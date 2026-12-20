"""No retry or card authorization may rely on malformed or aliased receipts."""
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import hyol_network_retry as retry
from hyol_errors import PendingError
from hyol_managed import validate_card_intent


class RetryBudget(TestCase):
    def setUp(self):
        self.account = NS(name='A')
        self.now = 0
        self.enterContext(patch.object(retry.time, 'monotonic', lambda: self.now))
        self.s = Mock()
        self.s.state.day = '2026-12-19'
        self.s.wait_interruptible.side_effect = lambda delay: setattr(self, 'now', self.now + delay)

    def use(self, ledger):
        self.s.state.accounts = {'A': ledger}
        self.s.state.action_status.side_effect = lambda _, key: ledger.get('actions', {}).get(key, {}).get('status', 'new')

    def test_malformed_attempt_blocks_even_positive_visual_before_any_write(self):
        label = 'mail_claim_all'
        ledgers = [None, {'actions':None}, {'network_retries':[]}, {'actions':{None:{}}}]
        ledgers += [{'network_retries':{label:rec}} for rec in
                    (None, [], {}, *({'attempts':n} for n in (True, 1.0, -1, 4, '2')))]
        ledgers += [{'actions':{label+suffix:{'status':'pending'}}} for suffix in
                    ('_network_0', '_network_01', '_network_4', '_network_２', '_network_'+'9'*5000)]
        ledgers += [{'actions':{label+suffix:row}} for suffix in ('', '_network_1')
                    for row in (None, {}, {'status':'unknown'})]
        callback = Mock(return_value=True)
        for index, ledger in enumerate(ledgers):
            with self.subTest(index=index):
                before = deepcopy(ledger)
                self.use(ledger)
                with self.assertRaises(PendingError):
                    retry.run(self.s, self.account, label, 'mail', callback, callback, callback)
                self.assertEqual(before, ledger)
                callback.assert_not_called()
                self.s.commit_action.assert_not_called()
                self.s.state.save_account.assert_not_called()

    def test_only_same_literal_target_counts_and_reconciliation_is_ordered(self):
        label = 'a+.b'
        ledger = {'actions':{'aaab_network_3':{'status':'pending'}, label+'_network_2':{'status':'pending'},
                             label+'_network_1':{'status':'done'}, label+'_other':None}}
        self.use(ledger)
        events = []
        def click(key):
            rec = ledger['network_retries'][label]
            self.assertEqual(rec, dict(attempts=3, source_day=self.s.state.day, verified=False))
            self.s.state.save_account.assert_called_once_with('A')
            events.append((key, self.now))
            ledger['actions'][key] = {'status':'pending'}
            return True
        retry.run(self.s, self.account, label, 'mail', lambda: bool(events), lambda: True, click)
        self.assertEqual(events, [(label+'_network_3', 10.)])
        self.assertTrue(ledger['network_retries'][label]['verified'])
        self.assertEqual([c.args[1] for c in self.s.commit_action.call_args_list],
                         [label, label+'_network_2', label+'_network_3'])

    def test_card_requires_canonical_receipt_and_real_evidence_path(self):
        day = self.s.state.day
        ledger = {'network_retries':{'start_managed':dict(attempts=1,source_day=day)}}
        self.use(ledger)
        for number, path in (('1',__file__), ('01',__file__), ('1',None), ('1',[]), ('1','missing.bmp')):
            with self.subTest(number=number, path=path):
                ledger['actions'] = {'start_managed_network_'+number:
                    dict(status='pending',updated_at=day+'T06:00',before_evidence=path)}
                if number == '1' and path == __file__:
                    validate_card_intent(self.s, self.account)
                else:
                    with self.assertRaises(PendingError):
                        validate_card_intent(self.s, self.account)

    def test_legacy_aggregate_pending_still_costs_one_attempt_with_a_stale_zero(self):
        ledger = {'actions':{'action':{'status':'pending'}}, 'network_retries':{'action':{'attempts':0}}}
        self.use(ledger)
        calls = []
        def click(key):
            calls.append((key, self.now))
            return True
        with self.assertRaisesRegex(PendingError, '3/3'):
            retry.run(self.s, self.account, 'action', 'mail', lambda: False, lambda: True, click)
        self.assertEqual(calls, [('action_network_2', 10.), ('action_network_3', 20.)])

    def test_cross_day_budget_never_downgrades_or_silently_replaces_malformed_counts(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from hyol_checkpoints import CheckpointError, restore_actions
        root = Path(self.enterContext(TemporaryDirectory()))
        prior = root/'2026-12-18'/'a.json'
        prior.parent.mkdir()
        pending = {'action_network_1':{'status':'pending'}}
        for original, current, expected in ((3, 1, 3), (1, 2, 2), (True, 1, None), (None, 2, None),
                                            (-1, 1, None), (2, None, None), (2, False, None)):
            with self.subTest(prior=original, current=current):
                old = dict(account='A', actions=pending, network_retries={'action':{'attempts':original}})
                raw = json.dumps(old)
                prior.write_text(raw, encoding='utf-8')
                ledger = {'network_retries':{'action':{'attempts':current}}}
                state = NS(directory=root, day='2026-12-19', accounts={'A':ledger}, global_state={},
                           account_paths={'A':root/'2026-12-19'/'a.json'})
                if expected is None:
                    with self.assertRaises(CheckpointError):
                        restore_actions(state)
                else:
                    restore_actions(state)
                    self.assertEqual(ledger['network_retries']['action']['attempts'], expected)
                self.assertEqual(prior.read_text(encoding='utf-8'), raw)
