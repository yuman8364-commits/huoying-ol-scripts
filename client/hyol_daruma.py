"""Weekend Daruma challenge. All coordinates are normalized 1920x1032 client pixels."""
from __future__ import annotations

from collections import deque
import statistics
import time
import atexit
from pathlib import Path
from dataclasses import dataclass
from datetime import datetime

import numpy as np
from PIL import Image, ImageGrab

import hyol_scheduler as hs
from hyol_daily_common import checkpoint
from hyol_opencv import native_cv2 as cv2
from hyol_gdi import GDISurface


HOTSPOT = (450, 69, 550, 145)
# Limited-time activities rotate the menu rows. Match the same text template
# anywhere in the proven left menu rather than assuming its September row.
MENU = (475, 340, 690, 745)
CATALOGUE_ARROWS = (('list_down', (595, 753, 645, 800)), ('list_up', (515, 753, 565, 800)))
WEEKEND_PAGE = (880, 245, 1190, 360)
GAME_PAGE = (920, 220, 1300, 325)
REWARD_DIGIT = (1289, 642, 1317, 666)
CHANCE_DIGIT = (1258, 328, 1288, 358)
BAR = (765, 717, 1324, 762)
TARGET_X = 1044
DRUM_POINT = (1045, 645)
DRUM_POINT_OPPOSITE = (1080, 650)
# The lower cylinder shifts sideways as upper layers are removed.
BOTTOM_SELECTION = (960, 610, 1190, 690)
BOTTOM_TRACK_ROI = (900, 615, 1200, 690)
OBTAINED_SLOTS = tuple((754, 402 + 45 * i, 798, 444 + 45 * i) for i in range(6))


class _BarCapture(GDISurface):
    """Reusable screen-sized GDI surface for the timing bar only."""
    error = hs.SafetyError
    init_error = bind_error = '达摩低延迟截图设备初始化失败'
    copy_error = '达摩低延迟判定条截图失败'

    def capture(self) -> tuple[np.ndarray, float, float]:
        return self._capture(dtype=np.int16, include_conversion=False)


_bar_capture: _BarCapture | None = None


def _close_bar_capture() -> None:
    global _bar_capture
    if _bar_capture is not None:
        _bar_capture.close()
        _bar_capture = None


atexit.register(_close_bar_capture)


def is_weekend(at: datetime | None = None) -> bool:
    from hyol_puzzle import activity_day
    return datetime.fromisoformat(activity_day(at or datetime.now())).weekday() >= 5


def _visible(r, name: str, roi: tuple[int, int, int, int], frame: Image.Image | None = None,
             threshold: float = .91) -> bool:
    return r.visible(name, roi, frame, threshold)


def _single_digit(r, prefix: str, roi: tuple[int, int, int, int], frame: Image.Image) -> int:
    matches = [number for number in range(4)
               if (hs.ASSETS / f'{prefix}{number}.bmp').exists()
               and _visible(r, f'{prefix}{number}.bmp', roi, frame, .95)]
    if len(matches) != 1:
        evidence = r.scheduler.save_raw_evidence(frame, r.account, prefix + 'unknown', 'pending')
        raise hs.PendingError(f'达摩次数无法唯一识别：{matches}；画面：{evidence}')
    return matches[0]


def reward_remaining(r, frame: Image.Image | None = None) -> int:
    frame = frame or r.scheduler.capture()
    hs.require_observation(_visible(r, 'daruma_weekend_page.bmp', WEEKEND_PAGE, frame, .93), '达摩剩余奖励次数读取时，周末福利页未确认')
    return _single_digit(r, 'daruma_reward_digit_', REWARD_DIGIT, frame)


def chance_remaining(r, frame: Image.Image | None = None) -> int:
    frame = frame or r.scheduler.capture()
    hs.require_observation(_visible(r, 'daruma_game_page.bmp', GAME_PAGE, frame, .93), '达摩今日剩余机会读取时，挑战页未确认')
    return _single_digit(r, 'daruma_chance_digit_', CHANCE_DIGIT, frame)


def _stable_count(read, r) -> int:
    first = read(r)
    r.scheduler.wait_interruptible(.25)
    second = read(r)
    hs.pending_if(first != second, f'达摩次数尚未稳定：{first}→{second}')
    return second


def _catalogue_arrow_enabled(s, key, roi, frame, *, standalone=False):
    from hyol_anniversary import name, color_fraction
    asset = name(key)
    ok, _, x, y = (s.match(frame, asset, roi, .98) if standalone
                   else s.template(asset, roi, frame, threshold=.98))
    if not ok:
        return False
    with Image.open(s.asset(asset) if standalone else hs.ASSETS/asset) as marker:
        width, height = marker.size
    return color_fraction(frame, (x, y, x+width, y+height), 'gold') > .04


