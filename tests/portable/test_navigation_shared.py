"""Checks for reversible navigation using only synthetic, in-memory observations."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

import hyol_navigation as nav
import hyol_scheduler as hs
from hyol_run_context import RunContext


class NavigationChecks(TestCase):
    def setUp(self):
        self.s = object.__new__(hs.Scheduler)
        self.s.templates = hs.TemplateStore(.98)
        self.frame = Image.new('RGB', (1920,1032), 'gray')
        self.frame._hyol_observations = {}
        self.s.templates.begin_frame(self.frame)

    def test_loading_requires_word_and_one_enrolled_path(self):
        check = RunContext.loading_scene_visible
        with patch.object(hs, 'ncc', side_effect=AssertionError('unnecessary full search')):
            self.assertFalse(check(self.s, self.frame))
        for name, expected in (('map_loading_word_current.bmp', False),
                               ('map_loading_npc_path_current.bmp', True)):
            with Image.open(hs.ASSETS / name) as tile:
                self.frame.paste(tile, (760,527 if not expected else 596))
            self.s.templates.begin_frame(self.frame)
            self.assertEqual(check(self.s, self.frame), expected)
        self.assertFalse(nav.content_loading_visible(self.s, self.frame))

    def test_recovery_skips_full_titles_only_if_their_required_close_is_absent(self):
        s = self.s
        s.hwnd = None
        s.state = SimpleNamespace(accounts={'role': {}})
        s.capture = lambda: self.frame
        s.main_ready = lambda frame: False
        s.check_stop = lambda: None
        s.wait_interruptible = lambda seconds: self.assertEqual(seconds, .35)
        for name in ('leave_hot_spring', 'close_black_market', 'preparation_blocked', 'preparation_panel'):
            self.enterContext(patch.object(nav, name, return_value=None))
        self.enterContext(patch('hyol_escort.pending_activity', return_value=False))
        clock = SimpleNamespace(monotonic=iter((0., 0., 1.)).__next__)
        self.enterContext(patch.object(nav, 'time', clock))
        title = 'daruma_weekend_page.bmp'
        close = 'daruma_weekend_close.bmp'
        with patch.object(s.templates, '_lookup', wraps=s.templates._lookup) as reads, \
             patch.object(s, 'click_template', side_effect=AssertionError('missing controls')):
            with self.assertRaisesRegex(hs.PendingError, '未重复点击回村按钮'):
                nav._return_to_leaf(s, hs.Account(1,'role',180), False, .35, {})
        checked = [(c.args[1].name, c.args[2]) for c in reads.call_args_list]
        self.assertIn((close, (1290,260,1420,370)), checked)
        self.assertNotIn((title, hs.VIEW), checked)
