"""Shared-client missing-surface incident; all native APIs and input are isolated."""
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import hyol_platform as platform
import hyol_preparation as prep
import hyol_runtime as runtime
import hyol_scheduler as hs
from hyol_desktop_journal import DesktopJournal
from hyol_log_messages import present_event


WINDOW = (0, 0, 1920, 1032)
CONTENT = (1, 69, 1919, 1031)


@contextmanager
def native_children(children):
    """Exercise the production EnumChildWindows callback, including class reads."""
    def enumerate_children(hwnd, callback, _):
        for child in children:
            callback(child, 0)
        return True

    def class_name(child, buffer, length):
        value = children[child][0]
        if isinstance(value, Exception):
            raise value
        buffer.value = value
        return len(value)

    native = SimpleNamespace(
        EnumChildWindows=Mock(side_effect=enumerate_children),
        IsWindowVisible=Mock(side_effect=lambda child: children[child][2]),
        GetClassNameW=Mock(side_effect=class_name),
        IsIconic=Mock(return_value=False))
    with patch.object(platform.Win32, 'user32', native), \
            patch.object(platform.Win32, 'rect', side_effect=lambda hwnd: WINDOW if hwnd == 42 else children[hwnd][1]):
        yield native


class SurfaceDiscoveryTests(unittest.TestCase):
    def test_legacy_cef_and_nested_chromium_are_one_surface(self):
        with native_children({1: ('CefBrowserWindow', CONTENT, True),
                              2: ('Chrome_RenderWidgetHostHWND', CONTENT, True)}):
            self.assertEqual(CONTENT, platform.Win32.game_content_rect(42))

    def test_visible_chromium_renderer_does_not_require_legacy_cef_wrapper(self):
        with native_children({1: ('Chrome_WidgetWin_0', CONTENT, True),
                              2: ('Chrome_RenderWidgetHostHWND', CONTENT, True)}):
            self.assertEqual(CONTENT, platform.Win32.game_content_rect(42))

    def test_duplicate_native_rectangles_remain_a_single_region(self):
        with native_children({1: ('Chrome_RenderWidgetHostHWND', CONTENT, True),
                              2: ('Chrome_RenderWidgetHostHWND', CONTENT, True)}):
            self.assertEqual(CONTENT, platform.Win32.game_content_rect(42))

    def test_unrelated_browser_widgets_do_not_authorize_a_content_rectangle(self):
        with native_children({1: ('Chrome_WidgetWin_0', CONTENT, True),
                              2: ('SomethingElse', CONTENT, True)}):
            with self.assertRaisesRegex(hs.SafetyError, '0 visible regions'):
                platform.Win32.game_content_rect(42)

    def test_hidden_renderer_does_not_authorize_content(self):
        with native_children({1: ('Chrome_RenderWidgetHostHWND', CONTENT, False)}):
            with self.assertRaisesRegex(hs.SafetyError, '0 visible regions'):
                platform.Win32.game_content_rect(42)

    def test_separate_rendering_regions_are_ambiguous(self):
        for primary in ('CefBrowserWindow', 'Chrome_RenderWidgetHostHWND'):
            with self.subTest(primary=primary), native_children({
                    1: (primary, (1, 69, 900, 1031), True),
                    2: ('Chrome_RenderWidgetHostHWND', (901, 69, 1919, 1031), True)}):
                with self.assertRaisesRegex(hs.SafetyError, '2 visible regions'):
                    platform.Win32.game_content_rect(42)

    def test_renderer_inside_cef_keeps_original_outer_coordinates(self):
        with native_children({1: ('CefBrowserWindow', CONTENT, True),
                              2: ('Chrome_RenderWidgetHostHWND', (2, 70, 1918, 1030), True)}):
            self.assertEqual(CONTENT, platform.Win32.game_content_rect(42))

    def test_renderer_outside_top_level_window_is_rejected(self):
        with native_children({1: ('Chrome_RenderWidgetHostHWND', (1, 69, 2000, 1031), True)}):
            with self.assertRaises(hs.SafetyError):
                platform.Win32.game_content_rect(42)

    def test_failed_child_inspection_cannot_hide_a_second_region(self):
        with native_children({1: ('CefBrowserWindow', CONTENT, True),
                              2: (OSError('child disappeared'), CONTENT, True)}):
            with self.assertRaises(hs.SafetyError):
                platform.Win32.game_content_rect(42)

    def test_scheduler_capture_uses_discovered_renderer_without_game_input(self):
        s = object.__new__(hs.Scheduler)
        s.hwnd, s.run_context, s.auto_foreground = 42, None, False
        s.config = {'AdaptiveGeometry': '1'}
        s.check_stop, s.check_offline_frame, s.event = Mock(), Mock(), Mock()
        s.templates = SimpleNamespace(begin_frame=Mock())
        with native_children({1: ('Chrome_RenderWidgetHostHWND', CONTENT, True)}), \
                patch.object(platform.Win32, 'foreground', return_value=42), \
                patch.object(hs.ImageGrab, 'grab', return_value=Image.new('RGB', (1920, 1032))), \
                patch('hyol_browser_recovery.recover_white_browser') as recovery, \
                patch.object(platform.Win32, 'click') as click:
            frame = s.capture()
        self.assertEqual((1920, 1032), frame.size)
        self.assertEqual(CONTENT, s._capture_geometry.content)
        recovery.assert_not_called()
        click.assert_not_called()


