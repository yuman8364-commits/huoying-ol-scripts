"""Portable equivalence checks for capture, OpenCV, and the original action keys."""
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import hyol_opencv as cv
import hyol_scheduler as hs
import hyol_survival_counts as counts
import hyol_vision as vision
from hyol_geometry import GameGeometry
from hyol_combat_watchdog import BattleWatchdog


class CaptureTests(unittest.TestCase):
    def test_owned_capture_matches_independent_buffer_even_on_offset_monitor(self):
        for x, y in ((0, 0), (-1920, 50)):
            geometry = GameGeometry((x, y, x+1920, y+1032), (x+1, y+69, x+1919, y+1031))
            source = Image.new('RGB', (1920, 1032), 'red')
            source.paste('blue', (0, 0, 1920, 69))
            source.paste('green', (84, 75, 1718, 1011))
            reference = geometry.normalize(source)
            self.assertEqual(source.getpixel((0, 69)), (255, 0, 0))
            result = geometry.normalize(source, owned=True)
            self.assertIs(result, source)
            self.assertEqual(reference.tobytes(), result.tobytes())

    def test_owned_capture_does_not_skip_shifted_or_scaled_content(self):
        for size, region in (((1920, 1032), (2, 69, 1919, 1031)), ((960, 600), (2, 56, 950, 590))):
            geometry = GameGeometry((0, 0, *size), region)
            source = Image.new('RGBA', size, (144, 90, 33, 120))
            source.paste('blue', (8, 9, 479, 67))
            actual = geometry.normalize(source, owned=True)
            self.assertIsNot(source, actual)
            self.assertEqual(geometry.normalize(source.convert('RGB')).tobytes(), actual.tobytes())

    def test_wrong_capture_size_still_fails(self):
        geometry = GameGeometry(hs.EXPECTED_WINDOW, hs.VIEW)
        with self.assertRaises(ValueError):
            geometry.normalize(Image.new('RGB', (1920, 1031)), owned=True)

    def test_managed_search_preserves_all_crop_local_edges(self):
        engine = object.__new__(hs.Scheduler)
        with Image.open(hs.ASSETS / 'managed_active.bmp') as im:
            ref = im.convert('L')
        rng = np.random.default_rng(713)
        for offset in (None, (-4, 3), (4, -3), (0, 0)):
            frame = Image.new('RGB', (1010, 200))
            frame.paste(Image.fromarray(rng.integers(0, 256, (80, 125, 3), dtype=np.uint8)), (880, 119))
            if offset:
                frame.paste(ref, (895+offset[0], 145+offset[1]))
            expected = max(hs.edge_f1(ref, frame.crop((x, y, x+ref.width, y+ref.height)))
                           for x in range(891, 900) for y in range(142, 149))
            self.assertEqual(engine.managed_active_score(frame), expected)

    def test_watchdog_samples_same_control_pixels_on_nonstandard_size(self):
        frame = Image.fromarray(np.random.default_rng(7).integers(0, 256, (730, 1170), dtype=np.uint8))
        for mode, regions in {
            'anniversary': [(815,680,1253,759), (790,395,1005,625)],
            'arena_loading': [(746,529,1174,550), (1070,553,1103,575)],
            'arena_matching': [(918,540,982,573)],
            'training_record': [(450,275,1358,705)],
        }.items():
            expected = []
            for roi in regions:
                box = tuple(round(v*(frame.width/1920 if i%2 == 0 else frame.height/1032))
                            for i,v in enumerate(roi))
                expected.extend(frame.crop(box).resize((96,48//len(regions)), Image.Resampling.BILINEAR).tobytes())
            np.testing.assert_array_equal(BattleWatchdog.sample(frame, mode), expected)


class PeakTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'control.bmp'
        self.frame = Image.fromarray(np.random.default_rng(112).integers(0, 256, (57, 91), dtype=np.uint8))
        self.frame.crop((18, 24, 32, 35)).save(self.path)
        self.roi = (4, 8, 88, 52)
        self.store = vision.TemplateStore(.98)
        self.store.begin_frame(self.frame)

    def test_flat_and_tied_byte_windows_use_the_full_map_decision(self):
        rng = np.random.default_rng(32)
        for shape in ((1, 3), (2, 4), (7, 9), (10, 17)):
            target = rng.integers(0, 256, shape, dtype=np.uint8)
            for copies in (0, 1, 2):
                frame = np.full((38, 64), 196, dtype=np.uint8)
                for x in (4, 30)[:copies]:
                    frame[10:10+shape[0], x:x+shape[1]] = target
                full_map = cv.correlation_map(frame, target)
                with patch.object(vision, 'correlation_map', return_value=full_map):
                    reference = vision.ncc(frame, target, backend='opencv', cutoff=.93)
                self.assertEqual(vision.ncc(frame, target, backend='opencv', cutoff=.93), reference)

    def test_batch_reuses_only_the_right_roi_threshold_and_frame(self):
        vision.prepare_matches(self.store, self.frame, [(self.path, self.roi, .95)])
        with patch.object(hs, 'ncc', wraps=hs.ncc) as ncc:
            self.assertEqual(self.store.match(self.frame, self.path, self.roi, .95)[2:], (18, 24))
            self.assertEqual(ncc.call_count, 0)
            self.assertFalse(self.store.match(self.frame, self.path, self.roi, 1.1)[0])
            self.assertFalse(self.store.match(self.frame, self.path, (40, 10, 80, 50), .95)[0])
            blank = Image.new('L', self.frame.size)
            self.store.begin_frame(blank)
            self.assertFalse(self.store.match(blank, self.path, self.roi, .95)[0])
            self.assertEqual(ncc.call_count, 3)

    def test_batch_rechecks_same_size_same_mtime_replacement_and_deletion(self):
        vision.prepare_matches(self.store, self.frame, [(self.path, self.roi)])
        stamp = self.path.stat()
        Image.new('L', (14, 11), 20).save(self.path)
        os.utime(self.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertFalse(self.store.match(self.frame, self.path, self.roi)[0])
        self.path.unlink()
        self.assertFalse(self.store.match(self.frame, self.path, self.roi)[0])

    def test_batch_does_not_override_scaled_variant_or_unregistered_frame(self):
        with patch.object(vision._CORRELATIONS, 'submit') as submit:
            vision.prepare_matches(self.store, self.frame.copy(), [(self.path, self.roi)])
            self.store.resize_scale = (1.05, .91)
            vision.prepare_matches(self.store, self.frame, [(self.path, self.roi)])
            self.store.resize_scale = (1., 1.)
            self.store.variants[self.path.name] = ('alternate.bmp',)
            vision.prepare_matches(self.store, self.frame, [(self.path, self.roi)])
            submit.assert_not_called()

    def test_failed_worker_is_recomputed_synchronously(self):
        with patch.object(vision._CORRELATIONS, 'submit') as submit:
            submit.return_value.result.side_effect = ValueError('background error')
            vision.prepare_matches(self.store, self.frame, [(self.path, self.roi)])
        self.assertTrue(self.store.match(self.frame, self.path, self.roi)[0])

    def test_unavailable_worker_pool_keeps_serial_fallback(self):
        with patch.object(vision._CORRELATIONS, 'submit', side_effect=RuntimeError('closed')):
            vision.prepare_matches(self.store, self.frame, [(self.path, self.roi)])
        self.assertTrue(self.store.match(self.frame, self.path, self.roi)[0])

    def test_counter_matches_exhaustive_search_including_ambiguous_masks(self):
        path = hs.ASSETS / 'survival_counter_glyphs.json'
        glyphs = [(int(k), np.pad(np.asarray(v, dtype=bool), 1))
                  for k, v in json.loads(path.read_text('utf-8')).items()]
        rng = np.random.default_rng(166)
        for digit, glyph in glyphs:
            for flips in (0, 2, 5, 35):
                region = np.zeros((15, 13), bool)
                y, x = (15-glyph.shape[0], 13-glyph.shape[1]) if flips == 0 else (1, 1)
                region[y:y+glyph.shape[0], x:x+glyph.shape[1]] = glyph
                region.flat[rng.choice(region.size, flips, replace=False)] ^= True
                scores = []
                for number, ref in glyphs:
                    h,w = ref.shape
                    best = max(np.mean(region[i:i+h, j:j+w] == ref)
                               for i in range(16-h) for j in range(14-w))
                    scores.append((best, number))
                scores.sort(reverse=True)
                best, number = scores[0]
                expected = number if best >= .96 and best-scores[1][0] >= .07 else None
                self.assertEqual(counts.read_counter(Image.fromarray(region), 3, 3, hs.ASSETS), expected)

    def test_survival_overlapping_and_repeated_badges_keep_original_order(self):
        frame = Image.new('RGB', (1920, 1032))
        with Image.open(hs.ASSETS / counts.GRADES[0][1]) as badge:
            for x in (661, 856, 1160):
                frame.paste(badge, (x, 209))
        expected = counts.grade_candidates(frame, hs.TemplateStore(.9, backend='numpy'), hs.ASSETS)
        actual = counts.grade_candidates(frame, hs.TemplateStore(.9), hs.ASSETS)
        self.assertGreaterEqual(len(actual), 3)
        self.assertEqual(actual, expected)



class TeamReceiptTests(unittest.TestCase):
    def setUp(self):
        self.team = hs.Team(2, ('a', 'b'))
        self.leader = hs.Account(1, 'a', 180)
        self.base = 'team2_group_instance_attempt_3'
        self.frame = object()
        self.status = {}
        s = self.s = object.__new__(hs.Scheduler)
        s.state = SimpleNamespace(action_status=lambda owner, key: self.status.get(key, 'new'), set_action=Mock())
        s.capture = Mock(return_value=self.frame)
        s.check_stop = Mock()
        s._team_battle_start_visible = Mock(return_value=True)
        s.save_raw_evidence = Mock(return_value='evidence.png')
        s._team_members_auto_complete = Mock(return_value=True)
        s._team_result_template = Mock(return_value=None)
        s._team_reward_result_visible = Mock(return_value=False)
        s._battle_auto_on_visible = Mock(return_value=False)
        s._set_team_activity_status = Mock()
        s.template = Mock(side_effect=lambda name, *a, **k: (name == "team_instance_close.bmp", 1., 0, 0))
        s.event = Mock()
        s.click_template = Mock(return_value=True)
        s.wait_absent = Mock(return_value=True)
        s.wait_interruptible = Mock(side_effect=AssertionError('unexpected polling'))
        s.commit_action = Mock(side_effect=lambda owner, key, detail: self.status.update({key: 'done'}))
        self.enterContext(patch.object(hs, 'check_battle_watchdog'))

    def test_instance_start_keeps_custom_key_and_all_member_gates(self):
        self.s._resume_team_instance_battle(self.team, self.leader, self.frame, 'resume', 3)
        self.assertEqual(self.s.click_template.call_args.args[5], 'resume')
        self.assertEqual(self.status, {'resume': 'done'})
        self.assertEqual(self.s._team_members_auto_complete.call_count, 2)
        self.assertEqual(self.s.state.set_action.call_args.args[:3], ('a', self.base+'_complete', 'done'))

    def test_instance_start_unknown_is_not_sent_twice(self):
        self.status[self.base+'_battle_start'] = 'pending'
        with self.assertRaises(hs.PendingError):
            self.s._resume_team_instance_battle(self.team, self.leader, self.frame, attempt_index=3)
        self.s.click_template.assert_not_called()
        self.s.state.set_action.assert_not_called()
        self.s.save_raw_evidence.assert_called_once()

    def test_incomplete_member_acknowledgement_cannot_finish(self):
        self.s._team_members_auto_complete.side_effect = (True, False)
        with self.assertRaises(hs.PendingError):
            self.s._resume_team_instance_battle(self.team, self.leader, self.frame, attempt_index=3)
        self.s.state.set_action.assert_not_called()

    def test_generic_lobby_only_commits_catalogue_start_if_battle_already_pending(self):
        spec = hs.TEAM_ACTIVITY_BY_KEY['strong_approach']
        base = 'team2_strong_approach_attempt_3'
        self.status.update({base+'_start': 'pending', base+'_battle_start': 'pending'})
        with self.assertRaises(hs.PendingError):
            self.s._resume_generic_team_battle(self.team, self.leader, spec, self.frame, attempt_index=3)
        self.assertEqual(self.status, {base+'_start': 'done', base+'_battle_start': 'pending'})
        self.s.click_template.assert_not_called()
        self.s.state.set_action.assert_not_called()

    def test_missing_reward_blocks_both_return_paths(self):
        spec = replace(hs.TEAM_ACTIVITY_BY_KEY['strong_approach'], require_reward_confirmation=True)
        self.status[self.base+'_result_confirm'] = 'done'
        self.s.main_ready = Mock(return_value=True)
        self.s.template = Mock(return_value=(True, 1., 0, 0))
        self.s.wait_interruptible = Mock()
        for direct in (False, True):
            self.assertFalse(self.s._team_return_verified(
                self.team, self.leader, spec, 3, self.base, 'resume', self.frame, direct=direct))
        self.s.state.set_action.assert_not_called()
        self.s.commit_action.assert_not_called()
        self.assertEqual([args.args[0] for args in self.s.wait_interruptible.call_args_list], [.3, .4])

    def test_timeout_keeps_pending_and_records_evidence(self):
        self.status[self.base+'_battle_start'] = 'done'
        with patch.object(hs.time, 'monotonic', side_effect=[100., 161.]), self.assertRaisesRegex(
                hs.PendingError, 'timeout'):
            self.s._resume_team_instance_battle(self.team, self.leader, self.frame, attempt_index=3)
        self.s.save_raw_evidence.assert_called_once()
        self.s.click_template.assert_not_called()
        self.s.state.set_action.assert_not_called()


if __name__ == '__main__':
    unittest.main()
