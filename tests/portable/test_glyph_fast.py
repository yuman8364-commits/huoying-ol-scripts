"""Offline name, counter and reward mask regressions. No live OCR."""
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch

import numpy as np
from PIL import Image, ImageOps

import hyol_arena_3v3 as arena
import hyol_bond_goals as bond
from hyol_checkpoints import decode_mask
from hyol_current_team_battles import bond_party
import hyol_escort as escort


def glyph_frame():
    frame = Image.new('RGB', (1500, 540))
    for kind, text, roi, color in [('score', '70102', bond.SCORE_ROI, 'white'),
                                   ('kill', '6/160', bond.KILL_DIGITS_ROI, (151, 80, 80))]:
        x, y = roi[:2]
        variants = {v: k for k, v in bond.digit_materials(kind).items()}
        for c in text:
            for dy, row in enumerate(variants[c]):
                for dx, value in enumerate(row):
                    if value == '1':
                        frame.paste(color, (x+dx, y+dy, x+dx+1, y+dy+1))
            x += len(row)+1
    return frame


class GlyphTests(unittest.TestCase):
    def setUp(self):
        self.store = SimpleNamespace(match=lambda *a, **kw: (True, 1., 1111, 271))

    def test_exact_score_and_kills_skip_all_ocr_preparation(self):
        frame = glyph_frame()
        with patch('hyol_ocr.recognize', side_effect=AssertionError), patch.object(
                ImageOps, 'expand', wraps=ImageOps.expand) as expand:
            self.assertEqual(bond.counters(frame, self.store), dict(score=70102, kills=6, kill_cap=160))
            expand.assert_not_called()

    def test_ocr_fallback_preserves_full_crop_and_rejects_truncation(self):
        frame = glyph_frame()
        frame.paste('white', (441, 356, 442, 373))
        with patch('hyol_ocr.recognize', return_value={'text': '1234'}) as ocr:
            with self.assertRaisesRegex(bond.hs.PendingError, '截断'):
                bond.counters(frame, self.store)
            patch_image = ocr.call_args.args[0]
            self.assertEqual((patch_image.mode, patch_image.size), ('L', (31*12+48, 17*12+48)))
            self.assertEqual((patch_image.getpixel((23, 24)), patch_image.getpixel((24, 24))), (255, 0))

    def test_party_material_preserves_binary_rows_and_ambiguity_check(self):
        frame = glyph_frame()
        frame.paste('white', (485, 394, 515, 395))
        frame.paste((181, 220, 181), (485, 509, 515, 510))
        party = bond_party(frame, self.store)
        self.assertEqual(party['lobby_rows'][0], '1'*30+'0'*55)
        self.assertEqual(party['member_rows'][1], party['lobby_rows'][0])
        material = party['material']
        self.assertEqual(decode_mask(material['mask'], material['shape']).sum(), 30)
        frame.paste(frame.crop(bond.LOBBY_NAME_ROI), (485, 508))
        self.assertIsNone(bond_party(frame, self.store))

    def test_legacy_names_keep_unshifted_coordinates_and_fail_closed(self):
        frame = Image.new('RGB', (600, 620))
        frame._hyol_arena3v3_offset = (8, 0)
        y = arena.ROWS[1]
        frame.paste((120, 30, 230), (390, y, 490, y+12))
        frame.paste((181, 220, 181), (379, y, 389, y+5))
        with patch.object(arena, 'page_visible', return_value=True):
            for function, start in [(arena.identity_mask, 0), (arena.legacy_identity_mask, 8)]:
                mask = function(frame, self.store)
                self.assertEqual((mask.dtype, mask.shape, mask.sum()), (np.uint8, (32, 145), 50))
                self.assertTrue(mask[12:17, start:start+10].all())
            duplicate = frame.copy()
            duplicate._hyol_arena3v3_offset = (8, 0)
            duplicate.paste((120, 30, 230), (390, 352, 490, 364))
            self.assertIsNone(arena.legacy_identity_mask(duplicate, self.store))
            with self.assertRaisesRegex(arena.hs.PendingError, '不唯一'):
                arena.identity_mask(duplicate, self.store)

    def test_only_live_snapshot_reuses_highlight_scan(self):
        frame = Image.new('RGB', (600, 620))
        frame._hyol_arena3v3_offset = (0, 0)
        frame.paste((120, 30, 230), (390, 352, 490, 364))
        self.assertEqual(arena.own_index(frame), 0)
        frame.paste('black', (390, 352, 490, 364))
        frame.paste((120, 30, 230), (390, 462, 490, 474))
        frame._hyol_observations = {}
        self.assertEqual(arena.own_index(frame), 1)
        with patch.object(frame, 'crop', wraps=frame.crop) as crop:
            self.assertEqual(arena.own_index(frame), 1)
            crop.assert_not_called()

    def test_amount_masks_and_template_ambiguity(self):
        frame = Image.new('RGB', (90, 50))
        frame.paste((180, 215, 180), (4, 23, 9, 25))
        box = (0, 20, 90, 50)
        scheduler = SimpleNamespace(templates=self.store, template=lambda *a, **kw: (True, 1., 4, 0))
        with tempfile.TemporaryDirectory() as directory, patch.object(
                escort.hs, 'ASSETS', Path(directory)), patch.object(escort, 'recognize', side_effect=AssertionError):
            bmp = Path(directory)/'escort_offer_amount_90_white_180.bmp'
            Image.new('RGB', (5, 2)).save(bmp)
            with patch.object(Image, 'open', wraps=Image.open) as opened:
                self.assertEqual(escort.offer_reward_amount(scheduler, frame, box)['amount'], 90)
                self.assertLessEqual(opened.call_count, 1)
            delivery = {'body': (0, 0, 90, 50)}
            result = escort.delivery_reward_amount(scheduler, frame, delivery, {'proof': {'box': (0, 0, 1, 0)}})
            self.assertEqual(result['readings'], [90, 90])
            bmp.with_name('escort_offer_amount_60_white_170.bmp').write_bytes(bmp.read_bytes())
            self.assertIsNone(escort.offer_reward_amount(scheduler, frame, box))
        ink = np.zeros((30, 90), np.uint8)
        ink[3:5, 4:9] = 1
        expected = hashlib.sha256(ink.tobytes()*2).hexdigest()
        self.assertEqual(escort.delivery_amount_proof(frame, box)['sha256'], expected)

    def test_escort_checks_current_template_bytes_before_each_read(self):
        frame = Image.new('RGB', (90, 50))
        frame.paste('white', (4, 23, 9, 25))
        scheduler = SimpleNamespace(templates=self.store)
        with tempfile.TemporaryDirectory() as directory, patch.object(
                escort.hs, 'ASSETS', Path(directory)), patch.object(escort, 'recognize', return_value={'text': '42'}):
            path = Path(directory)/'escort_offer_amount_90_white_180.bmp'
            Image.new('RGB', (5, 2), 'red').save(path)
            size = path.stat().st_size
            self.assertEqual(escort.offer_reward_amount(scheduler, frame, (0, 20, 90, 50))['amount'], 90)
            Image.new('RGB', (10, 1), 'red').save(path)
            self.assertEqual(path.stat().st_size, size)
            self.assertEqual(escort.offer_reward_amount(scheduler, frame, (0, 20, 90, 50))['amount'], 42)

    def test_delivery_tries_delivery_templates_first_and_requires_two_ocr_reads(self):
        frame = Image.new('RGB', (90, 50))
        frame.paste('white', (4, 23, 9, 25))
        matches = []
        def reject(image, path, *a, **kw):
            matches.append(path.name)
            return False, 0., 0, 0
        scheduler = SimpleNamespace(templates=SimpleNamespace(match=reject),
                                    template=lambda *a, **kw: (True, 1., 4, 0))
        with tempfile.TemporaryDirectory() as directory, patch.object(escort.hs, 'ASSETS', Path(directory)):
            offer = 'escort_offer_amount_90_white_180.bmp'
            delivery = 'escort_delivery_amount_91_white.bmp'
            for name in (offer, delivery):
                Image.new('RGB', (5, 2), 'blue').save(Path(directory)/name)
            with patch.object(escort, 'recognize', side_effect=[{'text': '90'}, {'text': '91'}]):
                value = escort.delivery_reward_amount(scheduler, frame, {'body': (0, 0, 90, 50)},
                                                       {'proof': {'box': (0, 0, 1, 0)}})
            self.assertIsNone(value)
            self.assertEqual(matches, [delivery, offer])

    def test_translated_live_roster_avoids_copying_the_entire_canvas(self):
        frame = Image.new('RGB', (1920, 1032))
        frame._hyol_arena3v3_offset = (11, -3)
        frame._hyol_observations = {}
        frame.paste((120, 30, 230), (401, 349, 501, 361))
        frame.paste('white', (382, 349, 392, 354))
        with patch.object(arena, 'page_visible', return_value=True):
            self.assertEqual(arena.own_index(frame), 0)
            live = arena.identity_mask(frame, self.store)
            archive = arena.legacy_identity_mask(frame, self.store)
            self.assertTrue(live[12:17, :10].all())
            self.assertIsNone(archive)
            np.testing.assert_array_equal(arena.row_mask(frame, 0), live[12:])
            self.assertFalse(hasattr(frame, '_hyol_arena3v3_canonical'))

    def test_blank_score_cannot_be_accepted_from_cache(self):
        frame = Image.new('RGB', (1500, 540))
        self.store._bond_counter_cache = {('score', bytes(84*17)): 4, ('kills', bytes(289*43*3)): (1, 20)}
        with self.assertRaisesRegex(bond.hs.PendingError, '积分字形数量'):
            bond.counters(frame, self.store)

    def test_panel_does_not_parse_unused_ocr_amounts(self):
        data = {'text': '免费刷新(2)', 'lines': [{'words': [{'x': 720, 'y': 12, 'text': '1/3'},
                                                     {'x': 200, 'y': 145, 'text': '42'}]}]}

        def find_all(frame, path, *args):
            return {'escort_dispatch.bmp': [(1., 340, 220)],
                    'escort_coin_currency.bmp': [(1., 210, 220)]}.get(path.name, [])

        scheduler = SimpleNamespace(templates=SimpleNamespace(find_all=find_all),
                                     template=lambda name, *a, **kw: (name != 'escort_free_ss_label.bmp', 1., 423, 29))
        with patch.object(escort, 'recognize', return_value=data), patch.object(
                escort, 'compact', wraps=escort.compact) as compact:
            result = escort.panel(scheduler, Image.new('RGB', (900, 600)))
        self.assertEqual((result['remaining'], result['free_refresh']), (1, 2))
        self.assertEqual(result['offers'], [])
        self.assertFalse(result['rows_complete'])
        self.assertNotIn(call('42'), compact.call_args_list)
