"""Scripted observations only. No real input, waiting, or filesystem state."""
from dataclasses import replace
from types import SimpleNamespace
import unittest

import hyol_scheduler as hs

LEADER = hs.Account(1,'lead',180)
TEAM = hs.Team(2,('lead','other'))
PVP = hs.TEAM_ACTIVITY_BY_KEY['team_pvp']
STRONG = hs.TEAM_ACTIVITY_BY_KEY['strong_approach']


class Battle(hs.Scheduler):
    def __init__(self, frames, base='team2_team_pvp', start='pending'):
        self.frames = iter(frames)
        self.ledger = {base+'_start': start}
        self.reads = []
        self.inputs, self.waits, self.events, self.status = [], [], [], []
        self.state = SimpleNamespace(
            action_status=lambda _, key: self.ledger.get(key, 'new'),
            set_action=lambda _, key, status, detail: self.ledger.update({key:status}))
        self._ack_strong_score_result = self._ensure_strong_battle_x2 = lambda *a: False
        self._team_battle_start_visible = lambda page: page == 'lobby'
        self._battle_auto_on_visible = lambda page: page == 'automatic'
        self._team_members_auto_complete = lambda *a: True
        self._team_reward_result_visible = lambda page: page == 'reward'
        self.main_ready = lambda page: page == 'main'
        self.event = lambda name, *a, **kw: self.events.append(name)
        self.check_stop = lambda: None
        self._set_team_activity_status = lambda t, l, s, value, detail: self.status.append(value)
        self._close_team_activity_page = lambda *a: self.events.append('close')
        self.wait_absent = lambda *a, **kw: True
        self.wait_interruptible = self.waits.append
        self.capture = lambda: next(self.frames)

    def template(self, name, roi, frame, **kwargs):
        match = {'team_result_confirm.bmp':'result', 'team_return_anchor.bmp':'catalogue',
                 'team_instance_close.bmp':'group', 'battle_auto_off.bmp':'manual'}
        return (frame == match.get(name), 1., 0, 0)

    def _team_result_template(self, frame=None):
        self.reads.append(frame)
        return {'result':'team_result_confirm.bmp','fallback':'arena_result_confirm.bmp'}.get(frame)

    def click_template(self, leader, name, roi, dx, dy, action, anchors, **kwargs):
        self.inputs.append((name, dx, dy, action, kwargs))
        self.ledger[action] = 'pending'
        return True

    def commit_action(self, leader, action, detail):
        self.ledger[action] = 'done'


