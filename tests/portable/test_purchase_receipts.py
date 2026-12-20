"""Offline checks for stale escort and shop receipts. All inputs are synthetic."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PIL import Image
import hyol_bond_goals as bond
import hyol_escort as escort
import hyol_grocery as shop
import hyol_scheduler as hs


class EscortReceipts(unittest.TestCase):
    def test_only_integer_counts_and_real_sample_lists_can_prove_completion(self):
        leg = dict(kind='coupon', status='done', completion_observed=True, before_evidence='before',
                   completion_evidence='after', before_remaining=1, remaining=0)
        valid = dict(status='done', task_completed=True, home_returned=True, legs=[leg], completed=1,
                     completion_policy='coupon_priority_remaining', policy_leg_start=0, policy_baseline_remaining=1,
                     remaining_after=0, remaining_zero_samples=['a', 'b'], daily_counter_required=True,
                     daily_remaining_after=0, daily_remaining_zero_samples=['a', 'b', 'c'])
        self.assertTrue(escort.verified(valid))
        for bad in (None, [], 'broken', dict(valid, legs=None), dict(valid, legs=[None]),
                    dict(valid, daily_remaining_zero_samples=None), dict(valid, daily_remaining_zero_samples='abc'),
                    dict(valid, remaining_zero_samples=[True, True]), dict(valid, daily_remaining_after=False),
                    dict(valid, remaining_after=0.0), dict(valid, completed=True), dict(valid, coin_completed=False),
                    dict(valid, legs=[dict(leg, remaining=False)]), dict(valid, legs=[dict(leg, before_remaining=1.0)])):
            with self.subTest(bad=bad):
                self.assertFalse(escort.verified(bad))

    def test_remaining_only_and_fixed_legs_reject_boolean_or_float_evidence(self):
        leg = dict(kind='coin', requested_kind='coupon', fallback_reason='ss_free_quota_exhausted',
                   free_ss_before=0, status='done', completion_observed=True, before_evidence='before',
                   completion_evidence='after', before_remaining=1, remaining=0)
        rec = dict(status='done', task_completed=True, home_returned=True, legs=[leg], completed=1,
                   scope='remaining_only', prior_settled_confirmed=True, prior_consumed_unverified=2,
                   baseline_remaining=1, baseline_evidence=['a', 'b'], remaining_after=0, coin_completed=1, coupon_completed=0)
        self.assertTrue(escort.remaining_verified(rec, 1))
        self.assertFalse(escort.remaining_verified(dict(rec, coin_completed=True), 1))
        self.assertFalse(escort.remaining_verified(dict(rec, baseline_remaining=1.0), 1))
        self.assertFalse(escort.remaining_verified(dict(rec, legs=[dict(leg, free_ss_before=False)]), 1))
        legs = [dict(leg, before_remaining=i+1, remaining=i) for i in (2, 1, 0)]
        full = dict(rec, legs=legs, completed=3, coin_completed=3)
        self.assertTrue(escort.verified(full))
        self.assertFalse(escort.verified(dict(full, coupon_completed=0.0)))

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.account = hs.Account(1, 'example', 120)
        state = NS(directory=self.root/'run', day='2026-12-19', action_status=Mock(return_value='new'))
        self.s = NS(state=state, identity_directory=self.root, commit_action=Mock())
        self.rec = {}
        self.runner = NS(scheduler=self.s, account=self.account, record=lambda _: self.rec, save=Mock())

    def test_delivery_needs_an_existing_unmodified_original_journal(self):
        state = self.s.state
        proof = self.root/'before'
        proof.write_bytes(b'proof')
        label = 'a_delivery'
        active = dict(action='a', departure_sent=True, delivery_action=label, phase='delivery_pending',
                      delivery_account=self.account.name, delivery_state_directory=str(state.directory),
                      delivery_before_evidence=str(proof))
        def unsent():
            return escort.unsent_delivery(self.s, self.account, active, label)
        self.assertFalse(unsent())
        path = state.directory/state.day/(hs.slug(self.account.name)+'.json')
        path.parent.mkdir(parents=True)
        journal = dict(account=self.account.name, date=state.day, actions={'a': {'status':'pending'}})
        path.write_text(json.dumps(journal))
        self.assertTrue(unsent())
        journal['actions'][label] = {'status':'pending'}
        path.write_text(json.dumps(journal))
        self.assertFalse(unsent())
        path.write_text(json.dumps(dict(journal, account='other', actions={})))
        self.assertFalse(unsent())

    def test_missing_start_cannot_erase_a_departure_or_delivery(self):
        driver = self.driver()
        state = self.s.state
        path = state.directory/state.day/(hs.slug(self.account.name)+'.json')
        path.parent.mkdir(parents=True)
        self.rec['execution_day'] = state.day
        self.s.capture, self.s.wait_interruptible = Mock(return_value='fresh'), Mock()
        base = dict(action='trip', before_remaining=1, source_account=self.account.name, state_directory=str(state.directory))
        for later, actions in ((dict(departure_sent=True), {}), (dict(delivery_action='trip_delivery'), {}),
                               ({}, {'trip_depart':{'status':'pending'}}), ({}, {'trip_delivery':{'status':'done'}}),
                               (dict(completion_observed=True), {})):
            journal = dict(account=self.account.name, date=state.day, actions=actions)
            path.write_text(json.dumps(journal))
            self.rec['active'] = active = dict(base, **later)
            with self.subTest(fields=later, actions=actions), patch.object(
                    escort, 'layout', return_value=(0, 0)), patch.object(escort, 'panel', return_value={'remaining':1}):
                with self.assertRaises(hs.PendingError):
                    driver.reconcile_unsent(active, 'first')
                self.assertIs(self.rec['active'], active)
                self.assertEqual(json.loads(path.read_text()), journal)
        self.s.capture.assert_not_called()
        self.runner.save.assert_not_called()
        self.rec['active'] = base
        with patch.object(escort, 'layout', return_value=(0,0)), patch.object(
                escort, 'panel', return_value={'remaining':1}) as panel:
            self.assertTrue(driver.reconcile_unsent(base, 'first'))
            self.assertEqual(panel.call_count, 2)
            self.assertTrue(all(c.kwargs['counters_only'] for c in panel.call_args_list))
        self.assertNotIn('active', self.rec)
        self.assertEqual(self.rec['unsent_attempts'][0]['status'], 'not_sent')
        self.runner.click.assert_not_called()

    def test_refresh_only_receipt_survives_restart_before_the_first_dispatch(self):
        path = self.root/'role.json'
        intent = dict(before=2, action='escort_free_refresh_1')
        original = dict(identity_key='role', execution_day=self.s.state.day, targets=list(escort.TARGETS),
                        refresh_pending=intent, refreshes=1, legs=[])
        path.write_text(json.dumps(original))
        with patch.object(escort, 'activity_identity', return_value=('role', path)):
            driver = escort.Driver(self.runner)
        self.assertEqual(driver.rec['refresh_pending'], intent)
        self.assertEqual(driver.rec['refreshes'], 1)
        self.assertEqual(json.loads(path.read_text()), original)

    def test_interrupted_second_checkpoint_requires_matching_done_ledger(self):
        day = self.s.state.day
        path = self.root/'role.json'
        source = self.root/'old'
        journal = source/day/(hs.slug('previous')+'.json')
        journal.parent.mkdir(parents=True)
        header = dict(identity_key='role', execution_day=day, targets=list(escort.TARGETS), account=self.account.name)
        for key in ('refresh_pending', 'active'):
            with self.subTest(key=key), patch.object(escort,'activity_identity',return_value=('role',path)):
                action = 'escort_free_refresh_1' if key=='refresh_pending' else 'escort_coupon_1_start'
                old = dict(action=action,source_account='previous',state_directory=str(source))
                saved = dict(header, legs=[], refreshes=1)
                if key=='refresh_pending':
                    old.update(before=2)
                    detail = '免费刷新次数已确认减少一次'
                    saved.update(last_panel={'free_refresh':1}, last_panel_evidence='snapshot')
                else:
                    old.update(before_remaining=3, before_evidence='snapshot', kind='coupon', leg=1)
                    detail = '押镖完成提示及两帧完成次数已核实：finish'
                    saved['legs'].append(dict(old, remaining=2, status='done', completion_observed=True,
                                               completion_evidence='finish'))
                path.write_text(json.dumps(saved))
                self.rec.clear()
                self.rec.update(header, legs=[], refreshes=1, **{key:old})
                for status, note in (('pending',detail), ('done','wrong'), ('done',detail)):
                    journal.write_text(json.dumps(dict(account='previous',date=day,actions={
                        action:dict(status=status, detail=note)})))
                    if status=='done' and note==detail:
                        resumed = escort.Driver(self.runner)
                        self.assertNotIn(key, resumed.rec)
                        self.assertEqual(resumed.rec['legs'], saved['legs'])
                    else:
                        with self.assertRaises(hs.PendingError):
                            escort.Driver(self.runner)
                        self.assertEqual(self.rec[key], old)
                    self.assertEqual(json.loads(path.read_text()), saved)
        self.s.commit_action.assert_not_called()

    def test_one_dispatch_button_cannot_represent_two_currencies(self):
        frame = Image.new('RGB', (900,600))
        template = lambda name,*a,**kw: (name!='escort_free_ss_label.bmp',1.,423,29)
        def find_all(frame, path, *args):
            return {'escort_dispatch.bmp': [(1.,340,220)], 'escort_coin_currency.bmp': [(1.,210,220)],
                    'escort_coupon_currency.bmp': [(1.,225,220)]}.get(path.name, [])
        self.s.template = template
        self.s.templates = NS(find_all=find_all)
        data = dict(text='免费刷新(2)', lines=[dict(words=[dict(x=720,y=12,text='1/3')])])
        with patch.object(escort, 'recognize', return_value=data), patch.object(
                escort, 'offer_reward_amount', return_value=dict(amount=40,proof={'box':(10,10,30,30)})):
            result = escort.panel(self.s, frame)
        self.assertEqual([o['kind'] for o in result['offers']], ['coupon', 'coin'])
        driver = self.driver(single_kind='coin')
        with self.assertRaisesRegex(hs.PendingError, '同一押镖按钮'):
            driver.tick_panel(frame, result)
        self.assertEqual(self.rec['last_panel'], result)
        self.runner.click.assert_not_called()

    def driver(self, **kwargs):
        self.s.save_raw_evidence, self.s.event = Mock(return_value='file'), Mock()
        self.runner.click = Mock()
        with patch.object(escort, 'activity_identity', return_value=(None, None)):
            return escort.Driver(self.runner, **kwargs)

    def test_no_fallback_when_live_free_refresh_meter_changes(self):
        driver = self.driver(single_kind='coupon')
        snap = dict(remaining=1, free_refresh=0, free_ss=1, origin=(10,20), rows_complete=True,
                    counter_proof='counter', ss_proof='ss', refresh_proof='refresh',
                    offers=[dict(kind='coin', amount=190000, x=420, y=120, proof='money', currency_proof='coin')])
        with patch.object(escort, 'opened', return_value=True), patch.object(
                escort, 'layout', return_value=snap['origin']), patch.object(
                escort, 'fresh_proof', side_effect=lambda f, proof, *args: proof != 'refresh'):
            driver.tick_panel(object(), snap)
            self.assertFalse(self.runner.click.call_args.kwargs['frame_predicate'](object()))

    def test_refresh_archive_in_untrusted_or_wrong_day_directory_never_commits(self):
        driver = self.driver()
        intent = dict(before=2, action='escort_free_refresh_1', source_account=self.account.name,
                      execution_day=self.s.state.day, state_directory=str(self.root/'previous'))
        original = self.s.state
        for corrupt in (dict(intent, state_directory=str(self.root.parent)), dict(intent, execution_day='2026-12-18')):
            with self.subTest(corrupt=corrupt), self.assertRaises(hs.PendingError):
                driver.commit_original(corrupt, detail='ok')
            self.assertIs(self.s.state, original)
        self.s.commit_action.assert_not_called()

    def test_original_alias_journal_is_idempotent_after_atomic_write_interruption(self):
        driver = self.driver()
        original = self.s.state
        label = 'escort_free_refresh_1'
        intent = dict(before=2, action=label, source_account='old', source_alias='bound',
                      execution_day=original.day, state_directory=str(self.root/'old'))
        proof = self.root/'old'/original.day/(hs.slug('bound')+'.json')
        proof.parent.mkdir(parents=True)
        journal = dict(date=original.day, account='bound', actions={label: dict(status='pending')})
        proof.write_text(json.dumps(journal))
        def interrupt(source, action, detail):
            self.s.state.set_action(source.name, action, 'done', detail)
            raise OSError('interrupted')
        self.s.commit_action.side_effect = interrupt
        with self.assertRaises(OSError):
            driver.commit_original(intent, detail='ok')
        self.assertIs(self.s.state, original)
        self.assertEqual(json.loads(proof.read_text())['actions'][label]['status'], 'done')
        driver.commit_original(intent, detail='ok')
        with self.assertRaises(hs.PendingError):
            driver.commit_original(intent, detail='different')
        self.s.commit_action.assert_called_once()
        self.assertIs(self.s.state, original)


class ShopReceipts(unittest.TestCase):
    def test_moved_shelf_cannot_authorize_original_quantity_control(self):
        record = {}
        store = shop.Grocery(NS(scheduler=NS(capture=Mock(return_value=Image.new('RGB',(320,320)))),
                               account=hs.Account(1,'role',96), record=lambda _:record))
        offer = dict(code='secret_pages', x=80, y=110, price=300, stock=2)
        store.offer = Mock(return_value=dict(offer, y=160))
        def probe(*args, predicate, **kwargs):
            self.assertFalse(predicate(object()))
            raise hs.PendingError('moved')
        store.click_asset = probe
        with patch.object(shop,'number',return_value=1), self.assertRaisesRegex(hs.PendingError,'moved'):
            store.set_quantity(offer,2)

    def test_receipt_requires_same_goods_and_strict_integer_money(self):
        quote = dict(code='secret_pages', stock=1, quantity=1, balance=300, price=300)
        after = dict(code='secret_pages', stock=0, price=300)
        self.assertTrue(shop.reconciled(quote,after,0))
        self.assertFalse(shop.reconciled(quote,dict(after,code='practice_potion'),0))
        self.assertFalse(shop.reconciled(quote,after,False))
        self.assertFalse(shop.reconciled(dict(quote,quantity=True),after,0))


class BondReceipts(unittest.TestCase):
    def setUp(self):
        self.goal = dict(mode='kills', target=20)
        self.claim = dict(status='done', owner='role', before=dict(kill_cap=20, kills=24),
                          after=dict(kill_cap=40, kills=4), samples=['one', 'two'])
        self.claims = {'20': self.claim}
        self.member = dict(owner='role', score=180, kills=24, tier_kills=4, banked_kills=20,
                           claimed_tier=20, kill_cap=40, samples=['a', 'b'], evidence='b')
        self.rec = dict(run_id='trial', completed=3, kill_chest_claims={'role':self.claims},
                        goal_observation=dict(run_id='trial', goal=self.goal, after_battle=3, members={'role':self.member}))

    def verified(self):
        return bond.observation_verified(self.rec, ('role',), self.goal)

    def test_legacy_done_and_pending_claims_are_kept_distinct(self):
        self.assertTrue(self.verified())
        self.assertEqual(bond.claimed_tiers(self.rec, 'role'), [20])
        pending = dict(status='pending', before=dict(kill_cap=40,kills=41), sent_at=2.,
                       action='bond_trial_kill_chest_1_40', before_evidence='previous')
        self.claims['40'] = pending
        self.assertIs(bond.pending_claims(self.rec, 'role')[0], pending)
        self.assertFalse(self.verified())
        for key, value in (('sent_at', True), ('sent_at', float('nan')), ('action','other'),
                           ('before_evidence', ''), ('before', {'kill_cap':40, 'kills':False})):
            with self.subTest(key=key), patch.dict(pending, {key:value}), self.assertRaises(hs.PendingError):
                bond.pending_claims(self.rec, 'role')

    def test_malformed_chest_blocks_matching_and_never_counts_as_complete(self):
        for key, value in (('samples',None), ('samples','ab'), ('owner','other'), ('status','new'),
                           ('after',dict(kill_cap=40.,kills=4)), ('before',None)):
            with self.subTest(key=key), patch.dict(self.claim,{key:value}):
                self.assertFalse(self.verified())
                with self.assertRaises(hs.PendingError):
                    bond.pending_claims(self.rec, 'role')
        for key, value in (('banked_kills',20.),('samples',None),('tier_kills',4.)):
            with self.subTest(key=key), patch.dict(self.member,{key:value}):
                self.assertFalse(self.verified())
