"""Pure image recognition and bounded caches. No window or ledger access."""
from __future__ import annotations
from collections import OrderedDict
import functools
import hashlib
from io import BytesIO
from itertools import islice
from pathlib import Path
import sys
from typing import Iterable
from hyol_errors import PendingError
from hyol_geometry import REFERENCE_VIEW
from hyol_environment import configure_numeric_runtime
configure_numeric_runtime()
import numpy as np
from PIL import Image
from hyol_opencv import (correlation_mode, effective_backend, NUMERIC_MARGIN, PROJECTION_STEPS, WIDE_STEPS, block_grid, changed_bounds, changed_windows, correlation_map,
                         exact_patch_score, possible_match, projection, projected_positions)
from hyol_resample import exact_origins, native_projections

IDENTITY_SERVER_WIDTH = 18
IDENTITY_TEXT_THRESHOLD = 120
IDENTITY_TEXT_SATURATION = 35


def _matcher(name):
    # Existing code instruments the public scheduler facade. New callers can
    # use this module directly without importing any Windows/runtime code.
    facade = sys.modules.get('hyol_scheduler')
    return getattr(facade, name, globals()[name]) if facade else globals()[name]


def dedupe_digit_matches(matches: Iterable[tuple[float, int, int]], min_x_gap: int = 3) -> list[tuple[float, int, int]]:
    """Keep one strongest template hit per horizontal digit position."""
    ordered = sorted(matches, key=lambda row: (-row[0], row[1], row[2]))
    accepted: list[tuple[float, int, int]] = []
    for match in ordered:
        if any(abs(match[1] - prior[1]) <= min_x_gap for prior in accepted):
            continue
        accepted.append(match)
    return sorted(accepted, key=lambda row: (row[1], row[2]))


def read_template_digits(
    frame: Image.Image,
    templates: "TemplateStore",
    asset_dir: Path,
    prefix: str,
    roi: tuple[int, int, int, int],
    threshold: float = 0.94,
    min_digits: int = 1,
    max_digits: int = 8,
) -> int:
    """Read a bounded integer using per-digit image templates.

    This intentionally rejects missing/ambiguous digits instead of guessing. A
    caller can then keep a purchase or balance check in ``pending`` safely.
    """
    found: list[tuple[float, int, int]] = []
    digit_min_gap = 3
    exact = []
    variants = [[] for _ in range(10)] if prefix.startswith("market_") else None
    if variants is not None:
        edge_threshold = 30 if prefix == "market_balance_digit_" else 70
        for variant in sorted(asset_dir.glob(f"{prefix}[0-9]_*.bmp")):
            variants[int(variant.name[len(prefix)])].append(variant)
    native = (type(templates) is TemplateStore
              and getattr(templates.load, '__func__', None) is _LOAD
              and getattr(templates.find_all_edges if variants else templates.find_all, '__func__', None)
              is (_EDGES if variants else _ALL))
    for digit in range(10):
        path = asset_dir / f"{prefix}{digit}.bmp"
        try:
            if native:
                snapshot = templates._asset(path)
            elif not path.exists():
                raise FileNotFoundError
        except FileNotFoundError:
            raise PendingError(f"missing digit template: {path.name}") from None
        # Collapse side lobes but keep adjacent repeated digits.
        tile = None
        try:
            tile = templates._decode(path, snapshot) if native else templates.load(path)
            digit_min_gap = max(digit_min_gap, int(tile.shape[1] * 0.6))
        except (AttributeError, TypeError, IndexError):
            pass  # Non-array adapters keep the default gap.
        if native:
            matches = templates._find_all(frame, path, roi, threshold, edge_threshold if variants else None, snapshot)
        elif variants is None:
            matches = templates.find_all(frame, path, roi, threshold)
        else:
            matches = list(templates.find_all_edges(frame, path, roi, threshold, edge_threshold=edge_threshold))
        if variants:
            if prefix == "market_balance_digit_" and isinstance(tile, np.ndarray):
                height, width = tile.shape
                for score, x, y in matches:
                    patch = frame.crop((x, y, x+width, y+height)).convert("L")
                    if score >= threshold and np.array_equal(tile, np.asarray(patch)):
                        exact.append((x, y, width, height, digit))
            for variant in variants[digit]:
                matches.extend(templates.find_all_edges(frame, variant, roi, threshold, edge_threshold=edge_threshold))
        found.extend((score, x, digit) for score, x, _y in matches)
    selected = dedupe_digit_matches(found, min_x_gap=digit_min_gap)
    if not (min_digits <= len(selected) <= max_digits):
        raise PendingError(f"digit count outside bounds for {prefix}: {len(selected)}")
    digits = [digit for _, _, digit in selected]
    # A stroke can resemble a narrower digit. Override an edge reading only
    # when complete, non-overlapping glyphs explain the entire row.
    if exact:
        exact.sort()
        base = [row[-1] for row in exact]
        if (base != digits and len({row[1] for row in exact}) == 1
                and all(x+w <= nxt[0] for (x, _, w, _, _), nxt in zip(exact, exact[1:]))
                and all(any(x-digit_min_gap <= pos < x+w for x, _, w, _, _ in exact)
                        for _, pos, _ in found)):
            residual = edge_binary(frame.crop(roi), edge_threshold)
            for x, y, w, h, _ in exact:
                left, top = x - roi[0], y - roi[1]
                # Forward differences also mark the first pixel after a glyph.
                residual[top:top+h+1, left:left+w+1] = False
            if not residual.any():
                if not min_digits <= len(base) <= max_digits:
                    raise PendingError(f"digit count outside bounds for {prefix}: {len(base)}")
                digits = base
    return int("".join(map(str, digits)))


def rgb_region(frame, box, dtype=np.int16):
    """Crop first, retaining NumPy slice semantics on incomplete replays."""
    x1, y1, x2, y2 = box
    if not (0 <= x1 <= x2 <= frame.width and 0 <= y1 <= y2 <= frame.height):
        return np.asarray(frame.convert('RGB'), dtype=dtype)[y1:y2, x1:x2]
    part = frame.crop(box)
    return np.asarray(part if part.mode == 'RGB' else part.convert('RGB'), dtype=dtype)


