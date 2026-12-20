"""Synthetic role masks and conflict receipts. No account or window is required."""
import base64
from unittest import TestCase
from unittest.mock import patch

import hyol_checkpoints as cp
import hyol_current_team_state as team


class LedgerTests(TestCase):
    def test_whole_role_ignores_surplus_bits_but_rejects_missing_pixels(self):
        row = dict(shape=[9, 9], mask=base64.b64encode(b'\xff' * 9 + b'\x00\x7fextra'))
        canonical = team._material(row)
        self.assertEqual(base64.b64decode(canonical['mask']), b'\xff' * 9 + b'\0\0')
        self.assertEqual(team._score(canonical, row), 1.)
        row['mask'] = base64.b64encode(b'\xff' * 10)
        with self.assertRaises(cp.CheckpointError):
            team._material(row)

    def test_single_local_action_never_serializes_its_evidence(self):
        row = dict(status='pending', evidence=[{'image':'one.png'}]*50)
        with patch.object(cp.json, 'dumps', side_effect=AssertionError('serialized without conflict')):
            view, = cp._action_views(row)
            self.assertIsNot(view, row)
            self.assertEqual(view, row)
        record = dict(row, checkpoint_conflict=[dict(row),dict(status='done')])
        self.assertEqual(cp._action_views(record), [row,dict(status='done')])

    def test_pending_scan_validates_even_after_a_match_and_keeps_evidence_independent(self):
        row = dict(status='pending', proof={'observations': [1, 2, 3]})
        versions = cp.action_versions(row)
        versions[0]['proof']['observations'].clear()
        self.assertEqual(row['proof']['observations'], [1, 2, 3])
        row['checkpoint_conflict'] = [dict(status='done'), None]
        with self.assertRaises(cp.CheckpointError):
            team._pending({'arena3v3_claim': row})


class DurableRows(TestCase):
    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import hyol_scheduler as hs
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.state = hs.StateStore(['role'], self.root, restore_history=False, execution_day='2026-11-01')
        self.account = self.state.accounts['role']

    def test_failed_write_preserves_previous_status_timestamp_and_pending_audit(self):
        from copy import deepcopy
        s = self.state
        s.set_action('role','opened','pending','intent')
        s.add_pending('role','mail','retry')
        prior = deepcopy((self.account,s.global_state))
        artifacts = {p:p.read_bytes() for p in self.root.rglob('*.json')}
        with patch('hyol_scheduler.now_iso',return_value='failed'), patch('hyol_scheduler.atomic_json',side_effect=OSError('full')):
            for setter,args in ((s.set_action,('role','opened','done')), (s.set_action,('role','other','pending')),
                                (s.set_module,('role','mail','done')), (s.set_market_offer,('role','key',{})),
                                (s.add_pending,('role','mail','other')), (s.resolve_pending,('role','mail'))):
                with self.subTest(fn=setter.__name__,key=args), self.assertRaises(OSError):
                    setter(*args)
                self.assertEqual((self.account,s.global_state),prior)
        self.assertEqual(artifacts,{p:p.read_bytes() for p in self.root.rglob('*.json')})

    def test_unresolved_conflict_cannot_be_lost_before_settlement(self):
        from hyol_errors import PendingError
        row = dict(status='pending', detail='first', checkpoint_conflict=[dict(status='pending',detail='second')])
        self.account['actions'] = {'claim':row}
        for status in ('pending','new','done'):
            with self.subTest(status=status), self.assertRaises(PendingError):
                self.state.set_action('role','claim',status,'rewrite')
            self.assertIs(self.account['actions']['claim'],row)

    def test_damaged_resolution_index_never_commits_a_cross_day_result(self):
        import hyol_scheduler as hs
        path = self.root/'checkpoint_resolutions.json'
        row = dict(status='pending',origin=dict(action='claim',token='prior'))
        self.account['actions'] = {'claim':row}
        self.state.save_account('role')
        original = self.state.account_paths['role'].read_bytes()
        for content in ('{', '{"prior":null}', '{"prior":{"token":"other","resolved_at":"2026-11-01"}}',
                        '{"prior":{"token":"prior","resolved_at":false}}'):
            with self.subTest(content=content):
                path.write_text(content)
                with self.assertRaises((cp.CheckpointError,hs.PendingError)):
                    self.state.set_action('role','claim','done','receipt')
                self.assertEqual(path.read_text(), content)
                self.assertIs(self.account['actions']['claim'], row)
                self.assertEqual(self.state.account_paths['role'].read_bytes(), original)
                with self.assertRaises(hs.PendingError):
                    hs.StateStore(['role'], self.root, execution_day='2026-11-02')

    def test_unusable_origin_cannot_retire_a_claim(self):
        for origin in ({'token':[]}, {'token':' '}, {'token':'prior','action':'other'}, 'broken'):
            row = dict(status='pending',origin=origin)
            self.account['actions'] = {'claim':row}
            with self.subTest(origin=origin), self.assertRaises(cp.CheckpointError):
                self.state.set_action('role','claim','done')
            self.assertIs(self.account['actions']['claim'],row)
            self.assertFalse((self.root/'checkpoint_resolutions.json').exists())

    def test_failed_account_write_cannot_resolve_yesterdays_action(self):
        self.account['actions'] = {'claim':dict(status='pending',origin=dict(token='prior'))}
        with patch.object(self.state,'save_account',side_effect=OSError('full')), self.assertRaises(OSError):
            self.state.set_action('role','claim','done','receipt')
        self.assertFalse((self.root/'checkpoint_resolutions.json').exists())
        self.assertEqual(self.state.action_status('role','claim'),'pending')
        self.state.set_action('role','claim','done','receipt')
        self.assertEqual(cp.read_checkpoint(self.root/'checkpoint_resolutions.json')['prior']['detail'],'receipt')
