"""Exact evidence and bounded preparation on synthetic, offline images."""
import unittest
from unittest.mock import patch

import numpy as np
import hyol_opencv as cv


class PreparationTests(unittest.TestCase):
    def test_same_roi_mixed_precision_does_not_quantize_fractional_template(self):
        image = np.random.default_rng(12).integers(0, 255, (17, 19), dtype=np.uint8)
        image.setflags(write=False)
        byte = image[1:6, 2:9].copy()
        fractional = image[8:13, 9:16] / 256.
        for first, second in ((byte, fractional), (fractional, byte)):
            prepared = {}
            cv.correlation_map(image, first, prepared=prepared)
            scores = cv.correlation_map(image, second, prepared=prepared)
            np.testing.assert_array_equal(scores, cv.correlation_map(image, second))
            self.assertGreater(scores.max(), .999)

    def test_edited_array_cannot_reuse_constant_windows(self):
        image = np.zeros((9, 11), dtype=np.uint8)
        target = np.arange(20, dtype=np.uint8).reshape(4, 5)
        prepared = {}
        cv.correlation_map(image, target, prepared=prepared)
        image[2:6, 4:9] = target
        self.assertGreater(cv.correlation_map(image, target, prepared=prepared)[2, 4], .999)
        image[:] = 13
        image[0, 0] = 0
        image.setflags(write=False)
        scores = cv.correlation_map(image, target, prepared=prepared)
        self.assertEqual(scores[2, 4], -1)
        self.assertTrue((scores[1:, :] == -1).all())

    def test_peak_only_avoids_mask_for_positive_hits_but_respects_invalid_zero_peaks(self):
        from hyol_vision import ncc
        image = np.zeros((150, 173), np.uint8)
        target = np.arange(24, dtype=np.uint8).reshape(4, 6)
        image[121:125, 137:143] = target
        with patch.object(cv, '_flat_windows', side_effect=AssertionError('unnecessary mask')):
            score, x, y = ncc(image, target, backend='opencv', cutoff=.98)
        self.assertEqual((137, 121), (x, y))
        self.assertAlmostEqual(score, 1.)
        full = cv.correlation_map(image, target)
        self.assertEqual(-1, full[0, 0])
        # A constant window's zero must never defeat a valid negative score.
        image = np.zeros((1, 4), np.uint8)
        image[0, -1] = 50
        target = np.array([[255, 120, 0]], dtype=np.uint8)
        score, x, y = ncc(image, target, backend='opencv', cutoff=.98)
        self.assertEqual((1, 0), (x, y))
        self.assertLess(score, 0)
        self.assertGreater(score, -1)

    def test_solid_screen_needs_no_search(self):
        image = np.full((120, 160), 250, dtype=np.uint8)
        with patch.object(cv.cv2, 'matchTemplate', side_effect=AssertionError('redundant search')):
            scores = cv.correlation_map(image, np.arange(18, dtype=np.uint8).reshape(3, 6))
        self.assertEqual(scores.shape, (118, 155))
        self.assertTrue((scores == -1).all())

    def test_binary_window_mask_on_borders_rows_columns_and_changed_sizes(self):
        image = np.zeros((21, 18), dtype=np.uint8)
        image[:10, :9] = 255
        image[-1, -1] = image[11, 0] = image[15, 15] = 1
        image.setflags(write=False)
        prepared = {}
        for shape in ((1, 8), (5, 1), (3, 4), (4, 3), (21, 1), (1, 18), (21, 18)):
            target = np.arange(np.prod(shape), dtype=np.uint8).reshape(shape)
            scores = cv.correlation_map(image, target, prepared=prepared)
            windows = np.lib.stride_tricks.sliding_window_view(image, shape)
            solid = np.ptp(windows, axis=(-2, -1)) == 0
            expected = cv.cv2.matchTemplate(image, target, cv.cv2.TM_CCOEFF_NORMED)
            expected[solid] = -1
            self.assertEqual(scores.dtype, np.float64)
            np.testing.assert_array_equal(scores, expected)
        self.assertTrue((cv.correlation_map(image, image[:1, :1]) == -1).all())

    def test_canonical_roi_preparation_fits_frame_budget(self):
        image = np.random.default_rng(1).integers(0, 256, (962, 1918), dtype=np.uint8)
        image.setflags(write=False)
        prepared = {}
        for h, w in ((9, 17), (57, 71), (11, 7)):
            cv.correlation_map(image, image[:h, :w], prepared=prepared)
        def bytes_used(value):
            if isinstance(value, np.ndarray):
                return value.nbytes
            if isinstance(value, dict):
                return sum(map(bytes_used, value.values()))
            if isinstance(value, (tuple, list)):
                return sum(map(bytes_used, value))
            return 0
        # Keep room within the 32 MiB frame budget for other UI regions.
        self.assertLess(bytes_used(prepared), 12 * 1024 * 1024)

    def test_nonfinite_and_float32_overflow_stay_conservative(self):
        image = np.arange(28, dtype=np.uint8).reshape(4, 7)
        target = np.array([[0., .5], [.25, .125]])
        for bad in (np.inf, -np.inf, np.nan):
            target[0, 0] = bad
            self.assertTrue((cv.correlation_map(image, target) == -1).all())
        target[0, 0] = 1e40
        with np.errstate(over='ignore'):
            self.assertIsNone(cv.correlation_map(image, target))

    def test_patch_evaluation_never_modifies_input_or_drops_precision(self):
        image = np.arange(90, dtype=np.float64).reshape(9, 10) / 7.
        target = np.arange(12, dtype=np.float64).reshape(3, 4).T / 11.
        image.setflags(write=False)
        target.setflags(write=False)
        a = image[2:6, 3:6]
        a, b = a - a.mean(), target - target.mean()
        expected = np.sum(a * b) / np.sqrt(np.sum(a*a) * np.sum(b*b))
        self.assertEqual(cv.exact_patch_score(image, target, 3, 2), expected)
        self.assertEqual(cv.exact_patch_score(image, np.ones((3, 2)), 1, 1), -1)


