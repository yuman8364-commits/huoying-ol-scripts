"""Serve the console assets. Only the explicit browser host has an API."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import select
import sys
import threading
import time
from urllib.parse import urlsplit
import webbrowser

WEB_FILES = ('index.html', 'styles.css', 'app.js', 'demo-data.js', 'native-adapter.js',
             'assets/favicon.svg', 'assets/demo-evidence.svg')
MIME = {'.js':'text/javascript', '.css':'text/css', '.html':'text/html', '.svg':'image/svg+xml'}
# No arbitrary attributes, paths, Python expressions or OS commands.
CALLS = frozenset(('get_state', 'poll_state', 'get_client_settings', 'get_task_order',
                   'get_onboarding', 'validate_plan', 'acknowledge_onboarding', 'complete_onboarding',
                   'save_client_settings', 'save_task_order', 'check_window', 'detect_leaders',
                   'start', 'stop', 'read_evidence', 'export_logs', 'open_logs', 'watch', 'disconnect'))
DESKTOP_ACTIONS = frozenset(('start', 'check_window', 'detect_leaders'))


def read_assets(folder):
    folder = Path(folder).resolve()
    assets = {}
    for name in WEB_FILES:
        path = folder / name
        if path.resolve() != path or not path.is_file() or not (data := path.read_bytes()):
            raise FileNotFoundError('界面资源缺失或异常，请完整解压客户端：' + name)
        assets[name] = data
    return assets


class ConsoleServer(ThreadingHTTPServer):
    """Serialize session expiry with dispatch. Never replay an interrupted command."""
    daemon_threads = True

    def __init__(self, folder, api):
        self.assets = read_assets(folder)
        self.api = api
        self.token = secrets.token_urlsafe(32) if api else None
        self.closed = threading.Event()
        self.watching = False
        self.lock = threading.Lock()
        self.last_seen = time.monotonic()
        super().__init__(('127.0.0.1', 0), _ConsoleHandler)
        self.host = f'127.0.0.1:{self.server_port}'

    def disconnect(self):
        with self.lock:
            if not self.closed.is_set():
                self.watching = False
                self.closed.set()
                if self.api is not None:
                    self.api.stop()


class _ConsoleHandler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        # Native pywebview injects its own bridge. The browser host never evaluates code.
        scripts = "'self'" if self.server.api else "'self' 'unsafe-eval'"
        self.send_header('Content-Security-Policy',
                         f"default-src 'none'; script-src {scripts}; style-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        super().end_headers()

    def _send(self, data, mime):
        self.send_response(200)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def do_GET(self):
        name = urlsplit(self.path).path.removeprefix('/') or 'index.html'
        if self.headers.get('Host') != self.server.host or name not in self.server.assets:
            return self.send_error(404)
        self._send(self.server.assets[name], MIME[Path(name).suffix])

    do_HEAD = do_GET

    def _watch(self):
        """One authenticated response stays open for the lifetime of the tab.

        Browsers need not deliver the last pagehide request. A dropped socket
        must still request a stop, even while the game has keyboard focus.
        """
        server = self.server
        with server.lock:
            if server.watching or server.closed.is_set():
                return self.send_error(403)
            server.watching = True
            server.last_seen = time.monotonic()
        try:
            self.close_connection = True
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Connection', 'close')
            self.end_headers()
            while not server.closed.is_set():
                self.wfile.write(b':\n\n')
                # No more requests on this connection. EOF or unexpected
                # incoming data invalidates this session immediately.
                if select.select([self.connection], [], [], 1)[0]:
                    break
        except OSError:
            pass
        finally:
            server.disconnect()

    def do_POST(self):
        server = self.server
        if self.path != '/api' or server.api is None:
            return self.send_error(404)
        if (self.headers.get('Host') != server.host
                or self.headers.get('Origin') != 'http://' + server.host
                or self.headers.get_content_type() != 'application/json'
                or not secrets.compare_digest(self.headers.get('Authorization', '').encode(),
                                              ('Bearer ' + server.token).encode())):
            return self.send_error(403)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 65536 or 'Transfer-Encoding' in self.headers:
                return self.send_error(413)
            request = json.loads(self.rfile.read(length).decode('utf-8'))
            if not isinstance(request, dict) or set(request) != {'method', 'args'}:
                return self.send_error(400)
            method, args = request['method'], request['args']
            if not isinstance(args, list) or method not in CALLS:
                return self.send_error(400)
            if method == 'watch':
                return self.send_error(400) if args else self._watch()
            if method == 'disconnect':
                server.disconnect()
                reply = {'ok':True}
            else:
                with server.lock:
                    if server.closed.is_set() or (method in DESKTOP_ACTIONS and not server.watching):
                        return self.send_error(403)
                    server.last_seen = time.monotonic()
                    reply = getattr(server.api, method)(*args)
            data = json.dumps(reply, ensure_ascii=True, allow_nan=False).encode()
        except (TypeError, ValueError, RecursionError, KeyError):
            return self.send_error(400)
        except Exception:
            return self.send_error(500)
        self._send(data, 'application/json')


def asset_server(folder, api=None):
    server = ConsoleServer(folder, api)
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval':.1},
                     daemon=True, name='HYOL-UI-assets').start()
    return server


def open_browser(url):
    """Keep the manual option available on desktops without a URL handler."""
    try:
        return webbrowser.open(url)
    except (OSError, webbrowser.Error):
        return False


def serve_browser(folder, api, *, no_open=False):
    """The fragment never travels in a GET. Closing the tab also stops the worker."""
    server = asset_server(folder, api)
    url = f'http://{server.host}/index.html?native=1&browser=1#{server.token}'
    try:
        if no_open or not open_browser(url):
            if sys.stdout is None:
                raise RuntimeError('未找到默认浏览器，请设置默认浏览器后重新打开。')
            print('请用本机浏览器打开以下会话地址。请勿分享，关闭前请先停止任务。', flush=True)
            print(url, flush=True)
        # Backgrounded browsers can throttle timers to once per minute.
        while not server.closed.wait(1):
            if time.monotonic() - server.last_seen > 130:
                break
    except KeyboardInterrupt:
        pass
    finally:
        server.disconnect()
        server.shutdown()
        server.server_close()
        while not api._can_close():
            time.sleep(.2)
        api._close()
    return 0
