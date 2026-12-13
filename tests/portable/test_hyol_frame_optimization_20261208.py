"""Regression coverage for flat matching windows, modal priority and fresh observations."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import hyol_checkpoints as checkpoints
import hyol_opencv as opencv
import hyol_scheduler as hs
import hyol_team_six as team
import hyol_training_record as training


class FrameRecognitionTests(unittest.TestCase):
    def test_byte_score_map_masks_every_constant_window_at_its_top_left(self):
        rng = np.random.default_rng(25)
        frame = rng.integers(0, 256, (31, 47), dtype=np.uint8)
        frame[1:19, 4:26] = 251
        frame[-11:, -17:] = 0
        for height, width in ((3, 5), (4, 8), (2, 1), (1, 6), frame.shape):
            with self.subTest(shape=(height, width)):
                template = rng.integers(0, 256, (height, width), dtype=np.uint8)
                windows = np.lib.stride_tricks.sliding_window_view(frame, template.shape)
                flat = windows.min(axis=(-2, -1)) == windows.max(axis=(-2, -1))
                expected = opencv.cv2.matchTemplate(frame, template, opencv.cv2.TM_CCOEFF_NORMED).astype(float)
                expected[flat] = -1
                np.testing.assert_array_equal(opencv.correlation_map(frame, template), expected)

    def test_changing_template_dtype_preserves_fractional_values_in_prepared_roi(self):
        rng = np.random.default_rng(71)
        frame = rng.integers(0, 32, (21, 32), dtype=np.uint8)
        target = frame[4:9, 8:15].copy()
        fractional = target + rng.random(target.shape)
        prepared = {}
        for current in (target, fractional, target):
            np.testing.assert_array_equal(opencv.correlation_map(frame, current, prepared=prepared),
                                          opencv.correlation_map(frame, current))

    def test_replaced_variant_preserves_freshness_and_match_size(self):
        rng = np.random.default_rng(87)
        frame = Image.fromarray(rng.integers(0, 256, (80, 113), dtype=np.uint8))
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'master.bmp'
            variant = Path(directory) / 'fallback.bmp'
            Image.new('L', (9, 9)).save(path)
            frame.crop((41, 53, 60, 66)).save(variant)
            store = hs.TemplateStore(.98)
            store.variants = {path.name: (variant.name,)}
            store.begin_frame(frame)
            found, score, x, y = store.match(frame, path, (0, 0, *frame.size))
            self.assertEqual((True, 41, 53), (found, x, y))
            self.assertAlmostEqual(score, 1.)
            self.assertEqual((13, 19), store.last_match_size)
            stamp = variant.stat()
            Image.new('L', (19, 13), 17).save(variant)
            os.utime(variant, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(stamp.st_size, variant.stat().st_size)
            self.assertFalse(store.match(frame, path, (0, 0, *frame.size))[0])
            self.assertIsNone(store.last_match_size)

    def test_nickname_crop_visits_only_team_badges_and_observes_the_next_frame(self):
        rng = np.random.default_rng(63)
        frame = Image.fromarray(rng.integers(0, 256, (130, 450, 3), dtype=np.uint8))
        left, top, right, bottom = hs.IDENTITY_ROI
        badge = 'identity_team_badge_core_forest_current.bmp'
        for shifted in (False, True, False):
            def check(image, path, roi, threshold):
                self.assertTrue(path.name.startswith('identity_team_badge_core_'))
                self.assertIs(image, frame)
                self.assertEqual(((106,75,139,105), .98), (roi, threshold))
                return (shifted and path.name == badge, 1, 106, 75)
            result = checkpoints.current_identity_crop(frame, SimpleNamespace(match=check))
            shift = 15 if shifted else 0
            self.assertEqual(frame.crop((left+shift, top, right+shift, bottom)).tobytes(), result.tobytes())

    def test_overlapping_panels_keep_the_deep_threshold_for_low_peaks(self):
        frame = Image.new('RGB', (1920, 1032))
        left, top, _, _ = hs.IDENTITY_ROI
        enabled = {'daily_practice_anchor.bmp', 'daily_practice_close.bmp',
                   'escort_support_title.bmp', 'escort_depart.bmp'}
        store = SimpleNamespace(match=lambda frame, path, roi, threshold: (path.name in enabled, 1, 0, 0))
        with patch('hyol_arena_3v3.identity_mask', return_value=None):
            for peak in (15, 16, 23, 31, 32, 77, 254):
                frame.paste((peak,)*3, (left+5, top+12, left+30, top+24))
                self.assertEqual(checkpoints._identity_layout(frame, store)[1], 25)
                result = checkpoints.current_identity_mask(frame, store)
                self.assertEqual(int(result.sum()), 0 if peak < 16 else 300)

    def test_outside_palette_pixels_cannot_form_friend_or_wanted_rows(self):
        frame = Image.new('P', (800, 600))
        frame.putpalette([255, 240, 40] * 256)
        self.assertEqual(team.yellow_friend_rows(frame), ())
        self.assertTrue(hs.wanted_task_list_is_empty(frame))

    def test_scaled_sidebar_matching_keeps_glyphs_outside_the_normal_search_box(self):
        frame = Image.new('RGB', (1920, 1032))
        frame.putpixel((1650, 400), (225,225,225))
        store = hs.TemplateStore(.9)
        store.resize_scale = (.95, .95)
        def inspect_mask(mask, path, roi, threshold):
            self.assertEqual(mask.getpixel((1650, 400)), (255,255,255))
            self.assertEqual(roi, (1690,340,1919,450))
            return True, .99, 1650, 400
        store.match = inspect_mask
        scheduler = SimpleNamespace(template=Mock(return_value=(True,1,0,0)), templates=store)
        self.assertEqual(training.entry_text_match(scheduler, frame), (True,.99,1650,400))

    def test_unknown_team_confirmations_never_dispatch(self):
        leader = hs.Account(1, 'test', 180)
        scheduler = object.__new__(hs.Scheduler)
        scheduler.state = SimpleNamespace(action_status=Mock(return_value='pending'))
        scheduler.click_template = Mock(side_effect=AssertionError('duplicate dispatch'))
        scheduler.commit_action = Mock(side_effect=AssertionError('unknown action committed'))
        with self.assertRaises(hs.PendingError):
            scheduler._confirm_team_result(leader, 'base', 'original_result', 'team_result_confirm.bmp',
                                           hs.TEAM_BATTLE_RESULT_ROI, (55,18))
        with self.assertRaises(hs.PendingError):
            scheduler._confirm_team_reward(leader, 'base', 'original_reward')
        scheduler.click_template.assert_not_called()
        scheduler.commit_action.assert_not_called()


if __name__ == '__main__':
    unittest.main()
