"""Pure three-frame identity checks. No desktop calls or private fixtures."""
import unittest
from unittest.mock import patch

import numpy as np

import hyol_accounts as accounts
import hyol_checkpoints as cp
from hyol_errors import PendingError


def glyph(index):
    # 60 shared server pixels, with a separate 60-pixel role in each column.
    mask = np.zeros((12, 64), np.uint8)
    mask[:, :5] = 1
    mask[:, 18+index*5:23+index*5] = 1
    return mask


def reference(mask):
    return dict(mask=cp.encode_mask(mask), shape=list(mask.shape))


class IdentityTests(unittest.TestCase):
    def test_partial_recovery_reuses_references_but_never_picks_a_duplicate(self):
        refs = {f'role{i}':reference(glyph(i)) for i in range(5)}
        observations = {i+1:[glyph(i) for _ in range(3)] for i in range(5)}
        observations[6] = [glyph(2)] * 3
        with patch.object(cp, 'decode_mask', wraps=cp.decode_mask) as decode:
            mapping, records, rejected = accounts.resolve_available_observations(observations, refs)
        self.assertEqual(mapping, {1:'role0', 2:'role1', 4:'role3', 5:'role4'})
        self.assertEqual(set(rejected), {3, 6})
        self.assertEqual(records, refs)
        self.assertLessEqual(decode.call_count, len(refs))
        records['role0']['shape'][0] = 0
        self.assertEqual(refs['role0']['shape'], [12, 64])

    def test_scores_keep_separate_server_and_role_weights_and_refresh_on_mutation(self):
        a, b = glyph(0), glyph(1)
        refs = {'a':reference(a), 'b':reference(b)}
        self.assertEqual(cp.identity_mask_scores(a, refs), {'a':1., 'b':.6})
        a[:, :5] = 0
        self.assertEqual(cp.identity_mask_scores(a, refs), {'a':.4, 'b':0.})
        refs['a'] = reference(b)
        self.assertEqual(cp.identity_mask_scores(a, refs), {'a':0., 'b':0.})
        with self.assertRaises(cp.CheckpointError):
            cp.identity_mask_scores(a[:, :20], refs)

    def test_three_frames_and_unresolved_lookalikes_still_block_new_enrollment(self):
        a, b = glyph(0), glyph(1)
        with self.assertRaisesRegex(PendingError, '连续三帧'):
            accounts.resolve_observations({1:[a, a, b]}, {})
        nearby = a.copy()
        nearby[:, 18:21] = 0  # 60% server + 40% * (2*24/84) = 0.82857...
        refs = {'old':dict(reference(a), has_unresolved_work=True)}
        with self.assertRaisesRegex(PendingError, '历史未决'):
            accounts.resolve_observations({1:[nearby]*3}, refs)

    def test_ambiguous_passing_names_block_and_weak_alternatives_are_excluded(self):
        a = glyph(0)
        refs = {'a':reference(a), 'other':reference(a)}
        self.assertEqual(cp.joint_identity_assignment({4:a}, refs),
                         ({}, {4:{'a':1., 'other':1.}}, 0.))
        weakened = a.copy()
        weakened[:, 18:20] = 0
        refs['other'] = reference(weakened)
        self.assertEqual(cp.joint_identity_assignment({4:a}, refs),
                         ({4:'a'}, {4:{'a':1., 'other':.9}}, 1.))

    def test_empty_or_short_observation_never_manufactures_an_identity(self):
        refs = {'a':reference(glyph(0))}
        self.assertEqual(cp.joint_identity_assignment({1:glyph(0)*0}, refs), ({}, {}, 0.))
        self.assertEqual(cp.joint_identity_assignment({1:glyph(0), 2:glyph(0)}, refs), ({}, {}, 0.))
        self.assertEqual(accounts.resolve_observations({}, refs), ({}, refs))

    def test_top_two_order_includes_equal_scores_and_respects_the_optional_floor(self):
        names = ['a','b','c']
        rows = [{'a':1., 'b':1., 'c':.5}, {'a':.5, 'b':.5, 'c':.92}]
        self.assertEqual(cp.best_two_assignments(rows, names, minimum=.92),
                         ((1.92, (1,2)), (1.92, (0,2))))
        self.assertEqual(cp.best_two_assignments(rows, names, minimum=.93), ())
        self.assertEqual(cp.best_two_assignments([{'a':.5,'b':-.5}], ['a','b']),
                         ((.5, (0,)), (-.5, (1,))))
        self.assertEqual(cp.best_two_assignments([], names), ((0., ()),))

    def test_corrupt_and_unhashable_glyph_cannot_bypass_checkpoint_validation(self):
        mask = glyph(0)
        record = dict(reference(mask), mask=['not an encoded bitmap'])
        with self.assertRaises(cp.CheckpointError):
            cp.identity_mask_scores(mask, {'bad':record})
        self.assertEqual(cp.identity_mask_scores(None, {}), {})

    def test_qualified_lookalike_can_enroll_only_for_the_unoccupied_tab(self):
        original = glyph(0)
        nearby = original.copy()
        nearby[:, 18] = 0
        ids = iter(('new',))
        mapping, refs = accounts.resolve_observations({1:[original]*3, 5:[nearby]*3},
                {'old':reference(original)}, id_factory=lambda:next(ids))
        self.assertEqual(mapping, {1:'old', 5:'new'})
        self.assertEqual(refs['new']['mask'], cp.encode_mask(nearby))

    def test_tied_columns_keep_two_best_assignments_without_exhaustive_search(self):
        class Score(float):
            additions = 0

            def __add__(self, other):
                Score.additions += 1
                return super().__add__(other)

        names = list(range(16))
        rows = [dict.fromkeys(names, Score(1.)) for _ in range(4)]
        self.assertEqual(cp.best_two_assignments(rows, names),
                         ((4., (15,14,13,12)), (4., (15,14,13,11))))
        self.assertLess(Score.additions, 1000)

    def test_clear_winner_at_start_of_each_row_does_not_expand_all_weaker_aliases(self):
        class Score(float):
            additions = 0

            def __add__(self, other):
                Score.additions += 1
                return super().__add__(other)

        names = list(range(18))
        rows = [{i: Score(1. if j == i else .96 - .001*i) for i in names} for j in range(5)]
        result = cp.best_two_assignments(rows, names)
        self.assertEqual(result[0], (5., (0, 1, 2, 3, 4)))
        self.assertAlmostEqual(result[1][0], 4.955)
        self.assertLess(Score.additions, 1500)

    def test_smaller_column_can_still_win_when_its_score_is_higher(self):
        names = list(range(12))
        rows = [dict.fromkeys(names, .94) for _ in range(2)]
        rows[0][0] = 1.
        self.assertEqual(cp.best_two_assignments(rows, names, minimum=.92),
                         ((1.94, (0,11)), (1.94, (0,10))))

    def test_mutable_encoded_bitmap_is_read_again_when_changed(self):
        current = glyph(0)
        data = bytearray(cp.encode_mask(current), 'ascii')
        refs = {'role': dict(reference(current), mask=data)}
        self.assertEqual(cp.identity_mask_scores(current, refs), {'role':1.})
        data[:] = cp.encode_mask(glyph(1)).encode('ascii')
        self.assertEqual(cp.identity_mask_scores(current, refs), {'role':.6})

    def test_missing_runtime_config_never_allows_cross_tab_observation(self):
        from types import SimpleNamespace
        from PIL import Image
        scheduler = SimpleNamespace(capture=lambda: Image.new('L', (12, 12)))
        with (patch('hyol_quiz.result_visible', return_value=True),
              patch.object(accounts, 'collect_current_identity', return_value=([glyph(0)]*3, None)),
              patch.object(accounts, 'register_observations', side_effect=PendingError('ambiguous')),
              patch.object(accounts, 'observe_accounts', side_effect=AssertionError('cross-tab'))):
            with self.assertRaisesRegex(PendingError, 'ambiguous'):
                accounts.bind_visible_identity(scheduler, SimpleNamespace(index=1))


class HiddenRoleTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock
        from PIL import Image
        from hyol_run_context import RunContext
        from hyol_scheduler import Account
        self.ctx = RunContext(Path('.'), Path('.'), identifier='offline')
        self.frame = Image.new('RGB', (320, 160))
        self.account = Account(1, 'a', 180)
        self.ctx.binding = dict(centers=(180,), mapping={1: 'a'}, frames={1: self.frame}, refs={})
        self.ctx.layout_matches = lambda _: True
        self.s = SimpleNamespace(
            _bound_role_verified=Mock(return_value=(False, {}, False)), templates=None,
            state=SimpleNamespace(aliases={}), available_account_names={'a'}, by_name={'a': self.account},
            check_stop=Mock(), capture=Mock(return_value=self.frame), offline_dialog_visible=lambda _:False,
            healthy=lambda _:False, _generic_active_tab_x=lambda _:180, event=Mock(),
            wait_interruptible=Mock(), save_raw_evidence=Mock(return_value='offline'),
            _combat_ready_visible=lambda *a:False)
        self.ctx.loading_scene_visible = Mock(return_value=True)

    def test_loading_cannot_overrule_a_visible_team_role(self):
        self.s._bound_role_verified.return_value = False, {'other': 1.}, True
        with patch.object(cp, 'current_identity_mask', return_value=np.zeros((32, 145), np.uint8)):
            with self.assertRaises(PendingError):
                self.ctx.select(self.s, self.account, allow_transition=True)
        self.assertEqual(self.s.capture.call_count, 3)
        self.s.event.assert_not_called()
        self.ctx.loading_scene_visible.assert_not_called()

    def test_observation_known_hidden_role_checked_once_for_all_modes(self):
        page = self.ctx.select(self.s, self.account, combat_mode='arena', allow_transition=True, allow_hidden=True)
        self.assertIs(page, self.frame)
        self.s._bound_role_verified.assert_called_once_with(self.account, self.frame)
        self.s.event.assert_called_once_with('account_observation_bound', self.account,
                                             content_authorized=False, phase='map_loading')

    def test_unbound_or_generic_scheduler_still_needs_a_hidden_strip_and_matching_title(self):
        self.s._bound_role_verified.return_value = True, {}, False
        with patch.object(cp, 'current_identity_mask', return_value=glyph(0)):
            self.assertFalse(self.ctx.hidden_identity_observation(self.s, self.account, self.frame))
            del self.s._bound_role_verified
            self.assertFalse(self.ctx.hidden_identity_observation(self.s, self.account, self.frame))
        wrong = self.frame.copy()
        wrong.paste('white', (132, 5, 204, 30))
        with patch.object(cp, 'current_identity_mask', return_value=glyph(0)*0):
            self.assertFalse(self.ctx.hidden_identity_observation(self.s, self.account, wrong))


