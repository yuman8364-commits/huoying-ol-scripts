"""Single-file resource installation with small, disposable local fixtures."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import hyol_app_paths as app


class InstalledResources(TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.src, self.dst = base/'bundle', base/'client'
        self.files = {'DAILY_Client.ini':b'ClientEdition=clean', 'web/main.js':b'code', 'assets/a.bmp':b'image'}
        self.rows = []
        for name, data in self.files.items():
            path = self.src/name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
            self.rows.append(dict(path=name, sha256=hashlib.sha256(data).hexdigest()))
        self.manifest()

    def manifest(self, *extra):
        (self.src/'manifest.json').write_text(json.dumps(dict(format=1, files=[*self.rows, *extra])))

    def install(self):
        self.assertEqual(app.materialize_bundle(self.src,self.dst),self.dst)

    def test_recheck_equal_size_and_timestamp_keep_user_settings_and_journals(self):
        self.install()
        config = self.dst/'DAILY_Client.ini'
        config.write_bytes(b'ClientEdition=custom')
        journal = self.dst/'state.json'
        journal.write_text('user')
        code = self.dst/'web/main.js'
        st = code.stat()
        code.write_bytes(b'xxxx')
        os.utime(code, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.install()
        self.assertEqual(code.read_bytes(), b'code')
        self.assertEqual(config.read_bytes(),b'ClientEdition=custom')
        self.assertEqual(journal.read_text(),'user')
        with patch.object(app,'_EDITION_CACHE',None), patch.object(app,'application_root',side_effect=AssertionError):
            self.assertEqual(app.read_client_edition(self.dst),'custom')
        with patch.object(app.os,'replace',side_effect=AssertionError('unchanged resource rewritten')):
            self.install()

    def test_changed_source_never_repairs_a_target_or_installs_any_initial_config(self):
        self.install()
        changed = self.src/'assets/a.bmp'
        st = changed.stat()
        changed.write_bytes(b'xxxxx')
        os.utime(changed, ns=(st.st_atime_ns, st.st_mtime_ns))
        with self.assertRaises(ValueError):
            self.install()
        (self.dst/'DAILY_Client.ini').unlink()
        (self.dst/'web/main.js').write_bytes(b'dirty')
        with self.assertRaises(ValueError):
            self.install()
        self.assertFalse((self.dst/'DAILY_Client.ini').exists())
        self.assertEqual((self.dst/'web/main.js').read_bytes(),b'dirty')

    def test_bad_names_are_rejected_before_install(self):
        for name in ('', '../outside','assets/../web/main.js','web/main.js','/abs','a:b','a//b',r'a\b','./asset'):
            self.manifest(dict(path=name,sha256='bad'))
            with self.subTest(name=name),self.assertRaises(ValueError):
                self.install()
            self.assertFalse(self.dst.exists())

    def test_redirect_within_install_must_not_replace_user_settings(self):
        self.install()
        config = self.dst/'DAILY_Client.ini'
        code = self.dst/'web/main.js'
        config.write_bytes(b'user')
        code.unlink()
        try:
            code.symlink_to(config)
        except OSError as exc:
            self.skipTest(f'Creating a temporary symlink unavailable: {exc}')
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual(config.read_bytes(),b'user')

    def test_failed_repair_keeps_current_file_and_drops_only_its_temporary(self):
        self.install()
        code = self.dst/'web/main.js'
        code.write_bytes(b'old')
        with patch.object(app.os, 'replace', side_effect=OSError('locked')),self.assertRaises(OSError):
            self.install()
        self.assertEqual(code.read_bytes(),b'old')
        self.assertEqual(list(code.parent.iterdir()),[code])

    def test_redirected_folder_and_file_cannot_redirect_updates(self):
        self.install()
        out = self.src.parent/'other'
        out.mkdir()
        (out/'main.js').write_bytes(b'user')
        for path in (self.dst/'web/main.js',self.dst/'web'):
            folder = path.is_dir()
            path.rmdir() if folder else path.unlink()
            try:
                path.symlink_to(out if folder else out/'main.js',target_is_directory=folder)
            except OSError as exc:
                self.skipTest(f'Creating a temporary symlink unavailable: {exc}')
            with self.assertRaisesRegex(ValueError,'超出目录'):
                self.install()
            self.assertEqual((out/'main.js').read_bytes(),b'user')
            path.unlink()