def _find_weekend_catalogue(r, menu_asset):
    """Search the verified rotating catalogue with bounded, guarded paging."""
    from hyol_anniversary import shell_visible, name, _move_clear
    s, visited = r.scheduler, set()
    frame = s.capture()
    for page in range(4):
        if _visible(r, menu_asset, MENU, frame, .95 if menu_asset.endswith('_core.bmp') else .91):
            return True
        if not shell_visible(s, frame):
            return False
        signature = hs.image_hash(frame.crop(MENU))
        for key, roi in CATALOGUE_ARROWS:
            if ((signature,key) not in visited and _catalogue_arrow_enabled(s,key,roi,frame)):
                break
        else:
            return False
        visited.add((signature,key))
        if not s.click_template(r.account,name(key),roi,12,12,
                'daruma_catalogue_'+key+'_'+str(page+1),[name('shell')],
                threshold=.98,anchor_threshold=.98,
                frame_predicate=lambda fresh:shell_visible(s,fresh)
                    and hs.image_hash(fresh.crop(MENU))==signature
                    and _catalogue_arrow_enabled(s,key,roi,fresh)):
            raise hs.PendingError('周末活动目录翻页前发生变化，未重复点击')
        _move_clear(s)
        s.wait_interruptible(.3)
        frame=s.capture()
        hs.require_observation(shell_visible(s,frame), '周末活动目录翻页后页面未核实，保留原页面')
        hs.pending_if(hs.image_hash(frame.crop(MENU)) == signature, '周末活动目录翻页未推进，停止重复点击并保留页面')
        r.event('daruma_catalogue_page_observed',page=page+2,
                detail='已核实活动目录翻页，继续查找周末活动文字')
    return _visible(r,menu_asset,MENU,frame,.95 if menu_asset.endswith('_core.bmp') else .91)


def _open_weekend(r) -> None:
    from hyol_anniversary import shell_visible
    s = r.scheduler
    frame = s.capture()
    if (_visible(r, 'daruma_game_page.bmp', GAME_PAGE, frame, .93)
            or _visible(r, 'daruma_weekend_page.bmp', WEEKEND_PAGE, frame, .93)):
        return
    from hyol_navigation import home_visible
    if home_visible(s, frame):
        r.return_to_main()
        frame = s.capture()
    if not shell_visible(s,frame):
        hs.require_observation(s.main_ready(frame), '达摩入口要求当前账号在木叶主界面或已核实的达摩页面')
        r.click('daruma_hotspot.bmp', HOTSPOT, 27, 27, 'daruma_open_hotspot',
                ['anchor_top_menu.bmp'], threshold=.91)
    # The catalogue animates in after the hotspot click. Wait for the stable
    # text core, rather than choosing a legacy full-row asset from that first
    # transitional frame (the timed badge can cover its right edge).
    core = (hs.ASSETS / 'daruma_weekend_menu_core.bmp').is_file()
    menu_asset = 'daruma_weekend_menu_core.bmp' if core else 'daruma_weekend_menu.bmp'
    threshold = .95 if core else .91
    try:
        deadline = time.monotonic() + 8
        while True:
            frame = s.capture()
            if _visible(r, menu_asset, MENU, frame, threshold):
                break
            if shell_visible(s,frame):
                hs.require_observation(_find_weekend_catalogue(r,menu_asset), '已核实活动目录，但其中未找到周末活动')
                break
            hs.pending_if(time.monotonic() >= deadline, '活动目录加载后仍未确认，保留原页面')
            s.wait_interruptible(.2)
    except hs.PendingError as exc:
        # Opening the hotspot can leave its initial activity over the role
        # strip when the requested entry is absent. Close only the independent
        # title/X pair proven for that initial page; an unknown activity stays
        # untouched. This cleanup gives neither task nor reward credit.
        from hyol_identity_overlays import inspect, dismiss_identity_overlays
        frame = getattr(s, '_last_frame', None)
        frame = frame if frame is not None else s.capture()
        from hyol_anniversary import _close
        catalogue = shell_visible(s,frame)
        overlay = inspect(s, frame)
        if not catalogue and (overlay is None or overlay[0] != 'recharge_activity'):
            raise
        evidence = s.save_raw_evidence(frame, r.account,
                                       'daruma_visible_menu_unconfirmed', 'pending')
        r.event('daruma_entry_unconfirmed', evidence=str(evidence),
                menu_roi=MENU, task_credit=False, reward_credit=False,
                detail='当前可见活动菜单未确认周末活动；不推断全天未开放')
        if catalogue:
            _close(s,r.account)
        else:
            dismiss_identity_overlays(s, r.account, frame, only_kind='recharge_activity')
        if not s.wait_until_main(8):
            raise hs.PendingError('达摩入口未确认，关闭已核实活动页后仍未确认木叶；'
                                  f'原任务保留pending；截图={evidence}') from exc
        returned = s.save_raw_evidence(s.capture(), r.account,
                                      'daruma_menu_unconfirmed_returned', 'verified')
        r.event('daruma_entry_unconfirmed_returned', evidence=str(returned),
                entry_evidence=str(evidence), task_credit=False, reward_credit=False)
        raise hs.PendingError('达摩当前可见活动菜单未确认周末活动；已关闭已核实活动页并回村，'
                              f'原任务保留pending；截图={evidence}') from exc
    r.click(menu_asset, MENU, 30 if core else 65, 8 if core else 15,
            'daruma_open_weekend', [menu_asset], threshold=threshold)
    r.wait('daruma_weekend_page.bmp', WEEKEND_PAGE, 8)


def _go_game(r) -> None:
    frame = r.scheduler.capture()
    if _visible(r, 'daruma_game_page.bmp', GAME_PAGE, frame, .93):
        return
    hs.require_observation(_visible(r, 'daruma_weekend_page.bmp', WEEKEND_PAGE, frame, .93), '达摩挑战入口页未确认')
    r.click('daruma_go.bmp', (1190, 635, 1330, 710), 47, 18, 'daruma_go',
            ['daruma_weekend_page.bmp'], threshold=.91)
    r.wait('daruma_game_page.bmp', GAME_PAGE, 8)