def channel_bounds(image):
    rgb = np.asarray(image if image.mode == 'RGB' else image.convert('RGB'))
    r, g, b = rgb.transpose(2, 0, 1)
    low = np.minimum(np.minimum(r, g), b)
    high = np.maximum(np.maximum(r, g), b)
    return low, high


def neutral_mask(image, floor, saturation=35):
    """Bright low-saturation pixels, with inclusive channel bounds."""
    low, high = channel_bounds(image)
    return (low >= floor) & (high - low <= saturation)


def _gradients(image):
    gray = np.asarray(image.convert("L"), dtype=np.int16)
    return (np.abs(np.diff(gray, axis=1, prepend=gray[:, :1])),
            np.abs(np.diff(gray, axis=0, prepend=gray[:1])))


def edge_binary(image: Image.Image, threshold: int = 70) -> np.ndarray:
    """Return a small, translation-stable edge mask for UI text/icons."""
    dx, dy = _gradients(image)
    return (dx + dy) > threshold


def edge_f1(reference: Image.Image, candidate: Image.Image, threshold: int = 70) -> float:
    return mask_f1(edge_binary(reference, threshold), edge_binary(candidate, threshold))


def best_edge_f1(reference, region, threshold=70):
    """Score all translations while retaining the local crop's zero border."""
    ref = edge_binary(reference, threshold)
    count = np.count_nonzero(ref)
    if not count:
        return 0.
    dx, dy = _gradients(region)
    windows = np.lib.stride_tricks.sliding_window_view
    edges = windows(dx + dy > threshold, ref.shape).copy()
    # Each individual crop has no horizontal gradient at x=0 or vertical
    # gradient at y=0. Using the search image's edges there changes the score.
    edges[..., 0, :] = windows(dx > threshold, ref.shape)[..., 0, :]
    edges[..., :, 0] = windows(dy > threshold, ref.shape)[..., :, 0]
    edges[..., 0, 0] = False
    hits = np.count_nonzero(edges & ref, axis=(-2, -1))
    sizes = np.count_nonzero(edges, axis=(-2, -1))
    return float(np.max(2. * hits / (count + sizes)))


def identity_text_mask(image: Image.Image, threshold: int = IDENTITY_TEXT_THRESHOLD) -> np.ndarray:
    """Extract the bright, low-saturation identity glyphs from a name strip.

    Grayscale NCC over the complete strip is dominated by the changing map
    texture.  The name itself is white/gray and low-saturation, so this mask
    keeps the server prefix and character name while discarding most of the
    background.
    """
    mask = neutral_mask(image, threshold, IDENTITY_TEXT_SATURATION).astype(np.uint8)
    # The enrolled strip is 32 px high and the glyphs start below the
    # animated map edge.  The first eight rows contain only background on the
    # current client; retaining them makes a repaint alter the identity score
    # even when the server/name text is unchanged.  Suppress that fixed
    # background band while keeping the complete glyph region for all tabs.
    if mask.shape[0] > 8:
        mask[:8, :] = 0
    return mask


def pack_mask(mask):
    """Pack for comparison with a binary reference, preserving integer sums."""
    if mask.dtype == np.bool_ or mask.dtype == np.uint8 and mask.max(initial=0) <= 1:
        bits = int.from_bytes(np.packbits(mask), 'big')
        return mask.shape, bits, bits.bit_count()
    return mask.shape, int.from_bytes(np.packbits(mask & 1), 'big'), int(mask.sum())


def packed_f1(a, b):
    total = a[2] + b[2]
    return 2.0 * (a[1] & b[1]).bit_count() / total if total and a[0] == b[0] else 0.


def mask_f1(reference: np.ndarray, candidate: np.ndarray) -> float:
    """Return F1 overlap for two equal-sized binary masks."""
    if reference.shape != candidate.shape:
        return 0.0
    intersection = int((reference & candidate).sum())
    denominator = int(reference.sum()) + int(candidate.sum())
    return (2.0 * intersection / denominator) if denominator else 0.0


def _wanted_text(roi):
    # 100:135:115 reduced exactly. 135*243 overflowed a signed 16-bit
    # channel, making yellow map details look like bright green quest text.
    red, green, blue = roi.transpose(2,0,1)
    strength = green * 20
    return (green > 110) & (strength > red * 27) & (strength > blue * 23)


def wanted_task_list_is_empty(image: Image.Image) -> bool:
    """Recognize the tested post-wanted state without OCR or a click.

    The ROI is the area below the fixed ``任务列表`` heading. While a wanted
    task is active it contains bright green task text and many character edges;
    after the automatic chain finishes the translucent panel is nearly blank.
    """
    # The translucent left border at x=1715..1724 exposes map vegetation.
    # Actual task text starts to its right; including that border can keep an
    # already empty list pending solely because the map behind it is green.
    roi = rgb_region(image, (1725, 480, 1910, 590))
    # The panel is translucent.  Once its task row disappears, grass, rocks,
    # NPCs, or animation can still produce arbitrarily many image edges.  Edge
    # density therefore cannot be a completion requirement: it caused the
    # wanted loop to wait forever on textured maps.  The active wanted row in
    # every recorded replay contains the distinctive bright-green task text;
    # completion is accepted only after that text is absent for consecutive
    # frames while the caller independently verifies the main page.
    return np.count_nonzero(_wanted_text(roi)) <= 10


