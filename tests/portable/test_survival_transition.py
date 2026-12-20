"""A verified first round must survive any partial failure during local bookkeeping."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import hyol_scheduler as hs
from hyol_multi_solo import MultiSoloRunner


class SurvivalTransition(TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(hs, 'now_iso', return_value='2026-11-01T10:00:00'))
        self.account = hs.Account(1,'one',400)
        self.s = s = object.__new__(hs.Scheduler)
        s.state = hs.StateStore(['one'], home, restore_history=False, execution_day='2026-11-01')
        s.event = Mock()
        s.template = Mock(return_value=(True,1.,0,0))
        s.wait_template = s._survival_full_score_visible = Mock(return_value=True)
        s.claim_survival_rewards = Mock()
        s.reconcile_survival_result_confirmations = Mock()
        s._stable_survival_reset_remaining = Mock(return_value=1)
        s._ensure_survival_reset = Mock()
        self.rec = s.state.accounts['one']
        self.actions = self.rec['actions'] = {
            'survival_battle_step_1':dict(status='done',before_evidence='old.png'),
            'survival_result_confirm_19':dict(status='done'),
            'survival_reset':dict(status='done',operation_id='reset-proof'),
            'other':dict(status='pending')}
        self.rec['survival_operation_scope'] = 'task'
        self.path = s.state.account_paths['one']
        self.slot = hs.CombatSlot(self.account, 'survival', next_index=21)
        self.runner = object.__new__(MultiSoloRunner)
        self.runner.scheduler = s
        self.runner.event = Mock()

    def test_inline_writes_archive_then_one_whole_transition(self):
        before = deepcopy(self.actions)
        writes = []
        actual = hs.atomic_json
        def save(path, data):
            writes.append(deepcopy(data))
            actual(path,data)
        with patch.object(hs, 'atomic_json', side_effect=save):
            self.s._finish_survival_slot(self.slot)
        self.assertEqual(len(writes),2)
        self.assertEqual(writes[0]['actions'],before)
        self.assertEqual(self.rec['survival_round_archives']['inline_run_1']['actions'],
                         {k:v for k,v in before.items() if k.startswith('survival_')})
        self.check_result()
        self.assertEqual(self.slot.next_index,1)
        self.assertEqual(self.actions['survival_route_c_first']['status'],'new')

    def test_deferred_preserves_its_separate_module_commit_and_reason(self):
        with patch.object(hs,'atomic_json', wraps=hs.atomic_json) as save:
            self.runner._queue_survival_second_run(self.account,'deferred')
        self.assertEqual(save.call_count,3)
        self.assertEqual(self.rec['survival_round_archives']['reset-proof']['reason'],'deferred')
        self.assertEqual(self.actions['survival_battle_step_1']['detail'],'deferred')
        self.assertNotIn('survival_route_c_first',self.actions)
        self.assertEqual(self.rec['modules']['survival']['status'],'new')
        self.check_result()

    def check_result(self):
        self.assertEqual(json.loads(self.path.read_text('utf-8')),self.rec)
        self.assertIs(self.rec['actions'],self.actions)
        self.assertEqual(self.actions['other'],{'status':'pending'})
        self.assertNotIn('before_evidence',self.actions['survival_battle_step_1'])
        self.assertEqual(self.actions['survival_reset']['status'],'done')
        marker = self.actions['survival_second_run_started']
        self.assertEqual(marker['status'],'done')
        self.assertEqual(marker['operation_id'],'task:run_2:survival_second_run_started')
        for i in range(1,21):
            for key in (f'survival_battle_step_{i}', f'survival_battle_step_{i}_start',
                        f'survival_select_step_{i}', f'survival_result_confirm_{i}'):
                self.assertEqual(self.actions[key]['status'],'new')
        for key in ('survival_claim_rewards','survival_claim_yes','survival_reward_result_confirm'):
            self.assertEqual(self.actions[key]['status'],'new')

    def test_late_foreign_origin_keeps_the_whole_old_round(self):
        self.actions['survival_claim_yes'] = dict(status='done',origin={'token':'foreign'})
        before = deepcopy(self.actions)
        with self.assertRaises(hs.PendingError):
            self.s._finish_survival_slot(self.slot)
        self.assertEqual(self.actions,before)
        self.assertEqual(json.loads(self.path.read_text('utf-8'))['actions'],before)
        self.assertEqual(self.slot.next_index,21)

    def test_replace_failure_leaves_same_state_on_disk_and_in_memory(self):
        before = deepcopy(self.actions)
        actual = hs.atomic_json
        def save(path, data):
            if data['actions'] != before:
                raise OSError('disk full')
            actual(path,data)
        with patch.object(hs,'atomic_json',side_effect=save), self.assertRaises(OSError):
            self.s._finish_survival_slot(self.slot)
        self.assertEqual(json.loads(self.path.read_text('utf-8')),self.rec)
        self.assertEqual(self.actions,before)
        self.assertEqual(self.slot.next_index,21)

    def test_a_pending_conflict_with_the_same_origin_still_blocks_a_reset(self):
        row = self.actions['survival_result_confirm_19']
        row['origin'] = dict(token='same')
        row['checkpoint_conflict'] = [dict(status='pending', origin=dict(token='same'))]
        self.assertTrue(hs.pending_survival(self.actions))
        with self.assertRaises(hs.PendingError):
            self.s._finish_survival_slot(self.slot)
        self.s.claim_survival_rewards.assert_not_called()
        self.s._ensure_survival_reset.assert_not_called()

    def test_no_transition_with_an_unresolved_result(self):
        self.actions['survival_result_confirm_19']['status'] = 'pending'
        with self.assertRaises(hs.PendingError):
            self.s._finish_survival_slot(self.slot)
        with self.assertRaises(hs.PendingError):
            self.runner._queue_survival_second_run(self.account,'deferred')
        self.s.claim_survival_rewards.assert_not_called()
        self.s._ensure_survival_reset.assert_not_called()
        self.assertFalse(self.path.exists())


class RewardScreens(TestCase):
    def setUp(self):
        s = self.s = object.__new__(hs.Scheduler)
        self.a = hs.Account(1, 'one', 400)
        self.ledger = {}
        self.status = 'new'
        s.state = NS(accounts={'one': self.ledger}, save_account=Mock(),
                     action_status=lambda _, key: self.status if key.startswith('survival_claim_rewards_run_') else 'new')
        s.event = Mock()
        s.template = lambda name, roi, frame=None, **opts: (name in (frame or ()), 1., 0, 0)
        s.save_raw_evidence = Mock(return_value='final.png')
        s.commit_action, s.click_template = Mock(), Mock(return_value=True)
        s.wait_template = Mock(return_value=True)
        s.check_stop = Mock()
        self.old, self.current = 'survival_final_claimed.bmp', 'survival_final_claimed_current.bmp'

    def test_both_skins_save_the_observed_frame_without_sending_a_claim(self):
        for skin, self.status in ((self.current, 'pending'), (self.old, 'new')):
            self.ledger.clear()
            observed = {skin}
            self.s.capture = Mock(side_effect=[observed])
            proof = self.s.claim_survival_rewards(self.a)
            self.assertEqual(proof['origin'], 'reconciled' if self.status == 'pending' else 'preexisting')
            self.assertIs(self.s.save_raw_evidence.call_args.args[0], observed)
            self.s.click_template.assert_not_called()
        self.s.commit_action.assert_called_once()

    def test_modal_masks_claimed_state_and_final_receipt_survives_redraw(self):
        final = {self.current}
        self.s.capture = Mock(side_effect=[{'survival_reward_result_confirm.bmp', self.old}, final])
        proof = self.s.claim_survival_rewards(self.a)
        self.assertEqual(proof['origin'], 'preexisting')
        self.assertIs(self.s.save_raw_evidence.call_args.args[0], final)
        self.s.click_template.assert_called_once()
        self.assertEqual(self.s.click_template.call_args.args[1], 'survival_reward_result_confirm.bmp')
        self.s.commit_action.assert_not_called()

    def test_done_without_a_receipt_cannot_use_a_different_screen_or_repeat_a_click(self):
        self.status = 'done'
        self.s.capture = Mock(return_value={'other page'})
        with self.assertRaises(hs.PendingError):
            self.s.claim_survival_rewards(self.a)
        self.s.save_raw_evidence.assert_not_called()
        self.s.click_template.assert_not_called()

    def test_failed_receipt_write_does_not_publish_an_unsaved_result(self):
        self.s.capture = Mock(return_value={self.old})
        self.s.state.save_account.side_effect = OSError('disk full')
        with self.assertRaises(OSError):
            self.s.claim_survival_rewards(self.a)
        self.assertFalse(self.ledger.get('survival_reward_observations'))
        self.s.click_template.assert_not_called()


class DeferredFullScore(TestCase):
    def setUp(self):
        s = self.s = object.__new__(hs.Scheduler)
        self.account = a = hs.Account(1, 'one', 400)
        self.actions = {}
        self.rec = dict(status='pending', followup_check_due=True, task_completed=False, home_returned=False)
        s.accounts, s.by_name, s.active = [a], {a.name:a}, None
        s.state = NS(accounts={'one':dict(actions=self.actions)},
                     action_status=lambda _,k: self.actions.get(k, {}).get('status','new'))
        s.capture = Mock(return_value=object())
        self.visible = {'survival_anchor.bmp', 'survival_reset_zero_text.bmp', 'survival_final_claimed.bmp'}
        s.template = lambda name,*a,**kw: (name in self.visible, 1., 0, 0)
        self.runner = NS(account=a, record=lambda _:self.rec, formation_checked=True, save=Mock(), enter=Mock(),
                         visible=lambda name,*a: name in self.visible, close_page=Mock(), survival=Mock())
        s.begin_task_observation, s.end_task_observation = Mock(), Mock()
        s.wait_interruptible = Mock()
        s._battle_hud_visible = s._survival_score_twenty_visible = Mock(return_value=False)
        s._survival_full_score_visible = Mock(return_value=True)
        s._survival_partial_score = Mock(return_value=None)
        s.claim_survival_rewards = Mock(return_value=dict(claimed=True, origin='preexisting', evidence='claim'))
        s._ensure_survival_reset = Mock()
        self.multi = object.__new__(MultiSoloRunner)
        self.multi.scheduler, self.multi.event = s, Mock()
        self.multi._queue_survival_second_run = Mock()

    def run_check(self, expected):
        self.multi._survival_followup(self.runner)
        self.assertEqual(self.rec['status'], expected)
        self.assertIs(self.rec['followup_check_due'], expected != 'done')
        if expected != 'done':
            self.s._ensure_survival_reset.assert_not_called()
            self.runner.close_page.assert_not_called()

    def test_current_and_classic_zero_counters_must_be_stable(self):
        for skin in ('text', 'current'):
            with self.subTest(skin=skin):
                self.visible = {'survival_anchor.bmp', f'survival_reset_zero_{skin}.bmp', 'survival_final_claimed.bmp'}
                self.rec.update(status='pending', followup_check_due=True)
                self.run_check('done')
        self.assertEqual(self.runner.close_page.call_count, 2)
        self.s.wait_interruptible.assert_called_with(.2)
        self.s._ensure_survival_reset.assert_not_called()

    def test_hidden_pending_result_still_owns_its_battle(self):
        self.actions['survival_result_confirm_2'] = dict(status='done', checkpoint_conflict=[dict(status='pending')])
        self.run_check('pending')
        self.s.claim_survival_rewards.assert_not_called()

    def test_original_pending_battle_blocks_claim_and_reset(self):
        for key in ('survival_battle_step_2', 'survival_result_confirm_2'):
            with self.subTest(key=key), patch.dict(self.actions, {key:dict(status='pending')}):
                self.run_check('pending')
                self.s.claim_survival_rewards.assert_not_called()

    def test_conflicting_counts_or_changed_frame_cannot_authorize_reset(self):
        self.visible.add('survival_reset.bmp')
        self.run_check('pending')
        self.visible.remove('survival_reset.bmp')
        self.s.wait_interruptible.side_effect = lambda _: self.visible.clear()
        self.run_check('pending')

    def test_one_remaining_needs_a_reward_receipt_before_reset(self):
        self.visible = {'survival_anchor.bmp', 'survival_reset.bmp'}
        self.s.claim_survival_rewards.return_value = None
        self.run_check('pending')
        self.s.claim_survival_rewards.return_value = dict(claimed=True, origin='actual', evidence='claim')
        self.s.main_ready = Mock(return_value=True)
        self.run_check('done')
        self.s._ensure_survival_reset.assert_called_once_with(self.account)
        self.multi._queue_survival_second_run.assert_called_once()
        self.runner.survival.assert_called_once()

    def test_twenty_resumes_proven_second_round_without_granting_another(self):
        self.actions.update(survival_second_run_started=dict(status='done'), survival_reset=dict(status='done'))
        self.s._survival_score_twenty_visible = Mock(return_value=True)
        self.s._survival_partial_score = Mock(return_value=20)
        self.runner.survival.side_effect = hs.PendingError('stop before battle')
        self.run_check('pending')
        self.runner.survival.assert_not_called()
        ledger = self.s.state.accounts[self.account.name]
        ledger['survival_round_archives'] = dict(inline_run_1=dict(actions={'survival_reset':dict(status='done')}))
        ledger['survival_reward_observations'] = dict(run_1=dict(claimed=True, evidence='receipt', origin='actual'))
        self.run_check('pending')
        self.runner.survival.assert_called_once()
        self.multi._queue_survival_second_run.assert_not_called()

    def test_second_run_does_not_create_a_third_budget(self):
        self.actions['survival_second_run_started'] = dict(status='done')
        self.visible = {'survival_anchor.bmp', 'survival_reset.bmp', 'survival_final_claimed.bmp'}
        self.run_check('pending')
        self.multi._queue_survival_second_run.assert_not_called()
