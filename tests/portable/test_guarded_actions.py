"""Exercise the error and success paths with inert in-memory guards only."""
from types import SimpleNamespace
from unittest.mock import Mock
import unittest

import hyol_scheduler as hs


class GuardedActions(unittest.TestCase):
    def test_required_observation_keeps_the_failure_and_tests_truth_once(self):
        class Observation:
            def __init__(self, value):
                self.value, self.checked = value, 0

            def __bool__(self):
                self.checked += 1
                return self.value

        for value in (True, False):
            observed = Observation(value)
            if value:
                self.assertIsNone(hs.require_observation(observed, 'still open'))
            else:
                with self.assertRaisesRegex(hs.PendingError, '^still open$'):
                    hs.require_observation(observed, 'still open')
            self.assertEqual(observed.checked, 1)

    def test_blocked_transition_stays_pending_without_touching_the_worker(self):
        reason = 'original action not verified'
        self.assertIsNone(hs.pending_if(False, reason))
        with self.assertRaisesRegex(hs.PendingError, '^'+reason+'$'):
            hs.pending_if(True, reason)

    def test_required_click_forwards_every_check_exactly_once(self):
        scheduler = SimpleNamespace(click_template=Mock(return_value=True))
        request = (object(), 'target.bmp', (1, 2, 3, 4), 5, 6, 'receipt', ['anchor.bmp'])
        options = dict(irreversible=True, threshold=.95, anchor_threshold=.9, frame_predicate=object())
        hs.require_click(scheduler, *request, missing='pending', **options)
        scheduler.click_template.assert_called_once_with(*request, **options)

    def test_required_click_keeps_pending_and_does_not_absorb_guard_errors(self):
        scheduler = SimpleNamespace(click_template=Mock(side_effect=[False, hs.SafetyError('stop')]))
        request = (object(), 'target.bmp', (1, 2, 3, 4), 5, 6, 'receipt', ['anchor.bmp'])
        with self.assertRaisesRegex(hs.PendingError, '^pending$'):
            hs.require_click(scheduler, *request, missing='pending')
        with self.assertRaisesRegex(hs.SafetyError, '^stop$'):
            hs.require_click(scheduler, *request, missing='pending')
        self.assertEqual(scheduler.click_template.call_count, 2)

    def test_team_activities_retain_their_distinct_gates_and_entry_assets(self):
        self.assertEqual(tuple(hs.TEAM_ACTIVITY_BY_KEY),
                         ('wanted', 'group_instance', 'strong_approach', 'rescue_jinchuriki', 'team_pvp'))
        for name, spec in hs.TEAM_ACTIVITY_BY_KEY.items():
            if spec.runner == 'generic':
                self.assertEqual(spec.entry_templates, (name+'_entry.bmp',))
                self.assertEqual(spec.closed_template, name+'_closed.bmp')
                self.assertEqual(spec.page_anchor, name+'_anchor.bmp')
                self.assertEqual(spec.highest_unlocked, name+'_highest_unlocked.bmp')
                self.assertEqual(spec.free_template, 'team_activity_free.bmp')
                self.assertEqual(spec.result_confirm, 'team_result_confirm.bmp')
            self.assertEqual(spec.require_all_member_auto, name in ('group_instance', 'strong_approach'))
            self.assertEqual(bool(spec.reward_counter_prefix), spec.require_all_member_auto)
            self.assertEqual(spec.direct_start, name == 'strong_approach')
            self.assertEqual(spec.reward_only, name == 'team_pvp')
            self.assertEqual(spec.required_member_count, 2 if name == 'team_pvp' else None)
            self.assertEqual(spec.entry_navigation, 'daily_limited' if name in ('team_pvp', 'rescue_jinchuriki') else None)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        for key in ('hyol_navigation.group_card_result_visible', 'hyol_managed.first_card_prompt_visible',
                    'hyol_managed.stopped_panel_visible', 'hyol_navigation.home_visible'):
            self.enterContext(patch(key, return_value=False))
        self.account = hs.Account(1, 'lead', 180)
        self.frame = object()
        self.active = set()
        self.s = SimpleNamespace(
            template=lambda name, *a, **kw: (name in self.active, 1., 0, 0),
            click_template=Mock(return_value=True), wait_until_main=Mock(return_value=True),
            wait_absent=Mock(return_value=True), capture=Mock(return_value=self.frame),
            _arena_waiting_battle_visible=lambda frame:False, _battle_auto_on_visible=lambda frame:False,
            _battle_hud_visible=lambda frame:False, _team_activity_visible=lambda *a:False)

    def recover(self):
        return hs.Scheduler.recover_known_page(self.s, self.account, self.frame)

    def test_blocking_confirmation_prevents_background_close(self):
        self.active = {'arena_defeat_confirm.bmp', 'daily_practice_anchor.bmp'}
        self.assertFalse(self.recover())
        self.s.click_template.assert_not_called()

    def test_failed_map_toggle_does_not_release_to_main_or_try_another_panel(self):
        self.active = {'world_map_training_field.bmp', 'friends_panel_close.bmp'}
        self.s.click_template.return_value = False
        self.assertFalse(self.recover())
        self.s.click_template.assert_called_once_with(self.account, 'world_map_button.bmp',
            (1769, 69, 1839, 169), 7, 7, 'recover_close_world_map', ['world_map_training_field.bmp'])
        self.s.wait_until_main.assert_not_called()

    def test_catalogue_and_arena_keep_their_own_bounds_thresholds_and_delays(self):
        self.active = {'wanted_claim_task.bmp'}
        self.assertTrue(self.recover())
        self.s.click_template.assert_called_once_with(self.account, 'daily_practice_close.bmp',
            (1300, 280, 1400, 390), 20, 20, 'recover_close_wanted_task_catalogue',
            ['wanted_claim_task.bmp', 'daily_practice_close.bmp'], threshold=.86)
        self.s.wait_until_main.assert_called_once_with(8)
        self.active = {'arena_ready_anchor.bmp'}
        self.assertTrue(self.recover())
        self.s.click_template.assert_called_with(self.account, 'survival_close.bmp',
            (1550, 60, 1700, 200), 20, 20, 'recover_close_arena',
            ['arena_ready_anchor.bmp', 'survival_close.bmp'], threshold=.84, anchor_threshold=.84)
        self.s.wait_until_main.assert_called_with(6)

    def test_mail_warehouse_requires_a_second_independent_page(self):
        from unittest.mock import patch
        self.active = {'mail_warehouse_anchor.bmp'}
        with patch.object(hs.time, 'sleep'):
            self.assertFalse(self.recover())
        self.s.capture.assert_called_once()
        self.s.click_template.assert_called_once()
        self.s.wait_until_main.assert_not_called()


