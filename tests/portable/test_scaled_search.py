"""Large expanded searches must keep uniqueness and small memory footprints."""
import unittest
from unittest.mock import patch

import numpy as np

import hyol_vision as vision
import hyol_opencv


class ExpandedSearch(unittest.TestCase):
    def test_numpy_limits_fft_working_sets_on_the_full_game_surface(self):
        rng = np.random.default_rng(171)
        image = np.zeros((962,1918), np.uint8)
        marker = rng.integers(0,256,(29,41),np.uint8)
        image[-29:,-41:] = marker
        with patch.object(np.fft, 'rfft2', wraps=np.fft.rfft2) as fft:
            hit = vision.scaled_peak(image, marker, .98, 'numpy')
        self.assertEqual(hit[1:], (1877,933))
        self.assertGreaterEqual(hit[0], .99999)
        self.assertTrue(fft.called)
        self.assertLess(max(a.args[0].size for a in fft.call_args_list), 600000)

    def test_edges_of_adjacent_regions_are_complete_but_never_duplicated(self):
        rng = np.random.default_rng(19)
        target = rng.integers(0,256,(26,42),np.uint8)
        backends = ['numpy'] + (['opencv'] if hyol_opencv.cv2 is not None else [])
        for backend in backends:
            for x,y in ((0,0), (489,501), (512,512), (713,577)):
                with self.subTest(backend=backend, origin=(x,y)):
                    frame = rng.integers(0,256,(603,755),np.uint8)
                    frame[y:y+26,x:x+42] = target
                    hit = vision.scaled_peak(frame,target,.98,backend)
                    self.assertEqual(hit[1:], (x,y))
                    self.assertGreaterEqual(hit[0],.99999)
                    frame[37:63,91:133] = target
                    self.assertIsNone(vision.scaled_peak(frame,target,.98,backend))

    def test_uniform_tiles_and_wrong_icons_cannot_create_a_match(self):
        rng = np.random.default_rng(170)
        image = np.zeros((600,900),np.uint8)
        marker = rng.integers(0,256,(37,75),np.uint8)
        self.assertIsNone(vision.scaled_peak(image,marker,.98,'numpy'))
        image[181:218,450:525] = marker[:,::-1]
        self.assertIsNone(vision.scaled_peak(image,marker,.98,'numpy'))
