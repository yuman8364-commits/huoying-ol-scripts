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
def _counter_glyphs(material):
    return tuple((int(digit), np.pad(np.asarray(pixels,dtype=bool),1))
                 for digit,pixels in json.loads(material.decode('utf-8')).items())


def read_counter(frame: Image.Image, x: int, y: int, assets: Path) -> int | None:
    """Match a single white counter glyph with dark padding and a clear margin."""
    crop = frame.crop((x - 3, y - 3, x + 10, y + 12)).convert("L")
    return _score_counter(crop.tobytes(), (assets/'survival_counter_glyphs.json').read_bytes())


@lru_cache(maxsize=64)
def _score_counter(pixels, material):
    # Compare fresh pixel and glyph bytes, including same-timestamp rewrites.
    region = np.frombuffer(pixels, np.uint8).reshape(15, 13) > 180
    candidates = []
    for digit, glyph in _counter_glyphs(material):
        best = 0.
        if all(a >= b for a, b in zip(region.shape, glyph.shape)):
            windows = np.lib.stride_tricks.sliding_window_view(region, glyph.shape)
            best = int(np.count_nonzero(windows == glyph, axis=(-1,-2)).max()) / glyph.size
        candidates.append((best, digit))
    candidates.sort(reverse=True)
    if candidates[0][0] >= .96 and candidates[0][0] - candidates[1][0] >= .07:
        return candidates[0][1]
    return None


def _sparse_grades(canvas, badge, spectra, grids, left, top, hits):
    """Score only certified origins. Keep the FFT for ties and rounding boundaries."""
    from hyol_vision import TemplateSpectra
    if not isinstance(spectra, TemplateSpectra) or badge.std() < 16:
        return None
    candidates = spectra.candidates(canvas, badge, .95, grids, (4,3))
    if candidates is None:
        return None
    for score, x, y in candidates:
        if abs(score-.95) < 1e-6:
            return None
        if score > .95:
            x, y = x+left, y+top
            if (abs(score-round(score, 4)) > .000049 or len(hits) == 12
                    or any(abs(x-px) <= 25 and abs(y-py) <= 25 for _,px,py in hits)):
                return None
            hits.append((score, x, y))
    return hits


def _grade_positions(canvas, badges, spectra, bounds=None, previous=()):
    from hyol_opencv import changed_windows
    from hyol_scheduler import ncc_map
    from hyol_vision import separated_peaks
    height, width = (max(badge.shape[axis] for badge in badges) for axis in (0, 1))
    region, left, top = changed_windows(canvas, bounds, height, width)
    bottom, right = top+region.shape[0], left+region.shape[1]
    grids, prepared, positions = {}, {}, []
    pixels = None
    for rank, badge in enumerate(badges):
        # Prior exact hits outside the rescanned origin range remain valid.
        # Keep them in the overlap and 12-result checks as well.
        h, w = badge.shape
        prior = [(score,x,y) for index,x,y,score in previous if index == rank
                 and not (left <= x <= right-w and top <= y <= bottom-h)]
        hits = _sparse_grades(region, badge, spectra, grids, left, top, prior)
        if hits is None:
            if pixels is None:
                pixels = canvas.astype(np.float64, copy=False)
                pixels.setflags(write=False)
            scores = ncc_map(pixels, badge, prepared=prepared, template_cache=spectra)
            hits = separated_peaks(scores, .95, (25,25), 12)
        positions.extend((rank, int(x), int(y), round(score,4)) for score,x,y in hits)
    # Non-max suppression can hide nearby tied peaks. In that case the next
    # changed frame must run a fresh search over the full canvas.
    return tuple(positions), pixels is None


def grade_candidates(frame: Image.Image, templates, assets: Path) -> list[dict]:
    from hyol_vision import TemplateStore
    roi = (650, 180, 1350, 760)
    paths = [assets / name for _, name, _, _ in GRADES]
    badges = [templates.load(path) for path in paths]
    spectra = getattr(templates, '_template_spectra', None)
    if isinstance(templates, TemplateStore) and frame is templates._frame:
        key = ('grades', roi, tuple(templates._asset_versions[p] for p in paths))
        found = templates._cached(frame, key, roi)
        if found is None:
            canvas = templates._crop(frame, roi)
            templates._trim_frame_cache(roi)
            prior, exact = templates._prior_matches.get(key, ((), False))
            changed = templates._changes.get(roi) if exact else None
            found = _grade_positions(canvas, badges, spectra, changed, prior)
            templates._frame_matches[key] = found
        positions, _ = found
    else:
        positions, _ = _grade_positions(np.asarray(frame.crop(roi).convert('L')), badges, spectra)
    # Some counter pixels fall outside the search area. Read them on every
    # frame, even when every badge and every pixel inside the ROI is unchanged.
    result = []
    for rank, bx, by, score in positions:
        x, y = bx+roi[0], by+roi[1]
        grade, name, dx, dy = GRADES[rank]
        result.append(dict(grade=grade, rank=rank, template=name, x=x, y=y,
                           remaining=read_counter(frame, x + dx, y + dy, assets), match_score=score))
    return sorted(result, key=lambda item: (item["rank"], item["x"], item["y"]))


def choose_grade(candidates: list[dict]) -> dict | None:
    """An unreadable higher grade blocks a lower-grade click."""
    for candidate in sorted(candidates, key=lambda item: (item["rank"], item["x"], item["y"])):
        if candidate["remaining"] is None:
            raise ValueError(f'{candidate["grade"]}级剩余次数未确认')
        if candidate["remaining"] > 0:
            return candidate
    return None
