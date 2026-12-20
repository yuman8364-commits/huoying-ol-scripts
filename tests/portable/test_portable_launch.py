"""Exercise a clean interpreter, a real loopback server and an inert UI boundary."""
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]


class PortableLaunch(unittest.TestCase):
    def run_clean(self, *args, cwd=None):
        # Embedded Windows Python lists its wheels explicitly in pythonXY._pth,
        # even with -I -S. Isolate the standard library on both distributions.
        clean = ('import sys, runpy; sys.path[:] = [p for p in sys.path if "site-packages" not in p];'
                 'sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0], run_name="__main__")')
        return subprocess.run([sys.executable, '-I', '-S', '-B', '-c', clean, str(REPO/'launch.py'), *args],
                              text=True, encoding='utf-8', errors='replace', capture_output=True, timeout=10, cwd=cwd)

    def test_help_and_doctor_need_no_desktop_packages(self):
        help_result = self.run_clean('--help')
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn('--doctor', help_result.stdout)
        self.assertIn('离线计划', help_result.stdout)
        result = self.run_clean('--doctor')
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report['offline_ready'])
        self.assertFalse(report['runtime_ready'])
        self.assertIn('numpy', report['missing'])
        self.assertIn('Pillow', report['missing'])

    def test_demo_report_is_honest_and_respects_the_callers_directory(self):
        with TemporaryDirectory() as folder:
            report = Path(folder)/'中文 目录'/'idle.json'
            result = self.run_clean('--demo', '--hidden', '--smoke-report', str(report.relative_to(folder)), cwd=folder)
            self.assertEqual(result.returncode, 0, result.stderr)
            info = json.loads(report.read_bytes())
            self.assertEqual((info['mode'], info['success'], info['game_input_count'],
                              info['game_task_started']), ('demo', True, 0, False))
            self.assertFalse(info['browser_rendered'])

    def test_offline_modes_cannot_start_even_when_no_dependencies_installed(self):
        for mode in ('--demo', '--doctor', '--browser'):
            result = self.run_clean(mode, '--task', 'puzzle', '--start')
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertNotIn('Traceback', result.stderr)

    @unittest.skipIf(sys.platform == 'win32', 'non-Windows dispatch')
    def test_non_windows_default_opens_an_isolated_file_without_a_worker(self):
        import hyol_desktop
        with patch('webbrowser.open', return_value=True) as opened:
            self.assertEqual(hyol_desktop.main([]), 0)
        self.assertEqual(opened.call_args.args[0], (REPO/'client/web/index.html').as_uri())

    def test_unavailable_windows_runtime_has_actionable_error_instead_of_demo(self):
        import hyol_desktop
        with patch.object(hyol_desktop, 'is_windows', return_value=True), \
                patch.object(hyol_desktop, 'missing_packages', return_value=['numpy']), \
                patch('webbrowser.open') as opened, self.assertRaises(SystemExit) as error:
            hyol_desktop.main([])
        self.assertEqual(error.exception.code, 2)
        opened.assert_not_called()


class InertController:
    def __init__(self):
        self.settings = None
        self.stopped = False

    def get_state(self):
        return {'status': 'idle', 'busy': False}

    def save_client_settings(self, config):
        self.settings = config
        return {'ok': True}

    def stop(self):
        self.stopped = True
        return {'ok': True}

    def _close(self):
        raise AssertionError('private methods are never addressable')


