"""Offline activity checks. Each probe only reads synthetic pixels or a fake ledger."""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import hyol_anniversary as anniversary
import hyol_inventory as inventory
import hyol_quiz as quiz
import hyol_sealed as sealed


class ActivityChecks(unittest.TestCase):
    def test_daruma_releases_interrupted_input_and_keeps_pending_intent(self):
        import hyol_daruma as daruma
        import hyol_platform as platform

        account = daruma.hs.Account(1, 'synthetic', 180)
        s = Mock(active=account, no_content_clicks=False, click_count=0, content_click_count=0)
        s.state.action_status.return_value = 'new'
        events = []
        fake = NS(mouse_event=lambda flag, *unused: events.append(flag))
        clock = NS(perf_counter=lambda: 10., sleep=Mock(side_effect=KeyboardInterrupt()))
        runner = NS(scheduler=s, account=account)
        with (patch.object(daruma, '_trusted_geometry'), patch.object(daruma, 'time', clock),
              patch.object(platform, 'time', clock), patch.object(platform.Win32, 'user32', fake),
              patch.object(platform.Win32, 'verify_pointer') as verify,
              self.assertRaises(KeyboardInterrupt)):
            daruma._fast_strike(runner, daruma.Motion(900, 160., 1, 10., .02), 0., 'attempt', expected_point=(23, 45))
        verify.assert_called_once_with(s.hwnd, 23, 45)
        clock.sleep.assert_called_once_with(.018)
        self.assertEqual(events, [platform.Win32.MOUSEEVENTF_LEFTDOWN, platform.Win32.MOUSEEVENTF_LEFTUP])
        self.assertEqual(s.state.set_action.call_args.args[:3], ('synthetic', 'attempt', 'pending'))
        s.commit_action.assert_not_called()
        s.capture.assert_not_called()

    def test_anniversary_needs_a_single_ring_and_an_independent_day_label(self):
        page = Image.new('RGB', (1280, 760))
        y, x = np.mgrid[-36:37, -36:37]
        radius = x*x + y*y
        ring = Image.fromarray(((radius >= 31.5**2) & (radius <= 34**2)).astype('uint8') * 255)
        center = anniversary.CENTERS[2]
        label = Image.fromarray(anniversary.day_label(8).astype('uint8') * 255)
        page.paste(label, (center-22, 709))
        self.assertIsNone(anniversary.selected_day(page))
        page.paste('white', (center-36, 685, center+37, 758), ring)
        self.assertEqual(anniversary.selected_day(page), 8)
        page.paste('white', (812, 685, 885, 758), ring)
        self.assertIsNone(anniversary.selected_day(page))

    def test_anniversary_rechecks_both_frames_without_probing_the_same_frame_twice(self):
        s = NS(content_guard=Mock(side_effect=['A','B']), wait_interruptible=Mock())
        with patch.object(anniversary,'page_visible',return_value=True) as checked, \
             patch.object(anniversary,'selected_day',return_value=5), \
             patch.object(anniversary,'matches',side_effect=lambda _,key,*a:key=='claimed'):
            self.assertEqual(anniversary._snapshot(s,None),('B',5,'claimed'))
        self.assertEqual([c.args[1] for c in checked.call_args_list],['A','B'])
        s.wait_interruptible.assert_called_once_with(.2)

    def test_quiz_enabled_disabled_and_solo_overlay_are_distinct(self):
        page = Image.new('RGB',(1100,720))
        names = {'quiz_zero.bmp','quiz_close.bmp','quiz_finish.bmp'}
        probes = []
        def match(name,roi,frame,threshold):
            probes.append((name,threshold))
            return name in names,
        s = NS(template=match)
        self.assertTrue(quiz.claimed_result_visible(s,page))
        self.assertEqual(probes.count(('quiz_finish.bmp',.92)),1)
        probes.clear()
        self.assertIsNone(quiz.claim_button_template(s,page))
        self.assertNotIn(('quiz_finish.bmp',.92),probes)
        page.paste((220,120,40),quiz.CLAIM_BUTTON_COLOR)
        self.assertEqual(quiz.claim_button_template(s,page),('quiz_finish.bmp',.92))
        names.remove('quiz_finish.bmp')
        names.update(('quiz_solo_layout.bmp','quiz_finish_current_20261027.bmp'))
        self.assertEqual(quiz.claim_button_template(s,page),('quiz_finish_current_20261027.bmp',.98))
        names.remove('quiz_finish_current_20261027.bmp')
        self.assertIsNone(quiz.claim_button_template(s,page))
        names.remove('quiz_zero.bmp')
        self.assertIsNone(quiz.claim_button_template(s,page))

    def test_fragment_points_require_strict_brightness_and_saturation(self):
        frame = Image.new('RGB',(720,403))
        empty = inventory.points_fingerprint(frame)
        for color in ((145,145,145),(146,186,146)):
            frame.paste(color, inventory.POINTS_ROI)
            self.assertEqual(inventory.points_fingerprint(frame),empty)
        frame.paste((146,185,146),inventory.POINTS_ROI)
        self.assertNotEqual(inventory.points_fingerprint(frame),empty)

    def test_sealed_must_check_later_slots_even_if_the_first_slot_is_unused(self):
        for value in ('unknown','pending'):
            with self.assertRaises(ValueError):
                sealed.next_attempt({'sealed_ninja_attempt_2':dict(status=value)})
        self.assertEqual(sealed.next_attempt({'sealed_ninja_attempt_2':dict(status='done')}),1)

    def test_three_sealed_frames_and_stop_before_any_completion(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import hyol_scheduler as hs
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(hs, 'ASSETS', root))
        actor = Mock()
        s = actor.scheduler
        self.assertFalse(sealed.verify_zero(actor))
        s.capture.assert_not_called()
        (root/'sealed_remaining_zero.bmp').touch()
        for fail, stop in ((True,False), (False,True), (False,False)):
            trace = []
            actor.reset_mock()
            s.capture.side_effect = lambda: trace.append('read') or len(trace)
            s.wait_interruptible.side_effect = trace.append
            actor.visible.side_effect = (True, not fail, True)
            s.check_stop.side_effect = KeyboardInterrupt if stop else None
            actor.record.return_value = {}
            if stop:
                with self.assertRaises(KeyboardInterrupt):
                    sealed.verify_zero(actor)
            else:
                self.assertIs(sealed.verify_zero(actor), not fail)
            self.assertEqual(trace,['read',.3,'read']+([] if fail else [.3,'read']))
            self.assertEqual(s.check_stop.call_count,int(not fail))
            if stop or fail:
                s.commit_action.assert_not_called()
                actor.save.assert_not_called()
            else:
                s.commit_action.assert_called_once()
                self.assertTrue(actor.record.return_value['zero_verified'])
                self.assertEqual(s.save_raw_evidence.call_args.args[0],5)

    def test_new_and_restored_bond_stop_before_tab_binding(self):
        from pathlib import Path
        import hyol_bond as bond
        owner = 'captain'
        scope = dict(owner=owner, session='S', tab_x=120, markers=[140], run_id='R', lobby_rows=['A'])
        runner = object.__new__(bond.BondRunner)
        runner.ready_visible = Mock(return_value=True)
        self.enterContext(patch.object(bond, 'page_scope',return_value=([140],[120],120,'S','key')))
        self.enterContext(patch('hyol_accounts.game_session_token',return_value='S'))
        self.enterContext(patch('hyol_bond_goals.lobby_identity',return_value=['A']))
        bind = self.enterContext(patch.object(bond,'bind_page_account'))
        for existing in (True,False):
            trace = []
            runner.scheduler = s = Mock(shared_state_directory=Path('unused'))
            s.main_ready.return_value = False
            s.capture.side_effect = lambda: trace.append('read') or len(trace)
            s._generic_active_tab_x.return_value = 120
            s.wait_interruptible.side_effect = trace.append
            s.check_stop.side_effect = KeyboardInterrupt
            with patch('hyol_checkpoints.read_checkpoint',return_value=scope if existing else {}):
                with self.assertRaises(KeyboardInterrupt):
                    runner.bind_repeatable_request()
            self.assertEqual(trace,['read','read',.2,'read',.2,'read'])
            bind.assert_not_called()
            s.click_template.assert_not_called()
