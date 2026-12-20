"""Synthetic team rooms, activity decisions and interval ledgers only."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import hyol_scheduler as hs
import hyol_team_pipeline as pipeline
from hyol_checkpoints import encode_mask
from hyol_team_six import TeamSelection

LEADER = hs.Account(1, 'lead', 120)


class TeamPipelineTests(unittest.TestCase):
    def test_bond_score_goal_keeps_its_full_range_in_live_and_saved_observations(self):
        import hyol_bond_goals as goals
        from hyol_team_bond import TeamBondDriver

        driver = object.__new__(TeamBondDriver)
        driver.slot = dict(owner='lead')
        row = dict(owner='lead', kills=0, kill_cap=5, samples=['first', 'second'], evidence='second')
        driver.observe_members = lambda: {'lead': row}
        for limit in (0, 999, 1000, 99999):
            goals.validate_options('score', 160, limit, [(1, 'score', limit)])
            driver.goal = dict(mode='score', target=limit)
            proof = dict(run_id='run', after_battle=0, goal=driver.goal, members=driver.observe_members())
            rec = dict(run_id='run', completed=0, goal_observation=proof)
            for score in {0, limit, min(99999, limit+1)}:
                with self.subTest(limit=limit, score=score):
                    row['score'] = score
                    self.assertIs(driver.goal_reached(), score <= limit)
                    self.assertIs(goals.observation_verified(rec, ('lead',), driver.goal), score <= limit)
        row.update(score=0, claimed_tier=1000)
        for mode, limit in (('kills', 1000), ('score', 100000), ('score', True)):
            driver.goal = dict(mode=mode, target=limit)
            self.assertFalse(driver.goal_reached())

    def test_finishing_must_keep_names_slots_and_friend_shortcut_size_consistent(self):
        from hyol_team_six import TeamRunner

        runner = object.__new__(TeamRunner)
        accounts = [hs.Account(i, f'tab{i}', 100*i) for i in range(1,5)]
        state = SimpleNamespace(global_state={}, aliases={}, day='2026-11-01')
        runner.scheduler = SimpleNamespace(state=state, by_name={a.name:a for a in accounts}, accounts=accounts)
        runner.selection = TeamSelection(1,(2,),tasks=('wanted',))
        group = runner._new_team_cycle(accounts[0], (2,))
        row = runner._run_record(group)
        row['phase'] = 'done'
        self.assertEqual(runner._resume_finishing_team(), group)
        runner.selection = TeamSelection(1,(),True,('wanted',))
        self.assertIsNone(runner._resume_finishing_team())
        row['phase'] = 'managed'
        with self.assertRaises(hs.PendingError):
            runner._resume_finishing_team()
        state.global_state.clear()
        runner.selection = TeamSelection(1,(3,2),tasks=('wanted',))
        group = runner._new_team_cycle(accounts[0], (2,3))
        row = runner._run_record(group)
        row['phase'] = 'dissolve'
        self.assertEqual(runner._resume_finishing_team(), group)
        for change in (dict(leader_slot=True),dict(member_slots=[2.,3]),dict(members=['tab1','tab2','tab4']),
                       dict(members=['tab1','tab2','tab2']),dict(members=['tab2','tab1','tab3'])):
            state.global_state['generic_team_runs'][str(group.index)] = dict(row, **change)
            with self.subTest(change=change), self.assertRaises(hs.PendingError):
                runner._resume_finishing_team()
        for key, data in (('invalid',row),('0223',row), ('224',dict(row,base_index=224)),
                          ('223',dict(row,member_slots=None)), ('223',dict(row,base_index=223.)),
                          ('223',dict(row,member_slots=[2,'3'])), ('223',dict(row,identity_binding={
                              'tab1':'', 'tab2':'B', 'tab3':'C'}))):
            state.global_state['generic_team_runs'] = {key:data}
            with self.subTest(key=key, data=data), self.assertRaises(hs.PendingError):
                runner._resume_finishing_team()
        row.update(phase='done', selected_tasks=[])
        state.global_state['generic_team_runs'][str(group.index)] = row
        with self.assertRaises(hs.PendingError):
            runner._new_team_cycle(accounts[0], (2,3))

    def test_new_team_cannot_take_over_an_unfinished_member_or_leader(self):
        from hyol_team_six import TeamRunner
        accounts = [hs.Account(i,f'user{i}',100*i) for i in range(1,7)]
        r = object.__new__(TeamRunner)
        state = SimpleNamespace(global_state={},aliases={},day='2026-11-01')
        r.scheduler = SimpleNamespace(state=state,accounts=accounts,by_name={a.name:a for a in accounts})
        r.selection = TeamSelection(1,(2,3),tasks=('wanted',))
        row = r._run_record(r._new_team_cycle(accounts[0],(2,3)))
        for phase in ('tasks','dissolve','managed','unknown'):
            row['phase'] = phase
            for leader,members in ((1,(2,4)),(3,(4,)),(4,(5,2))):
                r.selection = TeamSelection(leader,members,tasks=('wanted',))
                with self.subTest(phase=phase,leader=leader), self.assertRaises(hs.PendingError):
                    r._resume_finishing_team()
            r.selection = TeamSelection(4,(),True,('wanted',))
            self.assertIsNone(r._resume_finishing_team())
            with self.assertRaises(hs.PendingError):
                r._new_team_cycle(accounts[3],(5,2))
            self.assertEqual(r._new_team_cycle(accounts[3],(5,6)).index,556)
        row['phase'] = 'done'
        self.assertEqual(r._new_team_cycle(accounts[3],(5,2)).index,525)

    def test_friend_shortcut_checks_previous_day_after_resolving_friends(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from hyol_team_six import TeamRunner

        accounts = [hs.Account(i,f'user{i}',100*i) for i in range(1,7)]
        r = object.__new__(TeamRunner)
        with TemporaryDirectory() as folder:
            state = SimpleNamespace(global_state={},aliases={},day='2026-11-01',directory=Path(folder))
            r.scheduler = SimpleNamespace(state=state,accounts=accounts,by_name={a.name:a for a in accounts})
            r.selection = TeamSelection(1,(2,),tasks=('wanted',))
            row = r._run_record(r._new_team_cycle(accounts[0],(2,)))
            old, state.global_state, state.day = state.global_state, {}, '2026-11-02'
            r.selection = TeamSelection(4,(),True,('wanted',))
            for phase in ('tasks','dissolve','managed'):
                row['phase'] = phase
                (state.directory/'2026-11-01.json').write_text(json.dumps(dict(old,date='2026-11-01')))
                r._restore_finishing_runs()
                with self.subTest(phase=phase), self.assertRaises(hs.PendingError):
                    r._new_team_cycle(accounts[3],(2,3))
                self.assertEqual(r._new_team_cycle(accounts[3],(5,6)).index,556)

    def test_pending_card_must_be_reconciled_by_managed_gate(self):
        from hyol_managed import CARD_ACTION
        from hyol_team_six import TeamRunner
        group = hs.Team(220, ('A','B'))
        for resolves, active in ((True, True),(False, True),(False, False)):
            with self.subTest(resolves=resolves, active=active):
                card = {'status':'pending'}
                runner = object.__new__(TeamRunner)
                runner.scheduler = s = Mock(by_name={name:hs.Account(i,name,100*i)
                                                      for i, name in enumerate(group.members,1)})
                s.state.accounts = {'A':dict(actions={CARD_ACTION:card}), 'B':{}}
                s.managed_active_score.return_value = 1 if active else 0
                s.state.action_status.side_effect = lambda name, key: card['status'] if name=='A' else 'new'
                s.run_managed_gate.side_effect = lambda account: card.update(status='done') if resolves else None
                row = dict(phase='managed')
                runner._released_record, runner._save_run = Mock(return_value=row), Mock()
                if resolves:
                    runner._finish_managed(group,s.by_name['A'])
                    self.assertEqual(row['phase'], 'done')
                else:
                    with self.assertRaises(hs.PendingError):
                        runner._finish_managed(group,s.by_name['A'])
                    self.assertEqual(card['status'], 'pending')
                    self.assertEqual(s.run_managed_gate.call_count, int(active))
                s.commit_action.assert_not_called()

    def test_dissolve_verifies_room_at_recognition_and_again_before_input(self):
        import hyol_team_six as six
        members = ('lead', 'member')
        team = hs.Team(10, members)
        s = object.__new__(six.SixTabScheduler)
        s.by_name = dict(zip(members, (LEADER, hs.Account(2, 'member', 300))))
        s.state = SimpleNamespace(action_status=lambda *a: 'new', aliases=dict(zip(members, 'AB')))
        s._session_identity = {1, 2}
        s._known_identity_materials = {}
        s.templates, s.wait_interruptible, s.check_stop = object(), Mock(), Mock()
        s.return_member_to_leaf, s.switch_account, s.open_team_room = Mock(), Mock(), Mock()
        s.main_ready = s.wait_template = lambda *args: True
        runner = object.__new__(six.TeamRunner)
        runner.scheduler = s
        runner._selected_tasks_complete = lambda *a: True
        runner._assert_no_unresolved = Mock()
        # Exercise the real template/point preflight. Stop before evidence is
        # written or any native adapter can be reached.
        s.config, s.no_content_clicks = {}, False
        s.check_input_pause = s.event = Mock()
        s.active_template = Mock(return_value=(True, .999, 1062, 340))
        submitted = s.save_evidence = Mock(side_effect=hs.PendingError('offline boundary'))
        s._saved_tab_mapping = dict
        s.ensure_window = Mock()
        s.active, s.generic_current_tab_x = LEADER, None
        title = np.ones(6, np.uint8)
        s._tab_title_masks = {1:title}
        for fault in ('third', 'final', 'leader', 'lost_identity', 'missing', 'rebound',
                      'wrong_tab', 'retitled', 'other_role', 'hidden', 'valid',
                      'pipeline_valid', 'pipeline_replaced', 'pipeline_tab', 'pipeline_other_owner'):
            pipeline_case = fault.startswith('pipeline_')
            submitted.reset_mock()
            s.wait_interruptible.reset_mock()
            s._session_identity = {1} if fault == 'lost_identity' else {1, 2}
            s._bound_identity_names = {1:'A', 2:'B'}
            def visible(s, name, box, frame, *a, **checks):
                if name == 'team_room_close.bmp':
                    return True
                return name == 'team_dissolve_button.bmp' and not (fault == 'leader' and frame == 3)
            def roster(frame, *args, **kwargs):
                if (fault, frame) == ('pipeline_replaced', 4):
                    return ('A', 'C')
                if fault == 'pipeline_other_owner':
                    return ('B', 'C')
                return ('A', 'C') if (fault, frame) in (('third', 3), ('final', 4)) else ('A', 'B')
            def capture():
                frame = next(images)
                if frame == 4 and fault == 'rebound':
                    s._bound_identity_names[2] = 'C'
                if frame == 4 and fault == 'missing':
                    del s._bound_identity_names[2]
                return frame
            images = iter(range(3 if pipeline_case else 1,5))
            s.capture = capture
            s._generic_active_tab_x = lambda i: 300 if i == 4 and fault in ('wrong_tab', 'pipeline_tab') else LEADER.tab_x
            s._title_mask = lambda i,x: 1-title if i == 4 and fault == 'retitled' else title
            s._bound_role_verified = lambda a,i: (fault!='hidden' and (i!=4 or fault!='other_role'), {}, fault!='hidden')
            with (self.subTest(fault=fault), patch.object(hs, 'Win32', object()),
                  patch('hyol_team_invitation.inspect', return_value=None),
                  patch('hyol_treasure_recognition.trap_layout', return_value=None),
                  patch.object(hs, 'login_prompt', return_value=False),
                  patch.object(hs, 'visible', side_effect=visible),
                  patch.object(six,'room_member_assignment', side_effect=roster),
                  self.assertRaises(hs.PendingError)):
                if pipeline_case:
                    roster_at_open = ('B','C') if fault == 'pipeline_other_owner' else ('A','B')
                    six.send_dissolve(s, LEADER, 'pipeline_trial_dissolve', (LEADER.name,),
                                      observed=roster_at_open, threshold=.98, missing='blocked')
                else:
                    runner._dissolve_after_tasks(team, LEADER)
            accepted = fault in ('valid', 'hidden', 'pipeline_valid')
            self.assertEqual(submitted.call_count, int(accepted), fault)
            self.assertNotIn('_closing_team', vars(s))
            if accepted:
                self.assertEqual(s.wait_interruptible.call_count, 0 if pipeline_case else 2)

    def test_room_recheck_requires_three_stable_frames_with_original_members(self):
        import hyol_team_six as six
        original = ('A','B')
        for samples in ((original,)*3, (original,)*2, (original,original,('B','A')),
                        (('A','C'),)*3, (('A','B','C'),)*3, (('A','A'),)*3):
            with self.subTest(samples=samples), patch.object(six,'room_observations',
                    return_value=enumerate(samples)) as observe:
                if samples == (original,)*3:
                    six.verify_dissolve_room(None, original)
                else:
                    with self.assertRaises(hs.PendingError):
                        six.verify_dissolve_room(None, original)
                self.assertTrue(observe.call_args.kwargs['captain_error'])

    def test_team_selection_uses_exact_tab_and_shortcut_types(self):
        for args in ((True, (2, 3)), (1.0, (2,)), (1, (2.0, 3)), (2, (True,)), (1, (), 1.5), (1, (2,), 0)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                TeamSelection(*args)
        self.assertEqual(TeamSelection(6, (1, 2)).members, (1, 2))
        self.assertTrue(TeamSelection(1, (), True).friend_shortcut)

    def test_same_room_reuses_scores_but_verifies_every_frame(self):
        rng = np.random.default_rng(23)
        masks = {name: rng.integers(0, 2, (18, 53), dtype=np.uint8) for name in 'abc'}
        room = Image.new('L', (1200, 780))
        def place(i, name):
            room.paste(Image.fromarray(masks[name] * 255), (730, 474 + i * 123))

        place(0, 'a')
        place(1, 'b')
        first = room.copy()
        s = Mock(state=SimpleNamespace(aliases={'lead': 'a'}), _known_identity_materials={
            name: dict(shape=mask.shape, mask=encode_mask(mask)) for name, mask in masks.items()})
        s.template.return_value = True, 1, 0, 0
        runner = object.__new__(pipeline.TeamPipelineRunner)
        runner.scheduler, runner.record = s, {'teams': {'1': {'owner': 'a'}}}
        s.capture.side_effect = [first] * 4
        with patch.object(hs, 'ncc', wraps=hs.ncc) as ncc:
            self.assertEqual(runner.snapshot(LEADER)[0], ('a', 'b'))
        self.assertEqual((s.check_stop.call_count, s.capture.call_count, ncc.call_count), (3, 4, 6))
        self.assertEqual([c.args[0] for c in s.wait_interruptible.call_args_list], [.35, .35])
        place(1, 'c')
        s.capture.side_effect = [first, first, first, room, room]
        with self.assertRaisesRegex(hs.PendingError, '已有队伍人数'):
            runner.snapshot(LEADER, leave_open=True)
        self.assertEqual(s.click_template.call_count, 2)

    def test_group_poll_reuses_frame_detections(self):
        s = Mock(run_context=None, config={})
        s._team_result_template.return_value = None
        s._team_reward_result_visible.return_value = s._team_battle_start_visible.return_value = False
        s._battle_auto_on_visible.return_value = True
        owner = Mock(scheduler=s, record={'id': 'test'}, verify_all_combatants=False)
        driver = pipeline.LeaderActivityRunner(owner, LEADER, {})
        driver.visible = Mock(return_value=False)
        rec = driver.record('group')
        rec['phase'] = 'running'
        with patch.object(hs, 'check_battle_watchdog') as guard:
            driver.tick('group')
            guard.assert_called_once()
            s._battle_auto_on_visible.assert_called_once()
            self.assertEqual(owner.save.call_count, 2)  # Initial timer and progress.
            driver.tick('group')
            self.assertEqual(owner.save.call_count, 3)  # Only progress changed.
        self.assertEqual(sum(c.args[0] == 'group_return_game_current.bmp'
                             for c in driver.visible.call_args_list), 2)
        self.assertEqual((rec['launched_battle'], driver.next_poll_seconds), (1, 8))
        self.assertNotIn('battle_result_observed_at', rec)

    def test_overlap_handles_replays_and_scales_without_pairwise_scans(self):
        class Timestamp(int):
            subtractions = 0
            def __sub__(self, other):
                Timestamp.subtractions += 1
                return super().__sub__(other)

        runner = object.__new__(pipeline.TeamPipelineRunner)
        runner.leaders = 1, 2
        a, b = ([dict(started_at=Timestamp(i+d), ended_at=Timestamp(i+d+2), result_observed=True)
                 for i in range(0, 400, 2)] for d in (0, 1))
        runner.record = {'teams': {str(i): {'tasks': {'group': {'battle_timing_intervals': rows}}}
                                   for i, rows in enumerate((a, b), 1)}}
        summary = runner._pipeline_timing_summary(410)
        self.assertEqual(summary['observed_battle_overlap_seconds'], 399)
        self.assertTrue(summary['battle_overlap_fully_observed'])
        b.reverse()
        self.assertEqual(runner._pipeline_timing_summary(410), summary)
        self.assertLess(Timestamp.subtractions, 10000)
        b[:] = [dict(started_at=start, ended_at=end) for start, end in ((3, 7), (1, 6), (8, 7))]
        summary = runner._pipeline_timing_summary(410)
        self.assertEqual(summary['observed_battle_overlap_seconds'], 9)
        self.assertFalse(summary['battle_overlap_fully_observed'])
