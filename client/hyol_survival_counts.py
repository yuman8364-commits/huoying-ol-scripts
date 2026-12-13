"""Read enrolled Survival grade counters; never infer attempts from score."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image

# Counter positions relative to the enrolled grade badge, in canonical pixels.
GRADES = (
    ("SS", "survival_grade_ss.bmp", -12, -15),
    ("S", "survival_grade_s.bmp", -28, -7),
    ("A", "survival_grade_a_current.bmp", -15, -4),
    ("B", "survival_grade_b_current.bmp", -10, -6),
    ("C", "survival_grade_c.bmp", -14, 1),
)


@lru_cache(maxsize=4)
def _counter_glyphs(path: str, modified: int):
    return tuple((int(digit), np.pad(np.asarray(pixels,dtype=bool),1))
                 for digit,pixels in json.loads(Path(path).read_text(encoding='utf-8')).items())


def read_counter(frame: Image.Image, x: int, y: int, assets: Path) -> int | None:
    """Match a single white counter glyph with dark padding and a clear margin."""
    path = assets/'survival_counter_glyphs.json'
    glyphs = _counter_glyphs(str(path),path.stat().st_mtime_ns)
    region = np.asarray(frame.crop((x - 3, y - 3, x + 10, y + 12)).convert("L")) > 180
    candidates = []
    for digit, glyph in glyphs:
        best = 0.
        if all(n >= k for n, k in zip(region.shape, glyph.shape)):
            windows = np.lib.stride_tricks.sliding_window_view(region, glyph.shape)
            best = float((windows == glyph).sum(axis=(-1, -2)).max()) / glyph.size
        candidates.append((best, digit))
    candidates.sort(reverse=True)
    if candidates[0][0] >= .96 and candidates[0][0] - candidates[1][0] >= .07:
        return candidates[0][1]
    return None


def grade_candidates(frame: Image.Image, templates, assets: Path) -> list[dict]:
    from hyol_scheduler import ncc_map
    from hyol_opencv import NUMERIC_MARGIN, correlation_map, exact_patch_score
    result = []
    roi = (650, 180, 1350, 760)
    backend = getattr(templates, 'backend', 'numpy')
    canvas = np.asarray(frame.crop(roi).convert('L'), dtype=np.uint8 if backend == 'opencv' else np.float64)
    prepared = {}
    spectra = getattr(templates, '_template_spectra', None)

    def score_map(badge):
        if backend == 'opencv':
            # Flat windows cannot reach the positive cutoff. Avoid building
            # full variance maps unless a tie or boundary needs float64.
            scores = correlation_map(canvas, badge, peak_only=True)
            if scores is not None:
                peak = float(scores.max())
                if peak < .95 - NUMERIC_MARGIN:
                    return None, False
                if (peak > .95 + NUMERIC_MARGIN
                        and np.count_nonzero(scores >= np.float64(.95 - NUMERIC_MARGIN)) == 1):
                    return scores, True
            return ncc_map(canvas, badge), False
        return ncc_map(canvas, badge, prepared=prepared, template_cache=spectra, backend=backend), False

    badges = [templates.load(assets / name) for _, name, _, _ in GRADES]
    if backend == 'opencv':
        from hyol_vision import _CORRELATIONS
        try:
            maps = list(_CORRELATIONS.map(score_map, badges))
        except RuntimeError:  # May be shutting down or out of worker threads.
            maps = list(map(score_map, badges))
    else:
        maps = map(score_map, badges)
    for rank, ((grade, name, dx, dy), badge, (scores, fast)) in enumerate(zip(GRADES, badges, maps)):
        if scores is None:
            continue
        for _ in range(12):
            py, px = np.unravel_index(np.argmax(scores), scores.shape)
            score = float(scores[py, px])
            if score < .95:
                break
            if fast:
                score = exact_patch_score(canvas, badge, int(px), int(py))
                if score < .95:
                    break
            x, y = roi[0] + int(px), roi[1] + int(py)
            remaining = read_counter(frame, x + dx, y + dy, assets)
            result.append(dict(grade=grade, rank=rank, template=name, x=x, y=y,
                               remaining=remaining, match_score=round(score, 4)))
            scores[max(0, py - 25):py + 26, max(0, px - 25):px + 26] = -1
    return sorted(result, key=lambda item: (item["rank"], item["x"], item["y"]))


def choose_grade(candidates: list[dict]) -> dict | None:
    """An unreadable higher grade blocks a lower-grade click."""
    for candidate in sorted(candidates, key=lambda item: (item["rank"], item["x"], item["y"])):
        if candidate["remaining"] is None:
            raise ValueError(f'{candidate["grade"]}级剩余次数未确认')
        if candidate["remaining"] > 0:
            return candidate
    return None
