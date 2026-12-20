"""Observe one account/step for 30 seconds without meaningful visual change."""
from __future__ import annotations

from dataclasses import dataclass, field
import math

import numpy as np
from PIL import Image


@dataclass
class BattleWatchdog:
    idle_seconds: float = 30.0
    # Kept for callers that calculate a deadline. Progressing battles have no
    # total-duration cutoff; old CombatMaxSeconds values are intentionally ignored.
    max_seconds: float = math.inf
    started_at: float | None = None
    changed_at: float | None = None
    last_observed_at: float | None = None
    reference: np.ndarray | None = field(default=None, repr=False)
    mode: str = "battle"
    sampling_phase: str = "battle"

    @classmethod
    def from_config(cls, config, *, started_at=None):
        return cls(started_at=started_at)

    @staticmethod
    def sample(frame, mode="battle"):
        # Ignore browser chrome, chat, the auto badge and corner clocks. A
        # coarse battlefield sample also ignores tiny cursor/hover changes.
        if not isinstance(frame, Image.Image):
            return None
        cache = getattr(frame, '_hyol_observations', None)
        key = ('watchdog', mode)
        if isinstance(cache, dict) and key in cache:
            return cache[key].copy()
        w, h = frame.size

        def sample_box(box, size, *, scale=True):
            if scale:
                box = tuple(round(v * factor) for v, factor in zip(box, (w/1920, h/1032)*2))
            pixels = frame.crop(box).convert('L').resize(size, Image.Resampling.BILINEAR)
            return np.asarray(pixels, dtype=np.int16)

        # Sample the moving digits or task surface, excluding map animation.
        panels = {
            'anniversary': ((815,680,1253,759), (790,395,1005,625)),
            'arena_loading': ((746,529,1174,550), (1070,553,1103,575)),
            'arena_matching': ((918,540,982,573),),
            'training_record': ((450,275,1358,705),),
        }.get(mode)
        if panels:
            result = np.concatenate([sample_box(roi, (96, 48//len(panels))).ravel() for roi in panels])
        else:
            box = (round(w * .14), round(h * .21), round(w * .86), round(h * .77))
            field = sample_box(box, (96, 48), scale=False)
            field[:7, :] = 0  # Cross-server announcements.
            field[-10:, :32] = 0  # Bottom-left chat.
            extra = {'survival': (820,865,1130,980), 'ranking': (1430,150,1620,190),
                     'managed': (850,130,1070,190)}.get(mode)
            result = field.ravel()
            if extra:
                result = np.concatenate((result, sample_box(extra, (48,12)).ravel()))
        if isinstance(cache, dict):
            cache[key] = result.copy()
        return result

    def observe(self, frame, now, *, backgrounded=False):
        """Return a stall record, or None; only observed visual change resets idle."""
        if self.started_at is None:
            self.started_at = now
        elapsed = max(0.0, now - self.started_at)
        sample_mode = {'matching': 'arena_matching', 'loading': 'arena_loading'}.get(
            self.sampling_phase, self.mode)
        sample = self.sample(frame, sample_mode)
        # A background tab can run for over 30 seconds without being sampled.
        # Unobserved time is not evidence of a frozen frame: resume observation
        # from a fresh baseline instead of declaring a stall immediately.
        if (backgrounded and self.last_observed_at is not None
                and now - self.last_observed_at > self.idle_seconds):
            self.reference = None
            self.changed_at = None
        self.last_observed_at = now
        if sample is not None:
            if self.reference is None:
                self.reference = sample
                self.changed_at = now
            elif np.count_nonzero(np.abs(sample - self.reference) >= 12) >= sample.size * .02:
                # Compare with the last meaningful sample, so slow changes
                # accumulate rather than disappearing between adjacent polls.
                self.reference = sample
                self.changed_at = now
        idle = max(0.0, now - self.changed_at) if self.changed_at is not None else 0.0
        reason = 'unchanged_frame' if sample is not None and idle >= self.idle_seconds else None
        if reason is None:
            return None
        return dict(reason=reason, elapsed_seconds=round(elapsed, 3),
                    unchanged_seconds=round(idle, 3),
                    max_seconds=None, idle_seconds=self.idle_seconds)
