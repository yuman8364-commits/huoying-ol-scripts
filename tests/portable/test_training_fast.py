"""Exercise real recognizers with synthetic rows and public templates only."""
from types import SimpleNamespace
from unittest.mock import patch
import json
import unittest

import numpy as np
from PIL import Image

import hyol_scheduler as hs
import hyol_training_record as training
from hyol_survival_counts import GRADES, grade_candidates, read_counter


class RowMatchingTests(unittest.TestCase):
    def test_all_shifts_exact_ink_floor_and_discarded_edges(self):
        first = np.zeros((23, 315), bool)
        first[9:13, 21:26] = True
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                second = np.roll(first, (dy, dx), (0, 1))
                if dy:
                    second[0 if dy > 0 else -1, 10] = True
                self.assertTrue(training.same_row_mask(first, second), (dx, dy))
                second[13 + dy, 26 + dx] = True
                self.assertFalse(training.same_row_mask(first, second))
        self.assertFalse(training.same_row_mask(first, np.roll(first, 3, 1)))
        first[9, 21] = False
        self.assertFalse(training.same_row_mask(first, first))

    def test_logically_equal_boolean_views_and_changed_final_digit(self):
        mask = np.zeros((23, 315), bool)
        mask[9:14, 70:84] = mask[11:16, 265:270] = True
        other = (mask.astype('uint8') * 255).view(bool)
        lookup = training._RowIndex([{'mask': other}])
        self.assertEqual(lookup.matches(mask), [0])
        self.assertEqual(lookup.matches(np.roll(mask, (2, -1), (0, 1))), [0])
        mask[12, 268] = False
        self.assertEqual(lookup.matches(mask), [])

    def test_visual_history_checks_only_plausible_rows_and_rejects_ambiguity(self):
        masks = np.random.default_rng(104).random((40, 23, 315)) < .2
        prior = [dict(row=dict(description='target', task='quiz', key=str(i)), mask=m)
                 for i, m in enumerate(masks)]
        # Identical center lines are insufficient. Only the full glyph set can match.
        impostor = masks[0].copy()
        impostor[4, 11] ^= True
        queries = [impostor, masks[1], masks[1], masks[3]]
        rows = [{} for _ in queries]
        with patch.object(training, 'same_row_mask', wraps=training.same_row_mask) as verify:
            training.recover_visual_rows(rows, queries, prior, 'now')
        self.assertEqual([row.get('key') for row in rows], [None, None, None, '3'])
        self.assertLessEqual(verify.call_count, 8)

    def test_common_label_and_middle_line_do_not_force_full_pairwise_verification(self):
        rng = np.random.default_rng(186)
        masks = np.zeros((100, 23, 315), bool)
        masks[:, 5:17, 4:120] = rng.random((12, 116)) < .2
        masks[:, 5:11, 233:261] = rng.random((100, 6, 28)) < .3
        lookup = training._RowIndex([dict(mask=m) for m in masks])
        with patch.object(training, 'same_row_mask', wraps=training.same_row_mask) as verify:
            for dx, dy in ((0, 0), (2, -1), (-1, 2), (-2, -2)):
                query = np.roll(masks[73], (dy, dx), axis=(0, 1))
                self.assertEqual(lookup.matches(query), [73])
        self.assertLessEqual(verify.call_count, 8)

    def test_arena_label_recovery_is_lazy_and_does_not_imply_progress(self):
        class NoScan(list):
            def __iter__(self):
                raise AssertionError('unexpected scan for arena labels')
        mask = np.zeros((23, 315), bool)
        mask[9:13, 10:30] = True
        old = dict(mask=mask, row=dict(task='arena', key='x', description='竞技场获胜三场',
                                      current=2, target=3, progress_known=True, evidence='one'))
        query = mask.copy()
        query[9:13, 170:200] = True
        training.recover_visual_rows([{}], [query], NoScan([old]), 'two')
        row = dict(key='y', description='获胜五场', current=1, target=5, progress_known=True)
        training.recover_visual_rows([row], [query], [old], 'two')
        self.assertEqual((row['task'], row['key'], row['current'], row['target']), ('arena', 'y', 1, 5))

    def test_moved_rows_still_require_an_independent_counter_confirmation(self):
        mask = np.zeros((23, 315), bool)
        mask[6:19, 16:31] = True
        old = dict(key='original', y=80, counter_candidate=[2, 3], evidence='first')
        previous = [dict(row=old, bucket='original', mask=mask)]
        for evidence, value, expected in [('first', [2, 3], False),
                                          ('next', [1, 3], False), ('next', [2, 3], True)]:
            row = dict(key='fresh', y=70, counter_candidate=value)
            training.merge_scan_page({'original': old}, previous, [row], [np.roll(mask, 2, axis=0)], evidence)
            self.assertEqual(row.get('progress_known', False), expected)