class ToolbarFallbacks(unittest.TestCase):
    def test_opaque_cores_keep_the_original_size_and_require_full_containment(self):
        sched = object.__new__(hs.Scheduler)
        frame, roi = object(), (100, 200, 300, 400)
        missing = False, .8, 10, 11
        for toolbar, core, dy in (
                ('ranking_toolbar.bmp', 'ranking_toolbar_core_20261109.bmp', 6),
                ('grocery_toolbar.bmp', 'grocery_toolbar_label_core_20261109.bmp', 48)):
            for x, y, ok in ((100, 200, True), (240, 330, True), (99, 200, False),
                             (100, 199, False), (241, 330, False), (240, 331, False)):
                with self.subTest(toolbar=toolbar, x=x, y=y):
                    sched.templates = Mock()
                    sched.templates.load.return_value.shape = (70, 60)
                    sched.templates.match.side_effect = [missing, (True, .99, x+6, y+dy)]
                    actual = sched.template(toolbar, roi, frame)
                    self.assertEqual(actual, (True, .99, x, y) if ok else missing)
                    sched.templates.match.assert_called_with(frame, hs.ASSETS/core, roi, threshold=.98)
                    if ok:
                        self.assertEqual(sched.templates.last_match_size, (70, 60))
            sched.templates = Mock()
            sched.templates.match.return_value = (True, .981, 111, 222)
            self.assertEqual(sched.template(toolbar, roi, frame), (True, .981, 111, 222))
            sched.templates.match.assert_called_once()