class TeamSettlementTests(unittest.TestCase):
    def test_resume_reads_each_result_once_and_tracks_two_independent_receipts(self):
        battle = Battle(['fallback','reward','main'])
        battle._resume_generic_team_battle(TEAM, LEADER, PVP, frame='already running')
        self.assertEqual(battle.inputs, [
            ('arena_result_confirm.bmp',64,19,'team2_team_pvp_result_confirm',dict(irreversible=True)),
            (hs.TEAM_REWARD_RESULT_TEMPLATE,64,19,'team2_team_pvp_reward_confirm',
             dict(irreversible=True,threshold=.90))])
        self.assertEqual(battle.status, ['done'])
        self.assertEqual(battle.events, ['team_activity_done'])
        self.assertEqual(battle.reads, ['fallback','reward','main'])

    def test_catalogue_alone_cannot_complete_poll_before_confirmations(self):
        battle = Battle(['catalogue','result','catalogue','reward','catalogue'])
        battle._poll_generic_team_activity(TEAM, LEADER, replace(PVP,require_reward_confirmation=True))
        self.assertEqual(battle.waits,[.4,.3,.4,.3])
        self.assertEqual(battle.events,['team_activity_done','close'])
        self.assertEqual([i[1:3] for i in battle.inputs],[(55,18),(64,19)])
        self.assertEqual(set(battle.ledger.values()), {'done'})

    def test_pending_result_or_reward_is_never_clicked_again(self):
        for key in ('reward','result'):
            for poll in (True, False):
                with self.subTest(key=key,poll=poll):
                    battle = Battle([key])
                    battle.ledger[f'team2_team_pvp_{key}_confirm'] = 'pending'
                    with self.assertRaisesRegex(hs.PendingError,'refusing duplicate'):
                        if poll:
                            battle._poll_generic_team_activity(TEAM, LEADER, PVP)
                        else:
                            battle._resume_generic_team_battle(TEAM, LEADER, PVP, frame='running')
                    self.assertFalse(battle.inputs or battle.status)

    def test_resume_does_not_credit_missing_result_or_failed_disappearance(self):
        battle = Battle(['catalogue'])
        with self.assertRaisesRegex(hs.PendingError,'without a committed result'):
            battle._resume_generic_team_battle(TEAM, LEADER, PVP, frame='running')
        self.assertFalse(battle.status)
        battle = Battle(['result'])
        battle.wait_absent = lambda *a,**kw: False
        with self.assertRaisesRegex(hs.PendingError,'result confirmation remained'):
            battle._poll_generic_team_activity(TEAM, LEADER, PVP)
        self.assertEqual(battle.ledger['team2_team_pvp_result_confirm'],'pending')
        self.assertFalse(battle.status)

    def test_completed_strong_attempt_still_requires_remaining_count(self):
        for page in ('main','catalogue'):
            battle = Battle(['result',page],base='team2_strong_approach_attempt_2')
            battle._resume_generic_team_battle(TEAM, LEADER, STRONG, frame='battle',attempt_index=2)
            self.assertEqual(battle.ledger['team2_strong_approach_attempt_2_complete'], 'done')
            self.assertEqual(battle.status,['running'])
            self.assertEqual(battle.events,['team_activity_attempt_completed'])

    def test_same_lobby_has_different_start_receipts(self):
        prefix = 'team2_group_instance_attempt_1'
        battle = Battle([], base=prefix)
        battle.ledger[prefix+'_battle_start'] = 'pending'
        battle.save_raw_evidence = lambda *args:'pending.bmp'
        with self.assertRaisesRegex(hs.PendingError, 'refusing duplicate'):
            battle._resume_team_instance_battle(TEAM, LEADER, frame='lobby', attempt_index=1)
        self.assertEqual(battle.events, ['team_battle_start_pending'])
        self.assertEqual(battle.inputs, [])
        battle = Battle([], start='pending')
        battle.ledger['team2_team_pvp_battle_start'] = 'pending'
        with self.assertRaisesRegex(hs.PendingError, 'refusing duplicate'):
            battle._resume_generic_team_battle(TEAM, LEADER, PVP, frame='lobby')
        self.assertEqual(battle.ledger['team2_team_pvp_start'], 'done')
        self.assertEqual(battle.ledger['team2_team_pvp_battle_start'], 'pending')
        self.assertEqual(battle.inputs, [])

    def test_group_uses_battle_start_and_its_own_return_page(self):
        base = 'team2_group_instance_attempt_1'
        battle = Battle(['result','reward','group'],base=base)
        battle.ledger[base+'_battle_start']='done'
        battle._resume_team_instance_battle(TEAM, LEADER, frame='battle',attempt_index=1)
        self.assertEqual(battle.ledger[base+'_complete'],'done')
        self.assertEqual(battle.events,['team_activity_attempt_completed'])
        self.assertEqual(battle.reads,['result','reward','group'])

    def test_missing_member_auto_receipt_cannot_credit_completed_attempt(self):
        battle = Battle(['main'],base='team2_strong_approach_attempt_1')
        battle.ledger['team2_strong_approach_attempt_1_result_confirm']='done'
        battle._team_members_auto_complete = lambda *a:False
        with self.assertRaisesRegex(hs.PendingError,'without all members'):
            battle._poll_generic_team_activity(TEAM, LEADER, STRONG,attempt_index=1)
        self.assertNotIn('team2_strong_approach_attempt_1_complete',battle.ledger)
        self.assertFalse(battle.status)

    def test_lobby_start_is_single_and_needs_disappearance_before_commit(self):
        for group in (False, True):
            for vanished in (True, False):
                with self.subTest(group=group, vanished=vanished):
                    base = 'team2_group_instance_attempt_1' if group else 'team2_team_pvp'
                    battle = Battle(['result', 'group' if group else 'main'], base)
                    battle.wait_absent = lambda name, *a, **kw: vanished or name != hs.TEAM_BATTLE_START_TEMPLATE
                    def begin():
                        if group:
                            battle._resume_team_instance_battle(TEAM, LEADER, frame='lobby', attempt_index=1)
                        else:
                            battle._resume_generic_team_battle(TEAM, LEADER, PVP, frame='lobby')
                    if vanished:
                        begin()
                    else:
                        with self.assertRaisesRegex(hs.PendingError, 'outcome is pending'):
                            begin()
                    starts = [i for i in battle.inputs if i[0] == hs.TEAM_BATTLE_START_TEMPLATE]
                    key = base + '_battle_start'
                    self.assertEqual(starts, [(hs.TEAM_BATTLE_START_TEMPLATE, 65, 23, key,
                                               dict(irreversible=True, threshold=.9))])
                    self.assertEqual(battle.ledger[key], 'done' if vanished else 'pending')
