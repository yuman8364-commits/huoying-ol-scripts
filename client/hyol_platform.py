"""Windows window/input boundary; game orchestration lives in Scheduler."""
from __future__ import annotations
import ctypes
from ctypes.wintypes import POINT
from pathlib import Path
import time
from typing import Callable
from hyol_errors import SafetyError

GAME_TITLE = "火影忍者online"
GAME_EXE = "qqmicrogamebox.exe"
VK_F12 = 0x7B


class _NoDesktop:
    def __getattr__(self, name):
        raise SafetyError(f"Windows desktop required for {name}")


def _desktop_libraries():
    """Bind pointer-sized handles on private DLL objects, including on Win64."""
    if not hasattr(ctypes, 'WinDLL'):
        return _NoDesktop(), _NoDesktop()
    user = ctypes.WinDLL('user32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    handle, ptr = ctypes.c_void_p, ctypes.c_void_p
    uint, integer = ctypes.c_uint32, ctypes.c_int32
    for dll, entries in (
        (user, (
            ('GetWindowTextLengthW', integer, handle),
            ('GetWindowTextW', integer, handle, ctypes.c_wchar_p, integer),
            ('GetClassNameW', integer, handle, ctypes.c_wchar_p, integer),
            ('GetForegroundWindow', handle),
            ('GetAncestor', handle, handle, uint),
            ('WindowFromPoint', handle, POINT),
            ('GetCursorPos', integer, ptr),
            ('GetWindowRect', integer, handle, ptr),
            ('GetWindowThreadProcessId', uint, handle, ptr),
            ('IsWindowVisible', integer, handle), ('IsWindow', integer, handle),
            ('IsIconic', integer, handle), ('SetForegroundWindow', integer, handle),
            ('BringWindowToTop', integer, handle), ('GetAsyncKeyState', ctypes.c_short, integer),
            ('EnumWindows', integer, ptr, ctypes.c_ssize_t),
            ('EnumChildWindows', integer, handle, ptr, ctypes.c_ssize_t),
        )),
        (kernel, (
            ('OpenProcess', handle, uint, integer, uint),
            ('GetProcessTimes', integer, handle, ptr, ptr, ptr, ptr),
            ('QueryFullProcessImageNameW', integer, handle, uint, ctypes.c_wchar_p, ptr),
            ('CloseHandle', integer, handle),
        )),
    ):
        for name, result, *args in entries:
            fn = getattr(dll, name)
            fn.restype, fn.argtypes = result, args
    if hasattr(user, 'SetThreadDpiAwarenessContext'):
        user.SetThreadDpiAwarenessContext.argtypes = [handle]
        user.SetThreadDpiAwarenessContext.restype = handle
    if hasattr(user, 'GetDpiForWindow'):
        user.GetDpiForWindow.argtypes = [handle]
        user.GetDpiForWindow.restype = uint
    return user, kernel


class Win32:
    # Importing a pure recognition or ledger module must not need a desktop.
    user32, kernel32 = _desktop_libraries()
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    SW_RESTORE = 9
    SW_MAXIMIZE = 3
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_WHEEL = 0x0800
    VK_MENU = 0x12
    KEYEVENTF_KEYUP = 0x0002

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    @classmethod
    def title(cls, hwnd: int) -> str:
        length = cls.user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        cls.user32.GetWindowTextW(hwnd, buffer, len(buffer))
        return buffer.value

    @classmethod
    def physical_coordinates(cls):
        # Per-monitor v2 first, v1 on older Windows. Do not change the GUI
        # process's global scaling policy while a WebView already exists.
        set_context = getattr(cls.user32, 'SetThreadDpiAwarenessContext', None)
        if set_context is not None and not set_context(ctypes.c_void_p(-4)):
            if not set_context(ctypes.c_void_p(-3)):
                raise SafetyError('无法启用每显示器 DPI 坐标，未发送输入')

    @classmethod
    def chrome_height(cls, hwnd):
        # Without a CEF child, use DPI only as a search hint. A tab must still
        # be confirmed with the close glyph, layout and WM_NCHITTEST.
        get_dpi = getattr(cls.user32, 'GetDpiForWindow', None)
        dpi = get_dpi(hwnd) if get_dpi else 96
        if not 96 <= dpi <= 384:
            raise SafetyError('未能核实游戏窗口缩放比例')
        return round(69*dpi/96)

    @classmethod
    def work_area(cls):
        """Physical work area of the monitor hosting the initial native UI."""
        cls.physical_coordinates()
        rect = cls.RECT()
        if cls.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
            width, height = rect.right-rect.left, rect.bottom-rect.top
        else:
            width, height = (cls.user32.GetSystemMetrics(i) for i in (0,1))
        dpi = getattr(cls.user32, 'GetDpiForSystem', lambda:96)() or 96
        return width, height, dpi

    @classmethod
    def desktop_metrics(cls):
        cls.physical_coordinates()
        left, top, width, height, count = (cls.user32.GetSystemMetrics(i) for i in range(76, 81))
        if min(width, height, count) < 1:
            raise SafetyError('未找到可见桌面，请保持系统登录和桌面解锁')
        return dict(bounds=(left, top, left+width, top+height), monitors=count)

    @classmethod
    def rect(cls, hwnd: int) -> tuple[int, int, int, int]:
        cls.physical_coordinates()
        value = cls.RECT()
        if not cls.user32.GetWindowRect(hwnd, ctypes.byref(value)):
            raise SafetyError("GetWindowRect failed")
        return value.left, value.top, value.right, value.bottom

    @classmethod
    def pid(cls, hwnd: int) -> int:
        value = ctypes.c_ulong()
        cls.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(value))
        return int(value.value)

    @classmethod
    def process_path(cls, pid: int) -> str:
        handle = cls.kernel32.OpenProcess(cls.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = ctypes.c_ulong(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not cls.kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return ""
            return buffer.value
        finally:
            cls.kernel32.CloseHandle(handle)

    @classmethod
    def game_windows(cls) -> list[int]:
        found: list[int] = []
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_ssize_t)

        def callback(hwnd: int, _lparam: int) -> bool:
            # An exception inside a ctypes callback would silently terminate
            # the whole enumeration; skip the failing window and keep walking.
            try:
                if cls.user32.IsWindowVisible(hwnd) and cls.title(hwnd).strip().casefold() == GAME_TITLE.casefold():
                    path = cls.process_path(cls.pid(hwnd))
                    if Path(path).name.lower() == GAME_EXE:
                        found.append(int(hwnd))
            except Exception:
                pass
            return True

        callback_ref = callback_type(callback)
        cls.user32.EnumWindows(callback_ref, 0)
        return found

    @classmethod
    def foreground(cls) -> int:
        return int(cls.user32.GetForegroundWindow() or 0)

    @classmethod
    def game_content_rect(cls, hwnd: int) -> tuple[int, int, int, int]:
        candidates = set()
        callback_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_ssize_t)
        def callback(child, _):
            # Same as game_windows: never let one failing child window abort
            # the enumeration and masquerade as "no content surface".
            try:
                if cls.user32.IsWindowVisible(child):
                    name = ctypes.create_unicode_buffer(256)
                    cls.user32.GetClassNameW(child, name, len(name))
                    if name.value == "CefBrowserWindow":
                        candidates.add(cls.rect(child))
            except Exception:
                pass
            return True
        callback_ref = callback_type(callback)
        cls.user32.EnumChildWindows(hwnd, callback_ref, 0)
        if len(candidates) != 1:
            raise SafetyError(f"game content surface is ambiguous: {len(candidates)} visible regions")
        return candidates.pop()

    @classmethod
    def hit_test(cls, hwnd: int, x: int, y: int) -> int:
        """Bounded, read-only non-client hit test in screen coordinates."""
        if not (-32768 <= x < 32768 and -32768 <= y < 32768):
            raise SafetyError('目标坐标超过窗口命中测试范围')
        result = ctypes.c_size_t()
        send = cls.user32.SendMessageTimeoutW
        send.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t,
                         ctypes.c_ssize_t, ctypes.c_uint, ctypes.c_uint,
                         ctypes.POINTER(ctypes.c_size_t)]
        send.restype = ctypes.c_ssize_t
        point = (x & 0xFFFF) | ((y & 0xFFFF) << 16)
        if not send(hwnd, 0x0084, 0, point, 0x0002, 500, ctypes.byref(result)):
            raise SafetyError("window hit test timed out or failed")
        return ctypes.c_ssize_t(result.value).value

    @classmethod
    def activate(cls, hwnd: int) -> None:
        # Never restore, maximize, resize, or move the shared microclient here.
        # Repositioning the top-level window while clicking browser tabs can be
        # interpreted as a title/tab drag and has caused account disconnects.
        if cls.foreground() == hwnd:
            return
        cls.user32.SetForegroundWindow(hwnd)
        if cls.foreground() == hwnd:
            return
        # Windows can reject a foreground request when the panel (or another
        # desktop app) owns the foreground input queue.  Temporarily attach
        # only the input queues, then retry the focus request.  This changes
        # focus ordering but never restores, moves, resizes, or clicks either
        # window; the attachment is always released in the finally block.
        foreground = cls.foreground()
        foreground_pid = ctypes.c_ulong()
        foreground_thread = cls.user32.GetWindowThreadProcessId(foreground, ctypes.byref(foreground_pid))
        current_thread = cls.kernel32.GetCurrentThreadId()
        attached = bool(foreground_thread and foreground_thread != current_thread and cls.user32.AttachThreadInput(current_thread, foreground_thread, True))
        try:
            cls.user32.BringWindowToTop(hwnd)
            cls.user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                cls.user32.AttachThreadInput(current_thread, foreground_thread, False)
        if cls.foreground() == hwnd:
            return
        # Windows' foreground-lock policy can still reject both calls above
        # even on an unlocked desktop.  A press/release of Alt grants the
        # calling input queue the standard foreground transition privilege;
        # it does not move, resize, restore, or click the game window.
        cls.user32.keybd_event(cls.VK_MENU, 0, 0, 0)
        cls.user32.keybd_event(cls.VK_MENU, 0, cls.KEYEVENTF_KEYUP, 0)
        cls.user32.SetForegroundWindow(hwnd)

    @classmethod
    def verify_pointer(cls, hwnd, x, y):
        point = POINT()
        if not cls.user32.GetCursorPos(ctypes.byref(point)) or (point.x, point.y) != (x, y):
            raise SafetyError('鼠标偏离目标，请确认游戏窗口完整可见且鼠标未被限制')
        child = cls.user32.WindowFromPoint(point)
        if not child or cls.user32.GetAncestor(child, 2) != hwnd:  # GA_ROOT
            raise SafetyError('目标位置被其他窗口遮挡，未发送输入')

    @classmethod
    def _hover(cls, x, y, expected_hwnd, before_down, action):
        if not cls.user32.SetCursorPos(x, y):
            raise SafetyError('SetCursorPos failed' + (' before wheel' if action == 'wheel' else ''))
        # Focus and F12 may change while Flash waits for a stationary cursor.
        time.sleep(0.15)
        if before_down is not None:
            before_down()
        if expected_hwnd is not None:
            if cls.foreground() != expected_hwnd:
                raise SafetyError(f'game window lost foreground during pre-{action} hover')
            if cls.f12_down():
                raise KeyboardInterrupt('F12 before wheel' if action == 'wheel' else 'F12 before mouse down')
            cls.verify_pointer(expected_hwnd, x, y)

    @classmethod
    def click(cls, x: int, y: int, *, expected_hwnd: int | None = None,
              before_down: Callable[[], None] | None = None) -> None:
        cls._hover(x, y, expected_hwnd, before_down, 'click')
        cls.press_left(.06)

    @classmethod
    def press_left(cls, seconds: float) -> None:
        """Release a guarded press even when a pause interrupts the hold."""
        cls.user32.mouse_event(cls.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        try:
            time.sleep(seconds)
        finally:
            cls.user32.mouse_event(cls.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

    @classmethod
    def move(cls, x: int, y: int) -> None:
        if not cls.user32.SetCursorPos(x, y):
            raise SafetyError("SetCursorPos failed before hover")

    @classmethod
    def wheel(cls, x: int, y: int, delta: int, *, before_down=None, expected_hwnd=None) -> None:
        cls._hover(x, y, expected_hwnd, before_down, 'wheel')
        cls.user32.mouse_event(cls.MOUSEEVENTF_WHEEL, 0, 0, ctypes.c_uint32(delta).value, 0)

    @classmethod
    def f12_down(cls) -> bool:
        return bool(cls.user32.GetAsyncKeyState(VK_F12) & 0x8000)