class SidebarAndCounterTests(unittest.TestCase):
    def test_click_rechecks_each_new_frame_once_and_rejects_a_moved_label(self):
        first, fresh, moved = [Image.new('RGB', (1920, 1032)) for _ in range(3)]
        calls = []
        def match(s, frame):
            calls.append(id(frame))
            return True, 1., 1711 if frame is moved else 1710, 414
        def guarded(account, x, y, *args, frame_predicate, **kwargs):
            self.assertEqual((x, y), (1755, 421))
            self.assertFalse(frame_predicate(moved))
            self.assertTrue(frame_predicate(fresh))
        s = SimpleNamespace(capture=lambda: first, main_ready=lambda f: True, click_point=guarded,
                            template=lambda *a, **kw: (False, 0., 0, 0))
        with patch.object(training,'entry_text_match',side_effect=match), \
                patch.object(training,'layout',side_effect=[None, 'open']):
            self.assertEqual(training.open_record(SimpleNamespace(scheduler=s, account=None)), 'open')
        self.assertEqual(calls, [id(first), id(moved), id(fresh)])

    def test_resized_template_uses_the_expanded_search_region(self):
        store = hs.TemplateStore(.98)
        store.resize_scale = (1., 1.02)
        s = SimpleNamespace(templates=store, template=lambda *a, **kw: (True, 1., 0, 0))
        frame = Image.new('RGB', (1920, 1032))
        with Image.open(hs.ASSETS/'training_record_entry_textmask.bmp') as label:
            frame.paste(label, (1753, 322))
        with patch.object(frame, 'convert', side_effect=AssertionError('full frame conversion')):
            result = training.entry_text_match(s, frame)
        self.assertEqual((result[0], *result[2:]), (True, 1753, 322))
        self.assertEqual(store.last_match_source, 'template_scaled')

    def test_shifted_survival_digit_is_scored_without_per_pixel_python_loops(self):
        glyph = json.loads((hs.ASSETS/'survival_counter_glyphs.json').read_text('utf8'))['5']
        image = Image.new('L', (13, 15))
        image.paste(Image.fromarray(np.uint8(glyph)*255), (6, 5))
        with patch.object(np, 'mean', wraps=np.mean) as average:
            self.assertEqual(read_counter(image, 3, 3, hs.ASSETS), 5)
        self.assertLessEqual(average.call_count, 6)


