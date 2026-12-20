"""Synthetic battle records and cropped images. No browser, device or live OCR."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from PIL import Image

import hyol_arena_3v3 as arena
import hyol_scheduler as hs
from hyol_current_team_battles import CurrentArena3v3Driver
from hyol_current_team_state import CurrentTeamLedger


class ArenaReceipts(TestCase):
    def setUp(self):
        self.s = s = object.__new__(hs.Scheduler)
        self.account = hs.Account(1,'A',120)
        self.actions = {}
        s.state = SimpleNamespace(global_state={}, accounts={'A':dict(actions=self.actions)},
            action_status=lambda who, key: self.actions.get(key,{}).get('status','new'))
        s.arena_victory_target = 1

    def test_sparse_rounds_drain_pending_before_goals_and_never_scan_the_ceiling(self):
        s, a = self.s, self.account
        s.arena_calendar_policy_enabled = True
        s._arena_goal_complete = s._arena_daily_rewards_complete = Mock(return_value=True)
        s.check_stop = Mock()
        prefix = 'arena_casual_battle_'
        top = 2**31-1
        for i, status in ((top,'done'),(41,'pending'),(3,'pending'),(1,'done')):
            self.actions[prefix+str(i)] = dict(status=status)
        self.assertEqual(s._next_combat_index(a,'arena'),3)
        s._arena_goal_complete.assert_not_called()
        self.actions[prefix+'3']['status'] = self.actions[prefix+'41']['status'] = 'done'
        self.assertEqual(s._next_combat_index(a,'arena'),top+1)
        s._arena_goal_complete.return_value = False
        self.assertEqual(s._next_combat_index(a,'arena'),2)
        for invalid in ('01','0',str(top+1)):
            self.actions[prefix+invalid] = dict(status='pending')
            with self.subTest(invalid=invalid), self.assertRaises(hs.PendingError):
                s._next_combat_index(a,'arena')
            del self.actions[prefix+invalid]
        s.check_stop.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            s._next_combat_index(a,'arena')

    def test_old_arena_completion_never_skips_unsettled_battles_or_dialogs(self):
        s, a = self.s, self.account
        s.state.module_status = lambda who, task:'done'
        s.arena_calendar_policy_enabled = True
        s.check_stop = s.event = s.ensure_assets = s.ensure_arena_run_cap = Mock()
        s.combat_eligible_accounts = lambda:[a]
        s.accounts = [a]
        s.state.resolve_pending = Mock()
        s._prepare_arena_slot = Mock(side_effect=KeyboardInterrupt)
        for key in ('arena_attempt_victory_1','arena_daily_reward_claim_1','arena_daily_reward_claim_2'):
            self.actions[key] = dict(status='done')
        for key in ('arena_casual_battle_3','arena_result_confirm_3_1','arena_defeat_confirm_3',
                    'arena_rankdown_confirm_3','daily_arena_reward'):
            self.actions[key] = dict(status='pending')
            with self.subTest(key=key):
                self.assertFalse(s._account_module_complete(a,'arena'))
                with self.assertRaises(KeyboardInterrupt):
                    s.run_combat_interleaved('arena')
                s.state.resolve_pending.assert_not_called()
                with patch.object(hs, 'visible',return_value=True):
                    s._claim_arena_tasks, s._close_arena = Mock(), Mock()
                    with self.assertRaises(hs.PendingError):
                        s._finish_arena_slot(hs.CombatSlot(a,'arena'))
                    s._close_arena.assert_not_called()
            self.actions[key]['status'] = 'done'
        self.assertTrue(s._account_module_complete(a,'arena'))

    def test_switching_targets_cannot_leave_a_pending_result_or_claim_behind(self):
        s, a = self.s, self.account
        s.ensure_arena_run_cap, s.state.save_global, s.event = Mock(), Mock(), Mock()
        old = dict(status='running',target_mode='wins',requested_wins=1,target=1)
        for key in ('arena_casual_battle_2', 'arena_result_confirm_1_1', 'arena_rankdown_confirm_1',
                    'arena_daily_reward_claim_1','daily_arena_reward'):
            for mode in ('tickets','wins'):
                s.arena_target_mode = 'wins'
                state = s.state.global_state = {'arena_requests':{'A':old.copy()}}
                self.actions.clear()
                self.actions[key] = dict(status='pending')
                with self.subTest(key=key,mode=mode), self.assertRaises(hs.PendingError):
                    s.prepare_additional_arena_request(a,2,target_mode=mode)
                self.assertEqual(state,{'arena_requests':{'A':old}})
                self.assertEqual(s.arena_target_mode,'wins')
        s.state.save_global.assert_not_called()
        s.prepare_additional_arena_request(a,1,target_mode='wins')
        s.state.save_global.assert_called_once()

    def test_stale_result_cannot_authorize_reward_only_audit_or_a_finished_slot(self):
        s, a = self.s, self.account
        s.state.global_state.update(arena_requests={'A':dict(status='done',target=1)})
        self.actions.update(arena_attempt_victory_1=dict(status='invalidated'))
        s._open_arena = s._claim_arena_tasks = Mock(side_effect=AssertionError('no goal'))
        with self.assertRaises(hs.PendingError):
            s.recheck_arena_rewards(a)
        slot = hs.CombatSlot(a,'arena',victory_confirmed=True)
        with patch.object(hs,'visible',return_value=True), self.assertRaises(hs.PendingError):
            s._finish_arena_slot(slot)
        self.assertFalse(slot.complete)

    def test_neutral_acknowledgement_cannot_stand_in_for_a_win(self):
        s, a = self.s, self.account
        label = 'arena_rankup_confirm_2_1'
        self.actions[label] = dict(status='done',detail='post-battle confirmation disappeared; not used as victory proof')
        self.assertFalse(s._arena_victory_confirmed(a))
        self.actions[label]['detail'] = 'rank-up confirmation matched and acknowledged; victory verified'
        self.assertTrue(s._arena_victory_confirmed(a))
        self.actions['arena_rankdown_confirm_2'] = dict(status='done')
        self.assertFalse(s._arena_victory_confirmed(a))

    def test_only_an_integer_zero_confirms_a_present_ticket_counter(self):
        from hyol_arena_outcome import exhausted_evidence
        req = dict(status='done', target_mode='tickets', tickets_exhausted=True, home_returned=True)
        self.s.state.global_state = dict(arena_requests={'A':req})
        data = dict(arena_quota_pending_rewards=dict(day='D', evidence='ok', unfinished_tasks_observed=True))
        self.assertTrue(self.s._arena_goal_complete(self.account))
        self.assertIsNone(exhausted_evidence('D',dict(req, status='quota_exhausted'), data))
        for count in (0, False, 0., '0', 2, None):
            req.update(ticket_count_at_completion=count)
            with self.subTest(count=count):
                valid = type(count) is int and count == 0
                self.assertIs(self.s._arena_goal_complete(self.account), valid)
                self.assertIs(bool(exhausted_evidence('D',dict(req, status='quota_exhausted'), data)), valid)

    def test_overturned_round_does_not_recover_or_fall_back_to_aggregate(self):
        from hyol_arena_outcome import exhausted_evidence
        s, a = self.s, self.account
        self.actions.update(arena_victory_1=dict(status='done'))
        self.assertTrue(s._arena_victory_confirmed(a))
        s._arena_result_evidence = Mock(side_effect=AssertionError('stale image was reused'))
        self.actions.update(arena_attempt_victory_1=dict(status='invalidated'))
        self.assertFalse(s._arena_victory_confirmed(a))
        self.assertFalse(s._recover_arena_victory_from_evidence(a,1))
        request = dict(status='quota_exhausted',tickets_exhausted=True,ticket_count_at_completion=0,home_returned=True)
        proof = dict(day='D',evidence='proof',unfinished_tasks_observed=True)
        for loss in ('arena_rankdown_confirm_1','arena_attempt_defeat_1','arena_defeat_confirm_1'):
            with self.subTest(loss=loss):
                self.actions.clear()
                for key in ('arena_casual_battle_1','arena_attempt_victory_1','arena_victory_1',loss):
                    self.actions[key] = dict(status='done')
                self.assertFalse(s._arena_attempt_victory_confirmed(a,1))
                self.assertFalse(s._arena_victory_confirmed(a))
                self.assertFalse(s._recover_arena_victory_from_evidence(a,1))
                self.actions.update(arena_casual_battle_2=dict(status='done'),arena_attempt_victory_2=dict(status='done'))
                self.assertEqual(s._arena_victory_count(a),1)
                self.assertTrue(s._arena_victory_confirmed(a))
                rec = exhausted_evidence('D',request,dict(actions=self.actions,arena_quota_pending_rewards=proof))
                self.assertEqual((rec['verified_wins'],rec['verified_defeats']),(1,1))


class BattleTests(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        account = hs.Account(1, 'captain', 180)
        state = SimpleNamespace(day='2026-11-08', aliases={})
        s = SimpleNamespace(identity_directory=self.root, state=state)
        owner = SimpleNamespace(scheduler=s, preformed_trio=(1,2,3), save=Mock())
        self.driver = arena.Arena3v3Driver(owner, account, {})

    def test_reward_journal_deduplicates_only_matching_bytes_and_keeps_every_owner_save(self):
        d = self.driver
        with patch.object(hs, 'atomic_json', wraps=hs.atomic_json) as write:
            d.save()
            d.save()
            d.intents['captain:row:win_1'] = {'status':'pending'}
            d.save()
            d.save()
            d.intents['captain:row:win_1']['status'] = 'done'
            d.save()
        self.assertEqual((write.call_count, d.owner.save.call_count), (3, 5))

    def test_old_reward_json_is_read_then_normalized_exactly_once(self):
        d = self.driver
        d.intent_path.parent.mkdir(parents=True, exist_ok=True)
        d.intent_path.write_text('{\n  "captain": {}\n}', encoding='utf-8')
        d._load_intents(d.s.state.day)
        self.assertEqual(d.intents, {'captain': {}})
        with patch.object(hs, 'atomic_json', wraps=hs.atomic_json) as write:
            d.save()
            d.save()
            write.assert_called_once()
        self.assertEqual(d.intent_path.read_bytes(), hs.checkpoint_bytes(d.intents))

    def test_invalid_pending_chest_stops_before_the_first_reward_probe(self):
        from hyol_team_bond import TeamBondDriver
        d = object.__new__(TeamBondDriver)
        d.scheduler = SimpleNamespace(template=Mock(side_effect=AssertionError('unexpected probe')))
        d.request = {'run_id': 'old', 'kill_chest_claims': {'name': {'3': {'status': 'pending'}}}}
        with self.assertRaises(hs.PendingError):
            d.pending_kill_chest('name', object())
        d.scheduler.template.assert_not_called()

    def test_legitimate_pending_chest_can_resume_at_a_new_tab_position(self):
        from hyol_team_bond import TeamBondDriver
        d = object.__new__(TeamBondDriver)
        d._account = self.driver.account
        d.scheduler = SimpleNamespace(templates=None, wait_interruptible=Mock(), capture=Mock(return_value='second'),
                                      commit_action=Mock())
        d.save_request, d.event, d.ready_visible = Mock(), Mock(), Mock(return_value=True)
        row = dict(status='pending', before=dict(kills=5, kill_cap=3), sent_at=5., before_evidence='sent',
                   action='bond_old_kill_chest_2_3')
        d.request = {'run_id':'old', 'kill_chest_claims': {'name': {'3':row}}}
        with patch.object(hs, 'visible', return_value=False), \
             patch('hyol_bond_goals.counters', return_value=dict(kills=2, kill_cap=7)), \
             patch('hyol_team_bond.captain_proof', side_effect=['first', 'second']):
            self.assertFalse(d.pending_kill_chest('name', 'first'))
        self.assertEqual((row['status'], row['samples']), ('done', ['first','second']))
        self.assertEqual(d.scheduler.commit_action.call_args.args[1], 'bond_old_kill_chest_2_3')

    def test_external_reward_change_never_overwritten_even_when_size_and_time_match(self):
        d = self.driver
        d.intents['captain:row:win_1'] = {'status':'pending', 'action':'a'}
        d.save()
        before = d.intent_path.stat()
        external = d.intent_path.read_bytes().replace(b'"a"', b'"b"')
        d.intent_path.write_bytes(external)
        os.utime(d.intent_path, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaises(hs.PendingError):
            d.save()
        self.assertEqual(d.intent_path.read_bytes(), external)
        d.owner.save.assert_called_once()

    def test_restart_indexes_original_dispatches_without_merging_distinct_receipts(self):
        import hyol_current_team_state as ledger
        from hyol_checkpoints import action_versions, combine_action_versions, source_token
        d = object.__new__(CurrentTeamLedger)
        d.root, d.source, d.path = self.root, self.root/'source.json', self.root/'shared.json'
        d._sources, d._restored_tokens, d._read_cache = {str(d.source)}, set(), {}
        d._resolutions = lambda: {}
        d.account, d.task = self.driver.account, 'bond'
        action = 'bond_match'
        rows = [dict(status='pending', before_evidence=f'proof-{i}', updated_at=str(i)) for i in range(24)]
        derived = [dict(row, origin=dict(path=str(d.source), action=action, token=source_token(d.source, action, row)))
                   for row in reversed(rows)]
        d.data = dict(actions={action:combine_action_versions(derived)})
        rows[0]['before_evidence'] = 'different'
        current = dict(actions={action:combine_action_versions(rows)})
        state = SimpleNamespace(accounts={d.account.name:current}, save_account=Mock())
        d.scheduler = SimpleNamespace(state=state)
        with patch.object(ledger, 'source_token', wraps=source_token) as tokens:
            d._restore_actions()
        self.assertEqual(len(action_versions(current['actions'][action])), len(rows) + 1)
        self.assertLessEqual(tokens.call_count, 2 * len(rows) + 1)

    def test_activity_write_keeps_the_exact_pre_save_receipt_even_for_equal_numeric_values(self):
        from hyol_checkpoints import read_checkpoint
        account = self.driver.account
        state = hs.StateStore([account.name], self.root/'runs'/'sample', restore_history=False, execution_day='2026-11-08')
        s = SimpleNamespace(identity_directory=self.root, state=state)
        runner = SimpleNamespace(scheduler=s, account=account, record=lambda _: {}, save=Mock())
        d = CurrentTeamLedger(runner, 'bond', {}, dict(shape=[8, 8], mask='//////////8='))
        row = dict(status='done', proof={'verified':1})
        state.accounts[account.name]['actions'] = {'bond_claim': row}
        d.save()
        row['proof']['verified'] = True
        d.record['phase'] = 'next'
        runner.save.side_effect = lambda: row['proof'].update(verified=False)
        d.save()
        self.assertIs(read_checkpoint(d.path)['actions']['bond_claim']['proof']['verified'], True)

    def test_cached_source_cannot_hide_a_same_size_pending_rewrite(self):
        ledger = object.__new__(CurrentTeamLedger)
        ledger.root, ledger._read_cache = self.root, {}
        path = self.root/'source.json'
        path.write_bytes(b'{"status":"waiting"}')
        saved = path.stat()
        self.assertEqual(ledger._read(path)['status'], 'waiting')
        path.write_bytes(b'{"status":"pending"}')
        os.utime(path, ns=(saved.st_atime_ns, saved.st_mtime_ns))
        self.assertEqual(ledger._read(path)['status'], 'pending')

    def test_post_auto_lobby_is_classified_once_per_fresh_frame_even_with_nonfirst_captain(self):
        d = self.driver
        d.s.accounts = [hs.Account(i, str(i), i * 180) for i in (1, 2, 3)]
        d.account = d.s.accounts[1]
        d.s.templates = None
        d.rec['battle_auto_checks'] = {d.battle_key(): {a.name: dict(verified=True) for a in d.s.accounts}}
        d.observe_account = Mock(side_effect=lambda a: a.name)
        d.save = Mock()
        with patch.object(arena, 'page_visible', return_value=True) as visible:
            d.observe_battle()
        self.assertEqual([call.args[0].name for call in d.observe_account.call_args_list], ['2','1','3'])
        self.assertEqual(visible.call_count, 3)

    def test_redirected_journal_never_replaces_the_destination(self):
        d = self.driver
        d.save()
        original = d.intent_path.read_bytes()
        d.intents['new'] = dict(status='pending')
        with patch.object(Path, 'resolve', return_value=self.root/'other.json'), self.assertRaises(hs.PendingError):
            d.save()
        self.assertEqual(d.intent_path.read_bytes(), original)
        d.owner.save.assert_called_once()

    def test_reward_scope_includes_all_six_tasks_and_three_chests(self):
        rows = {key:dict(state='claimed') for key, *_ in arena.REWARDS}
        chests = {str(key):dict(state='claimed') for key in arena.MILESTONES}
        member = dict(rewards=rows, chests=chests, exited=True, home_evidence='h', unteamed_evidence='u')
        receipt = dict(status='done', task_completed=True, home_returned=True, evidence='e', members={'a':member})
        for field in (None, *rows.values(), *chests.values()):
            if field:
                field['state'] = 'unknown'
            self.assertEqual(arena.verified(receipt, ['a']), field is None)
            self.assertEqual(CurrentArena3v3Driver._all_claimed(rows, chests), field is None)
            if field:
                field['state'] = 'claimed'

    def test_offset_reward_read_does_not_duplicate_the_canvas(self):
        f = Image.new('RGB', (1920,1032))
        f._hyol_arena3v3_offset = (12,-3)
        f._hyol_observations = {}
        f.paste('white', (1537,372,1538,373))
        with patch.object(arena, 'match', side_effect=lambda s,f,k,*a: k == 'tasks_title'), \
             patch.object(arena, '_present', return_value=False), \
             patch('hyol_ocr.recognize', return_value={}) as recognize:
            observed = arena.observe_rewards(SimpleNamespace(templates=hs.TemplateStore(.98)), f)
        self.assertEqual(recognize.call_args.args[0].getpixel((0,0)), (255,255,255))
        self.assertEqual(observed['offset'], (12,-3))
        self.assertFalse(hasattr(f, '_hyol_arena3v3_canonical'))

    def test_checkpoint_digest_and_data_use_one_strict_utf8_read(self):
        from hyol_checkpoints import CheckpointError, decode_checkpoint, read_checkpoint
        path = self.root/'checkpoint.json'
        self.assertEqual(read_checkpoint(path, with_bytes=True), ({}, None))
        raw = '{"name":"队长"}'.encode()
        with patch.object(Path, 'read_bytes', side_effect=[raw, b'{}']) as read:
            self.assertEqual(read_checkpoint(path, with_bytes=True), ({'name':'队长'}, raw))
            read.assert_called_once()
        for invalid in (b'[]', b'\xef\xbb\xbf{}', b'\xff', b''):
            with self.assertRaises(CheckpointError):
                decode_checkpoint(path, invalid)

    def test_managed_receipt_does_not_finish_during_a_followup(self):
        from hyol_team_controls import managed_verified
        receipt = dict(status='done', task_completed=True, evidence='proof')
        self.assertTrue(managed_verified(receipt))
        self.assertFalse(managed_verified(dict(receipt, followup_check_due=True)))
        self.assertFalse(managed_verified(None))

    def test_preserved_bond_checks_every_sample_without_switching_accounts(self):
        from hyol_current_team_battles import bind_preserved_bond
        s = SimpleNamespace(shared_state_directory=self.root, config={}, templates=None, account_logs={},
                            capture=Mock(side_effect=['a','b','c']), template=Mock(return_value=(True,)),
                            _generic_active_tab_x=lambda _:180, wait_interruptible=Mock(), event=Mock(),
                            save_raw_evidence=Mock(side_effect=['p1','p2','p3']))
        with patch('hyol_accounts.game_session_token', return_value='session'), \
             patch('hyol_multi_solo.tab_close_positions', return_value=(220,360)), \
             patch('hyol_multi_solo.active_tab_centers', return_value=(180,315)), \
             patch('hyol_bond_goals.lobby_identity', return_value=['1'*60]), \
             patch('hyol_identity_overlays.inspect_bond_shell', return_value=None), \
             patch.object(hs, 'StateStore'), patch.object(hs, 'JsonlLogger'), \
             patch('hyol_checkpoints.load_tasks', return_value=('tasks',{})):
            proof = bind_preserved_bond(SimpleNamespace(scheduler=s), 'initial')
        self.assertEqual((s.template.call_count, s.wait_interruptible.call_count), (8, 2))
        self.assertEqual(proof['samples'], ['p1','p2','p3'])
        self.assertEqual((s.current_account_only, proof['content_clicks']), (proof['owner'], 0))

    def test_points_overlay_blocks_preserved_binding_before_any_tab_or_ledger_mutation(self):
        from hyol_current_team_battles import bind_preserved_bond
        s = SimpleNamespace(templates=None, template=Mock(return_value=(True,)))
        with patch('hyol_bond_goals.lobby_identity', return_value=['1'*60]), \
             patch('hyol_identity_overlays.inspect_bond_shell', return_value=('blocked_bond_points',)), \
             self.assertRaises(hs.PendingError):
            bind_preserved_bond(SimpleNamespace(scheduler=s), 'blocked')

    def test_fresh_role_observations_reuse_only_exact_masks_and_reference_values(self):
        import hyol_checkpoints as cp
        import numpy as np
        import hyol_team_six as six
        s = object.__new__(six.SixTabScheduler)
        first, other = np.random.default_rng(128).integers(0,2,(2,32,145),dtype=np.uint8)
        s._bound_identity_names = {1:'one', 2:'two'}
        s._bound_identity_masks = {1:first, 2:other.copy()}
        s._known_identity_materials = {name:dict(mask=cp.encode_mask(mask), shape=[32,145])
                                        for name,mask in [('one',first), ('two',other)]}
        check = lambda: s._bound_role_verified(self.driver.account, SimpleNamespace(_hyol_observations={}))
        with patch.object(cp, 'current_identity_mask', return_value=first) as read, \
             patch.object(cp, 'joint_identity_assignment', wraps=cp.joint_identity_assignment) as assign:
            self.assertTrue(check()[0])
            self.assertTrue(check()[0])
            s._known_identity_materials['one']['shape'][0] = 32.0
            with self.assertRaises(cp.CheckpointError):
                check()
            s._known_identity_materials['one']['shape'][0] = 32
            s._bound_identity_masks[2][:] = first
            self.assertFalse(check()[0])
            s._bound_identity_masks[2][:] = other
            s._known_identity_materials['one']['mask'] = cp.encode_mask(other)
            self.assertFalse(check()[0])
        self.assertEqual((read.call_count, assign.call_count), (5, 4))
