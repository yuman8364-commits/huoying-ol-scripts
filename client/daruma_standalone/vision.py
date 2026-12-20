"""Pure observations in canonical game coordinates; no input or state writes."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import statistics

import numpy as np
from PIL import Image

from hyol_daruma import (BAR, CHANCE_DIGIT as CHANCE, GAME_PAGE, HOTSPOT,
                         OBTAINED_SLOTS as SLOTS, WEEKEND_PAGE, _flame_columns,
                         _sweep_fit, _white_columns)
from hyol_opencv import native_cv2 as cv2
from hyol_scheduler import OFFLINE_DIALOGS, TemplateStore, _standard_store
from hyol_vision import channel_bounds
from .paths import ROOT, SAMPLES


ASSETS = ROOT / 'assets'
CLOSE = (1330, 288, 1385, 345)
START = (890, 480, 1200, 600)
OVER = (925, 415, 1170, 510)
REWARD = (1289, 635, 1317, 666)
BOTTOM = (880, 610, 1230, 690)
TRACE = (740, 390, 1340, 785)
IDENTITY = (105, 84, 265, 104)


class Pending(RuntimeError):
    """An observation is insufficient to authorize another input."""

    @classmethod
    def when(cls, blocked, reason):
        if blocked:
            raise cls(reason)


class Stopped(Pending):
    pass


def groups(mask: np.ndarray, max_gap: int = 0) -> list[tuple[int, int]]:
    indices = np.flatnonzero(mask)
    if not len(indices):
        return []
    if max_gap >= 0 and indices[-1] - indices[0] + 1 == len(indices):
        return [(int(indices[0]), int(indices[-1]) + 1)]
    cuts = np.flatnonzero(indices[1:] - indices[:-1] > max_gap + 1) + 1
    starts = [int(indices[0]), *indices[cuts].tolist()]
    ends = [*(indices[cuts-1] + 1).tolist(), int(indices[-1]) + 1]
    return list(zip(starts, ends))


def identity_mask(crop: Image.Image) -> np.ndarray:
    minimum, maximum = channel_bounds(crop)
    # White HUD glyphs survive the known modal dimming; colored map pixels do not.
    # The final eight HUD rows contain an animated stamina-bar sparkle.
    # Preserve only the enrolled name text rows; never weaken the match floor.
    result = np.zeros(minimum.shape, bool)
    maximum, minimum = maximum[:12], minimum[:12]
    peak = float(np.quantile(maximum, .99))
    if peak >= 30:
        result[:12] = (minimum >= peak*.75) & (maximum - minimum <= 38)
    return result


def f1(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        return 0.0
    left, right = (np.count_nonzero(mask) if mask.dtype == bool else mask.sum() for mask in (a, b))
    if min(int(left), int(right)) < 12:
        return 0.0
    return float(2 * np.count_nonzero(np.logical_and(a, b)) / (left + right))


def binding_matches(expected, current):
    return (expected['key'] == current['key'] and expected['session'] == current['session']
            and f1(np.asarray(expected['identity'], bool), np.asarray(current['identity'], bool)) >= .94)


def layer_count(frame: Image.Image | np.ndarray, origin=(0, 0)) -> int:
    """Classify the six tiles from one image crop or the same RGB strip saved in a trace."""
    x, y = origin
    box = (SLOTS[0][0]-x, SLOTS[0][1]-y, SLOTS[-1][2]-x, SLOTS[-1][3]-y)
    if (isinstance(frame, np.ndarray) and frame.dtype == np.uint8 and box[:2] == (0, 0)
            and frame.shape == (box[3], box[2], 3)):
        pixels = frame
    else:
        source = Image.fromarray(frame) if isinstance(frame, np.ndarray) else frame
        region = source.crop(box)
        pixels = region if region.mode == 'RGB' else region.convert('RGB')
    red, green, blue = np.asarray(pixels, dtype=np.int16).transpose(2, 0, 1)
    high = np.maximum(np.maximum(red, green), blue)
    spread = high - np.minimum(np.minimum(red, green), blue)
    dark = (high < 70) & (spread < 20)
    items = (high > 95) & (spread > 35)
    # The original 1.8 and 2.0 ratios are exact in the widened RGB range.
    background = (red >= 24) & (red*5 > green*9) & (red > blue*2)
    filled = []
    top = SLOTS[0][1]
    for _, y1, _, y2 in SLOTS:
        rows = slice(y1-top, y2-top)
        size = dark[rows].size
        neutral_dark = np.count_nonzero(dark[rows])/size
        if neutral_dark >= .20 and np.count_nonzero(items[rows])/size >= .07:
            filled.append(True)
        elif neutral_dark < .12 and np.count_nonzero(background[rows])/size >= .80:
            filled.append(False)
        else:
            raise Pending('奖励图标被动画遮挡或格子状态不明确')
    count = sum(filled)
    Pending.when(filled != [True]*count + [False]*(6-count), '奖励图标不连续，不能确认已击飞层数')
    return count


def moving_column(columns, judgment=None):
    """A verified old judgment is a stationary marker, never a new pointer."""
    if len(columns) == 1:
        return columns[0]
    if judgment is not None and any(abs(x-judgment) <= 4 for x in columns):
        moving = [x for x in columns if abs(x-judgment) > 12]
        if len(moving) == 1:
            return moving[0]
    return None


def bottom_bounds(pixels: np.ndarray) -> tuple[int, int] | None:
    if pixels.shape[:2] != (BOTTOM[3]-BOTTOM[1], BOTTOM[2]-BOTTOM[0]):
        return None
    selected = _white_columns(pixels, cv2)
    candidates = [(BOTTOM[0]+a, BOTTOM[0]+b-1)
                  for a, b in groups(selected, 5) if 70 <= b-a <= 158]
    return candidates[0] if len(candidates) == 1 else None


def flame_columns(pixels: np.ndarray) -> list[int]:
    return _flame_columns(pixels if pixels.dtype == np.uint8 else pixels.astype(np.int16, copy=False))


def perfect_zone(pixels: np.ndarray) -> tuple[int, int]:
    # A qualifying band ends within 4 + 89/2 columns of the centre.
    # Include the next three columns so a wider run across a gap cannot be clipped.
    centre = (BAR[2] - BAR[0] - 1) // 2
    radius = 90//2 + 4 + 3
    left = centre - radius
    p = pixels[7:40, left:centre+radius+1, :3].astype(np.int16, copy=False)
    r, g, b = p.transpose(2, 0, 1).astype(np.int32, order='C')
    yellow = ((r >= 120) & (r < 220) & (g >= 90)
              & (5*g >= 3*r) & (100*g <= 93*r) & (5*b < 3*g))
    origin = BAR[0] + left
    bands = [(origin+a, origin+b-1) for a, b in groups(yellow.mean(0) >= .65, 2)
             if 4 <= b-a <= 90 and abs(left+(a+b-1)/2-centre) <= 4]
    Pending.when(len(bands) != 1, 'Perfect 色带无法唯一定位')
    return bands[0]


@dataclass(frozen=True)
class Motion:
    x: float
    velocity: float
    captured_at: float
    capture_seconds: float
    residual: float
    noise: float | None = None
    sample_count: int = 0
    mean_age: float = 0
    sxx: float = 0


def estimate_motion(samples: list[tuple[float, int, float]]) -> Motion | None:
    fit = _sweep_fit(samples, forward=True)
    if fit is None:
        return None
    recent, ts, velocity, x, errors, residual = fit
    noise = float(np.sqrt((errors**2).sum()/(len(ts)-2)))
    mean = ts.sum()/len(ts) if ts.dtype == np.float64 else ts.mean()
    return Motion(float(x), float(velocity), recent[-1][0],
                  statistics.median(row[2] for row in recent[-8:]), residual,
                  noise, len(ts), float(ts[-1]-mean), float(((ts-mean)**2).sum()))


def dispatch_at(motion: Motion, zone: tuple[int, int], latency: float, now: float) -> float | None:
    crossing = ((zone[0]+zone[1])/2 - motion.x) / motion.velocity
    at = motion.captured_at + crossing - latency
    # This uncertainty budget includes sampling jitter; slow captures skip a sweep.
    fit_error = motion.residual
    if motion.noise is not None and motion.sxx > 0 and motion.sample_count >= 6:
        fit_error = 2*motion.noise*np.sqrt(1/motion.sample_count+(motion.mean_age+crossing)**2/motion.sxx)
    uncertainty = fit_error + motion.velocity*motion.capture_seconds/2
    if (not 0 <= crossing <= .65 or at < now+.035
            or uncertainty > (zone[1]-zone[0])/2-.75):
        return None
    return at


def judgment_from_frames(frames: list[np.ndarray], zone: tuple[int, int], roi=TRACE) -> int | None:
    rows = slice(BAR[1]-roi[1], BAR[3]-roi[1])
    cols = slice(BAR[0]-roi[0], BAR[2]-roi[0])
    return judgment_from_columns((flame_columns(frame[rows, cols]) for frame in frames), zone)


def judgment_from_columns(observations, zone):
    target = sum(zone)/2
    candidates = []
    for columns in observations:
        near = [x for x in columns if abs(x-target) < 110]
        if len(near) == 1 and any(abs(x-near[0]) >= 75 for x in columns):
            candidates.append(near[0])
    if len(candidates) < 3:
        return None
    median = statistics.median(candidates)
    inliers = [x for x in candidates if abs(x-median) <= 3]
    if len(inliers) < 3 or len(inliers) < len(candidates)*.75:
        return None
    return round(statistics.median(inliers))


def _ink(pixels, red):
    p = np.asarray(pixels, dtype=np.int16)
    if red:
        r, g, b = p[:, :, 0], p[:, :, 1], p[:, :, 2]
        return (r > 115) & (r > g+35) & (r > b+35)
    low = p.min(2)
    return (low > 135) & (p.max(2)-low < 65)


def _glyph(pixels: Image.Image | np.ndarray, red: bool = False) -> np.ndarray | None:
    mask = pixels if isinstance(pixels, np.ndarray) else _ink(pixels.convert('RGB'), red)
    ys, xs = np.where(mask)
    if len(xs) < 7:
        return None
    cropped = mask[ys.min():ys.max()+1, xs.min():xs.max()+1]
    if cropped.shape[1] > cropped.shape[0]*1.2 or cropped.shape[0] < 6:
        return None
    return np.asarray(Image.fromarray(cropped).resize((16, 24), Image.Resampling.NEAREST), bool)


class Vision:
    def __init__(self, asset_dir=ASSETS, sample_dir=None):
        self.assets = Path(asset_dir)
        self.samples = Path(sample_dir) if sample_dir is not None else SAMPLES
        self.templates = TemplateStore(.93)
        self.glyphs: dict[int, list[np.ndarray]] = {i: [] for i in range(4)}
        # Read real digit samples. Cross-style masks are a strict fallback, never
        # a missing-template-is-zero rule. Unknown/ambiguous glyphs remain unknown.
        sources = (('daruma_chance', 'ranking'), ('daruma_reward', 'daruma_chance'),
                   ('daruma_chance', 'daruma_reward', 'ranking', 'group_instance_reward'),
                   ('daruma_reward', 'daruma_chance'))
        for digit, prefixes in enumerate(sources):
            for prefix in prefixes:
                path = self.asset(f'{prefix}_digit_{digit}.bmp')
                if path.exists():
                    with Image.open(path) as image:
                        masks = (_glyph(image, red) for red in (True, False))
                        self.glyphs[digit].extend(mask for mask in masks if mask is not None)

    def asset(self, name):
        path = self.samples/name
        return path if path.exists() else self.assets/name

    def match(self, frame, name, roi, threshold=.93):
        return self.templates.match(frame, self.asset(name), roi, threshold)

    def visible(self, frame, name, roi, threshold=.93):
        if getattr(self.match, '__func__', None) is _NATIVE_MATCH and _standard_store(self.templates):
            return self.templates.presence(frame, roi)(self.asset(name), threshold)
        return self.match(frame, name, roi, threshold)[0]

    def catalogue(self, frame):
        return (self.visible(frame,'anniversary_shell_20261105.bmp',(540,270,620,330),.98)
                and self.visible(frame,'anniversary_close_20261105.bmp',(1325,280,1370,325),.98))

    def page(self, frame: Image.Image) -> str:
        if self.offline(frame):
            return 'offline'
        if self.visible(frame, 'daruma_game_page.bmp', GAME_PAGE):
            if self.visible(frame, 'daruma_game_over.bmp', OVER, .88):
                return 'over'  # The start button can be visible behind game-over.
            return 'ready' if self.visible(frame, 'daruma_start.bmp', START) else 'playing'
        if self.visible(frame, 'daruma_weekend_page.bmp', WEEKEND_PAGE):
            return 'weekend'
        if (self.catalogue(frame)
                or self.visible(frame, 'daruma_weekend_menu.bmp', (475, 240, 705, 755))):
            return 'menu'
        if self.visible(frame, 'daruma_hotspot.bmp', HOTSPOT):
            return 'home' if self.visible(frame, 'home_leave.bmp', (1800, 930, 1920, 1032)) else 'field'
        return 'unknown'

    def offline(self, frame):
        return any(self.visible(frame, name, (650, 350, 1300, 780), .98) for name in OFFLINE_DIALOGS[:3])

    def reward_completed(self, frame):
        return (self.page(frame) == 'weekend' and self.visible(frame, 'daruma_reward_completed.bmp',
                                                              (1190, 635, 1330, 710), .95))

    def digit(self, frame, kind: str) -> int:
        roi, prefix = (CHANCE, 'daruma_chance_digit_') if kind == 'chance' else (REWARD, 'daruma_reward_digit_')
        exact = [i for i in range(4) if self.visible(frame, f'{prefix}{i}.bmp', roi, .95)]
        if len(exact) == 1:
            return exact[0]
        if exact:
            raise Pending(f'{kind} 数字匹配不唯一：{exact}')
        # Locate individual red/light connected columns inside the bounded counter.
        crop = frame.crop(roi)
        red = kind == 'reward'
        mask = _ink(crop, red)
        scores = []
        for left, right in groups(mask.any(0)):
            glyph = (_glyph(mask[:, left:right]) if crop.mode == 'RGB'
                     else _glyph(crop.crop((left, 0, right, crop.height)), red))
            if glyph is None:
                continue
            ranking = sorted(((max((f1(glyph, ref) for ref in refs), default=0), number)
                              for number, refs in self.glyphs.items()), reverse=True)
            if ranking[0][0] >= .90 and ranking[0][0]-ranking[1][0] >= .10:
                scores.append(ranking[0][1])
        Pending.when(len(scores) != 1, f'{kind} 数字未可靠识别，不能推断为0')
        return scores[0]


_NATIVE_MATCH = Vision.match
