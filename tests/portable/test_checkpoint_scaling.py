"""Cross-day ledger semantics, using only temporary and synthetic records."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import hyol_checkpoints as cp


class CheckpointScalingTests(unittest.TestCase):
    def test_shared_action_family_is_scanned_once_without_losing_intents(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            prior = root/'2026-01-02'/'one.json'
            prior.parent.mkdir()
            actions = {f'arena_battle_{i}_network_1': {'status': 'pending'} for i in range(30)}
            actions.update(arena_claim={'status': 'done'}, daily_arena_first={'status': 'done'},
                           unrelated={'status': 'done'}, arena_present={'status': 'done'},
                           other_network_4={'status': 'pending'}, other_stage={'status': 'done'})
            prior.write_text(json.dumps(dict(account='one', actions=actions,
                    network_retries={'other': {'attempts': 4}, 'unrelated': {'attempts': 1}})), 'utf-8')
            state = SimpleNamespace(day='2026-01-03', directory=root, global_state={},
                        account_paths={'one':root/'2026-01-03'/'one.json'},
                        accounts={'one':{'actions': {'arena_present': {'status': 'pending'}}}})
            with patch.object(cp, 'action_family', wraps=cp.action_family) as lookup:
                cp.restore_actions(state)
            account = state.accounts['one']
            restored = account['actions']
            self.assertEqual(set(restored), set(actions) - {'unrelated'})
            self.assertEqual(restored['arena_present'], {'status':'pending'})
            self.assertEqual(restored['daily_arena_first']['continuation_context'], '2026-01-02')
            self.assertEqual(restored['other_stage']['continuation_context'], '2026-01-02')
            self.assertEqual(restored['arena_battle_29_network_1']['origin']['path'], str(prior))
            self.assertEqual(account['network_retries'], {'other':{'attempts':4,'source_day':'2026-01-02'}})
            self.assertLessEqual(lookup.call_count, len(actions))

    def test_context_removal_requires_exact_content_and_same_day(self):
        row = {'status':'done', 'proof':{'score':[2, 'a']}}
        origin = dict(row, origin={'path':str(Path('ledger')/'2026-01-02'/'one.json')})
        copy = dict(row, continuation_context='2026-01-02')
        other = dict(copy, continuation_context='2026-01-01')
        different = dict(copy, proof={'score':[2, 'b']})
        self.assertEqual(cp.dedupe_action_context([copy, other, different, origin, row]),
                         [other, different, origin, row])
        self.assertEqual(cp.dedupe_action_context([copy, copy]), [copy, copy])

    def test_many_unrelated_days_do_not_resolve_paths_pairwise(self):
        days = [f'2026-01-{day:02d}' for day in range(1, 29)]
        originals = [dict(status='pending', origin={'path':str(Path('ledger')/day/'x.json')})
                     for day in days]
        contexts = [dict(status='done', continuation_context=day) for day in days]
        with patch.object(cp, 'Path', wraps=Path) as paths:
            self.assertEqual(cp.dedupe_action_context(originals+contexts), originals+contexts)
        self.assertLessEqual(paths.call_count, len(originals))

    def test_unrecognized_context_is_retained_as_evidence(self):
        row = {'status':'pending', 'continuation_context':['wrong type']}
        source = {'status':'pending', 'origin':{'path':'ledger/2026-01-02/x.json'}}
        self.assertEqual(cp.dedupe_action_context([row, source]), [row, source])

    def test_restore_resolves_one_path_once_and_keeps_conflicts_and_overlap_order(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            path = home/'2026-01-01'/'one.json'
            path.parent.mkdir()
            actions = {f'special_{i}_network_1': {'status':'pending'} for i in range(40)}
            actions.update(special_1_ok={'status':'done'}, special_10_ok={'status':'done'},
                           extra={'status':'done'}, special_2_ok={'status':'done'})
            actions['special_6_network_1']['checkpoint_conflict'] = [{'status':'pending', 'origin':{'token':'other'}}]
            path.write_text(json.dumps(dict(account='one', actions=actions)), 'utf8')
            state = SimpleNamespace(day='2026-01-02', directory=home, global_state={},
                account_paths={'one':home/'2026-01-02'/'one.json'}, accounts={'one':{}})
            resolve = Path.resolve
            with patch.object(Path, 'resolve', autospec=True, side_effect=resolve) as resolved:
                cp.restore_actions(state)
                self.assertLessEqual(resolved.call_count, 1)
            restored = state.accounts['one']['actions']
            self.assertEqual(list(restored)[:6], ['special_0_network_1', 'special_1_ok', 'special_10_ok',
                             'special_1_network_1', 'special_2_ok', 'special_2_network_1'])
            self.assertNotIn('extra', restored)
            self.assertEqual(restored['special_6_network_1']['checkpoint_conflict'][0]['origin']['token'], 'other')
            for key, row in actions.items():
                if row['status'] == 'pending':
                    self.assertEqual(restored[key]['origin']['token'], cp.source_token(path, key, row))
