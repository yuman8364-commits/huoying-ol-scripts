"""Offline regressions for daily action routing and cooperative stage cleanup."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import hyol_scheduler as hs
from hyol_multi_solo import MultiSoloRunner
from hyol_training_record import unresolved_supported_tasks


class Actions(dict):
    scans = 0

    def items(self):
        self.scans += 1
        return super().items()


class DailyRoutingTests(unittest.TestCase):
    def setUp(self):
        self.account = account = hs.Account(1, 'test', 100)
        self.actions = Actions(daily_weekend_step={'status': 'pending'},
                               survival_result_confirm_2={'status': 'pending'},
                               daily_ranking_1_start={'status': 'pending'},
                               arena_1={'status': 'pending', 'manual': True},
                               daily_quiz_1={'status': 'done'}, invalid=None)
        state = NS(accounts={account.name: {'actions': self.actions}}, global_state={})
        scheduler = NS(accounts=[account], by_name={account.name: account}, state=state)
        self.runner = NS(account=account, scheduler=scheduler, save=Mock(),
                         records={'training_record': {'planned_tasks': ['ranking']}})
        self.runner.record = lambda task: self.runner.records.setdefault(task, {})
        self.owner = owner = object.__new__(MultiSoloRunner)
        owner.tasks = ('training_record', 'puzzle')
        owner.scheduler = scheduler
        owner.runners = {account.name: self.runner}

    @patch('hyol_manual_continuation.quarantined_external_action',
           side_effect=lambda row, name: row.get('manual', False))
    def test_pending_actions_follow_task_priority_in_one_pass(self, _):
        # Insertion order differs from both routing priorities.
        self.assertEqual(self.owner.unresolved_combat_task(self.account), 'training_record')
        self.assertEqual(self.actions.scans, 1)
        self.actions.scans = 0
        self.assertEqual(unresolved_supported_tasks(self.runner), ('ranking', 'survival'))
        self.assertEqual(self.actions.scans, 1)
        # In-place changes from a fresh reconciliation must take effect immediately.
        self.actions['arena_1']['manual'] = False
        self.assertEqual(self.owner.unresolved_combat_task(self.account), 'arena')
        self.actions['arena_1']['status'] = 'done'
        self.actions['daily_ranking_1_start']['status'] = 'done'
        self.actions['survival_result_confirm_2']['status'] = 'done'
        self.assertEqual(self.owner.unresolved_combat_task(self.account), 'puzzle')
        self.owner.tasks = ('weekend',)
        self.assertEqual(self.owner.unresolved_combat_task(self.account), 'weekend')

    def test_arena_exception_restores_original_account_scope_and_limits(self):
        owner, s = self.owner, self.owner.scheduler
        original = s.accounts
        owner.arena_target_mode, owner.arena_wins = 'wins', 3
        owner.startup_returned = {self.account.name}
        owner.manual_deferred, owner.excluded, owner.disconnected = set(), set(), set()
        owner.deferred = {}
        owner.check_account = Mock(return_value=True)
        owner.event = Mock()
        s.arena_target_mode, s.arena_attempt_limit = 'tickets', 6
        s.prepare_additional_arena_request = Mock()
        s.run_combat_interleaved = Mock(side_effect=hs.SafetyError('test'))
        with self.assertRaises(hs.SafetyError):
            owner._run_arena_stage()
        self.assertIs(s.accounts, original)
        self.assertEqual((s.arena_target_mode, s.arena_attempt_limit), ('tickets', 6))
        self.assertFalse(hasattr(s, 'arena_victory_target'))
        self.assertEqual(owner.event.call_args.args[0], 'multi_solo_arena_stage_elapsed')


class ScanReuseTests(unittest.TestCase):
    def test_focused_scan_keeps_page_history_without_cloning_discarded_ocr(self):
        import hyol_training_record as training
        from PIL import Image

        class OldPage(dict):
            def __deepcopy__(self, memo):
                raise AssertionError('Historical OCR pages are already retained by reference')

        old = dict(rows=[dict(task='ranking', notes=[])], pages=[OldPage(index=i) for i in range(80)])
        frame = Image.new('RGB', (8, 8))
        s = NS(content_guard=Mock(return_value=frame), save_raw_evidence=Mock(return_value='proof'),
               template=Mock(return_value=(False,)), wait_interruptible=Mock(), wait_until_main=Mock(return_value=True))
        rec = {}
        runner = NS(account=hs.Account(1, 'test', 100), scheduler=s, record=lambda _: rec,
                    save=Mock(), event=Mock(), click=Mock())
        changed = dict(task='arena', key='goal', progress_known=True, current=2, target=3,
                       proof_box=(0, 0, 4, 4), status_roi=(0, 4, 4, 8))
        with patch.multiple(training, open_record=Mock(return_value=((0, 0, 8, 8), (0, 0, 1, 1))),
                            layout=Mock(return_value=True), _seek_record_top=Mock(return_value=iter(())),
                            prior_goal_proofs=Mock(return_value=[]), observe_page=Mock(return_value=({}, [changed]))):
            result = training.drain_steps(training.scan_task_steps(runner, 'arena', 'test', old))
        self.assertEqual(len(result['pages']), 73)
        self.assertIs(result['pages'][0], old['pages'][-72])
        result['rows'][0]['notes'].append('changed')
        self.assertEqual(old['rows'][0]['notes'], [])
        self.assertEqual(result['rows'][1]['boundary_samples'], ['proof', 'proof'])

    def test_same_proof_files_are_decoded_once_across_both_complete_snapshots(self):
        import hyol_training_record as training
        from PIL import Image
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as folder:
            rows = []
            for i in range(3):
                path = Path(folder)/f'{i}.bmp'
                page = Image.new('RGB', (512, 100), 'white')
                page.putpixel((0, 0), (i, 0, 0))  # Distinct files with identical goal glyphs.
                page.save(path)
                rows.append(dict(evidence=str(path), proof_box=(25, 20, 400, 50),
                                 progress_known=True, current=1, target=2))
            snapshot = dict(scan_complete=True, rows=rows)
            runner = NS(record=lambda _: dict(latest=snapshot, before=snapshot))
            with patch.object(Image, 'open', wraps=Image.open) as load:
                self.assertEqual(len(training.prior_goal_proofs(runner)), 1)
                self.assertEqual(load.call_count, 3)
                self.assertEqual(len(training.prior_goal_proofs(runner)), 1)
                self.assertEqual(load.call_count, 3)

    def test_row_positions_are_reused_only_within_each_frame(self):
        import hyol_daily_observation as obs
        from PIL import Image
        frames = [Image.new('RGB', (1100, 730)) for _ in range(4)]
        hits = []
        def match(name, roi, frame=None, **kwargs):
            if name == obs.ROW_ASSETS['quiz']:
                hits.append(id(frame))
                return True, 1, 510, 320
            return name in ('daily_normal_tab_current.bmp', obs.DONE_ASSETS[0]), 0, 0, 0
        scheduler = NS(daily_observation_enabled=True, capture=Mock(side_effect=frames), template=match,
                       main_ready=Mock(return_value=True), verify_identity=Mock(return_value=(True,)),
                       check_stop=Mock(), wait_interruptible=Mock(), wait_until_main=Mock(return_value=True),
                       state=NS(day='2026-11-11'), diagnostics=NS(identifier='test'), save_raw_evidence=Mock())
        runner = NS(scheduler=scheduler, account=hs.Account(1, 'test', 100), record=lambda _: {},
                    click=Mock(), save=Mock(), event=Mock())
        with patch('hyol_escort.delivery_layout', return_value=None), patch('hyol_escort.daily_visible', return_value=True), \
             patch('hyol_identity_overlays.clear_hover_preview'), patch('hyol_ocr.recognize', return_value={'text': '0/3'}):
            row = obs.scan(runner, ['quiz'])['quiz']
        self.assertEqual(hits, [id(frames[1]), id(frames[2])])
        self.assertTrue(row['daily_complete'])
        self.assertEqual(row['remaining'], 0)


class DailyLifecycleTests(unittest.TestCase):
    def test_success_skips_old_summary_but_failed_return_preserves_it(self):
        import hyol_daily_tasks as daily
        r = object.__new__(daily.DailyRunner)
        r.task, r.current, r.selected_tasks = 'mail', '', ('mail',)
        r.account, r.records, r.path = hs.Account(1, 'test', 100), {}, None
        r.scheduler = Mock(config={}, content_click_count=0)
        r.scheduler.main_ready.return_value = True
        r.bind, r.prepare_request, r.mail = Mock(), Mock(), Mock()
        r.return_to_main = Mock()
        with patch.object(hs, 'ForegroundRuntimeLease'), patch.object(hs, 'atomic_json') as write, \
             patch.object(daily, 'read_json', return_value={'result': 0}) as read, \
             patch('hyol_daily_observation.before_tasks'):
            self.assertEqual(r.run(), 0)
            self.assertEqual(write.call_args.args[0].name, 'daily_mail_result.json')
            read.assert_not_called()
            r.records.clear()
            r.return_to_main.side_effect = hs.PendingError('missing proof')
            self.assertEqual(r.run(), 2)
            self.assertTrue(r.records['mail']['task_completed'])
            self.assertFalse(r.records['mail']['home_returned'])
            self.assertEqual(write.call_args.args[0].name, 'daily_mail_failure.json')
            read.assert_called_once()
            r.return_to_main.side_effect = None
            self.assertEqual(r.run(), 0)
            self.assertEqual(r.mail.call_count, 2)  # Re-enter only for the unresolved return.

    def test_latest_summary_reads_older_file_only_if_newer_is_invalid(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import os
        import hyol_daily_tasks as daily
        with TemporaryDirectory() as folder, patch.object(daily, 'read_json', wraps=daily.read_json) as read:
            root = Path(folder)
            older = root / 'daily_all_result.json'
            newest = root / 'daily_all_failure.json'
            older.write_text('{"result": 0}')
            os.utime(older, (10, 10))
            newest.write_text('{"result": 2}')
            self.assertEqual(daily.latest_client_result(root, 'all')['result'], 2)
            read.assert_called_once_with(newest)
            newest.write_text('{"result":')
            self.assertEqual(daily.latest_client_result(root, 'all')['result'], 0)

    def test_equal_tab_pixels_share_only_the_marker_search(self):
        from PIL import Image
        import hyol_multi_solo as multi
        with Image.open(hs.ASSETS / multi.TAB_MARKER_CORE) as src:
            marker = src.convert('RGB')
        frame = Image.new('RGB', (1800, 160), 'white')
        frame.paste(marker, (200, 10))
        with patch.object(hs, 'ncc_map', wraps=hs.ncc_map) as match:
            self.assertEqual(multi.tab_close_positions(frame), (196,))
            other = frame.copy()
            other.putpixel((10, 100), (7, 8, 9))
            self.assertEqual(multi.tab_close_positions(other), (196,))
            match.assert_called_once()
            other.paste(marker, (350, 10))
            self.assertEqual(multi.tab_close_positions(other), (196, 346))
            self.assertEqual(match.call_count, 2)