class PreparationIncidentTests(unittest.TestCase):
    def test_multiple_tab_summary_is_not_duplicated_when_consumed_again(self):
        check = {'accounts': [dict(tab_index=1, status='pending', reason='原因甲'),
                              dict(tab_index=2, status='offline', reason='原因乙')]}
        reason = prep.failure_reason(check)
        self.assertEqual('标签1：原因甲；标签2：原因乙', reason)
        self.assertEqual(reason, prep.failure_reason(dict(check, reason=reason)))

    def test_missing_surface_preserves_screenshot_and_native_classes_in_desktop_log(self):
        frame = Image.new('RGB', (1920, 1032))
        frame._hyol_chrome_only = True
        with TemporaryDirectory() as folder:
            root = Path(folder)
            proof = root / 'raw-before.png'
            frame.save(proof)
            s = SimpleNamespace(
                hwnd=42, config={}, run_context=None, no_content_clicks=False,
                content_click_count=0, check_stop=Mock(), wait_interruptible=Mock(),
                capture_account_observation=Mock(return_value=frame),
                _generic_active_tab_x=Mock(return_value=180), healthy=Mock(return_value=False),
                save_raw_evidence=Mock(return_value=proof), event=Mock())
            with patch('hyol_multi_solo.tab_close_positions', return_value=(214,)), \
                    patch('hyol_browser_recovery.recover_white_browser', return_value=False), \
                    patch.object(platform.Win32, 'window_snapshot', return_value={
                        'hwnd': 42, 'children': [{'class_name': 'UnrecognizedRenderer', 'rect': CONTENT}]}):
                rows = prep.prepare_accounts(s, {'scope': 'current', 'slots': []})
            row = rows[0]
            self.assertFalse(row['leaf_verified'])
            self.assertEqual('pending', row['status'])
            self.assertEqual(0, row['navigation_clicks'])
            self.assertEqual(str(proof), row['before_evidence'])
            self.assertIn('UnrecognizedRenderer', json.dumps(row['window_probe']))
            failures = [dict(call.kwargs, event=call.args[0]) for call in s.event.call_args_list
                        if call.args[0] == 'preparation_account_result']
            self.assertTrue(failures)
            journal = DesktopJournal(root, 'test')
            for event in failures:
                journal.write('20261110_232034_test', event)
            images = list(journal.folder('20261110_232034_test').glob('截图证据/*.png'))
            self.assertTrue(images)
            self.assertIn('游戏', (journal.folder('20261110_232034_test') / '问题汇总.txt').read_text('utf-8-sig'))

    def test_runtime_receipt_contains_recorded_tab_reason_and_starts_no_runner(self):
        check = {'preparation': True, 'status': 'pending', 'healthy': False, 'main_ready': False,
                 'content_clicks': 0, 'accounts': [dict(tab_index=1, status='pending',
                     leaf_verified=False, reason='当前标签没有可确认的游戏内容')]}
        with TemporaryDirectory() as folder:
            root = Path(folder)
            events = []
            controller = runtime.RuntimeController(events.append, root)
            lease = Mock()
            lease.acquire.return_value = True
            with patch.object(hs, 'ForegroundRuntimeLease', return_value=lease), \
                    patch('hyol_diagnostics.clear_manual_pause'), \
                    patch.object(runtime, 'preflight_live', return_value=check), \
                    patch.object(runtime, 'make_runner') as make:
                controller._run(runtime.RunRequest(mode='solo', tasks=('mail',), final_managed=False))
            receipt = next(event for event in events if event['event'] == 'unified_finished')
        self.assertEqual('pending', receipt['status'])
        self.assertIn('标签1', receipt['detail'])
        self.assertIn('当前标签没有可确认的游戏内容', receipt['detail'])
        self.assertNotIn('请查看逐号原因', receipt['detail'])
        make.assert_not_called()

    def test_failed_preparation_result_is_a_visible_warning(self):
        row = present_event(dict(event='preparation_account_result', tab_index=1,
                                 status='pending', leaf_verified=False,
                                 reason='当前标签没有可确认的游戏内容'))
        self.assertEqual('warning', row['level'])
        self.assertFalse(row['debug'])
        self.assertTrue(row['suggestion'])

    def test_minimized_window_reports_restore_instruction(self):
        row = present_event(dict(event='unified_finished', result=2,
                                 detail='准备检查已中止：SafetyError: 游戏窗口已最小化，请恢复游戏主界面后重试'))
        self.assertIn('最小化', row['message'])
        self.assertIn('恢复', row['suggestion'])


if __name__ == '__main__':
    unittest.main()
