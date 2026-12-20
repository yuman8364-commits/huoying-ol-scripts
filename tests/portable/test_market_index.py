"""No purchases. Read enrolled digit templates from a local temporary directory."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest

import numpy as np
from PIL import Image
import hyol_vision as vision
import hyol_scheduler as hs


class MarketIndex(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.prefix = 'market_balance_digit_'
        rng = np.random.default_rng(346)
        self.frame = Image.new('L', (96, 40))
        for digit in range(10):
            tile = Image.fromarray(np.pad(rng.integers(0, 2, (11, 7), np.uint8) * 255, 1))
            tile.save(self.path(digit))
            if digit in (2, 6):
                self.frame.paste(tile, (10 if digit == 2 else 50, 15))
        self.store = vision.TemplateStore(.98)
        self.store.begin_frame(self.frame)

    def path(self, name):
        return self.root/f'{self.prefix}{name}.bmp'

    def read(self):
        return vision.read_template_digits(self.frame, self.store, self.root, self.prefix, (0, 0, 96, 40), .86)

    def test_single_listing_keeps_numeric_order_and_sorts_per_digit(self):
        for name in ('2_z', '2_a', '6_k', '10_x', '0x', 'o_y'):
            self.path(name).write_bytes(self.path(5).read_bytes())
        calls = []
        def matches(frame, path, roi, threshold, edge_threshold):
            calls.append((path.name, edge_threshold))
            return [(1., 2, 2)] if path == self.path('6_k') else []
        glob = Path.glob
        with patch.object(Path, 'glob', autospec=True, side_effect=glob) as listing, \
                patch.object(self.store, 'find_all_edges', side_effect=matches):
            self.assertEqual(self.read(), 6)
            self.assertEqual(listing.call_count, 1)
        order = [0, 1, 2, '2_a', '2_z', 3, 4, 5, 6, '6_k', 7, 8, 9]
        self.assertEqual(calls, [(self.path(d).name, 30) for d in order])

    def test_base_width_intensity_and_edges_use_one_snapshot_per_digit(self):
        read = Path.read_bytes
        seen = []
        def capture(path):
            seen.append(path)
            return read(path)
        with patch.object(Path,'read_bytes',capture):
            self.assertEqual(self.read(),26)
        self.assertEqual(seen,[self.path(i) for i in range(10)])

    def test_edge_reuse_compares_current_pixels_and_every_asset_again(self):
        with patch.object(hs,'ncc_map',wraps=hs.ncc_map) as search:
            self.assertEqual(self.read(), 26)
            initial = search.call_count
            self.assertEqual(initial,10)
            self.frame = self.frame.copy()
            self.store.begin_frame(self.frame)
            self.assertEqual(self.read(), 26)
            self.assertEqual(search.call_count,initial)
            self.path(2).write_bytes(self.path(5).read_bytes())
            self.store.begin_frame(self.frame)
            self.assertEqual(self.read(), 6)
            self.assertEqual(search.call_count,initial+1)
            self.frame.paste(0,(0,0,96,40))
            self.store.begin_frame(self.frame)
            with self.assertRaises(vision.PendingError):
                self.read()
            self.assertEqual(search.call_count,2*initial+1)
        self.store.max_frame_bytes = 0
        self.store.begin_frame(self.frame)
        with self.assertRaises(vision.PendingError):
            self.read()
        self.assertEqual(self.store._frame_bytes,0)

    def test_missing_base_raises_even_if_a_variant_is_present(self):
        self.path(7).rename(self.path('7_variant'))
        with self.assertRaisesRegex(vision.PendingError, 'missing digit template: market_balance_digit_7.bmp'):
            self.read()

    def test_real_search_does_not_keep_deleted_variants(self):
        self.assertEqual(self.read(), 26)
        self.path(2).rename(self.path('2_a'))
        self.path(2).write_bytes(self.path(5).read_bytes())
        self.assertEqual(self.read(), 26)
        self.path('2_a').unlink()
        self.assertEqual(self.read(), 6)

    def test_whole_glyphs_resolve_conflicting_balance_edges_at_the_original_cutoff(self):
        for number in ('4678', '9527', '110', '900', '281'):
            frame = Image.new('RGB', (80, 30))
            x = 2
            for digit in number:
                with Image.open(hs.ASSETS/f'{self.prefix}{digit}.bmp') as glyph:
                    frame.paste(glyph, (x, 6))
                    x += glyph.width+3
            with self.subTest(number=number):
                actual = vision.read_template_digits(frame, self.store, hs.ASSETS, self.prefix,
                                                     (0, 0, 80, 30), .65)
                self.assertEqual(actual, int(number))

    def test_partial_exact_row_cannot_discard_another_digit_or_bypass_bounds(self):
        def matches(frame, path, roi, *args, **kwargs):
            if path == self.path(2):
                return [(.99, 10, 15)]
            if path == self.path(6):
                return [(.90, 50, 15)]
            return []
        self.frame.putpixel((52, 18), 128)
        with patch.object(self.store, 'find_all_edges', side_effect=matches):
            self.assertEqual(self.read(), 26)
            with self.assertRaises(vision.PendingError):
                vision.read_template_digits(self.frame, self.store, self.root, self.prefix,
                                            (0, 0, 96, 40), .86, max_digits=1)

    def test_overlapping_hit_with_unexplained_strokes_keeps_both_candidates(self):
        self.frame.paste(0, (35, 0, 96, 40))
        self.frame.putpixel((21, 18), 255)
        def matches(frame, path, *args, **kwargs):
            return {self.path(2): [(.99, 10, 15)], self.path(6): [(.90, 16, 15)]}.get(path, [])
        with patch.object(self.store, 'find_all_edges', side_effect=matches):
            self.assertEqual(self.read(), 26)

    def test_new_region_does_not_rescan_previous_transforms(self):
        class PastRegion(dict):
            def values(self):
                raise AssertionError('previously accounted correlation was traversed again')
        first = 0, 0, 40, 40
        self.store.match(self.frame, self.path(2), first)
        self.store._frame_correlation[first] = PastRegion(self.store._frame_correlation[first])
        self.store.match(self.frame, self.path(6), (40, 0, 96, 40))

    def test_corrupt_template_does_not_poison_the_next_region(self):
        self.store.max_frame_bytes = 0
        self.path(0).write_bytes(b'invalid')
        with self.assertRaises(OSError):
            self.store.find_all(self.frame, self.path(0), (1, 0, 75, 40))
        self.assertEqual(self.store._frame_bytes, 0)
        self.assertTrue(self.store.match(self.frame, self.path(2), (0, 0, 40, 40))[0])
        self.assertEqual(self.store._frame_bytes, 0)


class QuoteRecovery(unittest.TestCase):
    def setUp(self):
        from unittest.mock import Mock
        self.s = s = object.__new__(hs.Scheduler)
        self.account = hs.Account(1,'role',180)
        self.slot = s.market_slot_rois()[0]
        self.frame = object()
        self.quote = dict(phase='awaiting_confirm', cycle='0800', slot=1, price=20, coupon_before=100, ingot_before=4)
        s.state = Mock()
        s.state.action_status.return_value = 'pending'
        s.template = lambda name,*args,**kw: (name not in ('market_purchase_confirm_coupon.bmp','market_sold_out.bmp'),1.,0,0)
        s.market_purchase_prerequisites = Mock()
        s.event, s.save_evidence = Mock(), Mock(return_value='quote.png')
        s.market_price = Mock(return_value=20)
        s.market_balance = lambda frame,coupon: 100 if coupon else 4
        s.click_template = Mock(return_value=False)

    def test_invalid_quote_cannot_authorize_a_second_attempt(self):
        import json
        changes = [dict(dialog_retry_count=value) for value in (-1, True, 1.1, '-2')]
        changes += [dict(price=20.8),dict(coupon_before=100.9),dict(ingot_before=4.2),dict(cycle='1100'),
                    dict(slot=2),dict(slot=True),dict(currency='ingot'),dict(item='other')]
        records = [dict(detail=json.dumps(dict(self.quote,**value))) for value in changes]
        records += [dict(detail=json.dumps(self.quote),checkpoint_conflict=[dict(status='pending')]),
                    dict(detail='coupon insufficient for market_20261101_0800_slot2: price=20 coupon=10')]
        action = self.s.market_offer_key('0800',1)
        records.extend(dict(detail=f'coupon insufficient for {action}: price={price} coupon={coupon}')
                       for price, coupon in [(0,0), (20,20), (20,21), (100000,1), ('020',10), (20,'010')])
        for record in records:
            with self.subTest(record=record):
                self.s.state.action_record.return_value = record
                with self.assertRaises(hs.PendingError):
                    self.s.process_market_slot(self.account,'0800',1,self.slot,self.frame)
                self.s.click_template.assert_not_called()
                self.s.state.set_action.assert_not_called()

    def test_configured_price_cap_blocks_both_new_and_recovered_quotes(self):
        import json
        self.s.market_max_price = '19'
        self.s.state.action_record.return_value = dict(detail=json.dumps(self.quote))
        for status in ('new','pending'):
            self.s.state.action_status.return_value = status
            with self.subTest(status=status), self.assertRaisesRegex(hs.PendingError,'MarketMaxPrice'):
                self.s.process_market_slot(self.account,'0800',1,self.slot,self.frame)
            self.s.click_template.assert_not_called()
            self.s.state.set_action.assert_not_called()
        self.s.market_max_price = '20'
        with self.assertRaisesRegex(hs.PendingError,'market buy button missing'):
            self.s.process_market_slot(self.account,'0800',1,self.slot,self.frame)
        self.s.click_template.assert_called_once()

    def test_valid_legacy_digit_strings_and_exact_quote_still_reconcile(self):
        for price in (20,'20'):
            self.assertTrue(self.s.market_preconfirm_is_uncharged(self.frame,self.slot,dict(self.quote,price=price))[0])
