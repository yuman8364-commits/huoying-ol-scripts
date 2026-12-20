"""Offline checkpoints. A generic done flag cannot substitute for a claim or a handoff."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import hyol_desktop_settings as settings
import hyol_puzzle as puzzle
import hyol_runtime as runtime
import hyol_team_pipeline as team
from hyol_multi_solo import request_task_complete

DONE = dict(status='done', task_completed=True, home_returned=True)
DAY = '2026-10-11'


def pipeline(task, rec, day=DAY):
    owner = object.__new__(team.TeamPipelineRunner)
    owner.tasks, owner.leaders, owner.solo_tasks = ('wanted',), (1,), (task,)
    owner.managed_enabled = False
    names = ['A', 'B']
    slot = dict(status='done', members=names, home_returned=True, dissolve_evidence='released',
                tasks={'wanted':dict(DONE, evidence='ok', empty_evidence='empty')})
    plan = team.calendar_task_plan((task,), day)
    owner.record = dict(phase='done', solo_result=0, teams={'1':slot}, required_account_count=2,
                        expected_accounts=names, execution_day=day, request={'solo_tasks':[task]},
                        solo_eligible=names, solo_records={a:{task:deepcopy(rec)} for a in names},
                        requested_solo_tasks=plan['requested_tasks'], effective_solo_tasks=plan['effective_tasks'],
                        calendar_skipped_tasks=plan['calendar_skipped'])
    return owner


@patch('hyol_puzzle.activity_day', return_value=DAY)
class Receipts(unittest.TestCase):
    def check(self, owner, success, pending):
        self.assertIs(owner.completed(), success)
        summary = owner.summary()
        self.assertEqual(summary['batch_status'], 'complete' if success else 'pending')
        self.assertEqual(len(summary['solo_pending']), pending)

    def test_task_specific_evidence_applies_to_every_account_and_summary(self, _):
        for task in ('ranking','training_record','puzzle','escort','daruma','weekend','anniversary'):
            with self.subTest(task=task):
                self.check(pipeline(task, DONE), False, 2)
        for task, proof in (
            ('mail', {}),
            ('ranking', dict(remaining=0, zero_verified=True)),
            ('training_record', dict(all_goals_complete=True)),
            ('daruma', dict(zero_verified=True, remaining=0, zero_evidence='zero', checkpoint='c')),
            ('anniversary', dict(anniversary=dict(available_claims_verified=True, confirmed_days=[1],
                                                 completion_evidence='receipt'))),
            ('escort', dict(completion_policy='coupon_priority_remaining', policy_leg_start=0,
                            policy_baseline_remaining=0, legs=[], remaining_after=0, remaining_zero_samples=['a','b']))):
            with self.subTest(task=task):
                owner = pipeline(task, dict(DONE, **proof))
                self.check(owner, True, 0)
                owner.record['solo_records']['B'][task]['followup_check_due'] = True
                self.check(owner, False, 1)

    def test_deferred_mail_preserves_earlier_intent_without_promoting_an_old_receipt(self, _):
        owner = pipeline('mail', DONE)
        owner.deferred_solo_tasks = ('mail',)
        pending = {'status':'pending', 'before_evidence':'initial'}
        ledgers = {'A':{}, 'B':{'actions':{'mail_claim_all_network_1':pending}}}
        owner.solo = NS(scheduler=NS(state=NS(accounts=ledgers)), runners={})
        original = deepcopy(owner.record)
        self.check(owner, False, 1)
        self.assertEqual(owner.summary()['solo_pending'][0]['account'], 'B')
        self.assertEqual(owner.record, original)
        self.assertEqual(pending, {'status':'pending', 'before_evidence':'initial'})
        pending['status'] = 'done'
        self.check(owner, True, 0)

    def test_weekend_bundle_needs_both_children_and_same_activity_day(self, _):
        rows = {d.key:dict(solved=True, claimed=True, claim_evidence='ok') for d in puzzle.DIFFICULTIES}
        board = dict(status='done', game_day=DAY, difficulties=rows)
        legacy = dict(DONE, puzzle=board, remaining=0, zero_verified=True, zero_evidence='zero', daruma_game_day=DAY)
        current = dict(legacy, daruma_engine='standalone', checkpoint='checkpoint')
        for proof in (legacy, current):
            self.check(pipeline('weekend', proof), True, 0)
        for changes in (dict(daruma_game_day='2026-10-10'), dict(remaining=1), dict(remaining=False),
                        dict(zero_evidence=''), dict(zero_verified=1), dict(checkpoint='')):
            proof = dict(current, **changes)
            self.check(pipeline('puzzle', proof), True, 0)
            self.check(pipeline('weekend', proof), False, 2)
        rows['hard']['claim_evidence'] = ''
        for task in ('puzzle','weekend'):
            self.check(pipeline(task, current), False, 2)

    def test_observed_closure_satisfies_request_without_claiming_it(self, _):
        closed = dict(status='skipped', task_completed=False, home_returned=True,
                      availability=dict(status='not_open', observed=True))
        owner = pipeline('anniversary', closed)
        self.check(owner, True, 0)
        self.assertEqual(owner.record['solo_records']['A']['anniversary'], closed)
        for change in (dict(followup_check_due=True), dict(availability={}), dict(home_returned=1)):
            with patch.dict(closed, change):
                self.assertFalse(request_task_complete('anniversary', closed, final=True))
                self.check(pipeline('anniversary', closed), False, 2)

    def test_malformed_records_never_complete(self, _):
        for value in ([], None, 'done', False):
            with self.subTest(value=value):
                self.check(pipeline('anniversary', value), False, 2)
                self.check(pipeline('mail', value), False, 2)
        for change in (dict(solo_result=False), dict(solo_result=0.0), dict(expected_accounts=['A',[]]),
                       dict(solo_eligible='AB'), dict(teams={'1':None}), dict(solo_records={'B':[]})):
            with self.subTest(change=change):
                owner = pipeline('mail', DONE)
                owner.record.update(change)
                self.assertFalse(owner.completed())
                self.assertEqual(owner.summary()['batch_status'], 'pending')
        owner = pipeline('mail', DONE)
        owner.leaders = owner.solo_tasks = ()
        owner.tasks = ('bond',)
        owner.record = dict(phase='done', solo_result=0, teams={}, completion_scope='captains_only')
        self.assertFalse(owner.completed())


class TeamRelease(unittest.TestCase):
    def test_unobserved_user_pair_resumes_only_on_the_original_tags(self):
        runner = pipeline('mail', DONE)
        runner.preformed_duos, runner.preformed_pairs = True, ((1, 2),)
        runner.scheduler = Mock(accounts=[NS(name='a'), NS(name='b')], _bound_identity_names={1:'A',2:'B'})
        slot = runner.record['teams']['1']
        slot.clear()
        slot.update(status='pending', tasks={}, owner='A', leader_slot=1, members=['A','B'],
                    membership_source='user_preformed_pairs')
        runner._resume_leaders(runner.record, [1])
        for bad in (dict(owner='X'), dict(members=['B','A']), dict(leader_slot=True),
                    dict(tasks={'wanted':{}}), dict(phase='dissolve'), dict(membership_source=None)):
            with self.subTest(bad=bad), patch.dict(slot, bad), self.assertRaises(team.hs.PendingError):
                runner._resume_leaders(runner.record, [1])

    def test_restored_team_never_replaces_original_room_with_another_party(self):
        for status in ('pending', 'complete'):
            runner = pipeline('mail', DONE)
            runner.record['id'], runner.save = 'test', Mock()
            runner.run_context, runner.drivers, runner.event = NS(pipeline_resume=True), {}, Mock()
            a = NS(name='acct1', index=1)
            runner.scheduler = s = Mock(accounts=[a], by_name={a.name:a}, active=None,
                                         _bound_identity_names={1:'A', 2:'B', 3:'C'})
            s.state.action_status.return_value = 'new'
            runner.snapshot = Mock(return_value=(['A','C'], 'other'))
            slot = runner.record['teams']['1']
            slot.update(status=status, leader_slot=1, owner='A', team_evidence='original')
            slot.pop('dissolve_evidence')
            runner.prepare_teams()
            runner.run_teams()
            self.assertEqual((slot['members'], slot['team_evidence'], slot['status']), (['A','B'], 'original','pending'))
            self.assertEqual(runner.snapshot.call_count, 1)
            s.click_template.assert_not_called()

    def test_incomplete_wanted_receipt_blocks_dissolve_and_resumed_handoff(self):
        runner = pipeline('mail', DONE)
        runner.record['id'] = 'test'
        runner.run_context = NS(pipeline_resume=True)
        runner.scheduler = Mock(accounts=[NS(name='A')])
        runner.scheduler.switch_account.side_effect = AssertionError('must not switch before receipt validation')
        slot = runner.record['teams']['1']
        wanted = slot['tasks']['wanted']
        for key in ('empty_evidence', 'home_returned', 'evidence', 'task_completed'):
            with self.subTest(key=key), patch.dict(wanted, {key: None}):
                with self.assertRaises(team.hs.PendingError):
                    runner.dissolve(1, slot)
                with self.assertRaises(team.hs.PendingError):
                    runner.prepare_teams()
        runner.scheduler.switch_account.assert_not_called()
        runner.scheduler.click_template.assert_not_called()
        runner.tasks = ('group_instance', 'wanted')
        skip = dict(status='not_open', evidence='closed', home_returned=True, task_credit=False)
        slot['tasks']['group'] = dict(availability=skip)
        runner.prepare_teams()
        self.assertFalse(runner.completed())

    def test_pending_dissolve_can_be_confirmed_without_crediting_a_missing_task(self):
        runner = pipeline('mail', DONE)
        runner.record['id'], runner.save = 'test', Mock()
        runner.scheduler = s = Mock(accounts=[NS(name='A')])
        slot = runner.record['teams']['1']
        slot['tasks']['wanted'].pop('empty_evidence')
        s.state.action_status.side_effect = ['pending', 'new', 'pending', 'pending']
        with self.assertRaises(team.hs.PendingError):
            runner.dissolve(1, slot)
        with patch.object(team, 'verify_unteamed', return_value='alone'), patch('hyol_navigation.return_to_leaf', return_value=True):
            runner.dissolve(1, slot)
        s.click_template.assert_not_called()
        s.commit_action.assert_called_once()
        self.assertEqual(slot['dissolve_evidence'], 'alone')
        with self.assertRaises(team.hs.PendingError):
            runner._require_release(1, slot)
        self.assertFalse(runner.completed())

    def test_restart_after_dissolve_keeps_original_room_and_reconciles_only(self):
        for status, change, expected in (
                ('pending', {}, 'done'), ('done', {'status':'pending'}, 'done'),
                ('new', {}, 'pending'), ('pending', {'owner':'Z'}, 'pending'),
                ('pending', {'leader_slot':2}, 'pending'), ('pending', {'leader_slot':True}, 'pending'), ('pending', {'members':['A','A']}, 'pending'),
                ('pending', {'team_evidence':None}, 'pending')):
            with self.subTest(status=status, change=change):
                runner = pipeline('mail', DONE)
                runner.record['id'], runner.save = 'run', Mock()
                runner.run_context = NS(pipeline_resume=True)
                account = NS(name='acct1', index=1)
                runner.scheduler = s = Mock(accounts=[account], by_name={account.name:account}, active=None,
                                             _bound_identity_names={1:'A', 2:'B'})
                s.state.action_status.return_value = status
                runner.drivers, runner.preformed_trio, runner.preformed_duos = {}, (), False
                runner.snapshot = Mock(return_value=(['A','C'], 'different'))
                slot = runner.record['teams']['1']
                slot.pop('dissolve_evidence')
                slot.update(owner='A', leader_slot=1, status='complete', phase='dissolve',
                            team_evidence='team', home_returned=False)
                slot.update(change)
                original = deepcopy(slot)
                runner.tasks = ('group_instance', 'wanted')
                skip = dict(status='not_open', evidence='closed', home_returned=True, task_credit=False)
                slot['tasks']['group'] = dict(availability=skip)
                if status == 'new':
                    runner.tasks = ('wanted',)
                with patch.object(team, 'verify_unteamed', return_value='alone'), patch(
                        'hyol_navigation.return_to_leaf', return_value=True):
                    runner.prepare_teams()
                    runner.run_teams()
                self.assertEqual(slot['status'], expected)
                for key in ('owner', 'members', 'leader_slot', 'team_evidence'):
                    self.assertEqual(slot[key], original[key])
                self.assertEqual(s.commit_action.call_count, int(status == 'pending' and expected == 'done'))
                self.assertEqual(runner.snapshot.call_count, int(status == 'new'))
                s.click_template.assert_not_called()
                if expected == 'done':
                    self.assertEqual(slot['dissolve_evidence'], 'alone')
                    runner._require_release(1, slot)

    def test_partial_group_evidence_never_authorizes_a_requested_handoff(self):
        runner = pipeline('mail', DONE)
        runner.record['id'] = 'run'
        runner.tasks = ('group_instance','wanted')
        runner.scheduler = s = Mock(accounts=[NS(name='A')])
        s.state.action_status.return_value = 'new'
        slot = runner.record['teams']['1']
        group = dict(daily_remaining=0,friendship_remaining=0,reward_exhausted=True,zero_evidence='zero')
        slot.update(tasks={'group':group})
        for status, requested in (('running',True), ('complete',True), ('complete',False)):
            slot['status'] = status
            if not requested:
                runner.record.pop('request')
            with self.assertRaises(team.hs.PendingError):
                runner.dissolve(1, slot)
        s.switch_account.assert_not_called()
        s.click_template.assert_not_called()

    def test_team_arena_requires_three_distinct_members_with_full_claims(self):
        import hyol_arena_3v3 as arena
        runner = pipeline('mail', DONE)
        runner.tasks = ('arena_3v3',)
        slot = runner.record['teams']['1']
        row = dict(exited=True, unteamed_evidence='left', home_evidence='home',
                   rewards={k:dict(state='claimed') for k,_,_ in arena.REWARDS},
                   chests={str(k):dict(state='claimed') for k in arena.MILESTONES})
        rec = slot['tasks']['arena_3v3'] = dict(DONE, evidence='ok')
        for names in ([], ['A','B'], ['A','B','B'], ['A','B','C']):
            rec['members'] = {name:row for name in names}
            slot.update(owner='A', members=names)
            self.assertIs(team.task_verified(slot, 'arena_3v3', runner), len(set(names)) == 3)
        row['rewards']['win_1'] = None
        self.assertFalse(team.task_verified(slot, 'arena_3v3', runner))

    def test_bond_requires_exact_rounds_and_the_captains_own_pair(self):
        from hyol_team_bond import verified
        slot = dict(members=['A','B'], owner='A')
        result = dict(battle=1, result_evidence='result', ready_evidence='ready', team_evidence='room')
        rec = dict(DONE, phase='done', requested=1, completed=1, evidence='home',
                   owner='A', members=['B','A'], verified_results=[result])
        self.assertTrue(verified(rec, slot, 1))
        for invalid in (True, 1.0):
            with patch.dict(result, battle=invalid):
                self.assertFalse(verified(rec, slot, 1))
        with patch.dict(rec, members=['A','B','B']):
            self.assertFalse(verified(rec, slot, 1))
        with patch.dict(rec, owner='Z'), patch.dict(slot, owner='Z'):
            self.assertFalse(verified(rec, slot, 1))


class Options(unittest.TestCase):
    def test_desktop_checkpoint_freezes_the_same_policy_as_the_runner(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        source = directory / 'desktop_options.json'
        request = runtime.RunRequest(mode='team_then_multi', tasks=('training_record',))
        tickets = runtime.RunRequest(mode=request.mode, tasks=request.tasks, training_arena_stop_policy='tickets')
        owner = NS(scheduler=NS(config={}))
        factory = self.enterContext(patch.object(runtime, 'TeamPipelineRunner', return_value=owner))

        def resume(req, **prior):
            return runtime._make_runner(req, None, '.', NS(directory=directory, **prior))

        with self.subTest('new record'):
            resumed = resume(tickets)
            self.assertEqual(resumed.scheduler.training_arena_stop_policy, 'tickets')
            self.assertEqual(json.loads(source.read_bytes())['training_arena_stop_policy'], 'tickets')
            with self.assertRaises(runtime.hs.PendingError):
                resume(request)
        for data in ({}, {'grocery_items':[], 'arena_second_skill':0},
                     {'grocery_items':[], 'arena_second_skill':False}):
            source.write_text(json.dumps(data), encoding='utf-8-sig')
            saved = source.read_bytes()
            with self.subTest(legacy=data):
                if data.get('arena_second_skill') is False:
                    resume(request)
                    resume(tickets, resumed_arena_policy='tickets')
                    with self.assertRaises(runtime.hs.PendingError):
                        resume(request, resumed_arena_policy='tickets')
                factory.reset_mock()
                with self.assertRaises(runtime.hs.PendingError):
                    resume(tickets)
                factory.assert_not_called()
                self.assertEqual(saved,source.read_bytes())

    def test_absent_calendar_is_not_a_verified_skip(self):
        owner = pipeline('puzzle', {}, '2026-10-12')
        self.assertTrue(owner.completed())
        for key in ('requested_solo_tasks','effective_solo_tasks','calendar_skipped_tasks','request'):
            del owner.record[key]
        self.assertFalse(owner.completed())

    def test_nested_scheduler_inherits_runtime_options_and_restrictions(self):
        request = runtime.RunRequest(mode='team_then_multi', tasks=('training_record',), arena_second_skill=True,
                                     training_arena_stop_policy='tickets', grocery_items=('secret_pages',))
        s = NS(config={'AutoForeground':'1', 'AllowMarketPurchase':'1', 'MarketDirectBuyVerified':'1'},
               auto_foreground=True, allow_purchase=True, market_direct_buy_verified=True)
        owner = pipeline('mail', DONE)
        owner.scheduler = NS(config={})
        with patch.object(runtime, 'TeamPipelineRunner', return_value=owner):
            runtime._make_runner(request, None, '.', None)
        owner._use_solo_scheduler(s)
        self.assertIs(owner.scheduler, s)
        self.assertEqual(s.training_arena_stop_policy, 'tickets')
        self.assertTrue(s.arena_second_skill)
        self.assertEqual(s.grocery_items, ('secret_pages',))
        self.assertEqual(s.config['AutoForeground'], '0')
        self.assertFalse(s.auto_foreground or s.allow_purchase or s.market_direct_buy_verified)
        self.assertTrue(s.daily_observation_enabled)

    def test_invalid_activity_receipts_are_not_presented_as_success_or_replayed(self):
        from hyol_daily_tasks import DailyRunner
        from hyol_multi_solo import MultiSoloRunner
        import hyol_scheduler as hs
        a = hs.Account(1, 'A', 200)
        s = NS(check_stop=Mock(), accounts=[a], by_name={'A':a})
        r = object.__new__(DailyRunner)
        r.account, r.scheduler, r.save, r.event = a, s, Mock(), Mock()
        m = object.__new__(MultiSoloRunner)
        m.scheduler, m.startup_returned, m.deferred = s, {'A'}, {}
        m.runner_for, m.event, m.check_account = Mock(return_value=r), Mock(), Mock()
        for task in ('weekend', 'anniversary', 'daruma'):
            with self.subTest(task=task):
                rec = dict(DONE, actions=['original'])
                if task == 'weekend':
                    rec['puzzle'] = dict(status='done', game_day=puzzle.activity_day(), difficulties={
                        d.key:dict(solved=True, claimed=True, claim_evidence='p') for d in puzzle.DIFFICULTIES})
                r.records = {task:rec}
                r._process_task(task, [])
                self.assertEqual(rec['status'], 'pending')
                self.assertEqual(rec['actions'], ['original'])
                rec.update(DONE)
                m._run_sequential_stage(task)
                self.assertEqual(rec['status'], 'pending')
                m.check_account.assert_not_called()
                self.assertNotIn('multi_solo_task_skip_done', [call.args[0] for call in m.event.call_args_list])

    def test_calendar_only_handoff_reuses_the_team_release_check(self):
        owner = pipeline('puzzle', {}, '2026-10-12')
        self.assertEqual(owner._selected_solo_tasks(()), ())
        owner = pipeline('puzzle', {}, '2026-10-11')
        self.assertEqual(owner._selected_solo_tasks(()), ('puzzle',))
        self.assertEqual(owner._selected_solo_tasks(('puzzle',)), ())
        del owner.record['request']
        with self.assertRaises(team.hs.PendingError):
            owner._selected_solo_tasks(())

    def test_invalid_numbers_are_rejected_before_normalization(self):
        for key in ('account_count', 'arena_wins', 'bond_count', 'friend_shortcut'):
            for value in (False, True, 1., 1.5, None, '1'):
                if key == 'friend_shortcut' and type(value) is bool:
                    continue
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    runtime.RunRequest(mode='solo', tasks=('wanted',), **{key:value})
        with self.assertRaises(ValueError):
            settings.validate(dict(arenaWins=11))
        self.assertEqual(settings.validate(dict(arenaWins=10))['arenaWins'], 10)


class Resume(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cursor = dict(run_id='20261011_122345_123456_12ab34cd', execution_day=DAY, session_token='run',
                           resumable=True)
        folder = self.root / 'runs' / self.cursor['run_id']
        folder.mkdir(parents=True)
        for name in ('team_pipeline_latest.json', 'training_binding.json'):
            (folder / name).write_text('{}')

    def test_resume_rejects_changed_execution_day_or_original_tasks_before_saving(self):
        owner = pipeline('puzzle', {})
        owner.scheduler = NS(state=NS(day=DAY), session_token='run', event=Mock())
        owner.path = self.root / 'team_pipeline_latest.json'
        owner.run_context = NS(pipeline_resume=True, identifier=self.cursor['run_id'])
        owner.request_key = Mock(return_value=owner.record['request'])
        original = dict(owner.record, id=self.cursor['run_id'], session_token='run')
        for change in (dict(execution_day='2026-10-12'), dict(requested_solo_tasks=[])):
            data = json.dumps(dict(original, **change))
            owner.path.write_text(data)
            with self.assertRaises(team.hs.PendingError):
                owner.initialize_run()
            self.assertEqual(owner.path.read_text(), data)
        owner.scheduler.event.assert_not_called()
        owner.path.write_text(json.dumps(original))
        owner.initialize_run()
        self.assertEqual(owner._selected_solo_tasks(()), ('puzzle',))

    def test_automatic_resume_restores_original_captains_without_replaying_a_click(self):
        for status in ('pending', 'done', 'new'):
            runner = pipeline('mail', DONE)
            runner.leaders, runner.save = (), Mock()
            runner.run_context = NS(pipeline_resume=True, identifier='run')
            runner.path = self.root / 'team_pipeline_latest.json'
            runner.request_key = lambda:dict(leaders=list(runner.leaders), solo_tasks=['mail'])
            account = NS(name='tab', index=1)
            runner.scheduler = s = Mock(accounts=[account], session_token='token', active=None,
                                        _automatic_captain_slots=(), _bound_identity_names={1:'A'})
            s.state.day = DAY
            s.state.action_status.return_value = status
            runner.snapshot = Mock(side_effect=AssertionError('must not inspect a new room'))
            runner.record.update(id='run', session_token='token', request=dict(leaders=[1], solo_tasks=['mail']))
            slot = runner.record['teams']['1']
            slot.update(leader_slot=1, owner='A', team_evidence='team', status='pending', phase='dissolve')
            slot.pop('dissolve_evidence')
            for invalid in ([True], [1.0], [1,1], [], [2]):
                with patch.dict(runner.record['request'], leaders=invalid), self.assertRaises(team.hs.PendingError):
                    runner.path.write_text(json.dumps(runner.record))
                    runner.initialize_run()
            for altered in (dict(leader_slot=True), dict(owner='Z'), dict(members=['A','A']), dict(phase='running')):
                with patch.dict(slot, altered), self.assertRaises(team.hs.PendingError):
                    runner.path.write_text(json.dumps(runner.record))
                    runner.initialize_run()
            runner.path.write_text(json.dumps(runner.record))
            runner.initialize_run()
            self.assertEqual(runner.leaders, (1,))
            with patch.object(team, 'verify_unteamed', return_value='alone'), patch(
                    'hyol_navigation.return_to_leaf', return_value=True):
                runner.prepare_teams()
                runner.run_teams()
            self.assertEqual(bool(team.released(runner.record['teams']['1'])), status != 'new')
            self.assertEqual(s.commit_action.call_count, int(status == 'pending'))
            s.click_template.assert_not_called()
            runner.snapshot.assert_not_called()

    def test_recorded_release_still_requires_the_original_team_and_matching_action(self):
        for auto in (True,False):
            for status, change in (('pending',{}), ('done',{}), ('new',{}), ('done',{'owner':'Z'}),
                                   ('done',{'leader_slot':True}), ('pending',{'members':['A','X']}),
                                   ('done',{'team_evidence':''})):
                runner = pipeline('mail',DONE)
                runner.leaders = () if auto else (1,)
                runner.path = self.root/'team_pipeline_latest.json'
                runner.run_context = NS(pipeline_resume=True,identifier='run')
                runner.request_key = lambda:dict(leaders=list(runner.leaders),solo_tasks=['mail'])
                runner.scheduler = s = Mock(accounts=[NS(name='a',index=1)],session_token='token',active=None,
                                            _automatic_captain_slots=(),_bound_identity_names={1:'A',2:'B'})
                s.state.day = DAY
                s.state.action_status.return_value = status
                runner.record.update(id='run',session_token='token',request=dict(leaders=[1],solo_tasks=['mail']))
                slot = runner.record['teams']['1']
                slot.update(owner='A',leader_slot=1,team_evidence='proof',phase='done')
                slot.update(change)
                runner.path.write_text(json.dumps(runner.record))
                runner.snapshot = Mock(side_effect=AssertionError('must not open room'))
                runner.save, runner.drivers = Mock(), {}
                with self.subTest(auto=auto,status=status,change=change):
                    if change or status == 'new':
                        with self.assertRaises(team.hs.PendingError):
                            runner.initialize_run()
                        s.switch_account.assert_not_called()
                    else:
                        runner.initialize_run()
                        with patch.object(team,'verify_unteamed',return_value='alone'), patch(
                                'hyol_navigation.return_to_leaf',return_value=True):
                            runner.prepare_teams()
                            runner.run_teams()
                        self.assertEqual(s.commit_action.call_count,int(status == 'pending'))
                        self.assertTrue(team.released(runner.record['teams']['1']))
                    s.click_template.assert_not_called()

    def test_nested_types_and_calendar_are_exact_for_original_requests(self):
        import hyol_team_resume as teams
        import hyol_training_resume as training
        for request, module, filename in (
            (runtime.RunRequest(mode='team_then_multi', tasks=('mail',), account_count=1),
             teams, 'pipeline_active_run.json'),
            (runtime.RunRequest(mode='multi', tasks=('training_record',), account_count=1),
             training, 'training_active_run.json')):
            path = self.root / filename
            key = module.request_key(request)
            value = dict(self.cursor, request_key=key)
            path.write_text(json.dumps(value), 'utf-8-sig')
            self.assertEqual(module.read_candidate(self.root, request), value)
            for change in (dict(execution_day='20260229'), dict(execution_day='2026-02-30'),
                           dict(session_token=''), dict(session_token=1), dict(run_id=[]),
                           dict(request_key=dict(key, account_count=True)),
                           dict(request_key=dict(key, account_count=1.0))):
                with self.subTest(mode=request.mode, change=change):
                    content = json.dumps(dict(value, **change))
                    path.write_text(content)
                    with self.assertRaises(team.hs.PendingError):
                        module.read_candidate(self.root, request)
                    self.assertEqual(path.read_text(), content)
            path.unlink()

    def test_pipeline_allows_only_removing_later_solo_work(self):
        from dataclasses import replace
        import hyol_team_resume as teams
        request = runtime.RunRequest(mode='team_then_multi', tasks=('mail','training_record','welfare'),
                                    training_arena_stop_policy='tickets', arena_second_skill=True)
        path = teams.cursor_path(self.root, request)
        path.write_text(json.dumps(dict(self.cursor, request_key=teams.request_key(request))))
        shorter = replace(request, tasks=('mail','welfare'))
        self.assertEqual(teams.read_candidate(self.root, shorter)['deferred_tasks'], ['training_record'])
        for changes in (dict(training_arena_stop_policy='auto'), dict(arena_second_skill=False),
                        dict(tasks=('welfare','mail')), dict(tasks=('quiz',))):
            with self.assertRaises(team.hs.PendingError):
                teams.read_candidate(self.root, replace(request, **changes))

    def test_old_order_preserves_user_choices_in_both_saved_files(self):
        import hyol_task_order as order
        old = {group:list(reversed(values))[:2] for group,values in order.defaults().items()}
        old['solo'] = ['welfare','mail']
        path = self.root / 'desktop_task_order.json'
        path.write_text(json.dumps(old))
        restored = order.load(self.root)
        self.assertFalse(restored['warning'])
        config = dict(taskOrder=old, arenaWins=20, accountCount=4)
        result = settings.validate(config, restoring=True)
        self.assertEqual(result['taskOrder'], restored['order'])
        self.assertEqual(result['taskOrder']['solo'][:3], ['grocery','welfare','mail'])
        self.assertEqual(result['arenaWins'], 20)
        self.assertEqual(old['solo'], ['welfare','mail'])
        with self.assertRaises(ValueError):
            settings.validate(config)
        for broken in (['mail','mail'], ['wrong'], [None], 'mail'):
            data = dict(old,solo=broken)
            path.write_text(json.dumps(data))
            self.assertTrue(order.load(self.root)['warning'])
            with self.assertRaises(ValueError):
                settings.validate(dict(taskOrder=data), restoring=True)
