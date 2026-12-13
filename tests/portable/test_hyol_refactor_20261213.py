"""Synthetic inputs for the desktop refactor. No window, desktop or shared state."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import itertools
import os
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import hyol_accounts as accounts
import hyol_checkpoints as cp
import hyol_scheduler as hs
import hyol_training_record as training
import hyol_vision as vision
from hyol_errors import PendingError, SafetyError, pending_if, require_verified
from hyol_multi_solo import _stage_settings


class VerificationTests(unittest.TestCase):
    def test_guards_preserve_exception_and_detail(self):
        for guard, value in ((pending_if, True), (require_verified, False)):
            with self.assertRaisesRegex(PendingError, '^original$'):
                guard(value, 'original')
            self.assertIsNone(guard(not value, 'clear'))

    def test_save_is_immediate_and_preserves_unrelated_receipts(self):
        record = dict(owner='old', intent={'sent': True})
        history = []
        owner = SimpleNamespace(save=lambda: history.append(deepcopy(record)))
        cp.save_fields(owner, record, status='pending', phase='observe')
        cp.save_fields(owner, record, phase='verified')
        self.assertEqual([item['phase'] for item in history], ['observe', 'verified'])
        self.assertTrue(history[1]['intent']['sent'])
        self.assertEqual(history[1]['owner'], 'old')

    def test_save_error_propagates_without_second_attempt(self):
        writer = Mock(side_effect=OSError('full'))
        with self.assertRaisesRegex(OSError, 'full'):
            cp.save_fields(SimpleNamespace(save=writer), {}, phase='before')
        writer.assert_called_once_with()

    def test_stage_pause_restores_original_settings(self):
        engine = SimpleNamespace(accounts=['one', 'two'], navigator='old', _task_observation='opaque',
                                 arena_attempt_limit=1)
        original = vars(engine).copy()
        with self.assertRaises(KeyboardInterrupt):
            with _stage_settings(engine, 'arena_attempt_limit', 'temporary', navigation=True):
                engine.accounts = ['two']
                engine.navigator = None
                engine._task_observation = None
                engine.arena_attempt_limit = 99
                engine.temporary = 'new'
                raise KeyboardInterrupt()
        self.assertEqual(vars(engine), original)

    def test_observed_tab_restores_inherited_guard_even_after_failure(self):
        class Engine:
            def content_guard(self, account, anchors, anchor_threshold):
                return account.name, anchors, anchor_threshold

        engine = Engine()
        engine.active = 'old'
        verify = Mock(side_effect=PendingError('changed'))
        account = hs.Account(1, 'one', 123)
        with self.assertRaisesRegex(PendingError, 'changed'):
            with accounts.observed_tab(engine, account, verify, 'wrong tab'):
                self.assertIs(engine.active, account)
                engine.content_guard(account, ['anchor'], .98)
        self.assertEqual(vars(engine), {'active': 'old'})
        verify.assert_called_once_with(('one', ['anchor'], .98))

    def test_observed_tab_never_delegates_a_different_account(self):
        original = Mock()
        engine = SimpleNamespace(content_guard=original)
        with self.assertRaisesRegex(SafetyError, 'wrong tab'):
            with accounts.observed_tab(engine, hs.Account(1, 'one', 1), Mock(), 'wrong tab'):
                engine.content_guard(hs.Account(2, 'two', 2))
        original.assert_not_called()
        self.assertIs(engine.content_guard, original)


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(823)
        self.masks = {i: self.rng.integers(0, 2, (32, 145), dtype=np.uint8) for i in range(1, 7)}
        self.refs = {str(i): dict(mask=cp.encode_mask(m), shape=list(m.shape)) for i, m in self.masks.items()}

    def observations(self, labels):
        return {i: [self.masks[label].copy() for _ in range(3)] for i, label in enumerate(labels, 1)}

    def test_binary_f1_matches_full_arrays_including_padding(self):
        for shape in ((7, 9), (8, 18), (17, 29), (32, 145)):
            for dtype in (np.uint8, bool):
                for _ in range(10):
                    ref, sample = self.rng.integers(0, 2, (2, *shape), dtype=np.uint8).astype(dtype)
                    expected = .6 * hs.mask_f1(ref[:, :18], sample[:, :18]) + .4 * hs.mask_f1(ref[:, 18:], sample[:, 18:])
                    refs = {'one': dict(mask=cp.encode_mask(ref), shape=list(shape))}
                    self.assertEqual(cp.identity_mask_scores(sample, refs)['one'], expected)

    def test_nonbinary_mask_keeps_original_weight(self):
        sample = self.masks[1] * 255
        ref = self.masks[1].astype(bool)
        expected = .6 * hs.mask_f1(ref[:, :18], sample[:, :18]) + .4 * hs.mask_f1(ref[:, 18:], sample[:, 18:])
        self.assertEqual(cp.identity_mask_scores(sample, self.refs)['1'], expected)

    def test_identity_replacement_invalidates_packed_bits(self):
        self.assertEqual(cp.identity_mask_scores(self.masks[1], self.refs)['1'], 1.)
        self.refs['1']['mask'] = self.refs['2']['mask']
        self.assertLess(cp.identity_mask_scores(self.masks[1], self.refs)['1'], .92)

    def test_invalid_identity_is_not_used(self):
        self.refs['1']['mask'] = '*'
        with self.assertRaises(cp.CheckpointError):
            cp.identity_mask_scores(self.masks[1], self.refs)

    def test_multiple_duplicate_groups_quarantine_every_ambiguous_slot(self):
        obs = self.observations([1, 2, 1, 3, 4, 2])
        mapping, refs, unavailable = accounts.resolve_available_observations(obs, self.refs)
        self.assertEqual(mapping, {4: '3', 5: '4'})
        self.assertEqual(set(unavailable), {1, 2, 3, 6})
        refs['1']['mask'] = 'changed'
        self.assertNotEqual(self.refs['1']['mask'], 'changed')

    def test_all_duplicate_samples_keep_all_roles_pending(self):
        with self.assertRaisesRegex(PendingError, '歧义'):
            accounts.resolve_available_observations(self.observations([1] * 6), self.refs)

    def test_weak_third_frame_does_not_inherit_an_earlier_assignment(self):
        obs = self.observations(range(1, 7))
        self.assertEqual(len(accounts.resolve_observations(obs, self.refs)[0]), 6)
        obs[3][-1].fill(0)
        with self.assertRaisesRegex(PendingError, '三帧'):
            accounts.resolve_observations(obs, self.refs)

    def test_one_to_one_assignment_retains_ambiguous_runner_up(self):
        for delta in (.01, .039, .041):
            matrix = {1: {'A': 1., 'B': 1.-delta}, 2: {'A': 1.-delta, 'B': 1.}}
            mapping, _, gap = cp.assign_identity_scores(matrix, ('A', 'B'))
            self.assertEqual(bool(mapping), delta*2 >= .08)
            self.assertAlmostEqual(gap, 2*delta)

    def test_member_assignment_matches_exhaustive_permutations(self):
        engine = object.__new__(hs.Scheduler)
        engine.event = Mock()
        with TemporaryDirectory() as folder:
            for count in (2, 3):
                members = [SimpleNamespace(name=str(i), identity_path=Path(folder)/str(i)) for i in range(count)]
                for member in members:
                    member.identity_path.touch()
                starts = np.cumsum((hs.TEAM_ROOM_MEMBER_ORIGIN[1], *hs.TEAM_ROOM_MEMBER_ROW_HEIGHTS[:count-1]))
                for _ in range(60):
                    matrix = self.rng.choice([.12, .49, .5, .89, .92, .925, .99], (count, count))
                    def match(frame, path, roi, threshold):
                        i = int(np.argmin(abs(starts - roi[1])))
                        return True, matrix[i, int(path.name)], 0, 0
                    engine.templates = SimpleNamespace(match=match)
                    expected = []
                    for order in itertools.permutations(range(count)):
                        if all(matrix[i, col] >= .5 and matrix[i, col] - max(np.delete(matrix[i], col)) >= .035
                               for i, col in enumerate(order)):
                            expected.append(tuple(members[j] for j in order))
                    actual = engine._team_room_identity_assignment(None, members)
                    self.assertEqual(actual, (expected[0], hs.TEAM_ROOM_MEMBER_ORIGIN) if expected else None)


class PixelTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'button.bmp'
        self.store = vision.TemplateStore(.98)
        self.frame = Image.fromarray(np.random.default_rng(42).integers(0, 256, (128, 160), dtype=np.uint8))
        self.roi = (8, 9, 144, 108)
        self.frame.crop((12, 12, 42, 32)).save(self.path)

    def match(self, frame, *, batch=False, threshold=.98):
        self.store.begin_frame(frame)
        if batch:
            vision.prepare_matches(self.store, frame, [(self.path, self.roi, threshold)])
        return self.store.match(frame, self.path, self.roi, threshold)

    def test_exact_crop_reused_when_only_unrelated_pixels_change(self):
        reference = self.match(self.frame, batch=True)
        next_frame = self.frame.copy()
        next_frame.putpixel((3, 3), 17)
        with patch.object(hs, 'ncc', wraps=hs.ncc) as ncc:
            self.assertEqual(self.match(next_frame), reference)
            ncc.assert_not_called()

    def test_single_pixel_change_in_search_area_forces_new_calculation(self):
        self.match(self.frame)
        changed = self.frame.copy()
        changed.putpixel((100, 70), 255 - changed.getpixel((100, 70)))
        with patch.object(hs, 'ncc', wraps=hs.ncc) as ncc:
            self.match(changed)
            ncc.assert_called_once()

    def test_new_frame_prompt_cannot_be_hidden_by_old_negative(self):
        blank = Image.new('L', self.frame.size)
        self.assertFalse(self.match(blank)[0])
        self.assertEqual(self.match(self.frame, batch=True)[2:], (12, 12))
        self.assertFalse(self.match(blank, batch=True)[0])

    def test_changed_threshold_misses_old_result(self):
        self.assertTrue(self.match(self.frame)[0])
        self.assertFalse(self.match(self.frame.copy(), threshold=1.01)[0])

    def test_same_time_same_size_replacement_is_seen_across_frames(self):
        self.assertTrue(self.match(self.frame)[0])
        stamp = self.path.stat()
        Image.new('L', (30, 20)).save(self.path)
        os.utime(self.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertFalse(self.match(self.frame.copy(), batch=True)[0])
        self.path.unlink()
        self.assertFalse(self.match(self.frame.copy())[0])

    def test_scale_change_and_variants_bypass_region_cache(self):
        self.match(self.frame)
        with patch.object(self.store, '_match', wraps=self.store._match) as run:
            self.store.resize_scale = (1.01, 1.)
            self.match(self.frame.copy())
            self.store.resize_scale = (1., 1.)
            self.store.variants[self.path.name] = ('other.bmp',)
            self.match(self.frame.copy())
            self.assertEqual(run.call_count, 2)

    def test_budget_and_disposal(self):
        self.store = vision.TemplateStore(.98, max_frame_bytes=65000)
        for i in range(12):
            self.match(Image.new('L', self.frame.size, i))
        self.assertLessEqual(self.store._region_bytes, 32500)
        self.assertEqual(self.store._region_bytes, sum(map(len, self.store._regions)))
        self.store.clear()
        self.assertEqual((len(self.store._regions), self.store._region_bytes), (0, 0))

    def test_tiny_budget_computes_without_history(self):
        self.store = vision.TemplateStore(.98, max_frame_bytes=1)
        self.assertTrue(self.match(self.frame)[0])
        self.assertFalse(self.store._regions)

    def test_training_mask_all_shifts_and_changed_counter(self):
        rng = np.random.default_rng(71)
        for dtype in (bool, np.uint8):
            a = rng.integers(0, 2, (23, 315), dtype=np.uint8).astype(dtype)
            for dx, dy in itertools.product(range(-2, 3), repeat=2):
                b = np.roll(a, (dy, dx), axis=(0, 1))
                self.assertTrue(training.same_row_mask(a, b))
                b[10, 180] ^= True
                self.assertFalse(training.same_row_mask(a, b))

    def test_training_blank_row_still_fails(self):
        mask = np.zeros((23, 315), dtype=bool)
        mask[8, :19] = True
        self.assertFalse(training.same_row_mask(mask, mask.copy()))


if __name__ == '__main__':
    unittest.main()
