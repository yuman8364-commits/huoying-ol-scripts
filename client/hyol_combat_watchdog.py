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
        if not isinstance(frame, Image.Image):
            return None
        w, h = frame.size

        def sample_region(roi, size):
            box = tuple(round(v * (w / 1920 if i % 2 == 0 else h / 1032)) for i, v in enumerate(roi))
            gray = frame.crop(box).convert('L').resize(size, Image.Resampling.BILINEAR)
            return np.asarray(gray, dtype=np.int16).ravel()

        # Observe only controls that change with progress on otherwise
        # static pages. Animated backgrounds must not extend a stall.
        regions = {
            'anniversary': ((815,680,1253,759), (790,395,1005,625)),
            'arena_loading': ((746,529,1174,550), (1070,553,1103,575)),
            'arena_matching': ((918,540,982,573),),
            'training_record': ((450,275,1358,705),),
        }.get(mode)
        if regions:
            return np.concatenate([sample_region(roi, (96, 48 // len(regions))) for roi in regions])

        box = (round(w * .14), round(h * .21), round(w * .86), round(h * .77))
        sampled = np.asarray(frame.crop(box).convert('L').resize(
            (96, 48), Image.Resampling.BILINEAR), dtype=np.int16).copy()
        # The cross-server announcement runs across the top of this region.
        sampled[:7, :] = 0
        sampled[-10:, :32] = 0  # Bottom-left chat inside the combat frame.
        pieces = [sampled.ravel()]
        extra = {
            'survival': ((820, 865, 1130, 980),),
            'ranking': ((1430, 150, 1620, 190),),
            'managed': ((850, 130, 1070, 190),),
        }.get(mode, ())
        pieces.extend(sample_region(roi, (48, 12)) for roi in extra)
        return np.concatenate(pieces)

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
