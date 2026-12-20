"""Synthetic captures only. No window, account, input driver or real OCR."""
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import hyol_daruma as daruma
import hyol_scheduler as hs
import hyol_training_record as training
import hyol_vision as vision
from hyol_survival_counts import read_counter
from hyol_team_six import yellow_friend_rows


def capture():
    frame = Image.new('RGB', (1920, 1032))
    # A local color probe must never materialize a full-screen conversion.
    def forbid(*args, **kwargs):
        raise AssertionError('converted the entire frame for a local decision')
    frame.convert = forbid
    return frame


def scheduler():
    s = object.__new__(hs.Scheduler)
    s.templates = vision.TemplateStore(.98)
    return s


class LocalColorTests(unittest.TestCase):
    def test_wanted_green_threshold_and_outside_border(self):
        frame = capture()
        frame.paste('lime', (1715, 480, 1725, 590))
        frame.paste('lime', (1725, 480, 1735, 481))
        self.assertTrue(vision.wanted_task_list_is_empty(frame))
        frame.putpixel((1909, 589), (0, 255, 0))
        self.assertFalse(vision.wanted_task_list_is_empty(frame))

    def test_wanted_text_uses_exact_ratios_on_bright_backgrounds(self):
        frame = capture()
        for rgb in [(243,180,0), (255,255,0), (100,135,0), (0,138,120), (20,110,20),
                    (100,136,0), (0,139,120), (50,255,50)]:
            frame.paste(rgb,(1725,480,1736,481))
            red,green,blue = rgb
            active = green > 110 and green*100 > red*135 and green*100 > blue*115
            self.assertEqual(vision.wanted_task_list_is_empty(frame), not active, rgb)

    def test_grey_reward_is_rejected_and_clipped_button_stays_invalid(self):
        s, frame = scheduler(), capture()
        s.template = lambda *args: (True, 1., 742, 687)
        self.assertFalse(s.welfare_claim_enabled(1, frame))
        frame.paste((205, 180, 170), (760, 694, 824, 712))
        self.assertTrue(s.welfare_claim_enabled(1, frame))
        self.assertFalse(s.welfare_claim_enabled(1, frame.crop((0, 0, 823, 712))))

    def test_arena_requires_dark_map_and_independent_title(self):
        s, frame = scheduler(), capture()
        self.assertFalse(s._arena_waiting_battle_visible(frame))
        frame.paste('lime', (800, 460, 1100, 530))
        self.assertFalse(s._arena_waiting_battle_visible(frame))
        with Image.open(hs.ASSETS/'arena_waiting_title_current.bmp') as title:
            frame.paste(title, (822, 465))
        self.assertTrue(s._arena_waiting_battle_visible(frame))
        frame.paste('white', (300, 150, 740, 900))
        self.assertFalse(s._arena_waiting_battle_visible(frame))

    def test_friend_rows_keep_absolute_coordinates(self):
        frame = capture()
        for y in (396, 446, 496):
            frame.paste('yellow', (1756, y, 1770, y + 5))
        self.assertEqual(yellow_friend_rows(frame), (390, 440, 490))

    def test_daruma_exact_threshold_and_gap(self):
        before, after = capture(), capture()
        for i, box in enumerate(daruma.OBTAINED_SLOTS, 1):
            after.paste((30, 30, 30), box)
            self.assertEqual(daruma.obtained_count(before, after), i)
        after.paste((29, 29, 29), daruma.OBTAINED_SLOTS[2])
        with self.assertRaises(hs.PendingError):
            daruma.obtained_count(before, after)

    def test_training_requires_header_and_returns_screen_coordinates(self):
        frame, s = capture(), scheduler()
        with Image.open(hs.ASSETS/'training_record_entry_textmask.bmp') as label:
            frame.paste(label, (1753, 408))
        self.assertFalse(training.entry_text_match(s, frame)[0])
        with Image.open(hs.ASSETS/'training_record_sidebar_title.bmp') as title:
            frame.paste(title, (1710, 351))
        ok, score, x, y = training.entry_text_match(s, frame)
        self.assertEqual((ok, x, y), (True, 1753, 408))
        self.assertAlmostEqual(score, 1.)

    def test_identity_mask_threshold_saturation_and_suppressed_rows(self):
        frame = Image.new('RGB', (3, 9), 'white')
        frame.putpixel((0, 8), (120, 155, 130))
        frame.putpixel((1, 8), (156, 120, 120))
        frame.putpixel((2, 8), (119, 119, 119))
        self.assertEqual(vision.identity_text_mask(frame).tolist(), [[0,0,0]]*8 + [[1,0,0]])

    def test_survival_blank_and_every_enrolled_digit(self):
        glyphs = json.loads((hs.ASSETS/'survival_counter_glyphs.json').read_text('utf-8'))
        self.assertIsNone(read_counter(Image.new('L',(13, 15)), 3, 3, hs.ASSETS))
        for digit, glyph in glyphs.items():
            image = Image.new('L', (13, 15))
            image.paste(Image.fromarray(np.uint8(glyph) * 255), (3, 3))
            self.assertEqual(read_counter(image, 3, 3, hs.ASSETS), int(digit))

    def test_white_glyphs_support_other_pil_modes_and_inclusive_boundaries(self):
        self.assertTrue(hasattr(vision, 'neutral_mask'), 'local glyph classifier unavailable')
        pixels = Image.new('RGBA', (3,1), (155,120,120,0))
        pixels.putpixel((1,0), (120,156,120,255))
        pixels.putpixel((2,0), (119,119,119,255))
        self.assertEqual(vision.neutral_mask(pixels,120,35).tolist(), [[True,False,False]])
        self.assertEqual(vision.neutral_mask(Image.new('L',(1,1),128),128,0).tolist(), [[True]])

    def test_managed_score_uses_one_search_region_and_keeps_edge_alignment(self):
        s, frame = scheduler(), capture()
        with Image.open(hs.ASSETS/'managed_active.bmp') as badge:
            frame.paste(badge,(891,148))
        with patch.object(frame, 'crop', wraps=frame.crop) as crops:
            self.assertEqual(s.managed_active_score(frame), 1.)
        self.assertEqual(crops.call_count, 1)


class TemplateReuseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'digit.bmp'
        self.frame = Image.new('L', (96, 64))
        self.roi = 4, 6, 84, 56
        self.store = vision.TemplateStore(.98)
        self.store.begin_frame(self.frame)
        tile = np.random.default_rng(45).integers(0, 256, (12, 14), np.uint8)
        tile[:, 0] = tile[0, :] = 0
        self.tile = Image.fromarray(tile)
        self.tile.save(self.path)
        for pos in ((40, 14), (10, 32)):
            self.frame.paste(self.tile, pos)

    def test_decode_and_fingerprint_read_one_snapshot_per_file(self):
        reads = []
        read = Path.read_bytes
        def change_after_read(path):
            data = read(path)
            reads.append(path)
            Image.new('L', self.tile.size).save(path)
            return data
        with patch.object(Path, 'read_bytes', change_after_read):
            self.assertTrue(self.store.match(self.frame, self.path, self.roi)[0])
        self.assertEqual(reads, [self.path])
        self.assertFalse(self.store.match(self.frame, self.path, self.roi)[0])

    def test_shared_crops_and_result_ownership_on_a_registered_capture(self):
        other = self.path.with_name('other.bmp')
        self.tile.save(other)
        with patch.object(self.frame, 'crop', wraps=self.frame.crop) as crop, \
             patch.object(hs, 'ncc_map', wraps=hs.ncc_map) as maps:
            for read in (self.store.find_all, self.store.find_all_edges):
                actual = read(self.frame, self.path, self.roi)
                self.assertEqual(sorted((x,y) for _,x,y in actual), [(10,32),(40,14)])
                actual.clear()
                self.assertEqual(len(read(self.frame, self.path, self.roi)), 2)
                self.assertEqual(len(read(self.frame, other, self.roi)), 2)
            self.assertEqual(maps.call_count, 4)
            self.assertLessEqual(crop.call_count, 2)

    def test_new_capture_replay_mutation_and_identical_file_metadata(self):
        for read in (self.store.find_all, self.store.find_all_edges):
            self.tile.save(self.path)
            self.store.begin_frame(self.frame)
            stamp = self.path.stat()
            self.assertEqual(len(read(self.frame, self.path, self.roi)), 2)
            Image.new('L', self.tile.size).save(self.path)
            os.utime(self.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(read(self.frame, self.path, self.roi), [])
            self.tile.save(self.path)
            blank = Image.new('L', self.frame.size)
            self.store.begin_frame(blank)
            self.assertEqual(read(blank, self.path, self.roi), [])
            replay = self.frame.copy()
            self.assertEqual(len(read(replay, self.path, self.roi)), 2)
            replay.paste(0, self.roi)
            self.assertEqual(read(replay, self.path, self.roi), [])
            self.path.unlink()
            self.assertEqual(read(self.frame, self.path, self.roi), [])

    def test_variant_shape_and_replacement_are_not_stale(self):
        primary = self.path.with_name('master.bmp')
        Image.new('L',(6, 7)).save(primary)
        self.store.variants[primary.name] = (self.path.name,)
        self.assertTrue(self.store.match(self.frame,primary,self.roi)[0])
        self.assertEqual(self.store.last_match_size, (12,14))
        self.path.unlink()
        self.assertFalse(self.store.match(self.frame,primary,self.roi)[0])
        self.assertIsNone(self.store.last_match_size)

    def test_changing_cutoff_or_edge_strength_does_not_reuse_a_decision(self):
        self.assertEqual(len(self.store.find_all(self.frame, self.path, self.roi)), 2)
        self.assertFalse(self.store.find_all(self.frame, self.path, self.roi, 1.01))
        self.assertEqual(len(self.store.find_all_edges(self.frame, self.path, self.roi)), 2)
        self.assertFalse(self.store.find_all_edges(self.frame,self.path,self.roi,edge_threshold=520))

    def test_unchanged_region_is_read_again_before_reusing_its_correlation(self):
        for name, operation in [('ncc', self.store.match), ('ncc_map', self.store.find_all)]:
            with self.subTest(name=name), patch.object(hs, name, wraps=getattr(hs, name)) as search:
                self.store.clear()
                self.store.begin_frame(self.frame)
                first = operation(self.frame, self.path, self.roi)
                same = self.frame.copy()
                self.store.begin_frame(same)
                with patch.object(same, 'crop', wraps=same.crop) as crop:
                    self.assertEqual(first, operation(same, self.path, self.roi))
                    self.assertEqual(crop.call_count, 1)
                self.assertEqual(search.call_count, 1)
                changed = same.copy()
                changed.putpixel((10, 32), 255-changed.getpixel((10, 32)))
                self.store.begin_frame(changed)
                operation(changed, self.path, self.roi)
                self.assertEqual(search.call_count, 2)
                self.store.begin_frame(changed.copy())
                operation(self.store._frame, self.path, self.roi, .8)
                self.assertEqual(search.call_count, 3)

    def test_scaled_search_must_recheck_beyond_unchanged_roi(self):
        self.store.resize_scale = (1.1, 1.1)
        with patch.object(hs, 'ncc', wraps=hs.ncc) as search:
            self.store.match(self.frame, self.path, self.roi)
            other = self.frame.copy()
            self.store.begin_frame(other)
            self.store.match(other, self.path, self.roi)
            self.assertEqual(search.call_count, 2)

    def test_previous_frame_cache_counts_towards_budget_and_clears(self):
        self.store.max_frame_bytes = self.frame.width*self.frame.height
        self.store.match(self.frame, self.path, self.roi)
        other = self.frame.copy()
        self.store.begin_frame(other)
        self.store.find_all(other, self.path, (0, 0, other.width-1, other.height))
        arrays = [*self.store._frame_crops.values(), *self.store._prior_crops.values()]
        self.assertLessEqual(sum(a.nbytes for a in arrays), self.store.max_frame_bytes)
        self.store.clear()
        self.assertFalse(self.store._prior_crops or self.store._prior_matches)

    def test_zero_byte_cache_does_not_retain_arrays(self):
        self.store.max_frame_bytes = 0
        for method in (self.store.match, self.store.find_all, self.store.find_all_edges):
            method(self.frame, self.path, self.roi)
            self.assertFalse(self.store._frame_crops or self.store._frame_edges
                             or self.store._frame_correlation)


class CaptureScopeTests(unittest.TestCase):
    def test_health_fast_accept_uses_only_rows_from_the_exact_thumbnail(self):
        image = Image.new('RGB', (1920, 1032), 0)
        image.paste('white', (0,0,800,225))
        with patch.object(image, 'crop', wraps=image.crop) as cuts:
            self.assertTrue(hs.Scheduler.healthy(image))
            self.assertNotIn(hs.VIEW, [item.args[0] for item in cuts.call_args_list])
        # Bright chrome outside the viewport, plus several borderline
        # contrasts where the full result depends on the lower 42 rows.
        image.paste('white', (0,0,*image.size))
        for delta in (0,1,15,16,17,34,44,45,46,47):
            for end in (188,1031):
                image.paste(0,hs.VIEW)
                image.paste((delta,)*3,(1,69,960,end))
                thumb = np.asarray(image.crop(hs.VIEW).resize((96,48)).convert('L'))
                self.assertEqual(hs.Scheduler.healthy(image), thumb.std() >= 8., (delta,end))

    def test_hash_health_and_watchdog_reuse_only_their_own_frame(self):
        import hashlib
        data = np.random.default_rng(8).integers(0,256,(1032,1920,3),dtype=np.uint8)
        data[:, :600] = 0
        frame = Image.fromarray(data)
        frame._hyol_observations = {}
        expected = hashlib.sha256(data.tobytes()).hexdigest()
        with patch.object(Image.Image, 'tobytes', autospec=True, side_effect=Image.Image.tobytes) as raw:
            self.assertEqual(vision.image_hash(frame), expected)
            self.assertEqual(vision.image_hash(frame), expected)
            self.assertEqual(raw.call_count, 1)
        with patch.object(frame,'crop',wraps=frame.crop) as crops:
            self.assertTrue(hs.Scheduler.healthy(frame))
            self.assertTrue(hs.Scheduler.healthy(frame))
            first = hs.BattleWatchdog.sample(frame,'ranking')
            saved = first.copy()
            first[:] = 0
            np.testing.assert_array_equal(saved,hs.BattleWatchdog.sample(frame,'ranking'))
            self.assertEqual(crops.call_count,3)
        blank = Image.new('RGB',frame.size)
        blank._hyol_observations = {}
        self.assertFalse(hs.Scheduler.healthy(blank))
        self.assertNotEqual(vision.image_hash(blank), expected)
        self.assertFalse(hs.BattleWatchdog.sample(blank,'ranking').any())

    def test_mutable_unregistered_replay_and_chrome_only_frames(self):
        replay = Image.new('RGB',(1920,1032))
        blank = vision.image_hash(replay)
        self.assertFalse(hs.Scheduler.healthy(replay))
        replay.paste('white',(0,0,960,1032))
        self.assertTrue(hs.Scheduler.healthy(replay))
        self.assertNotEqual(vision.image_hash(replay),blank)
        replay._hyol_observations = {}
        self.assertTrue(hs.Scheduler.healthy(frame=replay))
        self.assertEqual(vision.image_hash(image=replay), vision.image_hash(replay))
        replay._hyol_chrome_only = True
        self.assertFalse(hs.Scheduler.healthy(replay))

    def test_phase_change_does_not_reuse_battlefield_thumbnail(self):
        frame = Image.new('RGB',(1920,1032))
        frame._hyol_observations = {}
        frame.paste('white',(918,540,982,573))
        self.assertTrue((hs.BattleWatchdog.sample(frame,'arena_matching')==255).all())
        self.assertFalse((hs.BattleWatchdog.sample(frame,'arena_loading')==255).all())
        self.assertEqual(hs.BattleWatchdog.sample(frame,'survival').size, 5184)