def _trusted_geometry(s):
    checked = getattr(s, '_health_checked_at', None)
    if isinstance(checked, (float, int)) and time.monotonic()-checked >= 3:
        s.capture()  # Even the tight timing loop checks the central disconnect dialog.
    geometry = getattr(s, '_capture_geometry', None)
    if (geometry is None or hs.Win32.foreground() != s.hwnd
            or hs.Win32.rect(s.hwnd) != geometry.window
            or hs.Win32.game_content_rect(s.hwnd) != geometry.content):
        raise hs.SafetyError('达摩计时期间窗口焦点或几何发生变化')
    return geometry


def _screen_roi(geometry, roi):
    x1, y1 = geometry.point(roi[0], roi[1])
    x2, y2 = geometry.point(roi[2]-1, roi[3]-1)
    return x1, y1, x2+1, y2+1


def _normalized_roi_capture(capture, roi):
    frame, at, elapsed = capture.capture()
    size = (roi[2]-roi[0], roi[3]-roi[1])
    if (frame.shape[1], frame.shape[0]) != size:
        started = time.perf_counter()
        frame = np.asarray(Image.fromarray(frame.astype(np.uint8)).resize(size, Image.Resampling.BILINEAR), dtype=np.int16)
        elapsed += time.perf_counter()-started
    return frame, at, elapsed


def _raw_bar(s) -> tuple[np.ndarray, float, float]:
    """Only the timing ROI is copied; full-frame matching is outside this loop."""
    geometry = _trusted_geometry(s)
    s.check_stop()
    global _bar_capture
    bounds = _screen_roi(geometry, BAR)
    if _bar_capture is not None and _bar_capture.bounds != bounds:
        _close_bar_capture()
    if _bar_capture is None:
        _bar_capture = _BarCapture(bounds)
    return _normalized_roi_capture(_bar_capture, BAR)


def moving_column(baseline: np.ndarray, frame: np.ndarray) -> int | None:
    if frame.shape != baseline.shape or frame.ndim != 3:
        return None
    columns = _flame_columns(frame)
    return columns[0] if len(columns) == 1 else None


