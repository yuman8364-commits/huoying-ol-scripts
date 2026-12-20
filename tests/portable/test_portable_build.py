"""The redistributable packages must work without a writable installation."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]/'client'


class PortableBuild(unittest.TestCase):
    def test_one_offline_page_includes_all_assets_in_execution_order(self):
        from tools.build_portable import offline_page
        page = offline_page(ROOT/'web').decode()
        for ref in ('<script src=', 'href="styles.css"', 'assets/favicon.svg', 'assets/demo-evidence.svg'):
            self.assertNotIn(ref, page)
        self.assertIn('data:image/svg+xml;base64,', page)
        self.assertLess(page.index('id="run-dock"'), page.index('window.HYOL_DEMO'))
        self.assertLess(page.index('window.HYOL_DEMO'), page.index('window.HYOL_NATIVE'))
        self.assertIn('导入计划', page)

    def test_corrupt_download_is_rejected_before_any_extraction(self):
        from tools.build_portable import checked_archive
        with TemporaryDirectory() as d:
            path = Path(d)/'demo.zip'
            path.write_bytes(b'bad')
            with self.assertRaisesRegex(ValueError, 'SHA256'):
                checked_archive(Path(d), 'https://example.invalid/demo.zip', '0'*64)
            self.assertEqual(path.read_bytes(), b'bad')

    def test_local_profile_is_independent_of_the_source_and_preserves_settings(self):
        import hyol_app_paths as paths
        from tools.build_portable import prepare_client
        with TemporaryDirectory() as d, patch.dict('os.environ', LOCALAPPDATA=str(Path(d)/'中文 用户')), \
                patch.object(paths, '_portable_root', None):
            root = Path(d)/'发行 目录'
            prepare_client(ROOT, root, Path(d)/'stage')
            package = root/'hyol_bundle'
            first = paths.activate_portable(package)
            self.assertEqual(first, paths.application_root())
            self.assertEqual(first, (Path(d)/'中文 用户/HYOLPortableClient/client').resolve())
            self.assertIn(r'%LOCALAPPDATA%\HYOLPortableClient\state', (first/'HYOL_Daily.ini').read_text('utf-8'))
            self.assertTrue((root/'client/hyol_portable.py').is_file())
            self.assertTrue(any((root/'client/daruma_standalone/samples').glob('*.bmp')))
            self.assertFalse(any(root.rglob('desktop_settings.json')))
            self.assertFalse(any(root.rglob('*.pyc')))
            (first/'HYOL_Daily.ini').write_text('mine', encoding='utf-8')
            (first/'web/index.html').write_text('out of date', encoding='utf-8')
            paths.activate_portable(package)
            self.assertEqual((first/'HYOL_Daily.ini').read_text('utf-8'), 'mine')
            self.assertEqual((first/'web/index.html').read_bytes(), (ROOT/'web/index.html').read_bytes())
            self.assertNotEqual((package/'HYOL_Daily.ini').read_text('utf-8'), 'mine')

    def test_single_launcher_selects_the_host_architecture_even_under_wow64(self):
        from tools.build_portable import ARCHIVES, launcher
        self.assertEqual(set(ARCHIVES), {'x64','x86','arm64'})
        for name, suffix in (('x86', 'win32'),('x64','win_amd64'),('arm64','win_arm64')):
            files = [url.rsplit('/',1)[1] for url, digest in ARCHIVES[name]]
            self.assertTrue(files[0].endswith('.zip'))
            self.assertTrue(all(f.endswith(suffix+'.whl') for f in files if f.endswith('.whl')))
            for module in ('numpy-', 'pillow-'):
                self.assertTrue(any(f.startswith(module) for f in files))
        for opts in ('--doctor','--browser'):
            cmd = launcher(opts).decode('ascii')
            self.assertIn('PROCESSOR_ARCHITEW6432',cmd)
            self.assertIn('PROCESSOR_ARCHITECTURE',cmd)
            self.assertIn('ARM64',cmd)
            self.assertNotIn('--start',cmd)
            self.assertIn('pushd "%~dp0"', cmd)
            self.assertNotIn('\n',cmd.replace('\r\n',''))

    def test_x86_includes_the_additional_cpp_runtime_needed_by_numpy(self):
        from tools.build_portable import ARCHIVES
        self.assertTrue(any(url.endswith('/Microsoft.VCLibs.x86.14.00.Desktop.appx') for url, _ in ARCHIVES['x86']))

    def test_every_binary_is_checked_even_if_archive_says_x86(self):
        from tools.build_portable import install_runtime
        from zipfile import ZipFile
        with TemporaryDirectory() as d:
            path = Path(d)/'Microsoft.VCLibs.x86.14.00.Desktop.appx'
            with ZipFile(path, 'w') as package:
                pe = bytearray(512)
                pe[:2] = b'MZ'
                pe[60:64] = (128).to_bytes(4, 'little')
                pe[128:134] = b'PE\0\0\x64\x86'  # 64-bit DLL in an x86 archive
                package.writestr('msvcp140.dll', pe)
            with (patch('tools.build_portable.checked_archive', return_value=path),
                  self.assertRaisesRegex(ValueError, '架构不符')):
                install_runtime(Path(d), Path(d), 'x86')
            self.assertFalse((Path(d)/'msvcp140.dll').exists())

    def test_offline_scaling_checks_are_runnable_from_the_archive(self):
        from tools.build_portable import prepare_client
        with TemporaryDirectory() as temp:
            root = Path(temp)/'client'
            prepare_client(ROOT, root, Path(temp)/'work')
            command = (root/'ScreenTest.cmd').read_text('ascii')
            self.assertIn('benchmarks\\compatibility.py', command)
            self.assertNotIn('--start', command)
            self.assertEqual((root/'benchmarks/compatibility.py').read_bytes(),
                             (ROOT.parent/'benchmarks/compatibility.py').read_bytes())

    def test_missing_or_locked_resources_produce_actionable_startup_errors(self):
        import hyol_portable
        from io import StringIO
        from unittest.mock import patch
        for reason, expected in ((FileNotFoundError('missing'), '完整解压'),
                                 (PermissionError('denied'), '写入权限'),
                                 (ValueError('hash'), '完整解压')):
            with (self.subTest(error=type(reason)), patch.object(hyol_portable, 'activate_portable', side_effect=reason),
                  patch('sys.stderr', new_callable=StringIO) as errors, patch('hyol_desktop.entrypoint') as ui):
                self.assertEqual(hyol_portable.main(), 1)
                self.assertIn(expected, errors.getvalue())
                self.assertNotIn('Traceback', errors.getvalue())
                ui.assert_not_called()
