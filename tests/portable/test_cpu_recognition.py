"""Independent references for the operations used without the OpenCV wheel."""
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import hyol_numpy_ops as cpu
import hyol_opencv as ops
import hyol_vision as vision


class CpuRecognition(unittest.TestCase):
    def test_provider_is_explicit_and_does_not_advertise_an_installed_opencv(self):
        with patch.object(ops, 'cv2', cpu):
            info = ops.backend_info()
            self.assertFalse(info['available'])
            self.assertIsNone(info['version'])
            self.assertEqual(info['backend'], 'numpy')
            self.assertEqual(vision.TemplateStore(.98).backend, 'numpy')

    def test_cpu_scores_match_independent_patch_math_across_tile_edges(self):
        rng = np.random.default_rng(1864)
        for shape, size in (((15, 22), (2, 5)), ((19, 27), (11, 7)), ((533, 542), (15, 23))):
            image = rng.integers(0, 256, shape, np.uint8)
            h, w = size
            target = image[-h:, -w:].copy()
            image[:h, :w] = 97
            with patch.object(ops, 'cv2', cpu):
                actual = ops.correlation_map(image, target)
            self.assertEqual(actual[0, 0], -1.)
            self.assertEqual(np.unravel_index(actual.argmax(), actual.shape), (shape[0]-h, shape[1]-w))
            for y in (0, 1, actual.shape[0]-1, min(511, actual.shape[0]-1)):
                for x in (0, 1, actual.shape[1]-1, min(512, actual.shape[1]-1)):
                    expected = ops.exact_patch_score(image, target, x, y)
                    self.assertAlmostEqual(float(actual[y,x]), expected, delta=2e-7)

    def test_valid_box_and_cross_correlation_cover_odd_strides_and_signed_values(self):
        rng = np.random.default_rng(150)
        for shape, size in (((33, 24), (4, 5)), ((171, 237), (23, 31)), ((4, 5), (4, 5))):
            pixels = rng.integers(-64, 128, shape).astype(float)[:, ::-1]
            weights = rng.normal(size=size)
            windows = np.lib.stride_tricks.sliding_window_view(pixels, size)
            np.testing.assert_array_equal(cpu.window_sums(pixels, size), windows.sum(axis=(-2, -1)))
            expected = np.einsum('ijkl,kl->ij', windows, weights)
            np.testing.assert_allclose(cpu.valid_correlation(pixels, weights), expected, atol=1e-8, rtol=1e-10)

    def test_changed_area_includes_the_entire_border_without_wrapping_on_subtraction(self):
        a = np.zeros((327, 238), np.uint8)
        b = a.copy()
        b[0, -3] = 255
        b[2, -1] = 1
        with patch.object(ops, 'cv2', cpu):
            self.assertEqual(ops.changed_bounds(b, a), (235, 0, 3, 3))
            self.assertEqual(ops.changed_bounds(a, b), (235, 0, 3, 3))
            self.assertEqual(ops.changed_bounds(a, a), ())

    def test_cpu_projection_must_never_discard_any_positive_origin(self):
        rng = np.random.default_rng(758)
        target = rng.integers(10, 244, (18, 20), np.uint8).repeat(4, 0).repeat(4, 1)
        with patch.object(ops, 'cv2', cpu):
            plan = ops.projection(target, .98, (4,))
            self.assertTrue(plan)
            for dy in range(4):
                for dx in range(4):
                    page = rng.integers(0, 256, (72+dy, 80+dx), np.uint8)
                    page[dy:, dx:] = target + rng.integers(-5, 6, target.shape)
                    self.assertGreater(ops.exact_patch_score(page, target, dx, dy), .98)
                    self.assertIn((dx, dy), ops.projected_positions(ops.block_grid(page), plan))

    def test_area_resize_keeps_coverage_when_only_one_axis_grows(self):
        data = np.arange(32, dtype=np.uint8).reshape(4,8)*7
        expected = [[3,12,25,34,46], [16,26,38,48,60], [59,68,81,90,102],
                    [87,96,109,118,130], [115,124,137,146,158], [156,166,178,188,200],
                    [171,180,193,202,214]]
        actual = cpu.resize(data, (5,7), interpolation=cpu.INTER_AREA)
        np.testing.assert_allclose(actual, expected, atol=1, rtol=0)

    def test_cpu_sampling_does_not_depend_on_the_native_library(self):
        data = np.arange(4*6*3, dtype=np.uint8).reshape(4,6,3)
        for mode in (cpu.INTER_LINEAR, cpu.INTER_AREA, cpu.INTER_CUBIC):
            self.assertTrue(np.array_equal(data, cpu.resize(data, (6,4), interpolation=mode)))
            flat = np.full((4,6,3), (71,100,223), np.uint8)
            grown = cpu.resize(flat, (31,25), interpolation=mode)
            self.assertTrue(np.all(grown == [71,100,223]))
        mean = data.reshape(2,2,3,2,3).mean(axis=(1,3))
        np.testing.assert_allclose(cpu.resize(data, (3,2), interpolation=cpu.INTER_AREA), mean, atol=.5)


class PortableScreenChecks(unittest.TestCase):
    def test_package_contains_both_offline_screen_checks_and_cpu_operators(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tools.build_portable import prepare_client
        client = Path(__file__).resolve().parents[2]/'client'
        with TemporaryDirectory() as folder:
            app = Path(folder)/'HYOL'
            prepare_client(client, app, Path(folder)/'work')
            for name in ('hyol_numpy_ops.py', 'hyol_resample.py'):
                self.assertEqual((app/'client'/name).read_bytes(), (client/name).read_bytes())
            basic = (app/'ScreenTest.cmd').read_text('ascii')
            stress = (app/'ScreenStress.cmd').read_text('ascii')
            self.assertNotIn('--stress', basic)
            self.assertEqual(stress, basic.replace('compatibility.py', 'compatibility.py --stress'))
            self.assertNotIn('--start', stress)
            self.assertIn('ScreenStress.cmd', (app/'使用说明.txt').read_text('utf-8-sig'))

    def test_hash_listing_can_be_parsed_without_a_leading_space_in_the_filename(self):
        from contextlib import redirect_stdout
        import hashlib
        from io import StringIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tools.build_portable import main
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()) as stream:
            with patch('sys.argv', ['build_portable.py','--offline-only','--output',folder]):
                main()
            digest, name = stream.getvalue().rstrip('\r\n').split('  ', 1)
            self.assertEqual(name, 'HYOL-Offline.html')
            self.assertEqual(hashlib.sha256((Path(folder)/name).read_bytes()).hexdigest(), digest)
