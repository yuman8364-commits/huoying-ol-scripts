"""No window, OCR or controller used. Exercise interrupted escort receipts."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import hyol_escort as escort
import hyol_scheduler as hs


class EscortClock(unittest.TestCase):
    def setUp(self):
        self.rec, self.saved = {}, []
        self.s = SimpleNamespace(state=SimpleNamespace(day='2026-12-19'), check_stop=Mock(), event=Mock(),
                                 template=Mock(return_value=(False, 0, -1, -1)),
                                 switch_account=Mock(return_value='frame'))
        self.r = SimpleNamespace(scheduler=self.s, account=hs.Account(1, 'test', 180),
                                 save=lambda: self.saved.append(deepcopy(self.rec)),
                                 click=Mock(), record=lambda key: self.rec)
        self.enterContext(patch.object(escort, 'activity_identity', return_value=(None, None)))
        self.ocr = self.enterContext(patch.object(escort, 'recognize', return_value={'text':'押镖进行中'}))
        self.enterContext(patch.object(escort, 'time', SimpleNamespace(time=lambda:500)))

    def test_invalid_zero_never_persists_done_even_briefly(self):
        driver = escort.RemainingPriorityDriver(self.r)
        self.rec.update(policy_baseline_remaining=0)
        with self.assertRaises(hs.PendingError):
            driver.finish_zero(['first','second'])
        self.assertEqual(self.saved[-1]['status'], 'pending')
        self.assertFalse(any(row.get('status') == 'done' or row.get('task_completed') for row in self.saved))
        self.s.event.assert_not_called()
        self.rec.update(daily_remaining_after=0, daily_remaining_zero_samples=['a','b','c'])
        self.assertTrue(driver.finish_zero(['first','second']))
        self.assertTrue(escort.verified(self.saved[-1]))

    def test_running_poll_keeps_each_timestamp_but_writes_first_sighting_only_once(self):
        driver = escort.Driver(self.r)
        self.rec['active'] = dict(action='cart', started_at=300, kind='coupon', leg=1, departure_sent=True)
        for i in range(8):
            self.s.check_stop.reset_mock()
            self.assertFalse(driver.tick())
            self.s.check_stop.assert_called_once()
            self.assertEqual(self.saved[-1]['active']['deadline_at'], 2100)
        self.assertEqual(self.ocr.call_count, 8)
        self.assertEqual(self.s.event.call_count, 8)
        self.assertEqual(len(self.saved), 9)
        self.r.click.assert_not_called()

    def test_invalid_clock_does_not_authorize_an_extra_trip(self):
        active = dict(started_at=400, departure_sent=True)
        self.assertEqual(escort.seconds_remaining(dict(active, deadline_checked_at=502)), 1700)
        for t in (None, True, '501', float('nan'), float('-inf'), -1, 503):
            with self.subTest(t=t):
                bad = dict(active, deadline_checked_at=t)
                with self.assertRaises(hs.PendingError):
                    escort.seconds_remaining(bad)
                self.assertEqual(escort.poll_seconds({'active':bad}), 1)

    def test_missing_step_label_never_reissues_a_sent_operation(self):
        driver = escort.Driver(self.r)
        self.s.template.return_value = (True, 1., 40, 50)
        for sent in ({'departure_sent':True}, {'delivery_action':'cart_delivery'}, {'phase':'delivery_pending'}, {'phase':'depart_pending'}):
            self.rec['active'] = dict(action='cart', started_at=300, kind='coupon', leg=1, **sent)
            with patch.object(hs, 'visible', side_effect=lambda _, name, *a: name == 'escort_support_title.bmp'):
                with self.assertRaises(hs.PendingError):
                    driver.tick()
        for sent in ({'departure_sent':True, 'delivery_sent':True}, {'departure_sent':1}):
            self.rec['active'] = dict(action='cart', started_at=300, kind='coupon', leg=1, **sent)
            with patch.object(hs, 'visible', return_value=False), patch.object(
                    escort, 'delivery_layout', return_value={'body':(0,0,100,100)}), patch.object(
                    escort, 'delivery_reward_currency', side_effect=AssertionError):
                with self.assertRaises(hs.PendingError):
                    driver.tick()
        self.r.click.assert_not_called()

    def test_committed_start_uses_original_completion_evidence_after_interrupt(self):
        driver = escort.Driver(self.r, single_kind='coupon')
        start = dict(action='cart', kind='coupon', leg=1, before_remaining=1, before_evidence='before',
                     departure_sent=True, departure_action='cart_depart', departure_account=self.r.account.name,
                     completion_observed=True, completion_evidence='first')
        self.rec['active'] = start
        self.s.state.action_status = lambda name, action: 'done' if action == 'cart' else 'pending'
        self.s.state.action_record = lambda *a: dict(detail='押镖完成提示及两帧完成次数已核实：first')
        self.s.capture, self.s.commit_action = Mock(return_value='second'), Mock()
        self.ocr.return_value = dict(lines=[{'text':'押镖已完成'}])
        self.s.save_raw_evidence = Mock(return_value='replacement')
        with patch.object(escort, 'open_page', return_value='first'), patch.object(
                escort, 'panel', return_value=dict(remaining=0)) as read:
            self.assertFalse(driver.tick())
        self.assertEqual(read.call_count, 2)
        self.ocr.assert_not_called()
        self.s.save_raw_evidence.assert_not_called()
        self.s.commit_action.assert_called_once_with(self.r.account, 'cart_depart', '押镖完成提示及两帧完成次数已核实：first')
        self.assertNotIn('active', self.rec)
        self.assertEqual(self.rec['legs'][0]['completion_evidence'], 'first')
        self.r.click.assert_not_called()

    def test_no_completion_when_the_journey_home_is_unconfirmed(self):
        driver = escort.Driver(self.r, single_kind='coin')
        self.rec['legs'] = [dict(kind='coin', status='done', before_remaining=1, remaining=0,
                                 completion_observed=True, completion_evidence='done', before_evidence='before')]
        self.s.capture = Mock(return_value='empty')
        with patch('hyol_navigation.return_to_leaf', return_value=False), self.assertRaises(hs.PendingError):
            driver.tick()
        self.assertFalse(self.rec.get('home_returned'))
        self.assertFalse(self.rec.get('task_completed'))

    def test_departure_click_failure_preserves_pending_and_never_retries(self):
        driver = escort.Driver(self.r)
        self.rec['active'] = dict(action='cart', started_at=300, kind='coupon', leg=1)
        self.s.template.return_value = (True, 1., 40, 50)
        self.r.click.side_effect = OSError
        with patch.object(hs, 'visible', side_effect=lambda _, name, *a: name == 'escort_support_title.bmp'):
            with self.assertRaises(OSError):
                driver.tick()
            intent = self.saved[-1]['active']
            self.assertEqual((intent['phase'],intent['departure_action']),('depart_pending','cart_depart'))
            self.assertNotIn('departure_sent', intent)
            with self.assertRaises(hs.PendingError):
                driver.tick()
        self.r.click.assert_called_once()
        self.assertTrue(self.r.click.call_args.kwargs['irreversible'])
