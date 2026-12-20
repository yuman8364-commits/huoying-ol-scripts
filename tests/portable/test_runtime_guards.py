"""Completion decisions must preserve all of the validated request options."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import hyol_runtime as rt


def batch(**options):
    req = rt.RunRequest(mode='multi', account_count=2, **options)
    accounts = [NS(name='A'), NS(name='B')]
    def done():
        return dict(status='done', task_completed=True, home_returned=True)
    def worker():
        return NS(records={**{t:done() for t in req.tasks}, 'managed':dict(done(), evidence='receipt')})
    return req, NS(scheduler=NS(accounts=accounts), excluded=[], startup_pending=[],
                   runners={a.name:worker() for a in accounts})


class DirectCommands(unittest.TestCase):
    def test_direct_requests_validate_counts_coordinates_and_flags_before_dispatch(self):
        import hyol_scheduler as hs
        hs.SchedulerCommand('arena', arena_victory_target=hs.ARENA_MAX_REQUESTED_WINS)
        hs.SchedulerCommand('arena', current_account='one', current_tab_x=50)
        hs.SchedulerCommand('team2', group_instance_count=0, strong_approach_count=0)
        for field in ('arena_victory_target', 'group_instance_count', 'strong_approach_count', 'current_tab_x'):
            for bad in (True, 100.5 if field == 'current_tab_x' else 1.5, '1'):
                args = {field:bad}
                if field == 'current_tab_x':
                    args.update(current_account='one')
                with self.subTest(field=field, bad=bad), self.assertRaises(ValueError):
                    hs.SchedulerCommand('arena', **args)
        for field in ('readonly_preflight', 'arena_additional_victories', 'generic_current_window'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                hs.SchedulerCommand('arena', **{field:'false'})


class Completed(unittest.TestCase):
    def test_valid_selection_survives_multi_account_finish(self):
        with self.assertRaises(ValueError):
            batch(tasks=('grocery',))
        req, runner = batch(tasks=('mail','grocery'), grocery_items=('secret_pages',))
        self.assertTrue(rt.completion_verified(req, runner, 0))
        runner.runners['B'].records['grocery']['task_completed'] = False
        self.assertFalse(rt.completion_verified(req, runner, 0))

    def test_verify_existing_request_without_revalidating_or_changing_it(self):
        req, runner = batch(tasks=('mail','welfare'))
        with patch.object(rt, 'RunRequest', side_effect=AssertionError('rebuilt request')):
            self.assertTrue(rt.completion_verified(req, runner, 0))
        self.assertEqual(req.mode, 'multi')
        rec = runner.runners['B'].records
        for task, field in [('mail','home_returned'), ('welfare','status'), ('managed','evidence'),
                            ('welfare','task_completed'), ('managed','task_completed')]:
            with self.subTest(task=task, field=field), patch.dict(rec[task], {field:None}):
                self.assertFalse(rt.completion_verified(req, runner, 0))
        rec['mail']['followup_check_due'] = True
        self.assertFalse(rt.completion_verified(req, runner, 0))

    def test_ranking_needs_a_proven_zero_in_all_three_views(self):
        from hyol_task_progress import complete
        from hyol_managed import task_settled_for_managed
        req, runner = batch(tasks=('ranking',), final_managed=False)
        for child in runner.runners.values():
            child.records['ranking'].update(zero_verified=True, remaining=0)
        local = runner.runners['B']
        local.record = local.records.get
        rec = local.record('ranking')
        for changes, valid in [({}, True), ({'zero_verified':False}, False),
                                ({'remaining':None}, False), ({'remaining':False}, False),
                                ({'remaining':2}, False), ({'followup_check_due':True}, False)]:
            with self.subTest(changes=changes), patch.dict(rec, changes):
                self.assertIs(rt.completion_verified(req, runner, 0), valid)
                self.assertIs(task_settled_for_managed(local, 'ranking'), valid)
                self.assertIs(complete('ranking', rec), valid)

        rec.pop('remaining')
        rec.pop('zero_verified')
        self.assertTrue(task_settled_for_managed(local, 'ranking'))
        self.assertFalse(rt.completion_verified(req, runner, 0))
        self.assertFalse(complete('ranking', rec))
        for partial in ({'remaining':0}, {'zero_verified':True}):
            with patch.dict(rec, partial):
                self.assertFalse(task_settled_for_managed(local, 'ranking'))

    def test_missing_accounts_and_pending_states_never_count(self):
        req, runner = batch(tasks=('training_record',), final_managed=False)
        self.assertFalse(rt.completion_verified(req, runner, 0))
        for child in runner.runners.values():
            child.records['training_record']['all_goals_complete'] = True
            child.records.pop('managed')
        self.assertTrue(rt.completion_verified(req, runner, 0))
        self.assertFalse(rt.completion_verified(req, runner, 130))
        for field in ('startup_pending', 'excluded'):
            with patch.object(runner, field, ['B']):
                self.assertFalse(rt.completion_verified(req, runner, 0))
        runner.runners.pop('B')
        self.assertFalse(rt.completion_verified(req, runner, 0))
        runner.scheduler.accounts.pop()
        self.assertFalse(rt.completion_verified(req, runner, 0))



class InterruptedRuns(unittest.TestCase):
    def test_failed_or_busy_wait_releases_our_handle_but_not_the_mutex(self):
        api = Mock()
        api.CreateMutexW.return_value = 15
        with patch.object(rt.hs.ctypes, 'windll', NS(kernel32=api), create=True):
            for code in [258, -1, OSError('failed')]:
                api.reset_mock()
                lease = rt.hs.ForegroundRuntimeLease()
                api.WaitForSingleObject.side_effect = [code]
                if code == 258:
                    self.assertFalse(lease.acquire())
                else:
                    with self.assertRaises(OSError):
                        lease.acquire()
                api.CloseHandle.assert_called_once_with(15)
                self.assertIsNone(lease.handle)
                lease.release()
                api.CloseHandle.assert_called_once_with(15)
                api.ReleaseMutex.assert_not_called()
            for code in [0, 128]:
                api.reset_mock()
                lease = rt.hs.ForegroundRuntimeLease()
                api.WaitForSingleObject.side_effect = [code]
                self.assertTrue(lease.acquire())
                api.CloseHandle.assert_not_called()
                lease.release()
                lease.release()
                api.ReleaseMutex.assert_called_once_with(15)
                api.CloseHandle.assert_called_once_with(15)

    def test_even_bad_pipeline_summary_or_cursor_publishes_pending_and_drops_resources(self):
        import hyol_run_context as rc
        import hyol_team_resume as resume
        req = rt.RunRequest(mode='team_then_multi', tasks=('mail',))
        for failing in ('report', 'cursor'):
            events = []
            worker = rt.RuntimeController(events.append, Path('synthetic'))
            worker.identifier = 'one'
            context = NS(directory=Path('synthetic'), begin=Mock(), activate=nullcontext,
                         stop=Mock(), interrupted=False, binding=None)
            runner = NS(scheduler=NS(), run=Mock(return_value=0), completed=Mock(return_value=True),
                        summary=Mock(return_value={'detail':'done'}))
            save = Mock(return_value={'resumable': True})
            if failing == 'report':
                runner.summary.side_effect = ValueError('report')
            else:
                save.side_effect = [None, KeyError('cursor')]
            with patch.object(rt.hs, 'ForegroundRuntimeLease') as lease, patch.object(rt.hs, 'atomic_json'), \
                 patch.object(rc.RunContext, 'create', return_value=context), \
                 patch.multiple(resume, read_candidate=lambda *a, **kw:None, save_cursor=save), \
                 patch.multiple(rt, shared_directory=lambda root:root, make_runner=lambda *a, **kw:runner,
                                manual_pause_status=lambda _:dict(paused=False),
                                preflight_live=lambda **kw:dict(status='ready', healthy=True, content_clicks=0)):
                worker._run(req)
            context.stop.set.assert_called_once()
            lease.return_value.release.assert_called_once()
            runner.run.assert_called_once()
            self.assertIsNone(worker.run_context or worker.scheduler or worker.runner)
            self.assertEqual([e['event'] for e in events[-2:]], ['unified_finished', 'unified_idle'])
            receipt = events[-2]
            self.assertEqual((receipt['status'], receipt['result']), ('pending', 2))
            self.assertIn(failing, receipt.get('save_error') or receipt['error_traceback'])
            if failing == 'report':
                self.assertEqual(save.call_args.kwargs['status'], 'pending')


class DurableJson(unittest.TestCase):
    def test_same_descriptor_synced_before_rename_without_replaying_write(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a' / 'state.json'
            value = {'组队':[1,2,3], 'done':False}
            previous = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True).encode()
            raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode()
            self.assertEqual(json.loads(previous), json.loads(raw))
            self.assertLess(len(raw), len(previous))
            real = os.replace
            def replace(src, dest):
                sync.assert_called_once()
                self.assertEqual(Path(src).read_bytes(), raw)
                if rename.call_count <= 2:
                    raise PermissionError('busy')
                real(src, dest)
            with patch.object(os, 'fdopen', wraps=os.fdopen) as opened, \
                 patch.object(os, 'fsync', wraps=os.fsync) as sync, patch.object(rt.hs.time, 'sleep') as pause, \
                 patch.object(os, 'replace', side_effect=replace) as rename:
                rt.hs.atomic_json(path, value)
                self.assertEqual(path.read_bytes(), raw)
                self.assertEqual(pause.call_count, 2)
                self.assertEqual(rename.call_count, 3)
                opened.assert_called_once()
                self.assertEqual(opened.call_args.args[0], sync.call_args.args[0])

    def test_old_and_new_checkpoint_bytes_share_exact_data(self):
        from hyol_checkpoints import decode_checkpoint
        data = dict(role='原角色', nested=[dict(value=2.5, active=True, origin=None, evidence='A\\B\\x.png')]*50)
        old = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True).encode()
        current = rt.hs.checkpoint_bytes(data)
        self.assertEqual(rt.hs.checkpoint_bytes(json.loads(old)), current)
        self.assertEqual(decode_checkpoint('old', old), decode_checkpoint('new', current))
        self.assertLess(len(current), len(old))

    def test_failure_leaves_last_good_checkpoint(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.json'
            path.write_bytes(b'{}')
            for operation in ('fsync', 'replace', 'fdopen'):
                with patch.object(os, operation, side_effect=PermissionError('busy')) as op, \
                     patch.object(rt.hs.time, 'sleep'), self.assertRaises(PermissionError):
                    rt.hs.atomic_json(path, {'next':True})
                self.assertEqual(op.call_count, 11 if operation=='replace' else 1)
                self.assertEqual(path.read_bytes(), b'{}')
                self.assertEqual(list(path.parent.iterdir()), [path])
            with self.assertRaises(TypeError):
                rt.hs.atomic_json(path, {'invalid': object()})
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(path.read_bytes(), b'{}')


class IntentCommit(unittest.TestCase):
    """Stop each inert input at its final mock, after checking the durable journal."""
    def setUp(self):
        hs = rt.hs
        root = Path(self.enterContext(TemporaryDirectory()))
        self.s = s = object.__new__(hs.Scheduler)
        s.state = hs.StateStore(['one'], root, restore_history=False, execution_day='2026-10-11')
        s.no_content_clicks = False
        s.hwnd = 0
        s.click_count = s.content_click_count = 0
        s.check_input_pause = Mock()
        s.screen_point = lambda x, y:(x, y)
        s.content_guard, s.save_evidence = Mock(return_value=object()), Mock(return_value=Path('proof.png'))
        self.path = s.state.account_paths['one']
        self.account = hs.Account(1, 'one', 80)
        self.input = Mock(side_effect=InterruptedError('offline boundary'))
        self.enterContext(patch.object(hs, 'Win32', NS(click=self.input)))
        self.write = self.enterContext(patch.object(hs, 'atomic_json', wraps=hs.atomic_json))

    def send(self):
        self.s.click_point(self.account, 85, 90, 'reward', ['reward.bmp'], irreversible=True)

    def test_the_first_persisted_intent_has_its_full_before_image(self):
        def boundary(*args, **kwargs):
            value = json.loads(self.path.read_bytes())['actions']['reward']
            self.assertEqual((value['status'], value.get('before_evidence')), ('pending', 'proof.png'))
            self.assertEqual(self.write.call_count, 1)
            raise InterruptedError('stop before input')
        self.input.side_effect = boundary
        with self.assertRaises(InterruptedError):
            self.send()
        with self.assertRaises(rt.hs.PendingError):
            self.send()
        self.input.assert_called_once()
        self.s.save_evidence.assert_called_once()

    def test_unwritable_receipt_never_dispatches_or_publishes_partial_state(self):
        self.write.side_effect = OSError('no space')
        with self.assertRaises(OSError):
            self.send()
        self.input.assert_not_called()
        self.assertFalse(self.path.exists())
        self.assertEqual(self.s.state.action_status('one', 'reward'), 'new')

    def test_nested_pending_origin_is_not_overwritten_by_a_new_attempt(self):
        row = dict(status='done', checkpoint_conflict=[dict(status='pending')])
        self.s.state.accounts['one'].setdefault('actions', {})['reward'] = row
        with self.assertRaises(rt.hs.PendingError):
            self.send()
        self.input.assert_not_called()
        self.write.assert_not_called()
        self.assertEqual(self.s.state.action_record('one', 'reward'), row)
