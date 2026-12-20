"""Combat decisions in memory. No window, live input or real-time waits."""
from unittest import TestCase
from unittest.mock import Mock, patch
from types import SimpleNamespace

from PIL import Image

import hyol_scheduler as hs


class BattleDecisions(TestCase):
    def test_zero_budget_requires_three_fresh_frames_of_one_control(self):
        casual = 'arena_casual_button_current.bmp'
        current = 'arena_battle_button_current.bmp'
        ready = 'arena_ready_anchor.bmp'
        for control in (current, casual):
            for goal in ('wins','tickets'):
                with self.subTest(control=control, goal=goal):
                    other = current if control == casual else casual
                    frames = [other]*2 + [control]*6
                    s = SimpleNamespace(capture=Mock(side_effect=frames), event=Mock(), check_stop=Mock(),
                        save_raw_evidence=Mock(), wait_interruptible=Mock(), no_content_clicks=True,
                        template=lambda name, roi, seen, **kw: (name in (seen, ready), 1., 0, 0),
                        _arena_token_count=Mock(return_value=0), _arena_target_mode_for=lambda _:goal,
                        click_template=Mock(side_effect=[False,True]))
                    with patch.object(hs.time,'monotonic',return_value=1):
                        result = hs.Scheduler._click_arena_mode_when_stable(s, None, 'attempt')
                    if goal == 'tickets':
                        self.assertEqual((result,s.capture.call_count), ('tickets_exhausted',5))
                        s.click_template.assert_not_called()
                    else:
                        self.assertEqual(result, 'casual' if control == casual else 'current_arena_page')
                        self.assertEqual(s.capture.call_count, 8)
                        self.assertEqual([call.args[1] for call in s.click_template.call_args_list], [control]*2)
                        s._arena_token_count.return_value = 1
                        self.assertFalse(s.click_template.call_args.kwargs['frame_predicate'](None))

    def test_ranked_click_guard_requires_the_same_positive_balance(self):
        s = SimpleNamespace(capture=Mock(), event=Mock(), check_stop=Mock(), no_content_clicks=True,
            template=lambda *a, **kw: (True, 1., 0, 0), _arena_token_count=Mock(return_value=2),
            click_template=Mock(return_value=True))
        mode = hs.Scheduler._click_arena_mode_when_stable(s, None, 'attempt')
        self.assertEqual(mode,'ranked')
        self.assertEqual(s.click_template.call_args.args[1], 'arena_ranked_button_current.bmp')
        guard = s.click_template.call_args.kwargs['frame_predicate']
        for n in (None, 0, 1, 2, 3):
            s._arena_token_count.return_value = n
            self.assertEqual(guard(None), n == 2)

    def test_cap_types_and_origin_survive_repeated_requests(self):
        s, a = object.__new__(hs.Scheduler), hs.Account(1,'one',185)
        s.state = SimpleNamespace(global_state={}, save_global=Mock())
        s.set_arena_attempt_cap(a, 2, carried=1, origin_run='original')
        s.set_arena_attempt_cap(a, 3, origin_run='original')
        self.assertEqual(s._combat_limit('arena', a), 1)
        for limit,carried,origin in ((True,0,'original'), (3,False,'original'), (2,0,'another')):
            with self.assertRaises(hs.PendingError):
                s.set_arena_attempt_cap(a, limit, carried=carried, origin_run=origin)
            self.assertEqual(s._combat_limit('arena', a), 1)
        self.assertEqual(s.state.save_global.call_count, 2)

    def test_full_score_cannot_use_the_two_hundred_variant(self):
        s = object.__new__(hs.Scheduler)
        s.templates = hs.TemplateStore(.98)
        s.template = lambda name, *args, **kwargs: (name=='survival_complete_220.bmp', 1., 0, 0)
        with Image.open(hs.ASSETS/'survival_complete_220.bmp') as source:
            frame = source.convert('RGB')
        self.assertTrue(s._survival_full_score_visible(frame))
        frame.paste(frame.crop((118,0,131,37)), (105,0))
        self.assertFalse(s._survival_full_score_visible(frame))
        self.assertTrue(s._survival_score_two_hundred_visible(frame))
