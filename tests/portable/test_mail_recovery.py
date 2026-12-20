"""All input, identity, navigation and image functions are synthetic substitutes."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import hyol_scheduler as hs
import hyol_inventory as inv

TICKET = 'ticket'
LABEL = 'mail_capacity_claim_' + TICKET
OLD = 'mail_claim_all_network_2'


class MailAudit(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        a = self.a = hs.Account(1, 'A', 180)
        s = self.s = object.__new__(hs.Scheduler)
        s.state = hs.StateStore([a.name], root / 'state')
        s.diagnostics = Mock(identifier=TICKET)
        for attr in ('ensure_assets','prepare_main','click_template','wait_template','_mail_empty_verified',
                     '_close_empty_mail','capture','event','wait_interruptible','check_stop'):
            setattr(s, attr, Mock(return_value=True))
        s.save_raw_evidence = Mock(return_value='fake.png')
        s.commit_action = Mock(side_effect=lambda a,k,detail: s.state.set_action(a.name,k,'done',detail))
        self.enterContext(patch.object(inv, 'observation_frames', return_value=[1,2,3]))
        self.enterContext(patch.object(inv, 'at_leaf', return_value=True))
        self.enterContext(patch.object(inv, 'close_shells'))
        self.ledger = s.state.accounts[a.name]
        self.ledger['network_retries'] = {'mail_claim_all':dict(attempts=2,verified=False)}
        self.actions = self.ledger['actions']
        self.actions[OLD] = dict(status='pending',before_evidence='original.png',updated_at='t1')
        self.r = inv.FragmentRecovery(s, a)
        self.r.request('trigger.png')
        self.r.save('space_verified', space_evidence='space.png', verified_frames=3)

    def test_invalid_recovery_cannot_turn_into_an_ordinary_claim(self):
        for value in ({}, {'phase':'requested'}, {'status':'broken'}, None):
            with self.subTest(value=value):
                self.ledger[inv.RECORD] = value
                before = deepcopy(self.ledger)
                with self.assertRaises(hs.PendingError):
                    self.s.module_mail(self.a)
                self.assertEqual(self.ledger, before)
                self.s.prepare_main.assert_not_called()
                self.s.click_template.assert_not_called()

    def test_legacy_migration_requires_an_unambiguous_day_and_readable_ticket(self):
        del self.r.record['original_account_path']
        for date in (None, '', 'not-a-day', '2026-02-29T02:00', [], 20261212):
            with self.subTest(date=date):
                self.r.record['started_at'] = date
                before = deepcopy(self.ledger)
                with self.assertRaises(hs.PendingError):
                    self.r.validate_originals()
                self.assertEqual(self.ledger, before)
                self.s.commit_action.assert_not_called()

    def test_empty_during_recovery_cannot_discharge_old_pending(self):
        original = deepcopy(self.ledger)
        with self.assertRaises(hs.PendingError):
            self.s.module_mail(self.a)
        self.assertEqual(self.ledger, original)
        self.s.commit_action.assert_not_called()
        self.s._close_empty_mail.assert_called_once_with(self.a)

    def after_click(self):
        self.r.save('mail_claim_requested', claim_action=LABEL)
        self.s.state.set_action(self.a.name, LABEL, 'pending', 'written before click')

    def test_empty_after_click_preserves_both_intents(self):
        self.after_click()
        original = deepcopy(self.ledger)
        with self.assertRaises(hs.PendingError):
            self.s.module_mail(self.a)
        self.assertEqual(self.ledger, original)
        self.s.commit_action.assert_not_called()

    def test_restart_positive_claim_stamp_reconciles_pending_without_replay(self):
        self.after_click()
        r = inv.FragmentRecovery(self.s,self.a)
        fail = Mock(side_effect=AssertionError('attempted to send again'))
        r.claim_remaining(lambda:True, fail, fail)
        r.finish()
        self.assertEqual(self.s.state.action_status(self.a.name, LABEL), 'done')
        self.assertEqual(self.s.state.action_status(self.a.name, OLD), 'done')
        self.assertFalse(hs.pending_mail(self.ledger))
        self.assertEqual(self.ledger['network_retries']['mail_claim_all'], dict(attempts=2, verified=True))
        self.assertEqual(self.s.commit_action.call_count, 2)
        fail.assert_not_called()

    def test_preexisting_positive_stamp_does_not_invent_a_send(self):
        fail = Mock(side_effect=AssertionError('attempted to send'))
        self.r.claim_remaining(lambda:True, fail, fail)
        self.r.finish()
        self.assertNotIn(LABEL, self.actions)
        self.assertEqual(self.s.state.action_status(self.a.name, OLD), 'done')
        self.assertFalse(hs.pending_mail(self.ledger))
        fail.assert_not_called()

    def test_normal_empty_recovery_without_originals(self):
        self.r.record['original_mail_actions'] = {}
        del self.actions[OLD]
        self.actions['irrelevant'] = {'status':'pending'}
        self.s.module_mail(self.a)
        self.assertFalse(hs.pending_mail(self.ledger))
        self.assertEqual(self.actions, {'irrelevant':{'status':'pending'}})
        self.assertEqual(self.r.record['phase'], 'done')
        self.s.commit_action.assert_not_called()

    def test_only_matching_receipts_can_resume(self):
        self.after_click()
        original = deepcopy(self.ledger)
        for key, fields in ((LABEL,None), (LABEL,{}), (LABEL,dict(status='invalid')),
                            (LABEL,dict(status='pending',checkpoint_conflict=[dict(status='done')])),
                            (LABEL,dict(status='done',checkpoint_conflict=True)),
                            (OLD,dict(status='pending',checkpoint_conflict=[dict(status='done')])),
                            ('mail_claim_all_network_3',dict(status='pending')),
                            ('mail_claim_all_network_9',dict(status='done')),
                            ('mail_capacity_claim_other', dict(status='pending'))):
            with self.subTest(key=key, receipt=fields), patch.dict(self.actions,{key:fields}):
                before = deepcopy(self.ledger)
                never = Mock(side_effect=AssertionError('action after inconsistent receipt'))
                with self.assertRaises(hs.PendingError):
                    self.r.claim_remaining(lambda:True, never, never)
                self.assertEqual(self.ledger, before)
                self.s.commit_action.assert_not_called()
                never.assert_not_called()
            self.assertEqual(self.ledger, original)

    def test_unrelated_actions_and_old_success_are_untouched(self):
        self.after_click()
        unrelated = {'arena_reward':dict(status='pending'), 'market':None, 'mail_capacity_claim_old':dict(status='done')}
        self.actions.update(deepcopy(unrelated))
        self.r.claim_remaining(lambda:True, None, None)
        self.r.finish()
        self.assertFalse(hs.pending_mail(self.ledger))
        self.assertEqual({k:self.actions[k] for k in unrelated},unrelated)
        self.assertEqual(len(self.actions),len(unrelated)+2)

    def test_ticket_text_must_match_exactly(self):
        self.after_click()
        self.r.save(mail_evidence='same-ticket-result.png')
        self.s.state.set_action(self.a.name, OLD, 'done', '腾仓后全部附件领取核实；恢复票据：another-ticket')
        before = deepcopy(self.ledger)
        with self.assertRaises(hs.PendingError):
            self.r.validate_originals()
        self.assertEqual(self.ledger, before)

    def test_wrong_activation_cannot_credit_another_ticket(self):
        self.after_click()
        self.r.save(claim_action='mail_capacity_claim_other')
        before = deepcopy(self.ledger)
        with self.assertRaises(hs.PendingError):
            self.r.claim_remaining(lambda:True, None, None)
        self.assertEqual(self.ledger, before)

    def test_injected_unrelated_original_cannot_be_confirmed(self):
        self.after_click()
        self.actions['arena_reward'] = dict(status='pending', updated_at='test')
        self.r.record['original_mail_actions']['arena_reward'] = deepcopy(self.actions['arena_reward'])
        before = deepcopy(self.ledger)
        with self.assertRaises(hs.PendingError):
            self.r.claim_remaining(lambda:True, None, None)
        self.assertEqual(self.ledger, before)

    def test_bad_budget_stops_before_mutation(self):
        self.after_click()
        self.ledger['network_retries']['mail_claim_all']['attempts'] = True
        before = deepcopy(self.ledger)
        with self.assertRaises(hs.PendingError):
            self.r.claim_remaining(lambda:True, None, None)
        self.assertEqual(self.ledger, before)
    def test_bad_ticket_and_corrupt_history_never_become_new_credit(self):
        self.after_click()
        for field, value in (('ticket',None), ('original_mail_actions',None), ('resolved_mail_actions',[OLD]),
                             ('resolved_mail_actions',None), ('original_account_path',{}),
                             ('resolved_mail_actions',['arena_battle'])):
            with self.subTest(field=field,value=value), patch.dict(self.r.record,{field:value}):
                before = deepcopy(self.ledger)
                with self.assertRaises(hs.PendingError):
                    self.r.claim_remaining(lambda:True, None, None)
                self.assertEqual(self.ledger,before)

    def test_bad_origin_is_rejected_before_partial_credit(self):
        self.after_click()
        for key in (LABEL,OLD):
            for origin in (None, {'action':'other','token':'fake'}, {'token':None}):
                with self.subTest(key=key,origin=origin), patch.dict(self.actions[key], {'origin':origin}):
                    before = deepcopy(self.ledger)
                    with self.assertRaises(hs.PendingError):
                        self.r.claim_remaining(lambda:True, None, None)
                    self.assertEqual(self.ledger,before)
                    self.s.commit_action.assert_not_called()

    def test_completed_matching_action_can_finish_without_doubled_commit(self):
        self.after_click()
        self.s.state.set_action(self.a.name,LABEL,'done','verified')
        self.r.claim_remaining(lambda:True, None, None)
        self.r.finish()
        self.s.commit_action.assert_called_once()
        self.assertEqual(self.s.commit_action.call_args.args[1],OLD)
        self.assertFalse(hs.pending_mail(self.ledger))

    def test_failed_positive_observation_does_not_retry_after_restart(self):
        self.after_click()
        self.s.check_stop.side_effect=KeyboardInterrupt
        no_replay = Mock(side_effect=AssertionError('retried the pending action'))
        before=deepcopy(self.ledger)
        with self.assertRaises(KeyboardInterrupt):
            self.r.claim_remaining(lambda:False,no_replay,no_replay)
        no_replay.assert_not_called()
        self.s.commit_action.assert_not_called()
        self.assertEqual(self.ledger,before)
    def test_late_positive_after_matching_done_never_double_commits(self):
        self.after_click()
        self.s.state.set_action(self.a.name,LABEL,'done','verified')
        self.r.claim_remaining(Mock(side_effect=[False,True]), None, None)
        self.r.finish()
        self.s.commit_action.assert_called_once()
        self.assertEqual(self.s.commit_action.call_args.args[1], OLD)
        self.assertFalse(hs.pending_mail(self.ledger))

    def test_orphan_capacity_action_stops_before_new_chain(self):
        self.after_click()
        self.ledger.pop('inventory_recovery')
        before=deepcopy(self.ledger)
        self.s._mail_empty_verified.return_value = False
        with patch('hyol_network_retry.run',side_effect=AssertionError('new claim chain started')), self.assertRaises(hs.PendingError):
            self.s.module_mail(self.a)
        self.assertEqual(self.ledger,before)
        self.s.commit_action.assert_not_called()

    def test_active_conflict_stops_before_conversion(self):
        self.r.save('requested')
        self.actions[OLD]['checkpoint_conflict'] = [dict(status='done')]
        before = deepcopy(self.ledger)
        self.r.open_refinery=Mock(side_effect=AssertionError('conversion page opened before validation'))
        with self.assertRaises(hs.PendingError):
            self.r.ensure_space()
        self.assertEqual(self.ledger,before)
        self.r.open_refinery.assert_not_called()
