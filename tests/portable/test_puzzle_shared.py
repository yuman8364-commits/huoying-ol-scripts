"""Pure puzzle transitions. All observations and input requests are synthetic."""
import unittest
from datetime import datetime
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import hyol_puzzle as puzzle
import hyol_puzzle_backend as backend
import hyol_scheduler as hs
from hyol_log_messages import present_event
from hyol_progress_index import Projection
from hyol_task_progress import TASK_LABELS, action_task, complete


LAYOUT = (818, 222)
CLAIMED = ('claimed', LAYOUT)


class PuzzleProgress(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.s = s = Mock()
        s._dynamic_identity_materials = {}
        s.state.directory = Path(temp.name)
        s.state.action_status.return_value = 'new'
        s._generic_active_tab_x.return_value = 180
        s.capture.return_value = 'claimed'
        s.external_input_count = None
        s.save_raw_evidence.side_effect = lambda frame, account, label, phase: s.state.directory / (label+'.png')
        self.events = []
        self.request = dict(task='puzzle', required=1)
        self.runner = SimpleNamespace(
            scheduler=s, account=hs.Account(1, 'synthetic', 180), training_request=self.request,
            record=Mock(return_value={}), save=Mock(), click=Mock(), wait=Mock(),
            event=lambda name, **fields: self.events.append(dict(event=name, account='synthetic', **fields)))
        observations = patch.multiple(
            puzzle, select_layout=lambda *_: LAYOUT, _visible=lambda *_: False, game_layout=lambda *_: None,
            claim_state=lambda r, frame, *_: 'active' if isinstance(frame, Image.Image) else frame)
        observations.start()
        self.addCleanup(observations.stop)
        self.run_puzzle = self.resume()

    def resume(self):
        run = puzzle.PuzzleRun(self.runner, session_factory=None, at=datetime(2026, 10, 10, 12))
        run.open_selection = Mock(return_value=('active', LAYOUT))
        run._selection = Mock(return_value=CLAIMED)
        return run

    def assert_partial(self, count):
        event = self.events[-1]
        self.assertEqual(event['event'], 'daily_task_partial_complete')
        self.assertEqual(event['completed_difficulties'], count)
        self.assertNotIn('puzzle_daily_complete', [e['event'] for e in self.events])
        shown = present_event(event)
        self.assertFalse(shown['debug'])
        self.assertEqual(shown['task_label'], '拼图')
        self.assertIn(f'{count}/3', shown['message'])
        projection = Projection(TASK_LABELS, action_task)
        start = dict(event='daily_task_started', account='synthetic', task='puzzle')
        for i, entry in enumerate([start, *self.events]):
            projection.consume(entry, 'offline', i)
        cell = projection.cell_records()[('synthetic', 'puzzle')]
        self.assertEqual((cell['completed'], cell['remaining']), (count, 3-count))
        self.assertIs(cell['task_completed'], False)
        self.assertNotEqual(cell['status'], 'done')
        self.assertFalse(complete('puzzle', cell))

    def test_one_requested_claim_is_not_three_and_resume_does_not_repeat(self):
        run = self.run_puzzle
        run.run()
        self.assert_partial(1)
        self.assertEqual((run.record['status'], self.request['settled']), ('pending', 1))
        self.assertEqual(run._selection.call_count, 4)  # Three confirmations and the exit.
        self.runner.click.reset_mock()
        resumed = self.resume()
        resumed.run()
        resumed.open_selection.assert_not_called()
        self.assert_partial(1)
        self.runner.click.assert_called_once()
        self.assertEqual(self.runner.click.call_args.args[0], 'puzzle_select_close.bmp')

    def test_already_claimed_counts_for_day_but_not_for_training(self):
        run = self.run_puzzle
        run.open_selection.side_effect = [CLAIMED, ('active', LAYOUT)]
        run.run()
        self.assert_partial(2)
        self.assertEqual(self.request['settled'], 1)
        self.assertEqual(run.record['difficulties']['easy']['origin'], 'observed_claimed')
        self.assertEqual(run._selection.call_count, 6)

    def test_all_three_claims_keep_the_full_completion_event(self):
        self.request['required'] = 3
        run = self.run_puzzle
        run.run()
        self.assertTrue(puzzle.progress_complete(run.record, run.day))
        self.assertEqual(self.request['settled'], 3)
        self.assertEqual(self.events[-1], dict(event='puzzle_daily_complete', account='synthetic',
                         game_day=run.day, completed_difficulties=3, external_input_count=None))
        self.runner.click.reset_mock()
        self.resume().run()
        self.assertEqual(self.events[-1]['event'], 'puzzle_daily_already_complete')
        self.runner.click.assert_not_called()

    def test_failure_does_not_publish_a_summary_or_drop_the_first_proof(self):
        run = self.run_puzzle
        self.request['required'] = 2
        run.open_selection.side_effect = [('active', LAYOUT), ('unknown', LAYOUT)]
        with self.assertRaisesRegex(hs.PendingError, '状态无法核实'):
            run.run()
        self.assertEqual([e['event'] for e in self.events], ['puzzle_difficulty_complete'])
        self.assertEqual(run.record['status'], 'pending')
        self.assertTrue(self.resume().record['difficulties']['easy']['claim_evidence'])

    def test_missing_exit_after_one_claim_does_not_report_three(self):
        run = self.run_puzzle
        run._selection.side_effect = [CLAIMED]*3 + [('missing', None)]
        with self.assertRaisesRegex(hs.PendingError, '1/3.*退出'):
            run.run()
        self.assertNotIn('三个难度奖励已核实', run.record['last_error'])
        self.assertEqual([e['event'] for e in self.events], ['puzzle_difficulty_complete'])

    def test_pending_claim_needs_prior_proof_and_three_consecutive_frames(self):
        run = self.run_puzzle
        self.s.state.action_status.return_value = 'pending'
        before = self.s.state.directory / 'before.png'
        row = run.record['difficulties']['easy']
        row.update(phase='claim_pending', solved=True, claim_before_evidence=str(before))
        with self.assertRaisesRegex(hs.PendingError, '禁止重复点击'):
            run.run()
        self.runner.click.assert_not_called()
        Image.new('RGB', (1, 1)).save(before)
        resumed = self.resume()
        resumed._selection.side_effect = [CLAIMED]*2 + [('unknown', LAYOUT)] + [CLAIMED]*4
        resumed.run()
        self.assert_partial(1)
        self.assertEqual(resumed._selection.call_count, 7)
        self.runner.click.assert_called_once()
        self.assertEqual(self.runner.click.call_args.args[0], 'puzzle_select_close.bmp')


class PuzzleAnchors(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        assets = patch.object(hs, 'ASSETS', Path(temp.name))
        assets.start()
        self.addCleanup(assets.stop)
        self.name = 'puzzle_game_anchor.bmp'
        self.icon = Image.frombytes('L', (90, 50), Random(14).randbytes(4500))
        self.icon.save(hs.ASSETS / self.name)
        self.s = object.__new__(hs.Scheduler)
        self.s.templates = hs.TemplateStore(.95)
        self.s.detector = None
        self.runner = SimpleNamespace(scheduler=self.s)

    def frame(self, *points):
        image = Image.new('L', (1920, 1032), 55)
        for point in points:
            image.paste(self.icon, point)
        image._hyol_observations = {}
        self.s.templates.begin_frame(image)
        return image

    def test_two_templates_at_same_origin_and_repeated_peak_keep_full_match_order(self):
        second = 'puzzle_game_shell_core.bmp'
        self.icon.crop((0, 0, 80, 40)).save(hs.ASSETS / second)
        origin = (810, 420)
        first = self.frame(origin)
        for name in (self.name, second):
            self.assertEqual(puzzle._locate(self.runner, name, first)[2:], origin)
        repeated = self.frame((160, 220), origin)
        for name in (self.name, second):
            expected = hs.TemplateStore(.95).match(repeated, hs.ASSETS / name, hs.VIEW, .95)
            self.assertTrue(expected[0])
            self.assertEqual(puzzle._locate(self.runner, name, repeated), expected)

    def test_missing_primary_template_cannot_be_replaced_by_a_variant(self):
        image = self.frame((300, 210))
        missing = 'puzzle_game_shell_core.bmp'
        self.s.templates.variants[missing] = (self.name,)
        self.assertFalse(puzzle._locate(self.runner, missing, image)[0])

    def test_replacing_detector_after_a_negative_probe_keeps_model_decision(self):
        image = self.frame()
        self.assertFalse(puzzle._locate(self.runner, self.name, image)[0])
        prediction = hs.Detection(self.name, (200, 220, 290, 270), .99, 'synthetic', True)
        self.s.detector = SimpleNamespace(session=object(), manifest={'classes': [self.name]},
                                          predict=Mock(return_value=[prediction]), enabled_for=lambda name: True)
        self.assertEqual(puzzle._locate(self.runner, self.name, image), (True, .99, 200, 220))
        self.s.detector.predict.assert_called_once_with(image)


class PuzzleControls(unittest.TestCase):
    def test_duplicate_and_foreign_controls_fail_closed(self):
        api = Mock()
        items = [dict(text=t, kind='Button', pid=1) for t in backend.REQUIRED]
        session = backend.PuzzleScriptSession(None, None, api=api, executable='synthetic')
        session.window = dict(hwnd=1)
        api.children.return_value = items + items[:1]*2
        with self.assertRaisesRegex(hs.PendingError, '唯一识别：启动'):
            session._controls()
        api.contained.assert_not_called()
        api.children.return_value = items + [dict(text='启动', kind='ComboBox', pid=2)]
        api.contained.side_effect = [True]*5 + [False]
        with self.assertRaisesRegex(hs.PendingError, '进程树'):
            session._controls()
        self.assertEqual(api.contained.call_count, 6)