class PeakMemoryTests(unittest.TestCase):
    def test_peak_search_does_not_expand_the_native_map(self):
        import hyol_vision as vision

        class NativeMap(np.ndarray):
            def astype(self, dtype, *args, **kwargs):
                if np.dtype(dtype) == np.float64:
                    raise AssertionError('copied entire peak map to double precision')
                return super().astype(dtype, *args, **kwargs)

        image = np.random.default_rng(789).integers(0, 256, (210, 370), np.uint8)
        target = image[13:28, 41:60].copy()
        match = cv.cv2.matchTemplate
        with patch.object(cv.cv2, 'matchTemplate', side_effect=lambda *a: match(*a).view(NativeMap)):
            result = vision.ncc(image, target, backend='opencv', cutoff=.98)
        self.assertEqual(result[1:], (41, 13))
        self.assertAlmostEqual(result[0], 1.)
        self.assertEqual(vision.ncc_map(image, target, backend='opencv').dtype, np.float64)

    def test_solid_frame_peak_has_coordinates_without_allocating_every_score(self):
        import hyol_vision as vision
        frame = np.zeros((180, 235), np.uint8)
        target = np.arange(42, dtype=np.uint8).reshape(7, 6)
        with patch.object(cv.np, 'full', wraps=np.full) as allocate:
            self.assertEqual(vision.ncc(frame, target, backend='opencv'), (-1., 0, 0))
        self.assertTrue(all(np.prod(item.args[0]) <= 1 for item in allocate.call_args_list))
        self.assertEqual(vision.ncc(frame[:2], target, backend='opencv'), (-1., -1, -1))


class BlockScreenTests(unittest.TestCase):
    def test_all_phase_offsets_and_last_legal_position_retain_exact_and_noisy_hits(self):
        rng = np.random.default_rng(724)
        # Non-square windows without padded edges, and all 16 offsets.
        base = rng.integers(35, 225, (13, 20), dtype=np.uint8).repeat(4, 0).repeat(4, 1)
        for i in range(16):
            h, w = 47 + i % 4, 74 + i // 4
            target = base[:h, :w]
            image = rng.integers(0, 255, (h+12+i//4, w+16+i%4), dtype=np.uint8)
            grid = cv.block_grid(image)
            self.assertFalse(cv.possible_match(grid, target, .98))
            for noise in (0, 14):
                image[-h:, -w:] = target + rng.integers(-noise, noise+1, target.shape)
                score = cv.exact_patch_score(image, target, image.shape[1]-w, image.shape[0]-h)
                self.assertGreater(score, .97)
                self.assertTrue(cv.possible_match(cv.block_grid(image), target, min(score, .98)))

    def test_fine_patterns_and_weak_evidence_fall_back_to_full_search(self):
        image = np.zeros((100, 170), np.uint8)
        grid = cv.block_grid(image)
        checker = (np.indices((40, 80)).sum(0) % 2).astype(np.uint8)
        for pattern in (checker, image[:60, :70], image[:6,:9]):
            self.assertTrue(cv.possible_match(grid, pattern, .98))
        self.assertTrue(cv.possible_match(grid, checker, .2))
