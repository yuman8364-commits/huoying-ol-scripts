"""In-memory room scores, canonical frames and reusable FFT state."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import hyol_scheduler as hs
import hyol_team_six as six
from hyol_geometry import GameGeometry


class RoomIdentity(unittest.TestCase):
    def setUp(self):
        self.s = object.__new__(hs.Scheduler)
        self.s.event = Mock()
        self.s.templates = Mock()
        self.accounts = [SimpleNamespace(name=name, identity_path=Mock(index=i))
                         for i, name in enumerate('abc')]

    def match(self, scores, count=3):
        def score(frame, path, roi, threshold):
            self.assertEqual(threshold, 0)
            x, y = roi[:2]
            row = round((y-380)/123)
            return False, scores(row, x, y-123*row)[path.index], 0, 0
        self.s.templates.match.side_effect = score
        return self.s._team_room_identity_assignment(None, self.accounts[:count])

    def test_ambiguous_first_row_skips_later_rows_at_all_25_offsets(self):
        self.assertIsNone(self.match(lambda *args: (.99, .96, .1)))
        self.assertEqual(self.s.templates.match.call_count, 25*3)
        self.s.event.assert_not_called()

    def test_distinct_winners_and_row_threshold_still_required(self):
        for values in ((.49, .1, .1), (.96, .1, .1), (.9, .9, .1)):
            self.assertIsNone(self.match(lambda *args: values))
        self.s.event.assert_not_called()

    def test_two_members_choose_closest_origin_on_tied_total(self):
        pair = self.match(lambda row, x, y: ((.1, .5), (.8, .1))[row], count=2)
        self.assertEqual(pair, ((self.accounts[1], self.accounts[0]), (700, 380)))
        self.assertEqual(self.s.event.call_args.kwargs['score'], 1.3)

    def test_offset_and_independent_last_row_can_change_assignment(self):
        def values(row, x, y):
            last = .99 if (x, y) == (698, 384) else .5
            return ((.1, .1, .8), (.6, .1, .1), (.1, last, .1))[row]
        self.assertEqual(self.match(values), ((self.accounts[2], *self.accounts[:2]), (698, 384)))

    def test_friends_require_one_assignment_even_on_exact_tie(self):
        scores = ((.9, .9), (.7, .95))
        with patch.object(six, 'name_shape_score', side_effect=lambda slot, row: scores[row][slot]):
            args = ({0:0, 1:1}, {390:0, 440:1}, (0, 1))
            self.assertEqual(six.assign_friend_rows(*args, min_margin=0), {390:0, 440:1})
            with self.assertRaises(hs.PendingError):
                six.assign_friend_rows(*args)
            with self.assertRaises(hs.PendingError):
                six.assign_friend_rows(args[0], {390:0}, args[2], min_margin=0)

    def test_friend_lookup_avoids_slot_permutations(self):
        rows = {i*50: i for i in range(6)}
        with patch.object(six, 'name_shape_score', side_effect=lambda a, b: float(a == b)), \
             patch('itertools.permutations', side_effect=AssertionError('factorial enumeration')):
            self.assertEqual(six.assign_friend_rows(dict(enumerate(range(6))), rows, tuple(range(6))), rows)

    def test_first_member_wins_a_tied_leader_selection(self):
        self.assertEqual(hs.choose_leader(iter('bca'), dict(a=1, b=5, c=5)), 'b')


class SnapshotReuse(unittest.TestCase):
    def test_reference_size_normalization_needs_no_resize_and_does_not_mutate_input(self):
        geometry = GameGeometry((22, 51, 1942, 1083), (23, 120, 1941, 1082))
        image = Image.new('RGB', (1920, 1032), (32, 200, 4))
        image.info['scratch'] = True
        with patch.object(Image.Image, 'resize', side_effect=AssertionError('unnecessary resize')):
            result = geometry.normalize(image)
        expected = Image.new('RGB', (1920, 1032))
        expected.paste((32, 200, 4), (0, 0, 1920, 69))
        expected.paste((32, 200, 4), (1, 69, 1919, 1031))
        self.assertEqual(result.tobytes(), expected.tobytes())
        self.assertFalse(result.info)
        self.assertEqual(image.getpixel((0, 70)), (32, 200, 4))
        self.assertTrue(image.info['scratch'])

    def test_mutable_numpy_replay_invalidates_fft_between_calls(self):
        rng = np.random.default_rng(619)
        image = rng.normal(size=(60, 70))
        template = image[10:25, 20:35].copy()
        prepared = {}
        image.setflags(write=False)
        hs.ncc_map(image, template, prepared=prepared)
        image.setflags(write=True)
        image[:] = rng.normal(size=image.shape)
        image[40:55, 42:57] = template
        self.assertEqual(hs.ncc(image, template, prepared=prepared)[1:], (42, 40))
        image.setflags(write=False)
        self.assertEqual(hs.ncc(image, template, prepared=prepared)[1:], (42, 40))