class BrowserTransport(unittest.TestCase):
    def start(self, controller=None):
        from hyol_browser import asset_server
        self.server = asset_server(REPO/'client/web', controller)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.host = f'127.0.0.1:{self.server.server_port}'
        self.assertEqual(self.server.server_address[0], '127.0.0.1')

    def send(self, method='POST', path='/api', body=None, **headers):
        connection = HTTPConnection(self.host, timeout=3)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, response.read(), response.headers
        finally:
            connection.close()

    def test_static_server_remains_read_only_and_never_lists_directories(self):
        self.start()
        self.assertNotEqual(self.send()[0], 200)
        for name in ('../HYOL_Daily.ini', '%2e%2e/logs', 'assets/', 'nonexistent.js'):
            self.assertEqual(self.send('GET', '/'+name)[0], 404)
        status, data, headers = self.send('GET', '/index.html?native=1')
        self.assertEqual(status, 200)
        self.assertIn(b'native-adapter.js', data)
        self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])

    def start_interactive(self):
        self.api = InertController()
        self.start(self.api)
        self.headers = {'Authorization':'Bearer '+self.server.token, 'Content-Type':'application/json',
                        'Origin':'http://'+self.host, 'Host':self.host}

    def test_write_requires_same_origin_host_session_and_json(self):
        self.start_interactive()
        body = b'{"method":"save_client_settings","args":[{"scope":"multi"}]}'
        for key, value in [('Origin','null'), ('Host','localhost'), ('Authorization','Bearer bogus'),
                           ('Content-Type','text/plain'), ('Origin','https://example.invalid')]:
            response = self.send(body=body, **{**self.headers, key:value})
            self.assertNotEqual(response[0], 200)
            self.assertIsNone(self.api.settings)
        self.assertEqual(self.send(body=body, **self.headers)[0], 200)
        self.assertEqual(self.api.settings, {'scope':'multi'})

    def test_invalid_calls_and_oversized_documents_are_denied(self):
        self.start_interactive()
        for data in (b'null', b'[]', b'{', b'{"method":"_close","args":[]}',
                     b'{"method":"get_state","args":{}}', b'x'*70000):
            self.assertIn(self.send(body=data, **self.headers)[0], (400, 403, 413))
        status, body, _ = self.send(body=b'{"method":"get_state","args":[]}', **self.headers)
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)['busy'])

    def test_lost_browser_connection_stops_even_without_a_close_message(self):
        from unittest.mock import Mock
        self.start_interactive()
        self.api.start = Mock(return_value={'ok': True})
        start = b'{"method":"start","args":[]}'
        watch = b'{"method":"watch","args":[]}'
        self.assertEqual(self.send(body=start, **self.headers)[0], 403)
        self.api.start.assert_not_called()
        stream = HTTPConnection(self.host,timeout=3)
        self.addCleanup(stream.close)
        stream.request('POST', '/api', body=watch, headers=self.headers)
        response = stream.getresponse()
        self.addCleanup(response.close)
        self.assertEqual(response.status, 200)
        self.assertTrue(response.readline().startswith(b':'))
        self.assertEqual(self.send(body=watch, **self.headers)[0], 403)
        self.assertEqual(self.send(body=start, **self.headers)[0], 200)
        response.close()
        stream.close()
        self.assertTrue(self.server.closed.wait(4))
        self.assertTrue(self.api.stopped)
        self.assertEqual(self.send(body=start, **self.headers)[0], 403)
        self.api.start.assert_called_once()

    def test_disconnect_invalidates_authorization_and_requests_stop(self):
        self.start_interactive()
        self.assertEqual(self.send(body=b'{"method":"disconnect","args":[]}', **self.headers)[0], 200)
        self.assertTrue(self.api.stopped)
        result = self.send(body=b'{"method":"save_client_settings","args":[{}]}', **self.headers)
        self.assertNotEqual(result[0], 200)
        self.assertIsNone(self.api.settings)


class HostFallbacks(unittest.TestCase):
    def test_redirected_cli_does_not_depend_on_an_english_windows_codepage(self):
        result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c',
            'import sys, runpy;sys.stdout.reconfigure(encoding="cp1252");sys.argv=sys.argv[1:];'
            'runpy.run_path(sys.argv[0],run_name="__main__")', str(REPO/'launch.py'), '--help'],
            capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('离线计划', result.stdout.decode('utf-8'))

    def test_desktop_respects_small_work_areas_and_dpi(self):
        from hyol_desktop import window_size
        self.assertEqual(window_size((2560,1400,96))[:2], (1180,820))
        for width,height,dpi in ((1366,728,120),(1024,552,96),(1920,1020,192),(800,538,120)):
            w,h,(min_w,min_h) = window_size((width,height,dpi))
            self.assertLessEqual(w*dpi, width*96)
            self.assertLessEqual(h*dpi, height*96)
            self.assertGreaterEqual(w, min_w)
            self.assertGreaterEqual(h, min_h)

    def test_browser_registration_error_still_prints_manual_address(self):
        from io import StringIO
        from unittest.mock import Mock
        import hyol_browser as browser
        server = Mock(host='127.0.0.1:7654', token='test-session')
        api = Mock()
        with (patch.object(browser, 'asset_server', return_value=server),
              patch.object(browser.webbrowser, 'open', side_effect=OSError('no handler')),
              patch.object(browser.sys, 'stdout', new_callable=StringIO) as output):
            self.assertEqual(browser.serve_browser('.', api), 0)
            self.assertIn('http://127.0.0.1:7654/index.html?native=1&browser=1#test-session', output.getvalue())
        server.disconnect.assert_called_once()
        api._close.assert_called_once()

    def test_bundler_needs_no_game_or_vision_dependencies(self):
        clean = ('import sys; sys.path[:]=[p for p in sys.path if "site-packages" not in p];'
                 'sys.path.insert(0,sys.argv[1]);from tools.build_shareable_exe import stage_release;'
                 'assert "numpy" not in sys.modules and "hyol_scheduler" not in sys.modules')
        result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', clean, str(REPO/'client')],
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
