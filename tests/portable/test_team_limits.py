"""Synthetic team counters, late starts, and observation boundaries."""
import unittest
from unittest.mock import Mock, patch

import hyol_scheduler as hs


class TeamLimitTests(unittest.TestCase):
    def setUp(self):
        s = self.s = object.__new__(hs.Scheduler)
        self.lead = s.active = hs.Account(1, 'lead', 100)
        self.team = hs.Team(1, ('lead','other'))
        s.event, s.state, s.switch_account = Mock(), Mock(), Mock()
        s.state.action_status.return_value = 'new'
        s.capture = Mock(side_effect=range(1,50))
        s._team_activity_status = Mock(return_value='running')
        s._team_activity_completion_verified = Mock(return_value=False)
        s._team_battle_start_visible = Mock(side_effect=lambda frame: frame == 1)
        s._team_result_template, s._team_reward_result_visible = Mock(return_value=None), Mock(return_value=False)
        s.template = lambda name,*args,**kw: (name != 'battle_auto_off.bmp', 1., 0, 0)
        s._battle_auto_on_visible = Mock(return_value=False)
        s._read_team_reward_remaining = Mock(return_value=2)
        s.click_template = Mock(return_value=True)
        s.wait_until_main = Mock(return_value=True)
        s._close_team_activity_page = Mock()
        s._finish_team_activity_at_zero = Mock()

    def test_delayed_battle_keeps_the_original_count_for_each_activity(self):
        for key in ('group_instance','strong_approach'):
            s, spec = self.s, hs.TEAM_ACTIVITY_BY_KEY[key]
            s.capture.reset_mock()
            s.capture.side_effect = range(1,50)
            s._next_team_attempt_index = Mock(side_effect=[1,2,2] if key == 'group_instance' else [1,1,2,2])
            if key == 'group_instance':
                s._resume_team_instance_battle = Mock()
                s.run_verified_group_instance(self.team, self.lead, 1)
                s._resume_team_instance_battle.assert_called_once_with(self.team, self.lead, 1, attempt_index=1)
                s.wait_until_main.assert_called_once_with(8)
            else:
                s._poll_generic_team_activity = Mock()
                s.run_verified_strong_approach(self.team, self.lead, spec, 1)
                s._poll_generic_team_activity.assert_called_once_with(self.team, self.lead, spec, attempt_index=1)
                s._close_team_activity_page.assert_called_once_with(self.lead, spec)
            self.assertEqual(s.event.call_args.args[0], 'team_selected_activity_target_complete')
            self.assertEqual(s.event.call_args.kwargs['completed_count'], int(key=='strong_approach'))
            s._finish_team_activity_at_zero.assert_not_called()

    def test_pending_start_with_visible_page_never_repeats(self):
        s = self.s
        s._team_battle_start_visible.return_value = False
        s._team_battle_start_visible.side_effect = None
        s._next_team_attempt_index = Mock(return_value=2)
        s.state.action_status.return_value = 'pending'
        s.save_raw_evidence = Mock(return_value='still-visible')
        for method, args in ((s.run_verified_group_instance, ()),
                             (s.run_verified_strong_approach,(hs.TEAM_ACTIVITY_BY_KEY['strong_approach'],))):
            with self.assertRaises(hs.PendingError):
                method(self.team, self.lead, *args)
            s.click_template.assert_not_called()
            s._finish_team_activity_at_zero.assert_not_called()

    def test_return_to_instance_catalogue_never_replays_an_old_card(self):
        s, base = self.s, 'team1_group_instance_attempt_1_'
        s._team_battle_start_visible = lambda frame: False
        s._next_team_attempt_index = Mock(return_value=1)
        s._resume_team_instance_battle = Mock(side_effect=hs.PendingError('resume original settlement'))
        original = {base+key:'done' for key in ('start','battle_start','result_confirm')}
        original.update({base+'auto_'+hs.slug(name):'done' for name in self.team.members})
        for left in (0, 2):
            s._read_team_reward_remaining.return_value = left
            for key in ('start','battle_start','result_confirm','reward_confirm','auto_'+hs.slug('other'),None):
                ledger = dict(original)
                if key:
                    ledger[base+key] = 'pending'
                s.state.action_status.side_effect = lambda name, action: ledger.get(action,'new')
                s._resume_team_instance_battle.reset_mock()
                with self.subTest(key=key, left=left), self.assertRaises(hs.PendingError):
                    s.run_verified_group_instance(self.team, self.lead, 1)
                self.assertEqual(s._resume_team_instance_battle.call_count, int(key is None))
                s.click_template.assert_not_called()
                s._finish_team_activity_at_zero.assert_not_called()

    def test_wanted_home_checks_refresh_after_switch_but_never_repeat_on_the_same_frame(self):
        s = self.s
        s.state.action_status.return_value = 'pending'
        s._team_members_auto_complete = Mock(return_value=False)
        s._ensure_team_members_auto = Mock()
        s._battle_auto_on_visible = lambda frame: frame == 1
        s._combat_active_visible = Mock(return_value=False)
        s.main_ready = Mock(side_effect=lambda frame: frame != 2)
        s.verify_identity = Mock(return_value=(True, {}))
        s.wait_interruptible, s.check_stop = Mock(), Mock()
        s.commit_action, s._set_team_activity_status = Mock(), Mock()
        with patch.object(hs, 'wanted_task_list_is_empty', return_value=True):
            s.run_verified_wanted(self.team, self.lead)
        s._ensure_team_members_auto.assert_called_once()
        self.assertEqual([c.args[0] for c in s.main_ready.call_args_list], list(range(1,8)))
        self.assertEqual([c.args[1] for c in s.verify_identity.call_args_list], list(range(3,8)))
        s.click_template.assert_not_called()
        s.commit_action.assert_called_once()
