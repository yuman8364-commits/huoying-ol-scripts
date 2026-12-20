"""UI contracts using in-memory values only. No Tk interpreter or live runner."""
import queue
import unittest
from unittest.mock import Mock, patch

import numpy as np

from daruma_standalone.runtime import GDICapture
from hyol_daruma import _BarCapture, _flame_columns
from hyol_bond import BondClient
from hyol_client import UnifiedClient
from hyol_team_six import TeamClient
from hyol_weekend_gui import WeekendApp
from hyol_panel import HyolPanel, display_market_cycle, format_panel_event


def variable(value):
    return Mock(get=Mock(return_value=value))


class UiTests(unittest.TestCase):
    def test_unchanged_settings_keep_controls_and_follow_target_mode(self):
        app = object.__new__(UnifiedClient)
        app.tabs = Mock()
        app.tabs.index.return_value = 0
        app.task_vars = {'mail': variable(True), 'arena': variable(False)}
        app.task_specific_box = Mock()
        child = Mock()
        app.task_specific_box.winfo_children.return_value = [child]
        app.formation_label = app.formation_control = app.managed_control = Mock()
        app.arena_use_win_target = variable(False)
        app.arena_wins = variable('5')
        with patch('hyol_client.ttk') as widgets:
            app._refresh_task_settings()
            app.task_vars['arena'].get.return_value = True
            app._refresh_task_settings()
            app.arena_use_win_target.get.return_value = True
            app._refresh_task_settings()
        self.assertEqual(app.current_setting_codes, ('mail', 'arena'))
        widgets.Spinbox.assert_called_once()
        self.assertEqual(child.destroy.call_count, 2)
        app.arena_wins_control.configure.assert_called_with(state='normal')

    def test_bond_worker_uses_only_settings_at_start(self):
        app = object.__new__(BondClient)
        app.events = queue.Queue()
        app.worker = None
        app.new_round = variable(True)
        app.stop_mode_value = variable('5场胜利')
        app.status, app.result, app.count, app.start_button, app.append = (Mock() for _ in range(5))
        with patch('threading.Thread') as thread, patch('hyol_bond.BondRunner') as runner, \
                patch('hyol_bond.prepare_current_window', return_value={'status': 'ready'}):
            app.start()
            app.stop_mode_value.get.side_effect = AssertionError('Tk read in worker')
            thread.call_args.kwargs['target']()
        app.new_round.set.assert_called_once_with(False)
        self.assertTrue(runner.call_args.kwargs['new_round'])
        self.assertEqual(runner.call_args.kwargs['stop_mode'], 'wins')
        runner.return_value.run.assert_called_once_with()

    def test_partial_task_receipt_is_visible_without_claiming_daily_completion(self):
        app = object.__new__(UnifiedClient)
        app.active_mode, app._append = 'solo', Mock()
        for task in ('puzzle', 'escort'):
            app.handle_event(dict(event='daily_task_partial_complete', task=task,
                                  account='甲', detail='本次 1/3', task_completed=False))
            app._append.assert_called()
            self.assertIn('已核实部分进度 本次 1/3', app._append.call_args.args[0])
        self.assertEqual(app._append.call_count, 2)

    def test_original_log_keywords_survive_shared_buffer(self):
        for cls, method, keyword in [(WeekendApp, 'append', 'line'), (HyolPanel, 'append_log', 'line'),
                                     (BondClient, 'append', 'message')]:
            with self.subTest(cls=cls):
                app = object.__new__(cls)
                app._batch, app.timestamp_gap = [], ''
                emit = getattr(app, method)
                emit(**{keyword: '一'})
                emit('二')
                self.assertEqual(app._batch, ['一', '二'])

    def test_batched_event_logs_preserve_order_and_polling(self):
        app = object.__new__(WeekendApp)
        app.events = queue.Queue()
        app.status, app.start_button, app.log, app.after = (Mock() for _ in range(4))
        for name in ('puzzle_start', 'unrelated', 'daruma_done'):
            app.events.put(('event', dict(event=name, remaining=2)))
        app.events.put(('finished', '完成'))
        app.drain()
        app.log.insert.assert_called_once_with('end', 'puzzle_start: 2\ndaruma_done: 2\n完成\n')
        app.start_button.configure.assert_called_once_with(state='normal')
        app.after.assert_called_once_with(200, app.drain)

    def test_unified_log_keeps_per_event_multiline_trim_thresholds(self):
        app = object.__new__(UnifiedClient)
        app.events, app.active_mode, app.log, app.after = queue.Queue(), 'solo', Mock(), Mock()
        app.log.index.return_value = '790.0'
        for index in range(25):
            app.events.put(dict(event='daily_task_complete', detail=f'{index}\n' * 9))
        app._drain()
        app.log.insert.assert_called_once()
        app.log.delete.assert_called_once_with('1.0', '301.0')
        app.after.assert_called_once_with(150, app._drain)

    def test_unchanged_account_rows_skip_tk_and_reorder_without_recreating(self):
        app = object.__new__(UnifiedClient)
        app.account_tree, app.account_hint, app.progress_view = Mock(), Mock(), Mock()
        app.account_tree.get_children.return_value = ()
        app.account_tree.xview.return_value = (.2, .9)
        app.account_tree.yview.return_value = (.3, .8)
        app.active_request = None
        rows = [dict(index=i, label=str(i)) for i in (1, 2, 3)]
        app.progress_view.snapshot = dict(rows=rows)
        app._refresh_account_list()
        app.account_tree.reset_mock()
        app._refresh_account_list()
        app.account_tree.item.assert_not_called()
        rows[:] = rows[2], rows[0]
        rows[0]['label'] = '新标签'
        app._refresh_account_list()
        app.account_tree.item.assert_called_once_with('3', values=('新标签', '待开始', '—', '—'))
        app.account_tree.delete.assert_called_once_with('2')
        app.account_tree.set_children.assert_called_once_with('', '3', '1')
        app.account_tree.insert.assert_not_called()
        app.account_tree.xview_moveto.assert_called_once_with(.2)
        app.account_tree.yview_moveto.assert_called_once_with(.3)

    def test_runner_window_closes_only_after_stop(self):
        app = object.__new__(TeamClient)
        app.runner, app.worker, app.after, app.destroy = (Mock() for _ in range(4))
        app.worker.is_alive.side_effect = [True, False]
        app.close()
        app.runner.scheduler.stop.set.assert_called_once_with()
        app.destroy.assert_not_called()
        app.after.assert_called_once_with(200, app.close)
        app.close()
        app.destroy.assert_called_once_with()

    def test_pipeline_has_distinct_three_player_and_bond_labels(self):
        from hyol_client import PIPELINE_LABELS, SUPPORTED_TEAM_TASKS
        self.assertTrue(set(SUPPORTED_TEAM_TASKS) <= PIPELINE_LABELS.keys())
        self.assertEqual(PIPELINE_LABELS['arena_3v3'], '竞技场3v3')
        self.assertEqual(PIPELINE_LABELS['bond'], '多人完成后羁绊（仅二人）')

    def test_trio_needs_explicit_tabs_and_normalizes_only_the_pipeline(self):
        from hyol_client import PIPELINE
        app = Mock()
        app.tabs.index.return_value = 1
        app.team_mode, app.pipeline_auto, app.preformed_duos = variable(PIPELINE), variable(True), variable(False)
        app.pipeline_task_vars = {'arena_3v3': variable(True), 'wanted': variable(True), 'bond': variable(False)}
        app.pipeline_leaders, app.member_vars, app.task_vars = (), {}, {}
        app.formation, app.leader, app.bond_target_mode = variable('速刷阵容'), variable('1'), variable('固定场数')
        app.arena_use_win_target = app.friend_shortcut = app.final_managed = variable(False)
        app.arena_wins = app.bond_count = app.bond_kill_target = app.bond_score_target = variable('5')
        for slots in (('', '', ''), ('1', '2', ''), ('1', '2', '1'), ('7', '2', '3')):
            app.preformed_trio = tuple(map(variable, slots))
            with self.assertRaisesRegex(ValueError, '3v3须指定'):
                UnifiedClient.request(app)
        app.preformed_trio = tuple(map(variable, ('4', '2', '6')))
        request = UnifiedClient.request(app)
        self.assertEqual((request.leaders, request.preformed_trio), ((4,), (4, 2, 6)))
        self.assertEqual(request.team_tasks, ('wanted', 'arena_3v3'))
        self.assertEqual(request.formation, 'keep')
        for conflict in (app.preformed_duos, app.pipeline_task_vars['bond']):
            conflict.get.return_value = True
            with self.assertRaisesRegex(ValueError, '不能与二人'):
                UnifiedClient.request(app)
            conflict.get.return_value = False
        app.pipeline_task_vars['arena_3v3'].get.return_value = False
        self.assertEqual(UnifiedClient.request(app).preformed_trio, ())

    def test_active_trio_disables_detection_and_locks_slots_during_a_run(self):
        app = Mock(trio_controls=[Mock() for _ in range(3)])
        UnifiedClient._busy(app, True)
        for control in app.trio_controls:
            control.configure.assert_called_with(state='disabled')
        UnifiedClient._busy(app, False)
        for control in app.trio_controls:
            control.configure.assert_called_with(state='readonly')
        app.detect_leaders_button.configure.assert_called_with(state='disabled')

    def test_custom_market_time_is_not_due_early(self):
        config = {'MarketRefreshTimes': '08:30,11:15'}
        self.assertEqual(display_market_cycle(config, {}, '08:29'), 'PRE08')
        self.assertEqual(display_market_cycle(config, {}, '08:30'), '0830')

    def test_panel_flushes_events_in_order_and_keeps_diagnostics(self):
        app = object.__new__(HyolPanel)
        app.events = queue.Queue()
        app.after, app.log, app.last_result_detail = Mock(), Mock(), Mock()
        app.status_vars = {'run': Mock()}
        first = dict(event='module_start', module='arena')
        last = dict(event='command_summary', result=2, detail='offline')
        app.events.put(first)
        app.events.put(last)
        app.drain_events()
        lines = [format_panel_event(first), '原始诊断：offline', format_panel_event(last)]
        app.log.insert.assert_called_once_with('end', '\n'.join(lines) + '\n')
        app.after.assert_called_once_with(150, app.drain_events)

    def test_synthetic_bgra_copy_keeps_both_latency_contracts(self):
        for cls, method, dtype, duration in ((_BarCapture, 'capture', np.int16, .01),
                                             (GDICapture, 'grab', np.uint8, .015)):
            surface = object.__new__(cls)  # No native initialization or window handles.
            surface.gdi = Mock()
            surface.screen = surface.memory = None
            surface.width = surface.height = 1
            surface.bounds = (0, 0, 1, 1)
            surface._bgra = np.array([[[25, 165, 225, 0]]], dtype=np.uint8)
            with patch('hyol_gdi.time.perf_counter', side_effect=(10., 10.01, 10.015)):
                rgb, midpoint, elapsed = getattr(surface, method)()
            surface._bgra.fill(0)
            self.assertEqual(rgb.tolist(), [[[225, 165, 25]]])
            self.assertEqual(rgb.dtype, dtype)
            self.assertAlmostEqual(midpoint, 10.005)
            self.assertAlmostEqual(elapsed, duration)

    def test_flame_runs_touching_either_edge_keep_inclusive_bounds(self):
        pixels = np.zeros((8, 40, 3), dtype=np.int16)
        pixels[:, :5] = pixels[:, -30:] = (220, 155, 114)
        self.assertEqual(_flame_columns(pixels), [767, 789])
        pixels[-1, :, 2] = 115
        self.assertEqual(_flame_columns(pixels), [])

    def test_unrelated_checkboxes_do_not_rebuild_task_settings(self):
        app = object.__new__(UnifiedClient)
        app.tabs, app.task_specific_box = Mock(), Mock()
        app.tabs.index.return_value = 0
        app.task_specific_box.winfo_children.return_value = ()
        app.formation_label = app.formation_control = app.managed_control = Mock()
        app.task_vars = {'arena': variable(True), 'mail': variable(False)}
        app.arena_wins, app.arena_use_win_target = variable('5'), variable(False)
        with patch('hyol_client.ttk') as widgets:
            app._refresh_task_settings()
            app.task_vars['mail'].get.return_value = True
            app._refresh_task_settings()
        widgets.Spinbox.assert_called_once()
        self.assertEqual(app.current_setting_codes, ('arena', 'mail'))

    def test_panel_refresh_keeps_unchanged_rows_and_rereads_evidence(self):
        app = object.__new__(HyolPanel)
        app.tree, app.warning_label, app.current_account = Mock(), Mock(), None
        app.tree.get_children.return_value = ()
        config = dict(TabAccountNames='甲,乙', TabXs='180,400')
        with patch('hyol_panel.hs.read_config', return_value=config), \
                patch('hyol_panel.read_record', return_value={}), \
                patch('hyol_panel._latest_evidence', side_effect=['a','b','a','b','a','c']):
            app.refresh_state()
            app.refresh_state()
            app.tree.item.assert_not_called()
            app.refresh_state()
        self.assertEqual(app.tree.insert.call_count, 2)
        app.tree.delete.assert_not_called()
        app.tree.item.assert_called_once()
        self.assertEqual(app.tree.item.call_args.kwargs['values'][-1], 'c')

    def test_window_checks_accept_early_results_and_ignore_late_workers(self):
        app = object.__new__(UnifiedClient)
        app.controller, app.events = Mock(), queue.SimpleQueue()
        app.status, app.result, app.after, app.log, app.progress_view = [Mock() for _ in range(5)]
        app.start_button, app.stop_button, app.check_button, app.detect_leaders_button = [Mock() for _ in range(4)]
        app.pipeline_leaders = [Mock() for _ in range(3)]
        app.log.index.return_value = "1.0"

        def publish():
            app.controller.identifier, app.controller.worker = 'new', object()
            app._enqueue(dict(event='unified_leaders_detected', run_id='new', check=dict(leaders=[3])))
            app._enqueue(dict(event='unified_idle', run_id='new'))
            return True

        app.controller.detect_team_leaders.side_effect = publish
        app._enqueue(dict(event='unified_finished', status='complete', run_id='new'))
        app._detect_leaders()
        self.assertTrue(app._running)
        app._enqueue(dict(event='unified_run_started', run_id='old'))
        app._enqueue(dict(event='unified_idle', run_id='old'))
        app._drain()
        self.assertFalse(app._running)
        app.progress_view.set_run.assert_not_called()
        app.pipeline_leaders[0].set.assert_called_once_with('3')
        app.result.set.assert_called_once_with('已识别队长标签：3。')

    def test_rejected_check_preserves_running_task_and_skips_stale_start(self):
        app = object.__new__(UnifiedClient)
        app.controller, app.progress_view, app.status = Mock(), Mock(), Mock()
        app.controller.identifier = app._active_run_id = 'live'
        app._append = Mock()
        app._running = True
        app.controller.check_window.side_effect = [False, RuntimeError('无法启动')]
        app._check()
        app.status.set.assert_not_called()
        app._check()
        app.status.set.assert_called_once_with('无法启动')
        app.handle_event(dict(event='unified_run_started', run_id='stale'))
        app.handle_event(dict(event='unified_idle', run_id='stale'))
        self.assertEqual(app._active_run_id, 'live')
        self.assertTrue(app._running)
        app.progress_view.set_run.assert_not_called()
        app.controller.identifier = 'resumed'
        app.handle_event(dict(event='unified_run_started', run_id='resumed'))
        app.progress_view.set_run.assert_called_once_with('resumed')

    def test_panel_thread_start_failure_releases_lock_and_partial_success_cannot_hide_error(self):
        from hyol_panel import PanelTaskController, hs
        controller = PanelTaskController(queue.SimpleQueue())
        commands = tuple(map(hs.SchedulerCommand, ('mail', 'welfare', 'managed')))
        with patch('threading.Thread') as thread, patch.object(hs, 'read_config', return_value={}), \
                patch.object(hs, 'Scheduler') as scheduler:
            thread.return_value.start.side_effect = [RuntimeError('启动失败'), None]
            thread.return_value.is_alive.return_value = False
            with self.assertRaisesRegex(RuntimeError, '启动失败'):
                controller.start(commands[0])
            self.assertTrue(controller.start(commands[0], sequence=commands))
            self.assertFalse(controller.start(commands[1]))
            scheduler.return_value.execute_command.side_effect = [0, ValueError('第二项失败')]
            thread.call_args.kwargs['target']()
        self.assertEqual(scheduler.return_value.execute_command.call_count, 2)
        self.assertEqual(controller.events.get_nowait(), dict(event='panel_worker_error', detail='ValueError: 第二项失败'))
        self.assertEqual(controller.events.get_nowait(), dict(event='panel_worker_finished', command='mail', result=3))
        self.assertIsNone(controller._scheduler)
        self.assertTrue(controller.events.empty())
