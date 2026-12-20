"""A native poll may skip the task payload only when its view is unchanged."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import hyol_desktop_bridge as bridge


class ClockUpdates(TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        self.controller = SimpleNamespace(busy=True, identifier='run', stop=lambda:True)
        self.ui = ui = bridge.DesktopBridge(home, controller_factory=lambda *args:self.controller,
                                           reader_factory=lambda root:SimpleNamespace())
        ui._run_id, ui._request = 'run', bridge.RunRequest(mode='multi', tasks=('mail',))
        ui._status = 'running'
        ui._timer.clock = lambda:42.
        ui._timer.since = 40.
        ui._queue_refresh = Mock()

    def test_trio_uses_only_selected_slots_even_while_the_progress_file_is_late(self):
        ui = self.ui
        ui._request = bridge.RunRequest(mode='team_then_multi', team_tasks=('arena_3v3',),
                                       preformed_trio=(6,2,4), tasks=(), final_managed=False)
        ui._bindings = {1:'无关账号'}
        ui._rows = [dict(index=1,account='无关账号'), dict(index=4,account=None,tasks={})]
        ui._slot_health = {3:dict(status='pending',reason='未绑定')}
        member = dict(rewards={'day1':{'state':'claimed'}})
        task = dict(status='running',members={'队员乙':member})
        team = dict(members=['队长','队员甲','队员乙'],tasks={'arena_3v3':task})
        ui._read_pipeline(dict(id='run',teams={'team':team}))
        accounts = ui.get_state()['snapshot']['accounts']
        self.assertEqual([(2,'队员甲'),(4,'队员乙'),(6,'队长')],[(r['slot'],r['account']) for r in accounts])
        self.assertEqual([0,1,0],[r['tasks']['arena_3v3']['completed'] for r in accounts])
        self.assertEqual(ui._rows[1],dict(index=4,account=None,tasks={}))

    def test_unchanged_polls_only_advance_time_and_keep_reading(self):
        ui = self.ui
        full = ui.poll_state(None)
        self.assertEqual(full['state'], ui.get_state())
        ui._timer.clock = lambda:73.
        ui._queue_refresh.reset_mock()
        with patch.object(ui, '_snapshot', side_effect=AssertionError('reprojected all tasks')):
            self.assertEqual(ui.poll_state(full['revision']), dict(elapsedSeconds=33.))
        ui._queue_refresh.assert_called_once()
        self.assertEqual(ui.poll_state(None)['state']['snapshot']['elapsedSeconds'], 33.)

    def test_log_updates_survive_repeats_evictions_and_run_change(self):
        from collections import deque
        ui = self.ui
        ui._logs, ui._debug_logs = deque(maxlen=2), deque(maxlen=2)
        ui._log('a', 'one', repeatable=True)
        packet = ui.poll_state(None)
        old = packet['state']['snapshot']['logs']
        for name, level in (('b','debug'), ('c','info'), ('a','info'), ('d','info'), ('a','info')):
            ui._log(name, 'one', repeatable=True, level=level)
            packet = ui.poll_state(packet['revision'])
            expected = ui.get_state()['snapshot']['logs']
            fresh = packet['state']['snapshot']['logs']
            self.assertEqual(len(fresh),1)
            old = [row for row in old if row['id'] in packet['retained']] + fresh
            self.assertEqual(old,expected)
        ui._generation += 1
        latest = ui.poll_state(packet['revision'])
        self.assertNotIn('retained',latest)
        self.assertEqual(latest['state'],ui.get_state())

    def test_invalidation_and_stale_clients(self):
        ui = self.ui
        logs = {}
        def full(rev):
            packet = ui.poll_state(rev)
            current = packet['state']['snapshot']['logs']
            current[:0] = [logs[k] for k in packet.get('retained',())]
            logs.update((row['id'],row) for row in current)
            self.assertEqual(packet['state'],ui.get_state())
            self.assertNotEqual(rev,packet['revision'])
            return packet['revision']
        initial = rev = full(None)
        for _ in range(2):
            ui._log('note', '重复行', repeatable=True)
            rev = full(rev)
        self.assertEqual(len(ui._logs),1)
        self.assertEqual(full(initial),rev)
        ui._journal.warning = 'new warning'
        rev = full(rev)
        ui._can_close()
        rev = full(rev)
        ui.stop()
        rev = full(rev)
        self.controller.busy = False
        rev = full(rev)
        self.assertFalse(ui.get_state()['snapshot']['timerRunning'])
        self.controller.detect_team_leaders = lambda:True
        self.assertTrue(ui.detect_leaders()['ok'])
        full(rev)

    def test_published_progress_and_read_error_invalidate_the_clock(self):
        ui = self.ui
        rev = ui.poll_state(None)['revision']
        pending = []
        def worker(*,target,**kw):
            return SimpleNamespace(start=lambda:pending.append(target))
        self.enterContext(patch.object(bridge, 'threading', SimpleNamespace(Thread=worker)))
        ui._reader.load = Mock(side_effect=[dict(rows=[dict(index=1,account='角色')]), ValueError('bad')])
        del ui._queue_refresh
        for _ in range(2):
            ui._next_read = 0.
            ui.poll_state(rev)
            pending.pop()()
            packet = ui.poll_state(rev)
            self.assertEqual(packet['state']['snapshot']['accounts'][0]['account'],'角色')
            self.assertNotEqual(packet['revision'],rev)
            rev = packet['revision']
        self.assertTrue(packet['state']['snapshot']['warning'])

    def test_stale_run_start_cannot_rebind_current_run(self):
        ui = self.ui
        ui._observe(dict(event='unified_run_started',run_id='old'))
        self.assertEqual(ui._run_id,'run')
        self.assertEqual(ui._timer.since,40.)
        self.controller.identifier = 'resumed'
        ui._observe(dict(event='unified_run_started',run_id='resumed'))
        self.assertEqual(ui._run_id,'resumed')
        self.assertEqual(ui._timer.identifier,'resumed')

    def test_reader_drops_late_publications_without_delaying_next_run(self):
        ui = self.ui
        pending = []
        def worker(*,target,**kw):
            return SimpleNamespace(start=lambda:pending.append(target))
        self.enterContext(patch.object(bridge,'threading',SimpleNamespace(Thread=worker)))
        del ui._queue_refresh
        row = dict(index=1,account='A',tasks=dict(mail=dict(task_completed=1)))
        ui._reader.load = Mock(return_value=dict(rows=[row]))
        def launch():
            ui._next_read = 0
            ui._queue_refresh()
            return pending.pop()
        stale = launch()
        ui._generation += 1
        stale()
        self.assertEqual(ui._rows,[])
        self.assertEqual(ui._next_read,0)
        launch()()
        rev = ui.poll_state(None)['revision']
        launch()()
        self.assertEqual(set(ui.poll_state(rev)), {'elapsedSeconds'})
        # Equality in Python alone would mistake 1 for True.
        ui._reader.load.return_value = dict(rows=[dict(row,tasks=dict(mail=dict(task_completed=True)))])
        launch()()
        latest = ui.poll_state(rev)
        self.assertIs(latest['state']['snapshot']['accounts'][0]['tasks']['mail']['task_completed'],True)
        last = launch()
        ui._observe(dict(event='unified_finished',run_id='run',status='complete'))
        last()
        self.assertEqual(ui._next_read,0)

    def test_identical_pipeline_refresh_skips_render_but_observes_replaced_ledger_and_live_events(self):
        import json
        import os
        ui = self.ui
        ui._request = bridge.RunRequest(mode='team_then_multi',team_tasks=('wanted',),tasks=())
        ui._reader.load = Mock(return_value=dict(rows=[dict(index=1,account='A')]))
        path = ui._root/'runs/run/team_pipeline_latest.json'
        path.parent.mkdir(parents=True)
        item = dict(status='running', evidence='x.png')
        record = dict(id='run',teams=dict(one=dict(members=['A'],tasks=dict(wanted=item))))
        path.write_text(json.dumps(record))
        stamp = path.stat().st_mtime_ns
        pending = []
        def worker(*,target,**kw):
            return SimpleNamespace(start=lambda:pending.append(target))
        self.enterContext(patch.object(bridge,'threading',SimpleNamespace(Thread=worker)))
        self.enterContext(patch.object(bridge,'shared_state', return_value=ui._root))
        del ui._queue_refresh
        def refresh():
            ui._next_read = 0
            ui._queue_refresh()
            pending.pop()()
        refresh()
        rev = ui.poll_state(None)['revision']
        refresh()
        self.assertEqual(set(ui.poll_state(rev)),{'elapsedSeconds'})
        item.update(status='pending')
        path.write_text(json.dumps(record))
        os.utime(path, ns=(stamp,stamp))
        refresh()
        packet = ui.poll_state(rev)
        self.assertEqual(packet['state']['snapshot']['accounts'][0]['tasks']['wanted']['status'], 'pending')
        ui._observe(dict(event='pipeline_team_tick',task='wanted',account='A',run_id='run'))
        self.assertEqual(ui._extras['A','wanted']['status'], 'running')
        refresh()
        self.assertEqual(ui._extras['A','wanted']['status'], 'pending')
        path.write_text('{')
        refresh()
        self.assertTrue(ui._warnings)
        self.assertEqual(ui._extras['A','wanted']['status'], 'pending')
        path.write_text(json.dumps(record))
        refresh()
        self.assertEqual(ui._warnings, [])

    def test_a_bad_pipeline_row_does_not_partially_replace_verified_records(self):
        ui = self.ui
        ui._request = bridge.RunRequest(mode='team_then_multi',team_tasks=('wanted',),tasks=())
        ui._rows = [dict(index=1,account='previous')]
        record = dict(id='run', teams=dict(
            first=dict(members=['A'], tasks=dict(wanted=dict(status='running'))),
            second=dict(members=['B'],tasks=dict(wanted=dict(availability=None)))))
        with self.assertRaises((TypeError,ValueError)):
            ui._read_pipeline(record)
        self.assertEqual(ui._extras,{})
