"""Host boundaries exercised without sending any input or reading a real session."""
from pathlib import Path
import ctypes
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

import hyol_accounts
import hyol_diagnostics as diag
import hyol_task_progress
from hyol_errors import SafetyError
from hyol_platform import Win32


class MachinePaths(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.local = self.root/'用户 数据'
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(self.local)))
        self.enterContext(patch.object(diag.tempfile, 'gettempdir', return_value=str(self.root)))
        self.config = r'%LOCALAPPDATA%\HYOLFolderClient\state'
        self.expected = self.local/'HYOLFolderClient/state'
        self.first = self.root/'旧目录'
        self.second = self.root/'解压 副本'
        for folder in (self.first, self.second):
            folder.mkdir()
            (folder/'HYOL_Daily.ini').write_text('SharedStateDirectory='+self.config+'\n', encoding='utf-8-sig')

    def test_all_consumers_resolve_the_same_config(self):
        self.assertEqual(hyol_accounts.state_directory({'SharedStateDirectory': self.config}, self.first), self.expected)
        self.assertEqual(hyol_task_progress.shared_state(self.first), self.expected)
        self.assertEqual(diag._pause_state_directory(self.first), self.expected)

    def test_a_pause_follows_the_user_across_installations(self):
        diag.mark_manual_pause(self.first, 'stopped', 'F12')
        self.assertTrue(diag.manual_pause_status(self.second)['paused'])
        self.assertFalse((self.first/self.config).exists())
        diag.clear_manual_pause(self.second, '测试用户显式恢复')
        self.assertFalse(diag.manual_pause_status(self.first)['paused'])

    def test_old_unexpanded_pause_is_not_skipped_or_revived_after_explicit_resume(self):
        old = (self.first/self.config).resolve()
        old.mkdir(parents=True)
        path = old/'manual_pause.json'
        path.write_text(json.dumps(dict(paused=True,state_directory=str(old),reason='F12')), encoding='utf-8')
        self.assertTrue(diag.manual_pause_status(self.first)['paused'])
        diag.clear_manual_pause(self.first, '测试用户显式恢复')
        self.assertFalse(json.loads(path.read_bytes())['paused'])

    def test_relative_gbk_ini_with_non_ascii_name(self):
        (self.first/'HYOL_Daily.ini').write_bytes('SharedStateDirectory=我的记录\\日常'.encode('gbk'))
        self.assertEqual(hyol_task_progress.shared_state(self.first), self.first/'我的记录/日常')

    def test_unknown_environment_variable_cannot_silently_fork_the_ledger(self):
        (self.first/'HYOL_Daily.ini').write_text(r'SharedStateDirectory=%HYOL_UNSET_FOR_TEST%\state',encoding='utf-8')
        self.assertTrue(diag.manual_pause_status(self.first)['paused'])
        with self.assertRaises(ValueError):
            hyol_task_progress.shared_state(self.first)


class DesktopGeometry(unittest.TestCase):
    def setUp(self):
        self.user = Mock()
        self.enterContext(patch.object(Win32, 'user32', self.user))
        self.enterContext(patch('hyol_platform.time.sleep'))

    def test_desktop_probe_supports_negative_virtual_origin_and_older_dpi_context(self):
        self.user.GetSystemMetrics.side_effect = {76:-1600,77:-40,78:3520,79:1120,80:2}.__getitem__
        self.user.SetThreadDpiAwarenessContext.side_effect = [None,1]
        self.assertEqual(Win32.desktop_metrics(), dict(bounds=(-1600,-40,1920,1080), monitors=2))
        self.assertEqual([row.args[0].value for row in self.user.SetThreadDpiAwarenessContext.call_args_list],
                         [ctypes.c_void_p(n).value for n in (-4,-3)])

    def test_transient_null_foreground_is_a_lost_focus_not_a_type_error(self):
        self.user.GetForegroundWindow.return_value = None
        self.assertEqual(Win32.foreground(), 0)

    def test_clamped_or_covered_cursor_never_receives_a_click(self):
        self.user.GetForegroundWindow.return_value = 123
        self.user.GetAsyncKeyState.return_value = 0
        self.user.WindowFromPoint.return_value = 345
        def cursor(ptr):
            ptr._obj.x, ptr._obj.y = self.actual
            return True
        self.user.GetCursorPos.side_effect = cursor
        for self.actual, root in (((0,10),123), ((-400,10),333)):
            self.user.GetAncestor.return_value = root
            with self.assertRaises(SafetyError):
                Win32.click(-400, 10, expected_hwnd=123)
            self.user.mouse_event.assert_not_called()
        self.user.GetAncestor.return_value = 123
        Win32.click(-400, 10, expected_hwnd=123)
        self.assertEqual(self.user.mouse_event.call_count, 2)


class ReadOnlyDoctor(unittest.TestCase):
    def test_engine_readiness_is_separate_from_a_usable_game_window(self):
        import hyol_compat as compat
        import hyol_scheduler as hs
        windows = Mock()
        windows.desktop_metrics.return_value = dict(bounds=(-1920,0,1920,1080),monitors=2)
        windows.user32.IsIconic.return_value = False
        windows.rect.return_value = (-1920,48,0,1080)
        windows.game_content_rect.return_value = (-1919,117,-1,1079)
        with patch.object(compat, 'is_windows', return_value=True), patch('hyol_platform.Win32',windows):
            for handles, ready in (([],False), ([42],True), ([42,43],False)):
                windows.game_windows.return_value = handles
                status = compat.report(hs.ROOT)
                self.assertTrue(status['runtime_ready'])
                self.assertEqual(status['game_window_ready'], ready)
                self.assertEqual(status['visible_game_windows'], len(handles))
            windows.game_windows.return_value = [42]
            windows.game_content_rect.side_effect = SafetyError('unavailable')
            status = compat.report(hs.ROOT)
            self.assertTrue(status['runtime_ready'])
            self.assertFalse(status['game_window_ready'])
        windows.activate.assert_not_called()
        windows.click.assert_not_called()
        windows.move.assert_not_called()