class PriorProofTests(unittest.TestCase):
    def test_prior_keeps_conflicting_verified_counts_and_ignores_partial_scans(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            path = Path(folder)/'identity.png'
            frame = Image.new('RGB', (512, 120))
            frame.paste((205, 180, 180), (40, 25, 50, 30))
            frame.save(path)
            def goal(count):
                return dict(proof_box=[25, 20, 400, 50], evidence=str(path),
                            progress_known=True, current=count, target=10)
            rec = dict(latest=dict(scan_complete=True, rows=[goal(1), goal(1), goal(2)]),
                       before=dict(scan_complete=False, rows=[goal(3)]))
            with patch.object(Image, 'open', wraps=Image.open) as fetch:
                proofs = training.prior_goal_proofs(SimpleNamespace(record=lambda _: rec))
            self.assertEqual([p['row']['current'] for p in proofs], [1, 2])
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(proofs[0]['mask'].sum(), 50)

    def test_empty_proof_cannot_become_a_fresh_identity(self):
        prior = [dict(mask=np.zeros((0, 8),bool), row={})]
        row = {}
        training.recover_visual_rows([row], [np.ones((4, 8),bool)], prior,'evidence')
        self.assertEqual(row, {})

    def test_glyph_replacement_is_seen_even_with_a_reused_timestamp(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            path = Path(folder)/'survival_counter_glyphs.json'
            glyphs = json.loads((hs.ASSETS/path.name).read_text('utf-8'))
            image = Image.new('L', (13, 15))
            image.paste(Image.fromarray(np.uint8(glyphs['1'])*255), (3, 3))
            path.write_text(json.dumps(glyphs), 'utf-8')
            stamp = path.stat()
            self.assertEqual(read_counter(image, 3, 3, path.parent), 1)
            glyphs['1'], glyphs['2'] = glyphs['2'], glyphs['1']
            path.write_text(json.dumps(glyphs), 'utf-8')
            os.utime(path,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
            self.assertEqual(read_counter(image, 3, 3, path.parent), 2)


class GradePositions(unittest.TestCase):
    def setUp(self):
        self.frame = Image.new('RGB', (1360, 780))
        self.store = hs.TemplateStore(.98)
        self.x, self.y = 757, 300
        self.name = GRADES[0][1]
        with Image.open(hs.ASSETS/self.name) as template:
            self.frame.paste(template, (self.x, self.y))

    def read(self, frame):
        self.store.begin_frame(frame)
        return grade_candidates(frame, self.store, hs.ASSETS)

    def test_stationary_page_skips_only_locations_and_never_reuses_counter(self):
        with patch('hyol_survival_counts.read_counter', side_effect=[3, 2]) as read:
            rows = self.read(self.frame)
            self.assertEqual(rows[0]['remaining'], 3)
            rows[0]['x'] = -1
            with patch.object(hs, 'ncc_map', side_effect=AssertionError('same grade pixels')):
                rows = self.read(self.frame.copy())
        self.assertEqual(read.call_count, 2)
        self.assertEqual((rows[0]['x'], rows[0]['remaining']), (self.x, 2))

    def test_changed_page_reuses_only_immutable_badge_transforms(self):
        rows = self.read(self.frame)
        self.assertEqual([row['grade'] for row in rows], ['SS'])
        blank = Image.new('RGB', self.frame.size)
        with patch.object(np.fft, 'rfft2', wraps=np.fft.rfft2) as fft:
            self.assertEqual(self.read(blank), [])
        self.assertLessEqual(fft.call_count, len(GRADES))
        self.assertEqual(len(self.store._template_spectra.entries), len(GRADES))

    def test_rewritten_badge_and_zero_frame_budget_force_new_search(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        root = Path(self.enterContext(TemporaryDirectory()))
        for name in ['survival_counter_glyphs.json', *(row[1] for row in GRADES)]:
            (root/name).write_bytes((hs.ASSETS/name).read_bytes())
        def run():
            page = self.frame.copy()
            self.store.begin_frame(page)
            return grade_candidates(page, self.store, root)
        self.assertTrue(run())
        (root/self.name).write_bytes((root/GRADES[2][1]).read_bytes())
        self.assertFalse(run())
        self.store = hs.TemplateStore(.98, max_frame_bytes=0)
        self.assertTrue(self.read(self.frame))
        self.assertEqual(self.store._frame_bytes, 0)
        self.assertFalse(self.store._frame_crops)