def _flame_columns(frame: np.ndarray) -> list[int]:
    # The flame is brighter than all five static bar bands. Starting the game
    # repaints several wide bands, so pre-game frame subtraction is unreliable.
    if cv2 is not None and frame.size and frame.shape[2] == 3 and frame.dtype in (np.uint8, np.int16):
        mask = cv2.inRange(frame, (220, 155, -32768), (32767, 32767, 114))
        score = cv2.reduce(mask, 0, cv2.REDUCE_SUM, dtype=cv2.CV_32S)[0] // 255
    else:
        red, green, blue = frame[:, :, 0], frame[:, :, 1], frame[:, :, 2]
        score = ((red >= 220) & (green >= 155) & (blue < 115)).sum(axis=0)
    # Pad both ends so edge-touching runs also have two transitions.
    selected = np.concatenate(([False], score >= 5, [False]))
    edges = np.flatnonzero(selected[1:] != selected[:-1])
    return [BAR[0] + int((a + b - 1) // 2) for a, b in edges.reshape(-1, 2)
            if 5 <= b - a <= 30 and score[a:b].max() >= 8]


def judgment_column_from_trace(path: str) -> int | None:
    with np.load(path) as trace:
        return _trace_judgment(trace['frames'], trace['roi'])


def _trace_judgment(frames, roi):
    left, top, right, bottom = map(int, roi)
    if not (left <= BAR[0] and top <= BAR[1] and right >= BAR[2] and bottom >= BAR[3]):
        return None
    fixed = []
    for frame in frames:
        bar = frame[BAR[1]-top:BAR[3]-top, BAR[0]-left:BAR[2]-left]
        columns = _flame_columns(bar if bar.dtype == np.uint8 else bar.astype(np.int16, copy=False))
        near = [x for x in columns if abs(x - TARGET_X) <= 95]
        if len(near) == 1 and any(abs(x - TARGET_X) >= 150 for x in columns):
            fixed.append(near[0])
    if len(fixed) < 3 or max(fixed) - min(fixed) > 8:
        return None
    return int(round(statistics.median(fixed)))


def _white_pixels(frame):
    red, green, blue = frame.transpose(2, 0, 1)
    return (red >= 210) & (green >= 210) & (blue >= 210)


def _white_columns(frame, cv):
    if cv is not None and frame.shape[2:] == (3,) and frame.dtype in (np.uint8, np.int16):
        mask = cv.inRange(frame, (210, 210, 210), (32767, 32767, 32767))
        return cv.reduce(mask, 0, cv.REDUCE_SUM, dtype=cv.CV_32S)[0] >= 2*255
    mask = _white_pixels(frame) if frame.shape[2:] == (3,) else (frame[:, :, :3] >= 210).all(2)
    return mask.sum(0) >= 2


def bottom_selected(frame: np.ndarray) -> bool:
    if frame.shape != (BOTTOM_SELECTION[3] - BOTTOM_SELECTION[1],
                       BOTTOM_SELECTION[2] - BOTTOM_SELECTION[0], 3):
        return False
    return int(np.count_nonzero(_white_pixels(frame))) >= 180


def selected_bottom_bounds(frame: np.ndarray) -> tuple[int, int] | None:
    if frame.shape != (BOTTOM_TRACK_ROI[3] - BOTTOM_TRACK_ROI[1],
                       BOTTOM_TRACK_ROI[2] - BOTTOM_TRACK_ROI[0], 3):
        return None
    columns = np.flatnonzero(_white_columns(frame, cv2))
    if len(columns) < 65:
        return None
    left = BOTTOM_TRACK_ROI[0] + int(columns[0])
    right = BOTTOM_TRACK_ROI[0] + int(columns[-1])
    if not 70 <= right - left <= 155 or right >= 1190 or left <= 910:
        return None
    return left, right


def obtained_count(before: Image.Image, current: Image.Image) -> int:
    left, top, _, _ = OBTAINED_SLOTS[0]
    region = left, top, *OBTAINED_SLOTS[-1][2:]
    first, now = (hs.rgb_region(frame, region) for frame in (before, current))
    filled = []
    for x1, y1, x2, y2 in OBTAINED_SLOTS:
        area = np.s_[y1-top:y2-top, x1-left:x2-left]
        filled.append(float(np.abs(first[area] - now[area]).mean()) >= 30.0)
    if filled != sorted(filled, reverse=True):
        raise hs.PendingError(f'达摩奖励图标顺序异常：{filled}')
    return sum(filled)


@dataclass(frozen=True)
class Motion:
    x: int
    velocity: float
    direction: int
    captured_at: float
    capture_seconds: float


def _sweep_fit(samples, *, forward):
    # The pointer teleports to the left edge at the end of a sweep. Fit only
    # the current uninterrupted sweep; adjacent-frame deltas are too noisy.
    recent = []
    for row in reversed(samples):
        if recent:
            x = recent[-1][1]
            if forward and row[1] == x:
                recent[-1] = row  # retain the first capture of a repeated position
                continue
            if len(recent) == 40 or (forward and x < row[1]-30) or abs(x-row[1]) > 100:
                break
        recent.append(row)
    recent.reverse()
    if forward and recent:
        # Keep up to forty distinct positions from this same sweep. At 30 Hz,
        # 0.65s supplied too few points to resolve the final seven-pixel band;
        # 1.3s averages Flash's quantized positions without weakening any fit,
        # direction, prediction-horizon or uncertainty gate.
        cutoff = recent[-1][0] - 1.3
        recent = [row for row in recent if row[0] >= cutoff]
    if len(recent) < 6 or recent[-1][0] - recent[0][0] < .18:
        return None
    dtype = None if forward else float
    start = recent[0][0]
    ts = np.asarray([row[0]-start for row in recent], dtype=dtype)
    xs = np.asarray([row[1] for row in recent], dtype=dtype)
    velocity, intercept = np.polyfit(ts, xs, 1)
    errors = xs - (velocity*ts + intercept)
    residual = float(np.abs(errors).max())
    if not 80 <= (velocity if forward else abs(velocity)) <= 2500 or residual > (7 if forward else 9):
        return None
    return recent, ts, velocity, velocity*ts[-1]+intercept, errors, residual


def estimate_motion(samples: list[tuple[float, int, float]]) -> Motion | None:
    if len(samples) < 6:
        return None
    fit = _sweep_fit(samples, forward=False)
    if fit is None:
        return None
    recent, _, velocity, x, _, _ = fit
    captured_at, _, capture_seconds = recent[-1]
    return Motion(int(round(x)), velocity, 1 if velocity > 0 else -1, captured_at, capture_seconds)


def predicted_hit_seconds(motion: Motion, target_x: int, latency_seconds: float,
                          now: float) -> float | None:
    crossing = (target_x - motion.x) / motion.velocity
    dispatch_in = motion.captured_at + crossing - latency_seconds - now
    if crossing < 0 or crossing > .42 or dispatch_in < -.012:
        return None
    return max(0.0, dispatch_in)


def _pointer_still_moving(s, baseline: np.ndarray) -> bool:
    first, _at, _duration = _raw_bar(s)
    s.wait_interruptible(.12)
    second, _at, _duration = _raw_bar(s)
    a = moving_column(baseline, first)
    b = moving_column(baseline, second)
    return a is not None and b is not None and abs(a - b) >= 4


def _fast_strike(r, motion: Motion, delay: float, click_label: str, *, expected_point=None) -> float | None:
    s = r.scheduler
    if s.no_content_clicks or s.active != r.account:
        raise hs.SafetyError('达摩敲击没有当前账号内容点击权限')
    _trusted_geometry(s)
    hs.pending_if(s.state.action_status(r.account.name, click_label) != 'new', '达摩敲击动作结果未核实，禁止重复输入')
    target_at = time.perf_counter() + delay
    s.state.set_action(r.account.name, click_label, 'pending',
                       f'敲击前落盘 x={motion.x},v={motion.velocity:.1f},dir={motion.direction}')
    remaining = target_at - time.perf_counter()
    if remaining < -.012:
        s.state.set_action(r.account.name, click_label, 'new', '落盘耗时超过本次时窗，未发送敲击')
        return None
    if remaining > 0:
        time.sleep(remaining)
    s.check_stop()
    _trusted_geometry(s)
    s.check_input_pause()
    if expected_point is None:
        raise hs.SafetyError('未确认达摩敲击的鼠标位置')
    hs.Win32.verify_pointer(s.hwnd, *expected_point)
    t = time.perf_counter()
    hs.Win32.press_left(.018)
    s.click_count += 1
    s.content_click_count += 1
    post_bar, post_at, _post_duration = _raw_bar(s)
    post_x = moving_column(post_bar, post_bar)
    s.event('daruma_strike_sent', r.account, x=motion.x, velocity=motion.velocity,
            direction=motion.direction, scheduled_wait_ms=round(delay * 1000, 2), action=click_label,
            post_x=post_x, post_elapsed_ms=round((post_at-t)*1000, 2))
    rec = r.record('weekend')
    if rec.get('calibration_retry_authorized'):
        rec['calibration_retry_authorized'] = False
        rec['calibration_retry_used_at'] = hs.now_iso()
        r.save()
    return t


def _record_strike_animation(r, action: str, *, analyze=False):
    """Capture a short read-only trace so an ambiguous hit can be reviewed."""
    trace_roi = (740, 420, 1340, 785)
    geometry = _trusted_geometry(r.scheduler)
    capture = _BarCapture(_screen_roi(geometry, trace_roi))
    frames: list[np.ndarray] = []
    timestamps: list[float] = []
    try:
        deadline = time.perf_counter() + .75
        while time.perf_counter() < deadline:
            r.scheduler.check_stop()
            _trusted_geometry(r.scheduler)
            frame, at, _elapsed = _normalized_roi_capture(capture, trace_roi)
            frames.append(frame.astype(np.uint8))
            timestamps.append(at)
            time.sleep(.012)
    finally:
        capture.close()
    directory = hs.LOGS / 'daruma_traces'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{action}.npz'
    captured = np.stack(frames)
    del frames
    np.savez_compressed(path, frames=captured, timestamps=np.asarray(timestamps),
                        roi=np.asarray(trace_roi), screen_roi=np.asarray(capture.bounds),
                        window=np.asarray(geometry.window), content=np.asarray(geometry.content))
    # Preserve the compressed replay; the live path already owns those pixels.
    return (str(path), _trace_judgment(captured, trace_roi)) if analyze else str(path)


def _close_game(r, action):
    r.click('daruma_game_close.bmp', (1330, 288, 1385, 345), 16, 16, action, ['daruma_game_page.bmp'])
    _open_weekend(r)


def _game_over(r, frame):
    return _visible(r, 'daruma_game_over.bmp', (925, 415, 1170, 510), frame, .84)


def _bottom_bounds(s):
    geometry = _trusted_geometry(s)
    bounds = _screen_roi(geometry, BOTTOM_TRACK_ROI)
    frame = ImageGrab.grab(bbox=bounds, all_screens=True).convert('RGB')
    if geometry != _trusted_geometry(s) or frame.size != (bounds[2]-bounds[0], bounds[3]-bounds[1]):
        raise hs.SafetyError('达摩采样期间窗口位置或截图尺寸变化')
    l, t, r, b = BOTTOM_TRACK_ROI
    if frame.size != (r-l, b-t):
        frame = frame.resize((r-l, b-t), Image.Resampling.BILINEAR)
    return selected_bottom_bounds(np.asarray(frame))


def _play_once(r, before_reward: int, before_chance: int, *, resume: bool = False) -> None:
    s, rec = r.scheduler, r.record('weekend')
    index = int(rec.get('attempts_started', 0)) + (0 if resume else 1)
    base = f'daruma_{hs.slug(r.account.name)}_{s.state.day}_{index}'
    start_action = base + '_start'
    start_status = s.state.action_status(r.account.name, start_action)
    hs.require_observation(start_status in (('pending', 'done') if resume else ('new',)),
                           '达摩上局动作未对账；禁止重复启动或敲击')
    frame = s.capture()
    if resume:
        pre_path = rec.get('last_before_evidence', '')
        hs.require_observation(pre_path, '达摩续局缺少开始前证据，不能猜测机会数')
    else:
        pre_path = s.save_raw_evidence(frame, r.account, base + '_before', 'before')
        checkpoint(r, rec, hits_verified=0, last_before_evidence=str(pre_path),
                   last_chance_before=before_chance, last_reward_before=before_reward)
    with Image.open(pre_path) as image:
        before_game = image.convert('RGB')
    observed = obtained_count(before_game, frame)
    recorded = int(rec.get('hits_verified', 0))
    if observed == recorded + 1 and resume:
        prior_root = base + ('_strike' if recorded == 0 else f'_strike_{observed}')
        retry = int(rec.get('layer_retry', 0))
        prior = prior_root if retry == 0 else f'{prior_root}_retry_{retry}'
        hs.pending_if(s.state.action_status(r.account.name, prior) != 'pending', '达摩奖励图标增加，但上一敲击动作状态不符')
        s.commit_action(r.account, prior, f'已获得图标{recorded}→{observed}')
        recorded = observed
        checkpoint(r, rec, hits_verified=observed, layer_retry=0)
    elif observed != recorded:
        raise hs.PendingError(f'达摩已获得图标与断点不符：画面{observed}，断点{recorded}')

    def settle(*, strike=None, stopped_x=None, motion=None, gained=None):
        # A six-icon receipt is already aligned with the last verified action.
        # Ordinary game-over needs both a stopped flame and a one-reward decrease.
        six_icons = strike is None
        evidence = rec['last_after_evidence']
        current_chance = _stable_count(chance_remaining, r)
        if current_chance >= before_chance:
            raise hs.PendingError('达摩结算页机会变化未核实' if six_icons else f'达摩敲击后机会未减少，结果不明：{evidence}')
        if s.state.action_status(r.account.name, start_action) == 'pending':
            s.commit_action(r.account, start_action, f'游戏机会{before_chance}→{current_chance}')
        if six_icons:
            checkpoint(r, rec, six_icons_verified=True, game_over_verified=True,
                       final_game_evidence=evidence, last_chance_after=current_chance)
        elif s.state.action_status(r.account.name, strike) == 'pending':
            s.commit_action(r.account, strike, f'游戏已结束，图标{recorded}→{gained}，奖励待核实')
        _close_game(r, base + '_close')
        current_reward = _stable_count(reward_remaining, r)
        offset = 0 if six_icons else stopped_x - TARGET_X
        if abs(offset) > 10 and motion is not None:
            adjustment = offset / motion.velocity
            rec['timing_correction_seconds'] = round(max(-.08, min(.08,
                float(rec.get('timing_correction_seconds', 0.0)) + adjustment)), 5)
            r.event('daruma_timing_adjusted', stopped_x=stopped_x,
                    direction=motion.direction, correction=rec['timing_correction_seconds'])
        if current_reward != before_reward - 1:
            hs.pending_if(six_icons, f'达摩六图标结算后奖励次数未按1减少：{before_reward}→{current_reward}')
            checkpoint(r, rec, remaining=current_reward)
            if current_reward == before_reward and current_chance > 0:
                r.event('daruma_miss_verified', reward_remaining=current_reward,
                        chance_remaining=current_chance, stopped_x=stopped_x, evidence=evidence)
                return
            raise hs.PendingError(f'达摩敲击未核实奖励次数减少1：{before_reward}→{current_reward}；证据：{evidence}')
        hs.pending_if(abs(offset) > 10, f'达摩奖励次数减少，但指针未停在Perfect中心：{stopped_x}；证据：{evidence}')
        checkpoint(r, rec, remaining=current_reward, perfect_count=int(rec.get('perfect_count', 0))+1, last_error='')
        r.event('daruma_perfect_verified', before=before_reward, remaining=current_reward,
                chance_before=before_chance, chance_after=current_chance, evidence=evidence)

    if observed == len(OBTAINED_SLOTS) and _game_over(r, frame):
        final_action = base + '_strike_6'
        trace = rec.get('last_animation_trace', '')
        if (s.state.action_status(r.account.name, final_action) != 'done'
                or not Path(trace).is_file()
                or not Path(rec.get('last_after_evidence', '')).is_file()):
            raise hs.PendingError('达摩六个图标与最终动作证据未对齐')
        return settle()
    strike_root = base + ('_strike' if recorded == 0 else f'_strike_{recorded + 1}')
    retry = int(rec.get('layer_retry', 0))
    hs.pending_if(retry > 2 and not rec.get('calibration_retry_authorized'), '达摩同层空击已达安全上限；保留当前局，禁止再次敲击')
    strike_action = strike_root if retry == 0 else f'{strike_root}_retry_{retry}'
    baseline = np.asarray(frame.crop(BAR).convert('RGB'), dtype=np.int16)

    def record_miss(*, resuming=False):
        s.commit_action(r.account, strike_action, '图标未增加、游戏未结束且指针仍在移动；本次为空击')
        rec['layer_retry'] = retry + 1
        hs.pending_if(resuming and rec['layer_retry'] > 2, '达摩同层空击超过2次，保留当前局人工核查')
        rec['hammer_side'] = 'right' if rec.get('hammer_side', 'left') == 'left' else 'left'
        rec.pop('preferred_direction', None)
        r.save()

    if s.state.action_status(r.account.name, strike_action) == 'pending' and resume:
        prior_path = rec.get('last_after_evidence', '')
        hs.require_observation(prior_path, '达摩上次敲击未决且缺少敲击后证据')
        with Image.open(prior_path) as prior_image:
            prior_frame = prior_image.convert('RGB')
        if (obtained_count(before_game, prior_frame) != recorded
                or _game_over(r, prior_frame)
                or not _pointer_still_moving(s, baseline)):
            raise hs.PendingError('达摩上次敲击结果仍不确定，禁止重复输入')
        record_miss(resuming=True)
        retry = rec['layer_retry']
        strike_action = f'{strike_root}_retry_{retry}'
    hs.pending_if(s.state.action_status(r.account.name, strike_action) != 'new', '达摩本层敲击尚未核实，禁止重复输入')
    if resume and start_status == 'pending' and chance_remaining(r, frame) < before_chance:
        s.commit_action(r.account, start_action, '游戏机会已减少，当前局仍在进行')
    if not resume:
        guarded = s.content_guard(r.account, ['daruma_game_page.bmp'], anchor_threshold=.92)
        ok, _score, sx, sy = s.template('daruma_start.bmp', (890, 480, 1200, 600), guarded, threshold=.92)
        hs.require_observation(ok, '达摩开始按钮未确认，未消耗本局机会')
        start_point = s.screen_point(sx + 105, sy + 46)
        s.state.set_action(r.account.name, start_action, 'pending', '开始前写入，等待游戏机会变化核实')
        checkpoint(r, rec, attempts_started=index)
        s.check_input_pause()
        hs.Win32.move(*start_point)
        time.sleep(.035)
        s.check_input_pause()
        _trusted_geometry(s)
        hs.Win32.verify_pointer(s.hwnd, *start_point)
        hs.Win32.press_left(.018)
        s.click_count += 1
        s.content_click_count += 1
        s.event('daruma_game_started', r.account, attempt=index, reward_before=before_reward,
                chance_before=before_chance, evidence=str(pre_path))
    hs.pending_if(_game_over(r, frame), '达摩游戏已结束但结束结果未对账，禁止继续敲击')
    # Hover first, then locate the current lowest rim. A weak strike can slide
    # that rim sideways by 50 px, so a fixed click can land outside its body.
    s.check_input_pause()
    hs.Win32.move(*s.screen_point(*DRUM_POINT))
    s.wait_interruptible(.12)
    bounds = _bottom_bounds(s)
    hs.pending_if(bounds is None, '达摩最下层当前位置无法测定，零敲击')
    centre = round((bounds[0] + bounds[1]) / 2)
    side = rec.get('hammer_side', 'left')
    strike_point = (centre + (20 if side == 'right' else -20), 650)
    checkpoint(r, rec, last_bottom_bounds=bounds, last_bottom_click=strike_point)
    point = s.screen_point(*strike_point)
    s.check_input_pause()
    hs.Win32.move(*point)
    selection_deadline = time.perf_counter() + .28
    while time.perf_counter() < selection_deadline:
        observed_bounds = _bottom_bounds(s)
        if observed_bounds is not None and abs(sum(observed_bounds) / 2 - centre) <= 8:
            break
        time.sleep(.015)
    else:
        evidence = s.save_raw_evidence(s.capture(), r.account, base + '_bottom_not_selected', 'pending')
        raise hs.PendingError(f'达摩最下层未出现白色选中轮廓，零敲击：{evidence}')
    samples = deque(maxlen=48)
    timings: list[float] = []
    recent_velocities = deque(maxlen=5)
    deadline = time.perf_counter() + 7.0
    strike_at = None
    last_motion = None
    correction = float(rec.get('timing_correction_seconds', 0.0))
    while time.perf_counter() < deadline:
        bar, midpoint, elapsed = _raw_bar(s)
        timings.append(elapsed)
        column = moving_column(baseline, bar)
        if column is None:
            continue
        samples.append((midpoint, column, elapsed))
        motion = estimate_motion(samples)
        if motion is None:
            continue
        recent_velocities.append(motion.velocity)
        if len(recent_velocities) < 5 or max(recent_velocities) - min(recent_velocities) > 16:
            continue
        last_motion = motion
        capture_latency = statistics.median(timings[-8:]) / 2
        hs.pending_if(capture_latency > .006, '达摩低延迟截图超过12毫秒，本轮零敲击')
        # The event crosses the centre when the down message reaches Flash.
        latency = min(.30, max(0.0, float(rec.get(
            'measured_judgment_latency_seconds', capture_latency + .008 + correction))))
        wait = predicted_hit_seconds(motion, TARGET_X, latency, time.perf_counter())
        if wait is None:
            continue
        strike_at = _fast_strike(r, motion, wait, strike_action, expected_point=point)
        if strike_at is not None:
            break
    rec['last_capture_latency_ms'] = round(statistics.median(timings) * 1000, 2) if timings else None
    rec['last_motion'] = vars(last_motion) if last_motion else None
    if strike_at is not None:
        rec['last_used_judgment_latency_seconds'] = round(latency, 5)
    r.save()
    if strike_at is None:
        evidence = s.save_raw_evidence(s.capture(), r.account, base + '_timing_unknown', 'pending')
        raise hs.PendingError(f'达摩移动指针未可靠定位，零敲击；保留现场：{evidence}')
    trace_path, judgment_x = _record_strike_animation(r, strike_action, analyze=True)
    rec['last_animation_trace'] = trace_path
    rec['last_judgment_x'] = judgment_x
    if judgment_x is not None and last_motion is not None:
        correction_by_trace = (judgment_x - TARGET_X) / last_motion.velocity
        rec['measured_judgment_latency_seconds'] = round(max(0.0, min(.30,
            latency + correction_by_trace)), 5)
        s.event('daruma_judgment_timing_measured', r.account, action=strike_action,
                judgment_x=judgment_x, centre=TARGET_X, velocity=last_motion.velocity,
                previous_latency=round(latency, 5),
                next_latency=rec['measured_judgment_latency_seconds'], trace=trace_path)
    r.save()
    # The large Perfect animation briefly paints over lower reward slots and
    # can make one hit look like two. Let it clear before counting icons.
    s.wait_interruptible(.7)
    end_deadline = time.monotonic() + (10 if recorded + 1 == len(OBTAINED_SLOTS) else 4)
    while True:
        after = s.capture()
        ended = _game_over(r, after)
        gained = obtained_count(before_game, after)
        if time.monotonic() >= end_deadline or ended or gained == recorded + 1 < len(OBTAINED_SLOTS):
            break
        s.wait_interruptible(.15)
    after_path = s.save_raw_evidence(after, r.account, base + '_after', 'after')
    checkpoint(r, rec, last_after_evidence=str(after_path), last_strike_at=strike_at)
    if gained == recorded + 1:
        s.commit_action(r.account, strike_action, f'最下层命中，已获得图标{recorded}→{gained}')
        checkpoint(r, rec, hits_verified=gained, layer_retry=0)
        r.event('daruma_layer_hit_verified', layer=gained, evidence=str(after_path))
    elif gained != recorded:
        raise hs.PendingError(f'达摩敲击后图标数量跳变：{recorded}→{gained}；{after_path}')
    if not ended:
        if gained == recorded + 1:
            if rec.pop('calibration_single_strike', False):
                r.save()
                raise hs.PendingError(f'达摩校准敲击已核实图标{gained}，先复核动画再敲下一层：{trace_path}')
            hs.pending_if(gained >= len(OBTAINED_SLOTS), f'达摩六层已敲中但结算页尚未出现；保留画面：{after_path}')
            return _play_once(r, before_reward, before_chance, resume=True)
        if rec.pop('calibration_single_strike', False):
            if _pointer_still_moving(s, baseline):
                s.commit_action(r.account, strike_action,
                                '校准单次敲击后图标未增加、游戏未结束且指针仍在移动')
                rec['layer_retry'] = retry + 1
                if judgment_x is not None:
                    rec['hammer_side'] = 'right' if rec.get('hammer_side', 'left') == 'left' else 'left'
            r.save()
            raise hs.PendingError(f'达摩校准敲击未增加图标，禁止继续输入；动画：{trace_path}')
        if _pointer_still_moving(s, baseline):
            record_miss()
            if rec['layer_retry'] <= 2:
                r.event('daruma_miss_retry_opposite', layer=recorded + 1,
                        next_hammer_side=rec['hammer_side'], evidence=str(after_path))
                return _play_once(r, before_reward, before_chance, resume=True)
        raise hs.PendingError(f'达摩敲击后既无新图标，也未结束；禁止重复敲击：{after_path}')
    rec.pop('calibration_single_strike', None)
    r.save()
    # The pre-game bar itself prints "Perfect". Require the game-over overlay
    # and final stopped flame, then check the reward counter.
    stopped_x = moving_column(baseline, np.asarray(after.crop(BAR).convert('RGB'), dtype=np.int16))
    if stopped_x is None:
        stopped_x = judgment_x
    checkpoint(r, rec, last_stopped_x=stopped_x)
    hs.pending_if(stopped_x is None, f'达摩结束后指针位置未知，不能判定Perfect：{after_path}')
    return settle(strike=strike_action, stopped_x=stopped_x, motion=last_motion, gained=gained)


def run(r) -> None:
    if not is_weekend():
        r.event('weekend_calendar_skip', detail='周末活动已按公告五点结束；未识别游戏')
        return
    s, rec = r.scheduler, r.record('weekend')
    if int(rec.get('hits_verified', 0)) == 5:
        final_path = Path(rec.get('last_after_evidence', ''))
        before_path = Path(rec.get('last_before_evidence', ''))
        if final_path.is_file() and before_path.is_file():
            with Image.open(final_path) as final_image, Image.open(before_path) as before_image:
                if (obtained_count(before_image, final_image) == 6
                        and _game_over(r, final_image)
                        and _visible(r, 'daruma_chance_digit_0.bmp', CHANCE_DIGIT,
                                     final_image, .95)):
                    base = f'daruma_{hs.slug(r.account.name)}_{s.state.day}_{int(rec["attempts_started"])}'
                    final_action = base + '_strike_6'
                    hs.pending_if(s.state.action_status(r.account.name, final_action) != 'pending', '达摩六图标证据与最后一击动作状态不符')
                    s.commit_action(r.account, final_action,
                                    f'结算画面六图标、机会0；{final_path}')
                    start_action = base + '_start'
                    if s.state.action_status(r.account.name, start_action) == 'pending':
                        s.commit_action(r.account, start_action, '结算画面机会0')
                    checkpoint(r, rec, hits_verified=6, six_icons_verified=True, game_over_verified=True,
                               final_game_evidence=str(final_path), last_chance_after=0)
                    r.event('daruma_finished_evidence_reconciled', evidence=str(final_path),
                            hits=6, chance_remaining=0)
    if 'preferred_direction' in rec:
        # Older checkpoints treated the one-way pointer as bidirectional.
        # Preserve the requested opposite hammer side on an in-flight retry.
        if int(rec['preferred_direction']) == -1 and 'hammer_side' not in rec:
            rec['hammer_side'] = 'right'
        rec.pop('preferred_direction', None)
        r.save()
    _open_weekend(r)
    if _visible(r, 'daruma_game_page.bmp', GAME_PAGE):
        if not _visible(r, 'daruma_start.bmp', (890, 480, 1200, 600)):
            previous = rec.get('last_before_evidence', '')
            hs.require_observation(previous, '达摩挑战仍在进行，但缺少上局开始前证据')
            try:
                before_frame = Image.open(previous).convert('RGB')
            except OSError as exc:
                raise hs.PendingError('达摩上局证据无法读取，不能猜测剩余机会') from exc
            previous_chance = chance_remaining(r, before_frame)
            previous_reward = int(rec.get('last_reward_before', rec.get('remaining', -1)))
            hs.require_observation(1 <= previous_reward <= 3, '达摩上局奖励次数未核实，禁止续敲')
            _play_once(r, previous_reward, previous_chance, resume=True)
        else:
            _close_game(r, 'daruma_close_unstarted')
    remaining = _stable_count(reward_remaining, r)
    checkpoint(r, rec, remaining=remaining)
    if remaining == 0:
        rec['zero_verified'] = True
    while remaining > 0:
        s.check_stop()
        _open_weekend(r)
        _go_game(r)
        chance = _stable_count(chance_remaining, r)
        hs.pending_if(chance == 0, f'达摩奖励剩余{remaining}，但今日机会已耗尽')
        _play_once(r, remaining, chance)
        remaining = int(rec['remaining'])
    final = s.save_raw_evidence(s.capture(), r.account, 'daruma_reward_zero', 'verified')
    checkpoint(r, rec, remaining=0, zero_verified=True, zero_evidence=str(final))
    r.click('daruma_weekend_close.bmp', (1330, 288, 1385, 345), 16, 16,
            'daruma_weekend_close_zero', ['daruma_weekend_page.bmp'])
    hs.require_observation(s.wait_until_main(10), '达摩奖励次数0，但关闭活动页后未确认回村')