def content_loaded(frame: Image.Image, *, toolbar=False) -> bool:
    """Prove sufficient contrast from a subset of the original 96 x 48 thumbnail."""
    if frame.mode == 'RGB' and frame.size == (1920, 1032):
        x, y, r, b = REFERENCE_VIEW
        if toolbar:
            # Include two rows of bicubic filter support across the split.
            split, pad = (b-y)/16, (b-y)/24
            strip = frame.crop((x, y, r, y+int(split+pad)+1))
            sample = strip.resize((96, 3), Image.Resampling.BICUBIC, box=(0, 0, r-x, split))
        else:
            # Daruma is centered. These are columns [18,78) and rows [21,27)
            # at exactly the full resize scale, clear of all four edges.
            dx, dy = (r-x)*3/16, (b-y)*7/16
            box = x+dx, y+dy, r-dx, b-dy
            # A 360-pixel sample needs a range of at least 58 to prove loading.
            # The cheap preview only chooses work, never the result.
            lo, hi = frame.resize((30, 3), Image.Resampling.NEAREST, box=box).convert('L').getextrema()
            sample = frame.resize((60, 6), Image.Resampling.BICUBIC, box=box) if hi-lo >= 58 else None
        if sample is not None:
            pixels = np.frombuffer(sample.convert('L').tobytes(), np.uint8).astype(np.int64)
            n = pixels.size
            # A subset's squared deviations about its own mean bound the full sum from below.
            if n*(pixels @ pixels) - pixels.sum()**2 > n*(96*48*8**2 + 1):
                return True
            if toolbar:
                top = int(split-pad)
                rest = frame.crop((x, y+top, r, b))
                last = rest.resize((96, 45), Image.Resampling.BICUBIC, box=(0, split-top, r-x, b-y-top))
                return bool(np.concatenate((pixels, np.asarray(last.convert('L')).ravel())).std() >= 8)
    return bool(np.asarray(frame.crop(REFERENCE_VIEW).resize((96, 48)).convert('L')).std() >= 8)


def image_hash(image: Image.Image) -> str:
    # Before-click evidence and the final receipt share one immutable snapshot.
    cache = getattr(image, '_hyol_observations', None)
    if isinstance(cache, dict) and 'rgb_sha256' in cache:
        return cache['rgb_sha256']
    rgb = image if image.mode == "RGB" else image.convert("RGB")
    digest = hashlib.sha256(rgb.tobytes()).hexdigest()
    if isinstance(cache, dict):
        cache['rgb_sha256'] = digest
    return digest


@functools.lru_cache(maxsize=256)
def _fast_fft_length(minimum: int) -> int:
    """Smallest 2/3/5-smooth length; padding keeps valid correlation intact."""
    best = 1 << (minimum - 1).bit_length()
    power5 = 1
    while power5 < best:
        power3 = power5
        while power3 < best:
            needed = (minimum + power3 - 1) // power3
            candidate = power3 * (1 << (needed - 1).bit_length())
            best = min(best, candidate)
            power3 *= 3
        power5 *= 5
    return best


class TemplateSpectra:
    """Bounded transforms of immutable templates, reusable across captures."""
    def __init__(self, max_bytes=64 * 1024 * 1024, max_entries=64):
        self.max_bytes = max_bytes
        self.max_entries = max_entries
        self.bytes = 0
        self.entries = OrderedDict()

    def positions(self, image, target, cutoff, prepared, steps=PROJECTION_STEPS):
        if image.ndim != 2 or image.dtype != np.uint8 or target.ndim != 2 or target.dtype != np.uint8:
            return None
        if steps is PROJECTION_STEPS and target.shape[1] >= max(80, 2*target.shape[0]):
            steps = WIDE_STEPS
        key = 'projection', cutoff, steps
        plan = self.derive(target, key, lambda: projection(target, cutoff, steps))
        if not plan:
            return None
        key = ('blocks', plan[0])
        if image.flags.writeable:
            prepared.clear()
            prepared = {}
        if key not in prepared or prepared[key][0] is not image:
            prepared[key] = image, block_grid(image, plan[0])
        return projected_positions(prepared[key][1], plan)

    def candidates(self, image, target, cutoff, prepared, steps=PROJECTION_STEPS):
        """Score the surviving in-bounds windows. None requests a full search."""
        points = self.positions(image, target, cutoff, prepared, steps)
        if points is None or len(points)*target.size > 512_000:
            return None
        h, w = target.shape
        return ((exact_patch_score(image, target, x, y), int(x), int(y)) for x,y in points
                if 0 <= y <= image.shape[0]-h and 0 <= x <= image.shape[1]-w)

    def get(self, template, shape):
        return self.derive(template, shape, lambda: _spectrum(template, shape, keep_flat=True))

    def derive(self, template, kind, build):
        """Share one bounded budget for spectra and score-free rejection data."""
        if template.flags.writeable:
            return build()
        key = id(template), kind
        if key in self.entries:
            self.entries.move_to_end(key)
            return self.entries[key][1]
        result = build()
        size = template.nbytes + sum(v.nbytes for v in result if isinstance(v, np.ndarray))
        if size <= self.max_bytes and self.max_entries > 0:
            while self.entries and (self.bytes + size > self.max_bytes or len(self.entries) >= self.max_entries):
                self.bytes -= self.entries.popitem(last=False)[1][-1]
            # Retain the source so its object identity cannot be recycled.
            self.entries[key] = template, result, size
            self.bytes += size
        return result


def _spectrum(template, shape, *, keep_flat=False):
    centered = template - template.mean()
    variance = float(np.sum(centered * centered))
    return variance, None if variance <= 1e-12 and not keep_flat else np.fft.rfft2(centered[::-1, ::-1], shape)


def ncc_map(image: np.ndarray, template: np.ndarray, *, prepared: dict | None = None,
            template_cache: TemplateSpectra | None = None, backend: str = 'numpy',
            cutoff: float | None = None) -> np.ndarray:
    """Return the normalized-correlation score at every valid position."""
    if backend == 'opencv':
        scores = correlation_map(image, template, prepared=prepared)
        if scores is not None and (cutoff is None or not scores.size
                or cutoff - scores.max() > NUMERIC_MARGIN
                or not np.any(np.abs(scores-cutoff) <= NUMERIC_MARGIN)):
            return scores
        # Boundary scores and low-contrast templates retain the original
        # float64 decision instead of loosening any recognition threshold.
    elif backend != 'numpy':
        raise ValueError(f'unknown recognition backend: {backend}')
    image = image.astype(np.float64, copy=False)
    # uint8.mean() and centering already promote to float64. Preserve the
    # immutable array identity so the spectrum can survive a frame change.
    if template.dtype != np.uint8:
        template = template.astype(np.float64, copy=False)
    height, width = image.shape
    th, tw = template.shape
    if th > height or tw > width:
        return np.empty((0, 0), dtype=np.float64)
    shape = (_fast_fft_length(height + th - 1), _fast_fft_length(width + tw - 1))
    spectrum = template_cache.get if template_cache is not None else _spectrum
    template_var, transform = spectrum(template, shape)
    if template_var <= 1e-12:
        return np.full((height - th + 1, width - tw + 1), -1.0, dtype=np.float64)
    if image.flags.writeable:
        # Replays can modify the same array between two template searches.
        if prepared is not None and prepared.get('image') is image:
            prepared.clear()
        prepared = None
    cache = prepared if prepared is not None else {}
    if cache.get('image') is not image:
        cache.clear()
        cache['image'] = image
    transforms = cache.setdefault('transforms', {})
    if shape not in transforms:
        # Bound memory even when many template sizes share a large ROI.
        if len(transforms) >= 2:
            transforms.pop(next(iter(transforms)))
        transforms[shape] = np.fft.rfft2(image, shape)
    correlation = np.fft.irfft2(transforms[shape] * transform, shape)
    numerator = correlation[th - 1 : height, tw - 1 : width]
    if 'integrals' not in cache:
        cache['integrals'] = tuple(np.pad(a, ((1, 0), (1, 0))).cumsum(0).cumsum(1) for a in (image, image*image))
    sums, sums2 = (a[th:,tw:] - a[:-th,tw:] - a[th:,:-tw] + a[:-th,:-tw] for a in cache['integrals'])
    variance = np.maximum(sums2 - sums * sums / (th * tw), 0)
    denominator = np.sqrt(variance * template_var)
    scores = np.full_like(numerator, -1.0)
    np.divide(numerator, denominator, out=scores, where=denominator > 1e-12)
    return scores


