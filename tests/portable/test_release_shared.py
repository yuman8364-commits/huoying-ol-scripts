"""Audit only in-memory archives and disposable local resources."""
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import marshal
import sys

from tools import build_shareable_exe as single
from tools import build_shareable_folder as folder
from tools import prepare_generic_release as generic


class ReleaseTests(TestCase):
    def setUp(self):
        self.root = root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.package = root/'installed'
        self.package.mkdir()
        self.exe = self.package/'火影OL.exe'
        self.exe.write_bytes(b'inert fixture')
        self.bundle = root/'bundle'
        self.puzzle = 'assets/puzzle_backend/'+single.PUZZLE_NAME
        self.resources = {self.puzzle:b'image fixture', 'web/a.js':b'const a = 3'}
        for label, raw in self.resources.items():
            for base in (self.package,self.bundle):
                (base/label).parent.mkdir(parents=True,exist_ok=True)
                (base/label).write_bytes(raw)
        code = compile('x = 13', 'embedded.py','exec')
        (root/'hyol_case.py').write_bytes(b'\xef\xbb\xbfx = 13\r\n')
        self.reads = Counter()
        entries = {'hyol_case':marshal.dumps(code), **{'hyol_bundle/'+k:v for k,v in self.resources.items()}}
        def read(name):
            self.reads[name]+=1
            return entries[name]
        pyz = SimpleNamespace(toc={'hyol_case':0}, extract=lambda key: self.reads.update(['pyz']) or code)
        self.archive = SimpleNamespace(toc={k:('s' if k=='hyol_case' else 'x',) for k in entries},
                                       open_embedded_archive=lambda name:pyz, extract=read)
        reader = SimpleNamespace(CArchiveReader=lambda _:self.archive)
        self.enterContext(patch.dict(sys.modules,{'PyInstaller.archive.readers':reader}))
        self.enterContext(patch.object(single,'PUZZLE_SHA256',single.sha(self.resources[self.puzzle])))

    def test_metadata_and_source_check_share_one_read_per_archive_entry(self):
        result = single.audit_executable(self.root,self.exe,self.bundle,self.root/'samples')
        self.assertEqual(result['result'],'PASS',result['findings'])
        self.assertEqual(result['source']['modules_checked'],2)
        self.assertEqual(self.reads,Counter(['pyz',*self.archive.toc]))
        (self.root/'hyol_case.py').write_text('x = 14')
        (self.bundle/'web/a.js').write_text('changed')
        report = single.audit_executable(self.root,self.exe,self.bundle,self.root/'samples')
        self.assertEqual({x['issue'] for x in report['findings']},{'embedded_source_mismatch','embedded_resource_changed'})

    def test_folder_uses_the_manifest_snapshot_and_detects_resource_drift(self):
        raw = Path.read_bytes
        reads = Counter()
        def track(path):
            reads[path]+=1
            return raw(path)
        with patch.object(Path,'read_bytes',track):
            result = folder.audit_folder(self.root,self.package,self.bundle)
        self.assertEqual(result['result'],'PASS',result['findings'])
        self.assertEqual([reads[self.package/k] for k in self.resources],[1,1])
        (self.package/self.puzzle).write_bytes(b'different')
        report = folder.audit_folder(self.root,self.package,self.bundle)
        self.assertEqual({x['issue'] for x in report['findings']},{'resource_changed','puzzle_original_hash'})

    def test_generic_source_guide_and_private_preferences(self):
        for filename in single.CONFIGS:
            (self.root/filename).write_text('TabAccountNames=user\nAllowMarketPurchase=1\n')
        (self.root/'README_DESKTOP.md').write_bytes(b'guide')
        private = ('desktop_settings.json','desktop_task_order.json','LOGS/user.json','state/user.json')
        for name in private:
            path = self.package/name
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(b'private')
        result = generic.prepare(self.root,self.package,self.root/'public')
        target = Path(result['folder'])
        self.assertEqual((target/'README.md').read_bytes(),b'guide')
        for name in private:
            self.assertFalse((target/name).exists())
            self.assertEqual((self.package/name).read_bytes(),b'private')
        self.assertEqual((target/'web/a.js').read_bytes(),self.resources['web/a.js'])

    def test_archive_missing_resource_or_original_binary_cannot_pass(self):
        original = 'hyol_bundle/'+self.puzzle
        with patch.dict(self.archive.toc):
            self.archive.toc.pop(original)
            report = single.audit_executable(self.root,self.exe,self.bundle,self.root/'samples')
            self.assertEqual({x['issue'] for x in report['findings']},{'resource_manifest_mismatch','puzzle_original_hash'})
        with patch.object(single,'PUZZLE_SHA256','invalid'):
            report = single.audit_executable(self.root,self.exe,self.bundle,self.root/'samples')
            self.assertEqual(report['findings'],[dict(issue='puzzle_original_hash')])

    def test_privacy_scan_recurses_into_nested_constants_and_checked_tools(self):
        module = 'tools.preflight_live'
        text = 'x = ((1, ("private-label", 4)), 2)'
        (self.root/'tools').mkdir()
        (self.root/'tools/preflight_live.py').write_text(text)
        pyz = SimpleNamespace(toc={module:0},extract=lambda _:compile(text,'preflight_live.py','exec'))
        with patch.object(self.archive,'open_embedded_archive',return_value=pyz), \
                patch.object(single,'known_labels',return_value=['private-label']):
            report = folder.audit_folder(self.root,self.package,self.bundle)
            self.assertEqual(report['findings'],[dict(path=module,issue='known_personal_identifier')])

    def test_privacy_scan_preserves_the_wider_daruma_prefix(self):
        module = 'daruma_standalone_extra'
        code = compile('x = "private-label"','extra.py','exec')
        pyz = SimpleNamespace(toc={module:0}, extract=lambda _:code)
        with patch.object(self.archive,'open_embedded_archive',return_value=pyz), \
                patch.object(single,'known_labels',return_value=['private-label']):
            report = single.audit_executable(self.root,self.exe,self.bundle,self.root/'samples')
            self.assertIn(dict(module=module,issue='known_personal_identifier'),report['findings'])
