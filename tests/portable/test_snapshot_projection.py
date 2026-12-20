"""Exercise plain-data snapshots only. Never initialize a controller or webview."""
from threading import RLock
from types import SimpleNamespace
import unittest

from hyol_desktop_bridge import DesktopBridge, RunRequest


def reader_stub():
    bridge = object.__new__(DesktopBridge)
    bridge._lock = RLock()
    bridge._controller = SimpleNamespace(busy=True)
    bridge._timer = SimpleNamespace(snapshot=lambda: {})
    bridge._journal = SimpleNamespace(base='', warning='')
    bridge._queue_refresh = lambda: None
    bridge._request = RunRequest(mode='multi', account_count=2, tasks=('mail',), final_managed=False)
    bridge._day, bridge._run_id, bridge._status = '2026-11-01', 'test', 'stopped'
    bridge._started = bridge._updated = bridge._detail = bridge._operation = bridge._close_notice = ''
    bridge._last_check = bridge._leaders = None
    bridge._bindings = {}
    bridge._slot_health = {2: dict(status='offline', reason='连接中断')}
    bridge._warnings = []
    bridge._logs = [dict(id=3), dict(id=1)]
    bridge._debug_logs = [dict(id=2)]
    bridge._extras = {('a', 'mail'): dict(details=[dict(x=9)])}
    events = [dict(slot=i) for i in range(100)]
    bridge._rows = [
        dict(index=1, account='a', health='已绑定', tasks=dict(
            mail=dict(status='running', events=events, evidence_paths=['p.png'], nested={'k': [0]}),
            arena=dict(status='done'))),
        dict(index=2, account=None, health='原状态', tasks={})]
    return bridge


class SnapshotProjectionTests(unittest.TestCase):
    def test_state_is_detached_and_does_not_change_rows(self):
        bridge = reader_stub()
        state = bridge.get_state()['snapshot']
        first, second = state['accounts']
        mail = first['tasks']['mail']
        self.assertEqual(list(first['tasks']), ['mail'])
        self.assertEqual([row['slot'] for row in mail['events']], [96, 97, 98, 99])
        self.assertEqual([row['id'] for row in state['logs']], [1, 2, 3])
        self.assertEqual(mail['status'], 'pending')
        self.assertEqual(second['tasks']['mail']['status'], 'offline')
        self.assertEqual(bridge._rows[1]['health'], '原状态')
        mail['nested']['k'].clear()
        mail['events'][0]['slot'] = -1
        mail['details'][0].clear()
        mail['evidence_paths'].clear()
        state['logs'][0].clear()
        again = bridge.get_state()['snapshot']['accounts'][0]['tasks']['mail']
        self.assertEqual(again['nested'], {'k': [0]})
        self.assertEqual(again['details'], [dict(x=9)])
        self.assertEqual(again['events'][0]['slot'], 96)
        self.assertEqual(again['evidence_paths'], ['p.png'])
        self.assertEqual(bridge._rows[0]['tasks']['mail']['status'], 'running')
        self.assertEqual(bridge._logs[1]['id'], 1)

    def test_refresh_publishes_complete_snapshots_and_discards_stale_runs(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        class Published(list):
            def __deepcopy__(self, memo):
                raise AssertionError('duplicated the entire read-only history under the lock')

        bridge = reader_stub()
        del bridge._queue_refresh
        bridge._root = Path(self.enterContext(TemporaryDirectory()))
        bridge._closed, bridge._reader_thread, bridge._generation = False, None, 1
        pending = []
        def worker(*, target, **kwargs):
            return SimpleNamespace(start=lambda: pending.append(target))
        self.enterContext(patch('hyol_desktop_bridge.threading', SimpleNamespace(Thread=worker)))
        data = Published(bridge._rows)
        bridge._reader = SimpleNamespace(load=lambda *args: dict(rows=data))
        bridge._rows, bridge._next_read = [], 0
        bridge._queue_refresh()
        bridge._generation += 1
        pending.pop()()
        self.assertEqual(bridge._rows, [])
        bridge._next_read = 0
        bridge._queue_refresh()
        pending.pop()()
        self.assertEqual(bridge.get_state()['snapshot']['accounts'][0]['account'], 'a')
        self.assertEqual(data[1]['health'], '原状态')
        bridge._timer.stop = bridge._journal.close = bridge._reader.close = lambda: None
        bridge._close()
        self.assertEqual(len(data), 2)

    def test_unselected_tasks_and_discarded_events_are_not_copied(self):
        class Discarded(dict):
            def __deepcopy__(self, memo):
                raise AssertionError('copied hidden data')
        bridge = reader_stub()
        tasks = bridge._rows[0]['tasks']
        tasks['arena'] = Discarded()
        tasks['mail']['events'][0] = Discarded()
        result = bridge.get_state()['snapshot']['accounts'][0]['tasks']['mail']
        self.assertEqual(len(result['events']), 4)