def _unique_match(image, target, cutoff, spectra, prepared, bounds=None, previous=(), steps=(4,(2,4),3)):
    """Certify absence or one identical icon. Preserve dense maps for ties and weak matches."""
    if (cutoff is None or not .95 <= cutoff <= .999 or image.size < 65536
            or image.ndim != 2 or image.dtype != np.uint8):
        return None
    # A possible solid field gets the much cheaper native constant check first.
    if not bounds and image[0,0] == image[-1,-1] == image[-1,0] == image[0,-1]:
        return None
    if spectra is None:
        spectra = TemplateSpectra()
    if not isinstance(spectra, TemplateSpectra):
        return None
    h, w = target.shape
    region, left, top = changed_windows(image, bounds, h, w)
    candidates = spectra.candidates(region, target, cutoff, {} if bounds or prepared is None else prepared, steps)
    if candidates is None:
        return None
    # Retain only a certified single peak outside the rescanned origins.
    hits = [(s,x,y) for s,x,y in previous if bounds and not (
        left <= x <= left+region.shape[1]-w and top <= y <= top+region.shape[0]-h)]
    for score,x,y in candidates:
        if score >= cutoff-.001:
            if hits or score < cutoff or not np.array_equal(region[y:y+h,x:x+w], target) or target.std() < 16:
                return None
            hits.append((score,x+left,y+top))
    return hits


def ncc(image: np.ndarray, template: np.ndarray, *, prepared: dict | None = None,
        template_cache: TemplateSpectra | None = None, backend: str = 'numpy',
        cutoff: float | None = None) -> tuple[float, int, int]:
    if backend == 'opencv':
        best = _unique_match(image, template, cutoff, template_cache, prepared)
        if best:
            return best[0]
    return _dense_peak(image, template, prepared=prepared, template_cache=template_cache, backend=backend, cutoff=cutoff)


def _dense_peak(image, template, *, prepared, template_cache, backend, cutoff):
    scores = correlation_map(image, template, prepared=prepared, peak_only=True) if backend == 'opencv' else None
    if scores is None:
        scores = ncc_map(image, template, prepared=prepared, template_cache=template_cache,
                         backend='numpy' if backend == 'opencv' else backend)
    if not scores.size:
        return -1.0, -1, -1
    y, x = np.unravel_index(np.argmax(scores), scores.shape)
    score = float(scores[y, x])
    if backend == 'opencv' and score > -1.:
        # A clearly rejected result cannot authorize a click. Its approximate
        # peak need not trigger a full-frame FFT merely because two negative
        # peaks are close; positive/threshold-adjacent ties remain exact.
        ambiguous = ((cutoff is None or score >= cutoff-NUMERIC_MARGIN)
                     and np.count_nonzero(scores >= np.float64(score-NUMERIC_MARGIN)) > 1)
        boundary = cutoff is not None and abs(score-cutoff) <= NUMERIC_MARGIN
        if ambiguous or boundary:
            return ncc(image, template, prepared=prepared, template_cache=template_cache)
        score = exact_patch_score(image, template, int(x), int(y))
    return score, int(x), int(y)


def separated_peaks(scores, cutoff, radii, limit, *, exact=None, x_first=False):
    """Consume a private score map. Edges break ties by x, other scans by y."""
    ry, rx = radii
    if x_first:
        scores = np.ascontiguousarray(scores.T)
        ry, rx = rx, ry
    hits = []
    while len(hits) < limit:
        i, j = divmod(int(scores.argmax()), scores.shape[1])
        score = float(scores[i, j])
        if score < cutoff or score == -np.inf:
            break
        y, x = (j, i) if x_first else (i, j)
        if exact is not None:
            score = exact_patch_score(*exact, x, y)
        # A rejected edge candidate must not suppress its neighbors.
        if x_first and score < cutoff:
            scores[i, j] = -np.inf
            continue
        scores[max(0, i-ry):i+ry+1, max(0, j-rx):j+rx+1] = -np.inf
        if score >= cutoff:
            hits.append((score, x, y))
    return hits