class EnrolledMaskTests(unittest.TestCase):
    def test_in_place_replacement_with_identical_metadata_cannot_bind_old_role(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from PIL import Image
        import hyol_scheduler as hs
        path = Path(self.enterContext(TemporaryDirectory())) / 'a.bmp'
        s = object.__new__(hs.Scheduler)
        s.templates = None
        s.accounts = [SimpleNamespace(name='a', identity_path=path)]
        frame = Image.new('L', (145, 32))
        frame.paste(255, (0, 13, 10, 30))
        frame.paste(255, (60, 13, 90, 30))
        frame.save(path)
        stamp = path.stat()
        current = hs.identity_text_mask(frame)
        with patch.object(cp, 'current_identity_mask', return_value=current):
            self.assertEqual(s.identity_scores(frame), {'a': 1.0})
            frame.paste(0, (60, 13, 90, 30))
            frame.paste(255, (100, 13, 130, 30))
            frame.save(path)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            ref = hs.identity_text_mask(frame)
            self.assertEqual(s.identity_scores(frame), {'a': .6 + .4*hs.mask_f1(ref, current)})
            path.unlink()
            self.assertEqual(s.identity_scores(frame), {'a': -1.0})

    def test_packed_overlap_is_exact_for_both_role_weighting_rules(self):
        import hyol_scheduler as hs
        from hyol_vision import pack_mask, packed_f1
        rng = np.random.default_rng(744)
        for shape in [(32, 145), (20, 18), (32, 127), (10, 0)]:
            ref = rng.integers(0, 2, shape, dtype=np.uint8)
            for cap in [2, 100]:
                cur = rng.integers(0, cap, shape, dtype=np.uint8)
                for sl in [slice(None), slice(18), slice(18, None)]:
                    a, b = ref[:, sl], cur[:, sl]
                    self.assertEqual(packed_f1(pack_mask(a), pack_mask(b)), hs.mask_f1(a, b))
                self.assertEqual(packed_f1(pack_mask(ref[:-1]), pack_mask(cur)), 0.)
