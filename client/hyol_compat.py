"""Startup checks shared by the desktop and portable distribution. Standard library only."""
from __future__ import annotations

from importlib.util import find_spec
import json
from pathlib import Path
import platform
import struct
import sys

from hyol_browser import open_browser, read_assets


def is_windows():
    return sys.platform == 'win32'


def missing_packages():
    return [package for package, module in (('numpy', 'numpy'), ('Pillow', 'PIL'))
            if find_spec(module) is None]


def _check_game_window(win, info):
    """Observe a potential game surface without activating or capturing it."""
    from hyol_geometry import GameGeometry
    notes = info['recommendations']
    try:
        windows = win.game_windows()
        info['visible_game_windows'] = len(windows)
        if not windows:
            notes.append('未检测到游戏窗口。请先打开火影忍者OL微端并登录，保持窗口可见。')
            return
        if len(windows) != 1:
            notes.append('检测到多个游戏窗口，请在一个微端窗口中打开所需账号标签。')
            return
        hwnd = windows[0]
        if win.user32.IsIconic(hwnd):
            notes.append('请还原最小化的游戏窗口。')
            return
        geometry = GameGeometry(win.rect(hwnd), win.game_content_rect(hwnd))
        l,t,r,b = geometry.content
        info['game_surface_pixels'] = [r-l,b-t]
        left,top,right,bottom = info['desktop']['bounds']
        if not (left <= l < r <= right and top <= t < b <= bottom):
            notes.append('游戏内容区超出桌面，请将整个窗口移到可见区域。')
            return
        info['game_window_ready'] = True
        notes.append('已检测到唯一游戏内容区。开始前请在界面中核对账号标签。')
    except (OSError, RuntimeError, ValueError) as exc:
        notes.append('游戏内容区暂时无法核实，请等待加载完毕后重试。'+str(exc))


def report(root):
    missing = missing_packages()
    info = dict(platform=sys.platform, machine=platform.machine(), python=platform.python_version(),
                bits=8*struct.calcsize('P'), missing=missing, offline_ready=False, runtime_ready=False,
                visible_game_windows=None, game_window_ready=False,
                webview_package=find_spec('webview') is not None, game_input_count=0,
                game_task_started=False, recommendations=[])
    notes = info['recommendations']
    try:
        read_assets(Path(root)/'web')
        info['offline_ready'] = True
    except OSError as exc:
        notes.append(str(exc))
    if not is_windows():
        notes.append('本机可用离线计划和演示。游戏任务需要运行微端的 Windows 桌面。')
    if sys.version_info < (3, 10):
        notes.append('请使用 Python 3.10 或更高版本运行识别和任务。')
    elif missing:
        notes.append('缺少识别依赖。请运行 python -m pip install -r client/requirements-core.txt')
    else:
        try:
            import numpy as np
            from PIL import Image
            from hyol_opencv import backend_info
            from hyol_vision import TemplateStore
            store = TemplateStore(.98)
            asset = Path(root)/'assets/microclient_tab_close_core.bmp'
            with Image.open(asset) as marker:
                image = marker.convert('RGB')
            if not store.match(image, asset, (0, 0, *image.size))[0]:
                raise ValueError('标签模板自检失败')
            info.update(numpy=np.__version__, pillow=Image.__version__, recognition=backend_info())
            if store.backend == 'numpy':
                notes.append('当前使用 NumPy 识别，部分任务可能较慢。')
            if is_windows():
                from hyol_platform import Win32
                from hyol_desktop_bridge import VERSION  # exercise the complete runtime import
                info['runtime_version'] = VERSION
                info['desktop'] = Win32.desktop_metrics()
                info['runtime_ready'] = info['offline_ready'] and bool(info['desktop'])
                if info['runtime_ready']:
                    notes.append('识别库和桌面自检通过。')
                if not info['webview_package']:
                    notes.append('使用系统浏览器即可，无需安装 pywebview。')
                _check_game_window(Win32, info)
        except Exception as exc:
            notes.append('识别或桌面自检失败：' + str(exc))
    return info


def write_report(path, data):
    from hyol_app_paths import atomic_bytes
    atomic_bytes(Path(path), (json.dumps(data, indent=2, ensure_ascii=False)+'\n').encode('utf-8'))


def offline(root, smoke_report=None):
    folder = Path(root)/'web'
    assets = read_assets(folder)
    if smoke_report:
        write_report(smoke_report, dict(mode='demo', success=True, browser_rendered=False,
                     assets_checked=len(assets), game_task_started=False, game_input_count=0))
        return 0
    address = (folder/'index.html').resolve().as_uri()
    if not open_browser(address):
        print('请在浏览器中打开离线计划页', address)
    return 0
