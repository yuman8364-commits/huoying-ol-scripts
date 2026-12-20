"""Diagnostics and timing tests use only in-memory frames and isolated files."""
from io import BytesIO
import json
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from PIL import Image

import hyol_diagnostics as diag
from hyol_performance import PerformanceMeter


class RunEvents(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.log = diag.Diagnostics(self.root)
        self.enterContext(patch.object(diag.platform, 'platform', return_value='test'))

    def test_scalar_event_is_an_independent_snapshot_without_json_decoding(self):
        fields = dict(hwnd=1, reason='归零', completed=True, ratio=-.32, page=None)
        with patch.object(diag, '_line', side_effect=AssertionError('redundant encode'), create=True), \
                patch.object(diag.json, 'loads', side_effect=AssertionError('redundant decode')):
            self.log.observe('result', fields)
        expected = dict(event='result', **fields)
        fields.clear()
        self.assertEqual(self.log.events[-1], expected)

    def test_nested_keys_paths_and_tuples_keep_original_json_rules(self):
        fields = dict(items=[(3, self.root), {1: True, '1': False}], event='override')
        expected = json.loads(json.dumps(fields, default=str))
        self.log.observe('sample', fields)
        fields['items'].clear()
        self.assertEqual(self.log.events[-1], expected)
        fields['items'].append(fields)
        with self.assertRaises(ValueError):
            self.log.observe('loop', fields)
        self.assertEqual(list(self.log.events), [expected])

    def test_tail_and_png_are_byte_exact_and_only_selected_events_export(self):
        for number in range(602):
            self.log.observe('step', dict(sequence=number))
        log = self.root/'one.jsonl'
        log.write_bytes(b'before' + b'x' * (4*1024*1024))
        frame = Image.frombytes('RGB', (160, 160), Random(7).randbytes(160*160*3))
        expected = BytesIO()
        frame.save(expected, format='PNG')
        with ZipFile(self.log.export(frame=frame, log_path=log)) as archive:
            name = 'last_game_frame.png'
            self.assertEqual(archive.read(name), expected.getvalue())
            self.assertEqual(archive.getinfo(name).compress_type, ZIP_STORED)
            self.assertEqual(archive.read('run_log_tail.jsonl'), log.read_bytes()[6:])
            rows = [json.loads(line) for line in archive.read('events.jsonl').splitlines()]
            self.assertEqual([row['sequence'] for row in rows], list(range(2, 602)))

    def test_small_flat_png_keeps_outer_compression(self):
        with ZipFile(self.log.export(frame=Image.new('RGB', (240, 120)))) as archive:
            self.assertEqual(archive.getinfo('last_game_frame.png').compress_type, ZIP_DEFLATED)

    def test_exception_arriving_after_snapshot_is_deferred_with_its_event(self):
        def delayed_platform():
            try:
                raise RuntimeError('second error')
            except RuntimeError:
                self.log.observe('later', {})
            return 'test'
        self.log.observe('first', {})
        with patch.object(diag.platform, 'platform', side_effect=delayed_platform):
            path = self.log.export()
        with ZipFile(path) as archive:
            self.assertEqual(json.loads(archive.read('events.jsonl')), {'event': 'first'})
            self.assertEqual(json.loads(archive.read('report.json'))['traceback'], '')
        with ZipFile(self.log.export()) as archive:
            self.assertIn('second error', json.loads(archive.read('report.json'))['traceback'])


class ScopedTimings(TestCase):
    def test_raising_switch_retains_child_counts_and_restores_original_scope(self):
        s = NS(active=NS(name='A'), templates=NS(match=lambda:None), _performance_task='mail')
        def switch(account):
            s.capture()
            raise RuntimeError('failure')
        for name in ('capture', 'template', 'click_point', 'click_template', 'save_raw_evidence',
                     'wait_interruptible', 'switch_account_for_combat'):
            setattr(s, name, lambda: None)
        s.switch_account = switch
        meter = PerformanceMeter(s)
        self.addCleanup(meter.close)
        with patch('hyol_performance.time.perf_counter', side_effect=[0,1,3,5,6,9]):
            with self.assertRaisesRegex(RuntimeError, 'failure'):
                s.switch_account(account=NS(name='B'))
            s.capture()
        rows = meter.snapshot()
        self.assertEqual(rows['capture'], dict(calls=2, seconds=5, exclusive_seconds=5))
        self.assertEqual(rows['switch_account'], dict(calls=1, seconds=5, exclusive_seconds=3))
        a, b = meter.scope_snapshot()
        self.assertEqual([a['account'], b['account']], ['A','B'])
        self.assertEqual(a['operations']['capture']['seconds'], 3)
        self.assertEqual(b['operations']['capture']['seconds'], 2)
