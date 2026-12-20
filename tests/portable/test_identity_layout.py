"""Identity region, modal precedence, and calibrated brightness limits."""
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from PIL import Image

import hyol_checkpoints as cp
import hyol_scheduler as hs

BADGES = {'identity_team_badge_core_current.bmp', 'identity_team_badge_core_forest_current.bmp'}
WELFARE = {'welfare_title_current.bmp', 'welfare_close_current.bmp'}
MANAGED = {'managed_settings_title_current.bmp', 'managed_settings_close_current.bmp'}
CARD = MANAGED | {'managed_first_card_prompt_current.bmp', 'managed_first_card_confirm_current.bmp'}
SUPPORT = {'escort_support_title.bmp', 'escort_depart.bmp'}
CANYON = {'identity_wanted_canyon_map_title_current.bmp'}


class Probes:
    def __init__(self, *groups):
        self.enabled = set().union(*groups)
        self.calls = []

    def match(self, frame, path, roi, threshold):
        self.calls.append((path.name, roi, threshold))
        return path.name in self.enabled, 1., 0, 0


class LayoutTests(TestCase):
    def setUp(self):
        self.frame = Image.new('RGB', (1920, 1032))
        self.frame.paste((203, 205, 199), (109, 85, 124, 95))

    def test_crop_requires_only_badge_geometry(self):
        for badge in [None, *sorted(BADGES)]:
            store = Probes({badge}, WELFARE, SUPPORT)
            image = cp.current_identity_crop(self.frame, store)
            offset = 15 if badge else 0
            expected = self.frame.crop((105+offset, 72, 250+offset, 104))
            self.assertEqual(image.tobytes(), expected.tobytes())
            self.assertTrue(store.calls)
            for name, roi, threshold in store.calls:
                self.assertIn(name, BADGES)
                self.assertEqual((roi, threshold), ((106, 75, 139, 105), .98))

    def test_modal_requires_two_controls_and_keeps_original_precedence(self):
        for assets, level in ((set(), 120), (CANYON, 145), (MANAGED|CANYON, 50),
                              (MANAGED|WELFARE, 56), (CARD|WELFARE, 25),
                              (WELFARE|SUPPORT, 25), ({'welfare_title_current.bmp'}, 120),
                              ({'escort_support_title.bmp'}, 120), (WELFARE, 56)):
            with self.subTest(assets=assets):
                self.assertEqual(cp._identity_layout(self.frame, Probes(assets)), (hs.IDENTITY_ROI, level))

    def test_missing_close_avoids_large_panels_and_titles_alone_never_qualify(self):
        costly = {'wanted_team_anchor.bmp', 'treasure_page_anchor.bmp', 'daily_practice_anchor.bmp'}
        store = Probes(costly)
        self.assertEqual(cp._identity_layout(self.frame, store)[1], 120)
        self.assertFalse(costly.intersection(name for name, _, _ in store.calls))
        for title, close in [('wanted_team_anchor.bmp', 'wanted_close_current.bmp'),
                             ('treasure_page_anchor.bmp', 'treasure_close.bmp'),
                             ('daily_practice_anchor.bmp', 'daily_practice_close.bmp')]:
            for group, level in [({title}, 120), ({close}, 120), ({title, close}, 56)]:
                self.assertEqual(cp._identity_layout(self.frame, Probes(group))[1], level)

    def test_dim_panel_with_both_local_anchors_skips_full_view_search(self):
        self.frame.paste((77, 77, 77), (109, 85, 124, 95))
        store = Probes(WELFARE)
        with patch('hyol_arena_3v3.identity_mask', return_value=None):
            mask = cp.current_identity_mask(self.frame, store)
        self.assertEqual(int(mask.sum()), 150)
        self.assertFalse(any(roi == hs.VIEW for _, roi, _ in store.calls))
        self.assertTrue(WELFARE.issubset({name for name, _, _ in store.calls}))

    def test_dim_compensation_bounds_do_not_brighten_unverified_dialogs(self):
        with patch('hyol_arena_3v3.identity_mask', return_value=None):
            for peak in (0, 15, 16, 23, 31, 32, 77, 119, 120, 144, 145, 254, 255):
                self.frame.paste((peak,)*3, (109, 85, 124, 95))
                for assets, minimum in ((set(), 120), (CANYON, 145), (CARD, 16),
                                        (SUPPORT, 16), (MANAGED, 32), (WELFARE, 32)):
                    mask = cp.current_identity_mask(self.frame, Probes(assets))
                    self.assertEqual(int(mask.sum()), 150 if peak >= minimum else 0, (peak, assets))
                    self.assertEqual(mask.dtype, np.uint8)
                    self.assertFalse(mask[:12].any())


class ViewProofTests(TestCase):
    def test_boolean_rejection_does_not_change_location_scores_or_leak_to_later_frames(self):
        rng = np.random.default_rng(712)
        frame = Image.fromarray(rng.integers(0, 255, (450, 720), dtype=np.uint8))
        roi = (0, 0, frame.width, frame.height)
        path = hs.ASSETS / 'puzzle_select_title.bmp'
        store = hs.TemplateStore(.98)
        store.begin_frame(frame)
        with patch.object(hs, 'ncc', wraps=hs.ncc) as exact:
            self.assertFalse(store.presence(frame, roi)(path, .98))
            exact.assert_not_called()
            score = store.match(frame, path, roi)
            self.assertEqual(exact.call_count, 1)
            self.assertFalse(score[0])
            self.assertGreater(score[1], -1.)
            with Image.open(path) as label:
                frame.paste(label, (17, 23))
            store.begin_frame(frame)
            self.assertTrue(store.presence(frame, roi)(path, .98))
            self.assertEqual(exact.call_count, 2)

    def test_registration_change_and_unregistered_mutation_never_use_the_old_grid(self):
        path = hs.ASSETS / 'puzzle_game_anchor.bmp'
        frame = Image.new('L', (300, 300))
        roi = (0, 0, 300, 300)
        store = hs.TemplateStore(.98)
        for registered in (False, True):
            frame.paste(0, roi)
            if registered:
                store.begin_frame(frame)
            present = store.presence(frame, roi)
            self.assertFalse(present(path, .98))
            with Image.open(path) as label:
                frame.paste(label, (71, 80))
            if registered:
                store.begin_frame(frame)
            self.assertTrue(present(path, .98))

    def test_resizing_and_alternate_assets_require_the_normal_search(self):
        frame = Image.new('RGB', (460, 160))
        roi = (0, 0, frame.width, frame.height)
        path = hs.ASSETS / 'puzzle_select_title.bmp'
        store = hs.TemplateStore(.98)
        with patch.object(hs, 'ncc', wraps=hs.ncc) as exact:
            store.resize_scale = (1.1, 1.1)
            self.assertFalse(store.presence(frame, roi)(path, .98))
            self.assertEqual(exact.call_count, 1)
            store.resize_scale = (1., 1.)
            store.variants[path.name] = ('escort_page_title.bmp',)
            with Image.open(hs.ASSETS / 'escort_page_title.bmp') as label:
                frame.paste(label, (20, 31))
            self.assertTrue(store.presence(frame, roi)(path, .98))
            self.assertEqual(exact.call_count, 3)
