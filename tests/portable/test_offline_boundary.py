"""Offline recognition can import the scheduler without enabling native I/O."""
import ctypes
import unittest


class OfflineBoundaryTests(unittest.TestCase):
    @unittest.skipIf(hasattr(ctypes, 'windll'), 'Windows has a native desktop API')
    def test_unavailable_library_fails_closed_without_a_window(self):
        from hyol_errors import SafetyError
        try:
            from hyol_platform import Win32
        except AttributeError as exc:
            self.fail(f'Importing the offline library required a desktop: {exc}')
        with self.assertRaises(SafetyError):
            _ = Win32.user32.GetForegroundWindow


class CaptureContract(unittest.TestCase):
    """Exercise validation order with local objects in place of both I/O modules."""
    def setUp(self):
        import hyol_scheduler as hs
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from PIL import Image

        self.s = object.__new__(hs.Scheduler)
        self.s.hwnd = 12
        self.s.event = Mock()
        self.s.check_stop = Mock()
        self.s.check_offline_frame = Mock()
        self.s.templates = hs.TemplateStore(.98)
        self.raw = Image.new('RGB', (1920, 1032), 'blue')
        self.win = SimpleNamespace(foreground=Mock(return_value=12),
            rect=Mock(return_value=hs.EXPECTED_WINDOW), game_content_rect=Mock(return_value=hs.VIEW))
        self.source = SimpleNamespace(grab=Mock(return_value=self.raw))
        self.enterContext(patch.object(hs, 'Win32', self.win))
        self.enterContext(patch.object(hs, 'ImageGrab', self.source))

    def test_rgb_frame_needs_no_extra_color_copy_but_output_is_independent(self):
        from unittest.mock import patch
        with patch.object(self.raw, 'convert', side_effect=AssertionError('redundant RGB copy')):
            image = self.s.capture()
        self.assertEqual(self.raw.getpixel((0, 90)), (0, 0, 255))
        self.assertEqual(image.getpixel((0, 90)), (0, 0, 0))
        self.assertEqual(image.getpixel((200, 200)), (0, 0, 255))
        self.assertIs(image, self.s.templates._frame)
        self.assertEqual(image._hyol_observations, {})
        self.s.check_offline_frame.assert_called_once_with(image)

    def test_inconsistent_frame_never_becomes_registered(self):
        from hyol_errors import SafetyError
        self.win.foreground.side_effect = (12, 13)
        with self.assertRaises(SafetyError):
            self.s.capture()
        self.assertIsNone(self.s.templates._frame)
        self.s.check_offline_frame.assert_not_called()

    def test_unbound_window_cannot_read_pixels(self):
        from hyol_errors import SafetyError
        self.win.foreground.return_value = 13
        with self.assertRaises(SafetyError):
            self.s.capture()
        self.source.grab.assert_not_called()