def scaled_peak(image, target, cutoff, backend):
    """Return one verified scaled hit, retaining the full expanded search area."""
    height, width = target.shape
    rows, cols = image.shape[0]-height+1, image.shape[1]-width+1
    if min(rows, cols) <= 0:
        return None
    if backend == 'opencv' and image.size >= 65536 and .95 <= cutoff <= .999:
        # A conservative projection can rule out most alignments on large
        # surfaces. Only full, unquantized patch scores can authorize a hit.
        candidates = TemplateSpectra().candidates(image, target, cutoff, {})
        if candidates is not None:
            hits = sorted(((-score,y,x) for score,x,y in candidates if score >= cutoff))
            if not hits:
                return None
            score, y, x = hits[0]
            if any(abs(x-px)>width or abs(y-py)>height for _,py,px in hits[1:]):
                return None
            return -score,x,y

    correlate = _matcher('ncc_map')
    if backend == 'numpy' and rows*cols > 512**2:
        # Partition valid origins, not source pixels. Neighboring tiles share
        # their halo, never a candidate. Avoid full-desktop FFT buffers.
        scores = np.full((rows,cols), -1., dtype=np.float64)
        for y in range(0,rows,512):
            for x in range(0,cols,512):
                crop = image[y:y+511+height,x:x+511+width]
                if crop.min() == crop.max():
                    continue
                scores[y:y+512,x:x+512] = correlate(crop,target,backend=backend,cutoff=cutoff)
    else:
        scores = correlate(image,target,backend=backend,cutoff=cutoff)
    y,x = map(int,np.unravel_index(scores.argmax(),scores.shape))
    if scores[y,x] < cutoff - NUMERIC_MARGIN:
        return None
    best = exact_patch_score(image,target,x,y)
    scores[max(0,y-height):y+height+1,max(0,x-width):x+width+1] = -1
    if best >= cutoff and scores.max() < cutoff:
        return best,x,y
    return None


def _navigation_asset(path):
    # Keep account names, amounts, rewards, battle outcomes and all other
    # evidence on their existing matchers. This path is only for navigation.
    stem = path.stem
    return (stem in {'leaf_village_name_current', 'home_map_name_current', 'mail_close',
                     'anchor_top_menu', 'anchor_bottom_menu', 'anchor_right_panel'}
            or '_toolbar' in stem or stem.startswith('toolbar_'))


def _project_landmarks(crop, target, roi, native_size, x, y):
    """Render the same complete label on the measured pixel grid.

    GPU bilinear sampling omits the filtering that Pillow applies when
    shrinking. Older clients can sample the nearest texel instead.
    """
    from math import floor, ceil
    sx, sy = native_size[0]/1918, native_size[1]/962
    h, w = target.shape
    if not (.5 <= sx <= 4 and .5 <= sy <= 4 and min(w, h) >= 12
            and w*h <= 65536 and min(w*sx, h*sy) >= 8 and target.std() >= 12):
        return
    ox, oy = x+roi[0]-1, y+roi[1]-69
    left, top = floor(ox*sx)-2, floor(oy*sy)-2
    right, bottom = ceil((ox+w)*sx)+2, ceil((oy+h)*sy)+2
    pad = 8
    padded = np.pad(target.astype(np.uint8, copy=False), pad, 'edge')
    # A render filter also touches the area around the icon. Estimate only
    # those exterior colors, using samples four pixels beyond its perimeter.
    # Every interior pixel, including the outermost row, is the stored asset.
    if x >= 4 and y >= 4 and x+w+4 <= crop.shape[1] and y+h+4 <= crop.shape[0]:
        # Smooth along each exterior edge. Fine noise four pixels away
        # is independent of the adjacent texels, unlike a color gradient.
        def border(line):
            return np.convolve(np.pad(line,5,'edge'), np.full(11,1/11), mode='valid').round()

        padded[:pad, pad:-pad] = border(crop[y-4, x:x+w])
        padded[-pad:, pad:-pad] = border(crop[y+h+3, x:x+w])
        padded[:, :pad] = np.pad(border(crop[y:y+h, x-4]), pad, 'edge')[:,None]
        padded[:, -pad:] = np.pad(border(crop[y:y+h, x+w+3]), pad, 'edge')[:,None]
    image = Image.fromarray(padded)
    size = right-left, bottom-top
    box = left/sx-ox+pad, top/sy-oy+pad, right/sx-ox+pad, bottom/sy-oy+pad
    sample = ox*sx-left, oy*sy-top, (ox+w)*sx-left, (oy+h)*sy-top

    def normalize(physical):
        return np.asarray(physical.resize((w,h), Image.Resampling.BILINEAR, sample))

    yield normalize(image.resize(size, Image.Resampling.BILINEAR, box))
    if min(sx, sy) < 1:
        affine = (1/sx, 0, box[0], 0, 1/sy, box[1])
        yield normalize(image.transform(size, Image.Transform.AFFINE, affine, Image.Resampling.BILINEAR))
    yield normalize(image.resize(size, Image.Resampling.NEAREST, box))
    yield normalize(image.resize(size, Image.Resampling.BICUBIC, box))


def _flat_surround(crop, shape, x, y):
    # Do not estimate a background from the marker itself. Sample a complete
    # ring outside both the target and the widest supported bilinear footprint.
    h, w = shape
    if x < 4 or y < 4 or x+w+4 > crop.shape[1] or y+h+4 > crop.shape[0]:
        return False
    box = crop[y-4:y+h+4, x-4:x+w+4]
    return all((edge == box[0,0]).all() for edge in (box[0],box[-1],box[:,0],box[:,-1]))


