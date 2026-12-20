"""Offline work bounds and replay parity for the read-only progress panel."""
import hashlib
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import hyol_task_progress as progress


DAY = '2026-10-01'
RUN = '20261001_local'


def lines(*events):
    return ''.join(json.dumps(event) + '\n' for event in events).encode()


class ProgressRefreshTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.logs = self.root / 'logs'
        self.logs.mkdir()
        self.log = self.logs / ('HYOL_Scheduler_' + RUN + '.jsonl')
        self.reader = progress.ProgressReader(self.root, log_roots=[self.logs])
        self.addCleanup(self.reader.close)
        self.event = dict(ts='01', run_id=RUN, event='account_bound', account='a', tab_index=1)

    def ledger(self, name, actions, scope=None):
        path = self.root / 'state'
        if scope:
            path = path / 'runs' / scope
        path = path / DAY
        path.mkdir(parents=True, exist_ok=True)
        stem = 'account_' + hashlib.sha256(name.encode()).hexdigest()[:10]
        (path / (stem + '.json')).write_text(json.dumps(dict(account=name, actions=actions)))
        (path / (stem + '_tasks.json')).write_text('{"mail":{"status":"new"}}')

    def test_actions_are_grouped_once_without_crossing_accounts_or_views(self):
        self.log.write_bytes(lines(self.event, dict(self.event, account='b', tab_index=3)))
        actions = {key: {'status': 'done'} for key in (
            'arena_attempt_victory_1', 'daily_mail_claim', 'mail_reward_result_confirm_1',
            'mail_defeat_3', 'unknown_claim', 'arena_3v3_reward')}
        actions.update(start_managed={'status': 'pending'}, ignored=None,
                       daily_training_record_x={'status': 'pending'})
        self.ledger('a', actions)
        self.ledger('b', {'mail_x': {'status': 'pending'}}, RUN)
        def files():
            return {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}

        before = files()
        daily = self.reader.load(DAY)
        self.assertEqual([row['account'] for row in daily['rows']], ['a', None, 'b'])
        tasks = daily['rows'][0]['tasks']
        self.assertEqual(tasks['mail']['verified_claims'], ['daily_mail_claim', 'mail_reward_result_confirm_1'])
        self.assertEqual(tasks['mail']['verified_results'], ['mail_reward_result_confirm_1', 'mail_defeat_3'])
        self.assertEqual(tasks['managed']['pending_actions'], ['start_managed'])
        self.assertEqual(tasks['training_record']['status'], 'pending')
        self.assertEqual(tasks['arena']['verified_wins'], 1)
        self.assertEqual(tasks['arena']['verified_claims'], ['arena_3v3_reward'])
        with patch.object(progress, 'action_task', wraps=progress.action_task) as classify:
            self.assertEqual(daily, self.reader.load(DAY))
        run = self.reader.load(DAY, RUN)
        self.assertEqual(run['rows'][0]['tasks']['mail']['verified_claims'], [])
        self.assertEqual(run['rows'][2]['tasks']['mail']['pending_actions'], ['mail_x'])
        self.assertEqual(daily, self.reader.load(DAY))
        self.assertEqual(before, files())
        self.assertLessEqual(classify.call_count, len(actions))

    def test_unchanged_log_avoids_writes_but_still_detects_rewrites_and_partial_tail(self):
        self.log.write_bytes(lines(self.event))
        previous = self.reader.load(DAY)
        index = self.reader.index
        changes = index.connection.total_changes
        self.assertEqual(previous, self.reader.load(DAY))
        writes = index.connection.total_changes - changes
        stamp = self.log.stat().st_mtime_ns
        self.log.write_bytes(lines(dict(self.event, account='b')))
        os.utime(self.log, ns=(stamp, stamp))
        self.assertEqual(self.reader.load(DAY)['rows'][0]['account'], 'b')
        extra = lines(dict(self.event, ts='02', tab_index=2))
        with self.log.open('ab') as handle:
            handle.write(extra[:-4])
        for _ in range(2):
            self.assertTrue(self.reader.load(DAY)['warnings'])
        with self.log.open('ab') as handle:
            handle.write(extra[-4:])
        self.assertEqual([r['account'] for r in self.reader.load(DAY)['rows']], ['b', 'a'])
        self.assertEqual(index.records_decoded, 3)
        self.assertEqual(writes, 0)

    def replace_in_place(self, path, before, after):
        stamp = path.stat()
        original = path.read_bytes()
        updated = original.replace(before, after)
        self.assertNotEqual(original, updated)
        self.assertEqual(len(original), len(updated))
        path.write_bytes(updated)
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        if path.stat().st_ctime_ns == stamp.st_ctime_ns:
            self.skipTest('No change timestamp on this filesystem')

    def test_old_mail_receipt_does_not_override_recovery_or_conflict(self):
        self.log.write_bytes(lines(self.event))
        for scope in (None, RUN):
            self.ledger('a', {}, scope)
            folder = (self.root / 'state' / 'runs' / scope if scope else self.root / 'state') / DAY
            path = next(folder.glob('account_??????????.json'))
            tasks = path.with_name(path.stem + '_tasks.json')
            tasks.write_text(json.dumps({'mail':dict(status='done', task_completed=True, home_returned=True)}))
            for fields in (
                {'inventory_recovery':{'status':'pending'}},
                {'actions':{'mail_claim_all_network_1':{'status':'done','checkpoint_conflict':True}}},
                {'actions':{'mail_capacity_claim_ticket':None}},
                {'actions':{'mail_capacity_claim_ticket':{}}},
                {'actions':{'mail_claim_all':{'status':'broken'}}},
                {'actions':{'mail_claim_all_network_01':{'status':'done'}}},
                {'actions':{'mail_claim_all_network_4':{'status':'done'}}},
                {'inventory_recovery':{'phase':'requested'}},
                {'actions':{'mail_claim_all_network_1':{'status':'done'}}},
            ):
                with self.subTest(scope=scope, fields=fields):
                    path.write_text(json.dumps(dict(account='a', **fields)))
                    before = path.read_bytes(), tasks.read_bytes()
                    row = self.reader.load(DAY, scope)['rows'][0]['tasks']['mail']
                    ok = fields.get('actions',{}).get('mail_claim_all_network_1') == {'status':'done'}
                    self.assertEqual(row['status'], 'done' if ok else 'pending')
                    self.assertIs(row['task_completed'], ok)
                    if not ok:
                        self.assertEqual(row['verified_claims'], [])
                    self.assertEqual(before, (path.read_bytes(), tasks.read_bytes()))

    def test_restored_mtime_does_not_hide_in_place_ledger_edit(self):
        self.log.write_bytes(lines(self.event))
        self.ledger('a', {'mail_reward': {'status': 'pending'}})
        def pending():
            return self.reader.load(DAY)['rows'][0]['tasks']['mail']['pending_actions']
        self.assertEqual(pending(), ['mail_reward'])
        path = next((self.root / 'state' / DAY).glob('account_??????????.json'))
        self.replace_in_place(path, b'mail_reward', b'mail_photos')
        self.assertEqual(pending(), ['mail_photos'])

    def test_restored_mtime_does_not_hide_middle_of_log_edit(self):
        self.log.write_bytes(lines(dict(run_id=RUN, event='other', ts='00', pad='x' * 300),
                                   self.event, dict(run_id=RUN, event='other', ts='02', pad='x' * 100)))
        def account():
            return self.reader.load(DAY)['rows'][0]['account']
        self.assertEqual(account(), 'a')
        self.replace_in_place(self.log, b'account_bound", "account": "a"', b'account_bound", "account": "b"')
        self.assertEqual(account(), 'b')

    def test_action_index_expires_with_ledger_and_snapshots_do_not_share_lists(self):
        self.log.write_bytes(lines(self.event))
        self.ledger('a', {'mail_reward': {'status': 'pending'}, 'survival_battle_step_1': {'status': 'done'}})

        def mail():
            return self.reader.load(DAY)['rows'][0]['tasks']['mail']

        mail()['pending_actions'].clear()
        with patch.object(progress, 'action_task', wraps=progress.action_task) as classify, \
                patch.object(progress, '_confirmed_battles', create=True,
                             wraps=getattr(progress, '_confirmed_battles', None)) as verify:
            self.assertEqual(mail()['pending_actions'], ['mail_reward'])
        self.ledger('a', {'mail_claim': {'status': 'done'}})
        self.assertEqual(mail()['verified_claims'], ['mail_claim'])
        self.assertEqual(mail()['pending_actions'], [])
        classify.assert_not_called()
        verify.assert_not_called()

    def test_later_source_wins_then_rebuild_decodes_each_remaining_event_once(self):
        base = dict(self.event, ts='02', task='mail', event='mail_checked')
        self.log.write_bytes(lines(self.event, *(dict(base, target=str(i)) for i in range(110))))
        other = self.logs / 'HYOL_Scheduler_20261001_z.jsonl'
        other.write_bytes(lines(dict(base, target='107', detail='latest')))
        self.reader.load(DAY)
        with self.log.open('ab') as handle:
            handle.write(lines(dict(base, target='107', detail='earlier source')))

        def details():
            return self.reader.load(DAY)['rows'][0]['tasks']['mail']['events']

        self.assertEqual(details()[-1]['detail'], 'latest')
        other.unlink()
        with patch.object(json, 'loads', wraps=json.loads) as loads:
            result = details()
        self.assertEqual(len(result), 100)
        self.assertEqual([e['target'] for e in result[-3:]], ['108', '109', '107'])
        self.assertEqual(result[-1]['detail'], 'earlier source')
        self.assertLessEqual(loads.call_count, 111 + 2)  # One cursor and one decode per surviving key.

    def test_day_view_skips_action_history_and_run_view_keeps_battle_counts(self):
        event = dict(self.event, event='irreversible_committed')
        self.log.write_bytes(lines(self.event, *(dict(event, target='mail_' + str(i)) for i in range(100)),
                                   dict(event, target='survival_battle_step_1')))
        self.reader.load(DAY)
        with patch.object(json, 'loads', wraps=json.loads) as loads:
            row = self.reader.load(DAY)['rows'][0]
        self.assertEqual(row['tasks']['survival']['verified_battles'], 0)
        run = self.reader.load(DAY, RUN)
        self.assertEqual(run['rows'][0]['tasks']['survival']['verified_battles'], 1)
        self.assertLessEqual(loads.call_count, 1)

    def test_done_arena_request_must_agree_with_its_own_receipts(self):
        self.log.write_bytes(lines(self.event))
        done = dict(status='done', task_completed=True, home_returned=True)
        actions = {'arena_attempt_victory_1': done}
        request = dict(status='done', target=1, target_mode='wins')
        for extra, valid in (({}, True), ({'target':2}, False), (dict(target_mode='tickets'), False),
                              (dict(tickets_exhausted=True), True), (dict(ticket_count_at_completion=0), True),
                              (dict(ticket_count_at_completion=False), False), (dict(ticket_count_at_completion=2), False)):
            request.update(extra)
            for scope in (None, RUN):
                self.ledger('a', actions, scope)
                root = self.root / 'state'
                if scope:
                    root = root / 'runs' / scope
                (root / (DAY+'.json')).write_text(json.dumps(dict(arena_requests=dict(a=request))))
                next((root / DAY).glob('*_tasks.json')).write_text(json.dumps(dict(arena=done)))
                rec = self.reader.load(DAY, scope)['rows'][0]['tasks']['arena']
                with self.subTest(scope=scope, request=request.copy()):
                    self.assertEqual(rec['status'], 'done' if valid else 'pending')
                    self.assertIs(rec['task_completed'], valid)

    def test_overturned_arena_result_only_revokes_the_matching_round(self):
        win = dict(self.event, ts='02', event='arena_victory_confirmed', index=1)
        self.log.write_bytes(lines(self.event,win,dict(win,ts='03',index=2)))
        def wins(*args):
            return self.reader.load(DAY,*args)['rows'][0]['tasks']['arena']['verified_wins']
        self.assertEqual(wins(RUN),2)
        loss = dict(win,ts='04',event='arena_defeat_confirmed',variant='rank_down')
        with self.log.open('ab') as handle:
            handle.write(lines(loss,dict(loss,ts='05'),dict(loss,account='b',index=2,tab_index=2,ts='06')))
        self.assertEqual(wins(RUN),1)
        actions = {key:dict(status='done') for key in
                   ('arena_attempt_victory_1','arena_rankdown_confirm_1','arena_attempt_victory_2')}
        self.ledger('a',actions)
        self.assertEqual(wins(),1)
        with self.log.open('ab') as handle:
            handle.write(lines(dict(loss,ts='07',event='arena_defeat_recovered',index=2)))
        self.assertEqual(wins(RUN),0)
        self.assertEqual(wins(),1)
        self.log.write_bytes(lines(self.event,win))
        self.assertEqual(wins(RUN),1)

    def test_run_counters_refresh_on_append_and_truncation(self):
        battle = dict(self.event, ts='02', event='irreversible_committed', target='survival_battle_step_1')
        win = dict(self.event, ts='03', event='arena_victory_confirmed', index=1)
        self.log.write_bytes(lines(self.event, battle, win))

        def counts():
            tasks = self.reader.load(DAY, RUN)['rows'][0]['tasks']
            return tasks['survival']['verified_battles'], tasks['arena']['verified_wins']

        self.assertEqual(counts(), (1, 1))
        with patch.object(self.reader.index, 'survival_events', wraps=self.reader.index.survival_events) as replay:
            self.assertEqual(counts(), (1, 1))
        with self.log.open('ab') as handle:
            handle.write(lines(dict(battle, ts='04', target='survival_battle_step_2'),
                               dict(win, ts='05', index=2), dict(win, ts='06', index=2)))
        self.assertEqual(counts(), (2, 2))
        self.log.write_bytes(lines(self.event))
        self.assertEqual(counts(), (0, 0))
        replay.assert_not_called()

    def test_unavailable_index_and_failed_writes_never_publish_partial_results(self):
        self.log.write_bytes(lines(self.event))
        with patch.object(progress, 'ProgressLogIndex', side_effect=OSError('locked')):
            unavailable = self.reader.load(DAY)
        self.assertEqual(unavailable['rows'], [])
        self.assertIn('locked', unavailable['warnings'][0])
        good = self.reader.load(DAY)
        self.reader.index.connection.execute("""CREATE TRIGGER fail BEFORE INSERT ON events
            WHEN NEW.account='c' BEGIN SELECT RAISE(ABORT, 'full'); END""")
        with self.log.open('ab') as handle:
            handle.write(lines(dict(self.event, ts='02', account='b'), dict(self.event, ts='03', account='c')))
        degraded = self.reader.load(DAY)
        self.assertEqual(good['rows'], degraded['rows'])
        self.assertIn('full', degraded['warnings'][0])
        self.assertEqual(self.reader.load(DAY)['rows'][0]['account'], 'c')

    def test_longer_replacement_with_identical_first_and_last_bytes_is_not_an_append(self):
        first = dict(run_id=RUN, ts='00', event='note', filler='z' * 400)
        last = dict(first, ts='02')
        self.log.write_bytes(lines(first, self.event, last))
        self.assertEqual(self.reader.load(DAY)['rows'][0]['account'], 'a')
        self.log.write_bytes(lines(first, dict(self.event, account='b'), last, dict(last, ts='03')))
        result = self.reader.load(DAY)
        self.assertEqual(result['rows'][0]['account'], 'b')
        before = self.reader.index.records_decoded
        with self.log.open('ab') as stream:
            stream.write(lines(dict(self.event, account='c', ts='04')))
        self.assertEqual(self.reader.load(DAY)['rows'][0]['account'], 'c')
        self.assertEqual(self.reader.index.records_decoded - before, 1)

    def test_extending_an_unterminated_record_rechecks_the_whole_line(self):
        first = lines(self.event).rstrip()
        self.log.write_bytes(first)
        self.assertEqual(self.reader.load(DAY)['rows'][0]['account'], 'a')
        with self.log.open('ab') as stream:
            stream.write(lines(dict(self.event, ts='02', account='b')))
        invalid = self.reader.load(DAY)
        self.assertTrue(invalid['warnings'])
        self.assertFalse(invalid['rows'])
        self.log.write_bytes(first + b'\n' + lines(dict(self.event, ts='02', account='b')))
        self.assertEqual(self.reader.load(DAY)['rows'][0]['account'], 'b')

    def test_content_fallback_handles_filesystems_without_change_time(self):
        import hyol_progress_index as log_index
        self.enterContext(patch.object(log_index, 'change_time', return_value=None))
        self.enterContext(patch.object(progress, 'change_time', return_value=None))
        self.log.write_bytes(lines(self.event))
        self.ledger('a', {'mail_claim': {'status': 'pending'}})
        first = self.reader.load(DAY)
        self.assertEqual(self.reader.load(DAY), first)
        actions = first['rows'][0]['tasks']['mail']['pending_actions']
        self.assertEqual(actions, ['mail_claim'])
        path = next((self.root / 'state' / DAY).glob('account_??????????.json'))
        for p, old, new in [(path, b'mail_claim', b'mail_other'), (self.log, b'"a"', b'"b"')]:
            original = p.stat()
            p.write_bytes(p.read_bytes().replace(old, new))
            os.utime(p, ns=(original.st_atime_ns, original.st_mtime_ns))
            row = self.reader.load(DAY)['rows'][0]
            if p == path:
                self.assertEqual(row['tasks']['mail']['pending_actions'], ['mail_other'])
            else:
                self.assertEqual(row['account'], 'b')

    def test_simultaneous_events_use_file_order_even_after_late_append(self):
        other = self.logs / 'HYOL_Scheduler_20261001_z.jsonl'
        self.log.write_bytes(lines(dict(self.event, ts='00')))
        other.write_bytes(lines(dict(self.event, account='b')))
        self.assertEqual(self.reader.load(DAY)['rows'][0]['account'], 'b')
        with self.log.open('ab') as stream:
            stream.write(lines(dict(self.event, account='c')))
        warm = self.reader.load(DAY)
        cold = progress.ProgressReader(self.root, log_roots=[self.logs])
        self.addCleanup(cold.close)
        self.assertEqual(warm, cold.load(DAY))
        self.assertEqual(warm['rows'][0]['account'], 'b')

    def test_unchanged_run_ages_after_thirty_seconds_and_refreshes_detail_lists(self):
        start = datetime.fromisoformat(DAY + 'T00:00:00+00:00')
        event = dict(self.event, ts=start.isoformat(), task='mail', event='daily_task_started',
                     evidence='mail.png')
        self.log.write_bytes(lines(event))
        clock = self.enterContext(patch.object(progress, 'datetime', wraps=datetime))
        clock.now.return_value = start + timedelta(seconds=30)
        first = self.reader.load(DAY, RUN)['rows'][0]['tasks']['mail']
        self.assertEqual(first['status'], 'running')
        first['events'].clear()
        first['evidence_paths'].clear()
        clock.now.return_value += timedelta(microseconds=1)
        later = self.reader.load(DAY, RUN)['rows'][0]['tasks']['mail']
        self.assertEqual(later['status'], 'pending')
        self.assertIn('运行已停止', later['last_error'])
        self.assertEqual(later['events'], [event])
        self.assertEqual(later['evidence_paths'], ['mail.png'])

    def test_content_verification_budget_preserves_last_valid_actions_on_bad_write(self):
        import hyol_progress_index as log_index
        self.enterContext(patch.object(log_index, 'change_time', return_value=None))
        self.enterContext(patch.object(progress, 'change_time', return_value=None))
        self.log.write_bytes(lines(self.event))
        self.ledger('a', {'mail_claim': {'status': 'pending'}})
        self.reader.max_cache_entries = 2
        self.reader.max_cache_bytes = 128
        good = self.reader.load(DAY)
        self.assertEqual(self.reader.load(DAY), good)
        path = next((self.root / 'state' / DAY).glob('account_??????????.json'))
        path.write_bytes(b'{"actions":')
        broken = self.reader.load(DAY)
        self.assertTrue(broken['warnings'])
        self.assertEqual(broken['rows'], good['rows'])
        self.assertEqual(broken['rows'][0]['tasks']['mail']['pending_actions'], ['mail_claim'])
        self.assertLessEqual(self.reader.cache_bytes, self.reader.max_cache_bytes)

    def test_duplicate_can_move_past_a_tied_event_without_being_counted_twice(self):
        self.log.write_bytes(lines(self.event, dict(self.event, account='b')))
        self.assertEqual(self.reader.load(DAY)['rows'][0]['account'], 'b')
        with self.log.open('ab') as stream:
            stream.write(lines(self.event))
        self.assertEqual(self.reader.load(DAY)['rows'][0]['account'], 'a')
        self.assertEqual(self.reader.index.connection.execute('SELECT count(*) FROM events').fetchone()[0], 2)

    def test_malformed_nested_record_keeps_pending_actions_until_repaired(self):
        self.log.write_bytes(lines(self.event))
        self.ledger('a', {'mail_claim': {'status': 'pending'}})
        good = self.reader.load(DAY)
        base = self.reader.state
        tasks = next((base / DAY).glob('*_tasks.json'))
        for path, bad in ((tasks, {'mail': {'daily_observation': None}}),
                          (base / (DAY + '.json'), {'tab_map': []})):
            original = path.read_bytes() if path.exists() else b'{}'
            path.write_text(json.dumps(bad))
            stale = self.reader.load(DAY)
            self.assertEqual(stale['rows'], good['rows'])
            self.assertTrue(stale['warnings'])
            self.assertEqual(json.loads(path.read_bytes()), bad)
            path.write_bytes(original)
            self.assertEqual(self.reader.load(DAY)['warnings'], [])

    def test_invalid_binding_fields_cannot_replace_latest_snapshot(self):
        self.log.write_bytes(lines(self.event))
        original = self.reader.load(DAY)
        for fields in (dict(tab_index=True), dict(event=None),
                       dict(event='multi_solo_tabs_counted', count=7)):
            with self.subTest(fields=fields):
                bad = dict(self.event, ts='02', account='b', **fields)
                self.log.write_bytes(lines(self.event, bad))
                degraded = self.reader.load(DAY)
                self.assertEqual(degraded['rows'], original['rows'])
                self.assertTrue(degraded['warnings'])
                self.log.write_bytes(lines(self.event))
                self.assertEqual(self.reader.load(DAY)['warnings'], [])

    def test_invalid_account_count_in_ledger_cannot_expand_view(self):
        self.log.write_bytes(lines(self.event))
        original = self.reader.load(DAY)
        root = self.reader.state
        root.mkdir(exist_ok=True)
        status = root / 'multi_solo_latest.json'
        status.write_text(json.dumps(dict(updated_at=DAY, tab_count=7)))
        degraded = self.reader.load(DAY)
        self.assertEqual(degraded['rows'], original['rows'])
        self.assertTrue(degraded['warnings'])
        status.write_text(json.dumps(dict(updated_at=DAY, tab_count=2)))
        self.assertEqual(len(self.reader.load(DAY)['rows']), 2)

    def test_failed_file_sync_cannot_publish_the_first_half_of_an_append(self):
        self.log.write_bytes(lines(self.event))
        good = self.reader.load(DAY)
        for bad in (dict(self.event, ts='03', oversized='x' * 400),
                    dict(self.event, ts='03', event='multi_solo_tabs_counted', count='invalid')):
            with self.subTest(bad=bad['event']), patch('hyol_progress_index.MAX_LINE_BYTES', 250):
                self.log.write_bytes(lines(self.event, dict(self.event, ts='02', account='b'), bad))
                partial = self.reader.load(DAY)
                self.assertTrue(partial['warnings'])
                self.assertEqual(partial['rows'], good['rows'])
                self.assertIsNone(self.reader.index)
        self.log.write_bytes(lines(self.event, dict(self.event, ts='02', account='b')))
        self.assertEqual(self.reader.load(DAY)['rows'][0]['account'], 'b')

    def test_bad_line_warning_survives_fast_refresh_until_source_is_fixed(self):
        self.log.write_bytes(lines(self.event) + b'invalid\n')
        first = self.reader.load(DAY)
        self.assertIn('日志行无法解析', first['warnings'][0])
        before = self.reader.index.bytes_read
        self.assertEqual(first, self.reader.load(DAY))
        self.assertEqual(before, self.reader.index.bytes_read)
        with self.log.open('ab') as stream:
            stream.write(lines(dict(self.event, ts='02')))
        self.assertEqual(self.reader.load(DAY)['warnings'], first['warnings'])
        self.log.write_bytes(lines(self.event))
        self.assertEqual(self.reader.load(DAY)['warnings'], [])

    def test_invalid_action_shape_never_drops_pending_actions(self):
        self.log.write_bytes(lines(self.event))
        self.ledger('a', {'mail_claim': {'status': 'pending'}})
        good = self.reader.load(DAY)
        self.ledger('a', [])
        invalid = self.reader.load(DAY)
        self.assertTrue(invalid['warnings'])
        self.assertEqual(invalid['rows'], good['rows'])
        self.ledger('a', {'mail_claim': {'status': 'done'}})
        self.assertEqual(self.reader.load(DAY)['rows'][0]['tasks']['mail']['verified_claims'], ['mail_claim'])

    def test_archive_and_current_round_have_separate_evidence_and_dates(self):
        def battle(number, stamp):
            return {key: dict(status='done', updated_at=stamp) for key in
                    (f'survival_battle_step_{number}', f'survival_battle_step_{number}_start',
                     f'survival_result_confirm_{number}')}
        old = battle(1, '2026-09-30')
        current = {**battle(2, DAY), **battle(3, DAY), 'survival_second_run_started': {'status': 'done'}}
        archive = dict(self.event, event='survival_first_run_archived', actions=old)
        ledger = dict(actions=current, survival_round_archives={'first': archive, 'duplicate': archive},
                      survival_reward_observations={'run_1': dict(claimed=True, origin='actual'),
                                                    'run_2': dict(claimed=True, origin='reconciled')})
        self.assertEqual(progress.survival_battle_counts([archive], 'a', DAY, current)['verified_battles'], 2)
        self.assertEqual(progress.survival_execution_counts(ledger),
                         dict(completed=2, verified_battles=3, actual_reward_claims=1,
                              reconciled_reward_claims=1, preexisting_reward_rounds=0,
                              observed_complete_rounds=2))