def _verified_landmark(crop, target, roi, native_size, peak, cutoff, backend, native=None):
    """Require a unique, full-template hit. Fail closed on ambiguous re-sampling."""
    score, x, y = peak
    if not score > 0 or x < 0 or y < 0:
        return None
    if native is not None and native.size != native_size:
        return False, -1., -1, -1
    exact = exact_origins(native, target, roi)
    if exact is None:
        return False, -1., -1, -1
    realigned = bool(exact and exact[0] != (x, y))
    if realigned:
        # A downsampled peak may shift one canonical pixel. A different
        # location, or a conflict with an already strong peak, is unsafe.
        px, py = exact[0]
        if score >= cutoff or max(abs(x-px), abs(y-py)) > 1:
            return False, -1., -1, -1
        x, y = px, py

    def projections(px, py, allow_blending, minimum):
        if allow_blending:
            yield from _project_landmarks(crop, target, roi, native_size, px, py)
        # Independent physical evidence has its own stricter screening:
        # either bit-exact nearest samples or a verified native core.
        yield from native_projections(crop, target, roi, native, px, py,
                                      nearest_only=realigned and (px, py) == (x, y), cutoff=minimum)

    if score < cutoff:
        blend = not realigned and (score >= .60 or _flat_surround(crop, target.shape, x, y))
        for projected in projections(x, y, blend, cutoff):
            verified = exact_patch_score(crop, projected, x, y)
            if verified >= max(.98, cutoff):
                score = verified
                break
        else:
            return None
        scores = ncc_map(crop, projected, backend=backend, cutoff=.93)
        if np.unravel_index(scores.argmax(), scores.shape) != (y, x):
            return False, -1., -1, -1
        scores[max(0,y-2):y+3, max(0,x-2):x+3] = -1
        if scores.max() >= .93:
            return False, -1., -1, -1

    # The same sprite at a second position has a different fractional
    # origin. Checking only the first projection can miss that duplicate.
    # Inspect plausible alternatives using their own sampling coordinates.
    h, w = target.shape
    other = ncc_map(crop, target, backend=backend)
    other[max(0,y-h//2):y+h//2+1, max(0,x-w//2):x+w//2+1] = -1
    # Only a small number of independent competitors can be checked
    # before a timed click. A cluttered region is not a trustworthy hit.
    budget = 5
    candidates = separated_peaks(other, .45, (h//2,w//2), budget+1)
    if len(candidates) > budget:
        return False, -1., -1, -1
    for candidate, px, py in candidates:
        if (candidate >= min(cutoff,.93) or
                any(exact_patch_score(crop, image, px, py) >= .93
                    for image in projections(px, py, True, .93))):
            return False, -1., -1, -1
    return True, score, roi[0]+x, roi[1]+y


class TemplateStore:
    def __init__(self, threshold: float, *, max_frame_bytes=32 * 1024 * 1024, backend='opencv'):
        self.backend = effective_backend(backend)
        # The default byte search can use either implementation. An explicit
        # NumPy request retains the original float64 reference path for replay.
        self._mode = correlation_mode(backend)
        self.byte_search = self._mode == 'opencv'
        self.max_frame_bytes = max_frame_bytes
        self.threshold = threshold
        self.cache: dict[Path, np.ndarray] = {}
        self.variants = {"leaf_return_current.bmp":
                         ("leaf_return_hover.bmp", "leaf_return_village_current.bmp", "leaf_return_rooftop_current.bmp", "leaf_return_rooftop_second.bmp", "leaf_return_rooftop_live.bmp", "leaf_return_rotation_1.bmp", "leaf_return_rotation_2.bmp", "leaf_return_rotation_3.bmp", "leaf_return_rotation_4.bmp", "leaf_return_rotation_5.bmp")}
        self.resize_scale = (1.0, 1.0)
        self.last_match_size = None
        self.last_match_source = "template"
        self._asset_versions = {}
        self._recent_assets = OrderedDict()
        self._asset_bytes = 0
        self._locations = OrderedDict()
        self.begin_frame(None)
        self._edge_templates = OrderedDict()
        # The mail and welfare cycle uses 94 distinct plans. Match the asset
        # working set without increasing the 64 MiB transform budget.
        self._template_spectra = TemplateSpectra(max_entries=128)

    def clear(self):
        self.begin_frame(None)
        self.cache.clear()
        self._asset_versions.clear()
        self._recent_assets.clear()
        self._asset_bytes = 0
        self._locations.clear()
        self._edge_templates.clear()
        self._template_spectra.entries.clear()
        self._template_spectra.bytes = 0

    def _trim_frame_cache(self, region):
        # Only this region's transforms can have changed. A prepared buffer
        # can alias its input, which is already charged as a crop.
        buffers = self._frame_correlation.get(region)
        if buffers is not None:
            image = (self._frame_crops.get(region) if len(region) == 4
                     else self._frame_edges.get(region[1:]))
            seen = {id(image)}

            def cost(value):
                if isinstance(value, np.ndarray) and id(value) not in seen:
                    seen.add(id(value))
                    return value.nbytes
                if isinstance(value, dict):
                    return sum(map(cost, value.values()))
                if isinstance(value, (tuple, list)):
                    return sum(map(cost, value))
                return 0

            size = cost(buffers)
            self._frame_bytes += size - self._buffer_sizes.get(region, 0)
            self._buffer_sizes[region] = size
        # Drop transforms before their inputs. No full-cache walk per search.
        for cache in (self._prior_crops, self._frame_correlation, self._frame_crops, self._frame_edges):
            while cache and self._frame_bytes > self.max_frame_bytes:
                key, value = cache.popitem(last=False)
                self._frame_bytes -= self._buffer_sizes.pop(key) if cache is self._frame_correlation else value.nbytes

    def begin_frame(self, frame: Image.Image | None) -> None:
        # Prior edge maps and grayscale inputs share the same byte budget.
        self._prior_crops = {} if frame is None else self._frame_crops
        if frame is not None:
            self._prior_crops.update(self._frame_edges)
        self._prior_matches = {} if frame is None else self._frame_matches
        self._frame = frame
        self._share_gray = (self.byte_search and isinstance(frame, Image.Image)
                            and frame.mode in ('RGB', 'L')
                            and isinstance(getattr(frame, '_hyol_observations', None), dict))
        self._frame_matches, self._frame_crops = {}, OrderedDict()
        self._frame_correlation, self._frame_edges = OrderedDict(), OrderedDict()
        self._frame_bytes = sum(a.nbytes for a in self._prior_crops.values())
        self._buffer_sizes = {}
        self._changes = {}
        self._excluded = {}
        if self._frame_bytes > self.max_frame_bytes:
            self._trim_frame_cache(None)

    def _cached(self, frame, key, roi, edge=None):
        if frame is not self._frame:
            return None
        if key not in self._frame_matches and roi is not None and key in self._prior_matches:
            # Compare the actual input, including the edge transform and its cutoff.
            region = roi if edge is None else (roi, edge)
            old = self._prior_crops.pop(region, None)
            if old is not None:
                self._frame_bytes -= old.nbytes
                self._changes[region] = changed_bounds(old, self._crop(frame, roi, edge))
            if self._changes.get(region) == ():
                self._frame_matches[key] = self._prior_matches[key]
        return self._frame_matches.get(key)

    def _pixels(self, image, edge):
        if edge is not None:
            return edge_binary(image, edge).astype(np.float64)
        dtype = np.uint8 if self.byte_search else np.float64
        return np.asarray(image if image.mode == 'L' else image.convert('L'), dtype=dtype)

    def prepare_region(self, frame, roi):
        """Prepare one common input only when it fits alongside a subregion."""
        x, y, r, b = roi
        if (self._share_gray and frame is self._frame and self._contains((0,0,*frame.size), roi)
                and 2 * (r-x) * (b-y) <= self.max_frame_bytes):
            self._crop(frame, roi)
            self._trim_frame_cache(roi)

    def _region_pixels(self, frame, roi, edge):
        # Luminance is pixel-local. Edges need their own boundary gradients,
        # and mutable, unregistered or fractionally cropped inputs opt out.
        if (edge is None and self._share_gray and all(type(n) is int for n in roi)
                and self._contains((0,0,*frame.size), roi)):
            x, y, r, b = roi
            for outer, pixels in islice(reversed(self._frame_crops.items()), 8):
                if self._contains(outer, roi) and all(type(n) is int for n in outer):
                    # Keep a frequently used parent among the eight recent crops.
                    self._frame_crops.move_to_end(outer)
                    left, top = outer[:2]
                    # Own the smaller buffer so eviction frees the larger one.
                    return pixels[y-top:b-top, x-left:r-left].copy()
        return self._pixels(frame.crop(roi), edge)

    def _crop(self, frame, roi, edge=None):
        cache, key = (self._frame_crops, roi) if edge is None else (self._frame_edges, (roi, edge))
        if frame is not self._frame:
            return self._pixels(frame.crop(roi), edge)
        if key not in cache:
            pixels = self._region_pixels(frame, roi, edge)
            pixels.setflags(write=False)
            cache[key] = pixels
            self._frame_bytes += pixels.nbytes
        return cache[key]

    @staticmethod
    def _snapshot(path, recent=None):
        # Fingerprint and decode the same bytes, even when stat fields did not change.
        raw = path.read_bytes()
        previous = recent.get(path) if recent is not None else None
        return previous if previous and previous[1] == raw else (hashlib.sha256(raw).digest(), raw)

    def _asset(self, path):
        recent = self._recent_assets
        current = self._snapshot(path, recent)
        # The cache may change during I/O or hashing. Charge only what we replace.
        if previous := recent.pop(path, None):
            self._asset_bytes -= len(previous[1])
        # Keep the working set under 4 MiB without charging each asset 256 KiB.
        size = len(current[1])
        if size <= 262144:
            recent[path] = current
            self._asset_bytes += size
            while self._asset_bytes > 4194304 or len(recent) > 128:
                self._asset_bytes -= len(recent.popitem(last=False)[1][1])
        return current

    def _decode(self, path, snapshot, edge=None):
        version, raw = snapshot
        cache, key = (self.cache, path) if edge is None else (self._edge_templates, (version, edge))
        if key not in cache or (edge is None and self._asset_versions.get(path) != version):
            with Image.open(BytesIO(raw)) as asset:
                pixels = self._pixels(asset, edge)
            pixels.setflags(write=False)
            cache[key] = pixels
            if edge is None:
                self._asset_versions[path] = version
            elif len(cache) > 64:
                cache.popitem(last=False)
        if edge is not None:
            cache.move_to_end(key)
        return cache[key]

    def load(self, path: Path) -> np.ndarray:
        return self._decode(path, self._asset(path))

    def presence(self, frame, roi):
        """Return a boolean probe whose rejected candidates never supply scores."""
        def present(path, threshold):
            return self._lookup(frame, path, roi, threshold, True)[0]
        return present

    def _possible(self, frame, roi, target, cutoff, key):
        image = self._crop(frame, roi)
        changed = self._changes.get(roi) if self._share_gray and frame is self._frame else None
        if changed and key in self._prior_matches and self._prior_matches[key][0] is None:
            # The previous projection rejected every origin. A new match must
            # touch the changed pixels. Include its full extent on all sides.
            image = changed_windows(image, changed, *target.shape)[0]
            prepared = {}
        else:
            prepared = self._frame_correlation.setdefault(roi, {}) if frame is self._frame else {}
        scores = self._template_spectra.candidates(image, target, cutoff, prepared)
        return scores is None or any(score >= cutoff-.001 for score, _, _ in scores)

    @staticmethod
    def _contains(outer, inner):
        return (outer[0] <= inner[0] <= inner[2] <= outer[2]
                and outer[1] <= inner[1] <= inner[3] <= outer[3])

    def _exact_hint(self, frame, roi, target, version):
        # A prior location never proves a current hit. Recheck *all* current
        # luminance pixels, including the border, within the requested ROI.
        if version not in self._locations:
            return None
        x, y = self._locations[version]
        h, w = target.shape
        box = x, y, x+w, y+h
        if (self._contains(roi, box) and self._contains((0,0,*frame.size), box)
                and np.array_equal(self._crop(frame, box), target) and target.std() >= 16):
            return True, 1., x, y
        return None

    def match(self, frame: Image.Image, path: Path, roi: tuple[int, int, int, int], threshold: float | None = None) -> tuple[bool, float, int, int]:
        return self._lookup(frame, path, roi, threshold, False)

    def locate(self, frame, path, roi, threshold):
        """Return full positive peaks, including ties. Do not score certified misses."""
        return self._lookup(frame, path, roi, threshold, True, coordinates=True)

    def _lookup(self, frame, path, roi, threshold, screen, *, coordinates=False):
        self.last_match_size = None
        self.last_match_source = "template"
        try:
            source = self._asset(path)
        except OSError:
            return False, -1.0, -1, -1
        variants = []
        for name in self.variants.get(path.name, ()):
            variant = path.with_name(name)
            try:
                variants.append((variant, self._asset(variant)))
            except FileNotFoundError:
                continue
        cutoff = self.threshold if threshold is None else threshold
        # Several names share the same bitmap. Every lookup still reads the
        # current bytes and considers all alternates before reusing a result.
        native_size = getattr(frame, '_hyol_native_size', None) if _navigation_asset(path) else None
        # Equal normalized pixels need not imply equal physical samples.
        # Neither the previous screen nor a plain-byte rejection can certify
        # a new measured navigation label.
        canonical = native_size is None and self.resize_scale == (1., 1.)
        plain = not variants and self.byte_search and canonical
        if screen and plain and frame is self._frame and source[0] in self._excluded:
            outer, minimum = self._excluded[source[0]]
            if cutoff >= minimum and self._contains(outer, roi):
                return False, -1., -1, -1
        key = (self.backend, source[0], tuple(v[0] for _, v in variants) if variants else (), roi, cutoff, self.resize_scale, native_size)
        found = self._cached(frame, key, roi if canonical else None)
        if found is not None and (screen or found[0] is not None):
            result, self.last_match_size, self.last_match_source = found
            return result or (False, -1., -1, -1)
        try:
            target = self._decode(path, source)
            probe = screen and plain and not coordinates
            if probe and .92 <= cutoff <= .999 and (hint := self._exact_hint(frame, roi, target, source[0])):
                return hint
            result = None
            if not probe or self._possible(frame, roi, target, cutoff, key):
                result = self._match(frame, target, roi, cutoff, variants, coordinates and plain, native_size)
            if result is None:
                # Only a proof excluding every possible origin can be used
                # for a smaller ROI. Preserve a later caller's right to a score.
                if frame is self._frame:
                    self._excluded[source[0]] = roi, cutoff
            elif plain and result[0] and result[1] >= .95:
                self._locations[source[0]] = result[2:]
                if len(self._locations) > 64:
                    self._locations.popitem(last=False)
        finally:
            if frame is self._frame:
                self._trim_frame_cache(roi)
        if frame is self._frame:
            self._frame_matches[key] = result, self.last_match_size, self.last_match_source
        return result or (False, -1., -1, -1)

    def _match(self, frame, original, roi, cutoff, variants, coordinates=False, native_size=None):
        x1, y1, x2, y2 = roi
        crop = self._crop(frame, roi)
        prepared = self._frame_correlation.setdefault(roi, {}) if frame is self._frame else None
        matcher = _matcher('ncc')
        if coordinates:
            peaks = _unique_match(crop, original, cutoff, self._template_spectra, prepared, steps=PROJECTION_STEPS)
            if peaks is not None:
                if not peaks:
                    return None
                score, x, y = peaks[0]
                return True, score, x1+x, y1+y
            matcher = _dense_peak

        def locate(template):
            return matcher(crop, template, prepared=prepared, backend=self._mode,
                           template_cache=self._template_spectra, cutoff=cutoff)

        score, x, y = locate(original)
        if native_size:
            result = _verified_landmark(crop, original, roi, native_size, (score, x, y), cutoff, self._mode,
                                        getattr(frame, '_hyol_native_luma', None))
            if result is not None:
                if result[0] and score < cutoff:
                    self.last_match_size = original.shape
                    self.last_match_source = 'template_resampled'
                return result
        if score < cutoff:
            for path, snapshot in variants:
                template = self._decode(path, snapshot)
                candidate = locate(template)
                if candidate[0] > score:
                    score, x, y = candidate
                    self.last_match_size = template.shape
        sx, sy = self.resize_scale
        # Canonical game captures can enlarge/shrink native UI independently
        # of browser chrome. Keep the original cutoff, and reject duplicates.
        if score < cutoff and (abs(sx-1) > .01 or abs(sy-1) > .01):
            width, height = max(2,round(original.shape[1]*sx)), max(2,round(original.shape[0]*sy))
            pad_x, pad_y = round(abs(sx-1)*frame.width), round(abs(sy-1)*frame.height)
            expanded = (max(1,x1-pad_x), max(69,y1-pad_y), min(frame.width-1,x2+pad_x), min(frame.height-1,y2+pad_y))
            if width < expanded[2]-expanded[0] and height < expanded[3]-expanded[1]:
                source = Image.fromarray(original.astype(np.uint8, copy=False))
                resized = np.asarray(source.resize((width,height), Image.Resampling.BILINEAR))
                hit = scaled_peak(self._crop(frame, expanded), resized, cutoff, self._mode)
                if hit is not None:
                    best,bx,by = hit
                    self.last_match_size = (height,width)
                    self.last_match_source = "template_scaled"
                    return True,best,expanded[0]+bx,expanded[1]+by
        return score >= cutoff, score, x1 + x, y1 + y

    def find_all(self, frame: Image.Image, path: Path, roi: tuple[int, int, int, int],
                 threshold: float | None = None) -> list[tuple[float, int, int]]:
        return self._find_all(frame, path, roi, threshold, None)

    def find_all_edges(self, frame: Image.Image, path: Path, roi: tuple[int, int, int, int],
                       threshold: float | None = None, edge_threshold: int = 18) -> list[tuple[float, int, int]]:
        return self._find_all(frame, path, roi, threshold, edge_threshold)

    def _find_all(self, frame, path, roi, threshold, edge, source=None):
        try:
            source = source or self._asset(path)
        except FileNotFoundError:
            return []
        cutoff = self.threshold if threshold is None else threshold
        key = ('all', self.backend, path, source[0], roi, cutoff, edge)
        cached = frame is self._frame
        found = self._cached(frame, key, roi, edge)
        if found is not None:
            return list(found[0])

        region = roi if edge is None else ('edge', roi, edge)
        template = self._decode(path, source, edge)
        image = self._crop(frame, roi, edge)
        prepared = self._frame_correlation.setdefault(region, {}) if cached else None
        exact = (image, template) if self.byte_search else None
        try:
            peaks = None
            if exact and edge is None:
                prior, certified = self._prior_matches.get(key, ((), False)) if cached else ((), False)
                bounds = self._changes.get(roi) if certified else None
                previous = ((s,x-roi[0],y-roi[1]) for s,x,y in prior)
                peaks = _unique_match(image, template, cutoff, self._template_spectra, prepared, bounds, previous)
            sparse = peaks is not None
            if not sparse:
                scores = _matcher('ncc_map')(image, template, prepared=prepared, backend=self._mode,
                                             template_cache=self._template_spectra, cutoff=cutoff)
                radii = tuple(max(2, min(4, n//3)) for n in template.shape)
                peaks = separated_peaks(scores, cutoff, radii, 16, exact=exact, x_first=edge is not None) if scores.size else []
        finally:
            if cached:
                self._trim_frame_cache(region)
        hits = [(score, roi[0]+x, roi[1]+y) for score, x, y in peaks]
        if edge is not None:
            hits.sort(key=lambda row: (row[1], row[2]))
        if cached:
            self._frame_matches[key] = tuple(hits), sparse
        return hits


_LOAD, _EDGES, _ALL = TemplateStore.load, TemplateStore.find_all_edges, TemplateStore.find_all
