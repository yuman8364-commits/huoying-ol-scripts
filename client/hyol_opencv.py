"""CPU template correlation, with explicit handling of degenerate windows."""
from __future__ import annotations

import numpy as np

import hyol_numpy_ops as numpy_ops

try:
    import cv2 as native_cv2
    if not callable(getattr(native_cv2, 'matchTemplate', None)):
        raise ImportError('incomplete OpenCV installation')
    # The application owns one foreground worker. Avoid an independent GPU or
    # a large OpenCV thread pool for its many small UI regions.
    native_cv2.setNumThreads(0)
    native_cv2.ocl.setUseOpenCL(False)
except (ImportError, OSError, AttributeError, RuntimeError):
    native_cv2 = None

# Historical callers use this name for the image-operation provider. Keep
# the actual optional library separate for diagnostics, GDI and color masks.
# The NumPy implementation never installs or registers a module named cv2.
cv2 = native_cv2 if native_cv2 is not None else numpy_ops


def _native():
    return cv2 is not None and cv2 is native_cv2


def correlation_mode(requested):
    """Choose the byte matcher (historically named 'opencv') or the FFT reference."""
    if requested not in ('numpy', 'opencv'):
        raise ValueError(f'unknown recognition backend: {requested}')
    return requested if cv2 is not None else 'numpy'


def effective_backend(requested='opencv'):
    """Name the actual library, including on a NumPy-only installation."""
    mode = correlation_mode(requested)
    return mode if _native() else 'numpy'


NUMERIC_MARGIN = 2e-4
# Try coarse rectangular cells for horizontal titles first. Every selected
# size must pass the same residual bound for every possible alignment.
PROJECTION_STEPS = (24, 12, 8, 6, 4, 3)
WIDE_STEPS = ((10,48), (5,36), (3,28), (3,18), 12, (5,20), 8, (5,12), (4,12), 6, 4, 3)


def backend_info():
    return dict(backend=effective_backend(), available=_native(),
                version=cv2.__version__ if _native() else None,
                method='TM_CCOEFF_NORMED' if _native() else 'FFT NCC', numeric_margin=NUMERIC_MARGIN,
                threads=1, opencl=False)


def _sides(step):
    return step if isinstance(step, tuple) else (step,step)


def changed_bounds(a, b):
    """Return () for equal crops, None for full checks, otherwise x, y, w, h."""
    if (a.dtype != np.uint8 or b.dtype != np.uint8 or a.shape != b.shape
            or a.ndim != 2 or a.size < 16384):
        return () if np.array_equal(a, b) else None
    if a[0,0] != b[0,0] and a[-1,-1] != b[-1,-1]:
        return None  # Both corners changed. Cropping cannot help.
    if _native():
        if not cv2.norm(a, b, cv2.NORM_INF):
            return ()
        box = cv2.boundingRect(cv2.absdiff(a, b))
    else:
        changed = a != b
        rows = np.flatnonzero(changed.any(axis=1))
        if not rows.size:
            return ()
        cols = np.flatnonzero(changed.any(axis=0))
        box = int(cols[0]), int(rows[0]), int(cols[-1]-cols[0]+1), int(rows[-1]-rows[0]+1)
    return box if box[2]*box[3] < a.size//2 else None


def changed_windows(image, bounds, height, width):
    """Include every template window that touches at least one changed pixel."""
    if not bounds:
        return image, 0, 0
    x, y, w, h = bounds
    left, top = max(0, x-width+1), max(0, y-height+1)
    return image[top:y+h+height-1, left:x+w+width-1], left, top


def block_grid(image, step=4):
    """Sum disjoint tiles, excluding incomplete tiles on the right and bottom."""
    dy, dx = _sides(step)
    if not _native():
        rows, cols = image.shape[0]//dy, image.shape[1]//dx
        tiles = image[:rows*dy, :cols*dx].reshape(rows, dy, cols, dx)
        return tiles.sum(axis=(1, 3), dtype=np.float64)
    sums = cv2.integral(image, sdepth=cv2.CV_32S)[::dy, ::dx]
    strips = sums[:,1:] - sums[:,:-1]
    return (strips[1:] - strips[:-1]).astype(np.float64)


def projection(template, cutoff, steps=PROJECTION_STEPS):
    """Build a conservative union of cones for all pixel offsets of a tile.

    For centered t and a patch x with NCC >= c, the least-squares residual
    of t on x is at most sqrt(1-c²) ||t||. Projecting onto complete tiles
    and removing their mean cannot increase this error. A tile sum equals
    the projection coefficient times sqrt(tile area). Keep one extra margin
    for numeric error and use the full matcher if the bound is weak.
    """
    if not .95 <= cutoff <= 1 or min(template.shape) < 16 or template.size > 131072:
        return ()
    ii = cv2.integral(template) if _native() else numpy_ops.integral(template)
    bound = np.sqrt((1-(cutoff-.001)**2) * template.var() * template.size)
    for step in steps:
        dy, dx = _sides(step)
        h, w = (template.shape[0]+1)//dy-1, (template.shape[1]+1)//dx-1
        if h < 1 or w < 1:
            continue
        k = (dy*dx)**.5
        sums = ii[dy:,dx:] - ii[:-dy,dx:] - ii[dy:,:-dx] + ii[:-dy,:-dx]
        blocks = sums[:dy*h,:dx*w].reshape(h,dy,w,dx).transpose(1,3,0,2).reshape(dy*dx,-1)
        blocks = blocks - blocks.mean(1, keepdims=True)
        norms = np.linalg.norm(blocks, axis=1)
        if norms.min() <= k * bound:
            continue
        unit = blocks / norms[:,None]
        center = unit.mean(0)
        length = np.linalg.norm(center)
        if length < .5:
            continue
        center /= length
        residual = k * bound / norms
        # Keep these small reductions independent of the platform BLAS.
        cosine = np.einsum('ij,j->i', unit, center)
        angle = np.arccos(np.clip(cosine, -1, 1)) + np.arcsin(residual)
        # Very wide cones admit most smooth backgrounds. Prefer the finer
        # partition in that case and keep the old full search as a fallback.
        worst = angle.max()
        if worst < np.pi/2 and (step == steps[-1] or np.cos(worst) >= .25):
            return step, center.reshape(h,w), np.cos(worst), unit, np.sqrt(1-residual**2)
    return ()


def possible_match(grid, template, cutoff):
    return projected_positions(grid, projection(template, cutoff, (4,))) != ()


def projected_positions(grid, plan):
    """Return possible origins, () when ruled out, or None for a full search."""
    if not plan:
        return None
    step, center, minimum, unit, limits = plan
    dy, dx = _sides(step)
    h, w = center.shape
    if h > grid.shape[0] or w > grid.shape[1]:
        return None
    # At most 131072 byte pixels contribute, so even squared sums fit
    # exactly below the 53-bit integer limit of a float64.
    area = np.s_[:grid.shape[0]-h+1, :grid.shape[1]-w+1]
    def box(pixels):
        if not _native():
            return numpy_ops.window_sums(pixels, (h, w))
        return cv2.boxFilter(pixels, -1, (w,h), anchor=(0,0), normalize=False)[area]
    variance = box(grid*grid)*center.size - box(grid)**2
    score = (cv2.filter2D(grid, -1, center, anchor=(0,0))[area] if _native()
             else numpy_ops.valid_correlation(grid, center))
    lengths = np.sqrt(np.maximum(variance, 0)/center.size)
    hits = (variance > 0) & (score + 1e-4 >= lengths*minimum)
    count = np.count_nonzero(hits)
    if not count:
        return ()
    if count*max(center.size, dy*dx) > 512_000:
        return None
    patches = np.lib.stride_tricks.sliding_window_view(grid, (h,w))[hits].reshape(count,-1)
    scores = np.einsum('ij,kj->ik', patches, unit)
    accepted = scores + 1e-4 >= lengths[hits,None]*limits
    if not accepted.any():
        return ()
    if np.count_nonzero(accepted) > 64:
        return None
    # The first complete block starts (phase_y,phase_x) pixels inside a
    # template. Convert each surviving block phase back to the source grid.
    index, phase = np.nonzero(accepted)
    y, x = np.nonzero(hits)
    return tuple(zip(x[index]*dx - phase%dx, y[index]*dy - phase//dx))


def _flat_windows(pixels, th, tw, exact_bytes):
    if not _native():
        data = pixels.astype(np.float64, copy=False)
        sums = numpy_ops.window_sums(data, (th, tw))
        squares = numpy_ops.window_sums(data*data, (th, tw))
        if exact_bytes:
            return squares*(th*tw) == sums*sums
        return squares-sums*sums/(th*tw) <= 1e-12
    # Each byte window is constant iff every fully contained 2x2 block
    # (1x2 or 2x1 for a single row or column) has zero range. Only zero
    # matters, so an unsigned saturating sum is exact. Larger windows keep
    # the original variance formula once squared sums may round in float64.
    if exact_bytes:
        kh, kw = min(2, th), min(2, tw)
        edges = cv2.morphologyEx(pixels, cv2.MORPH_GRADIENT, np.ones((kh, kw), np.uint8),
                                 anchor=(0, 0))
        sums = cv2.boxFilter(edges, -1, (tw-kw+1, th-kh+1), anchor=(0, 0), normalize=False)
        return sums[:pixels.shape[0]-th+1, :pixels.shape[1]-tw+1] == 0
    ii = cv2.integral2(pixels, sdepth=cv2.CV_64F, sqdepth=cv2.CV_64F)
    sums, squares = (a[th:, tw:]-a[:-th, tw:]-a[th:, :-tw]+a[:-th, :-tw] for a in ii)
    return squares-sums*sums/(th*tw) <= 1e-12


def correlation_map(image, template, *, prepared=None, peak_only=False):
    """Return dense scores, or None when float64 evaluation is necessary.

    Full maps mark constant windows as -1. Peak-only maps preserve the
    winning location and scores within NUMERIC_MARGIN of it, at native
    precision. Only an immutable snapshot may reuse a same-precision mask.
    """
    if cv2 is None:
        raise RuntimeError('OpenCV版缺少依赖，请安装 requirements.txt 或使用完整客户端')
    if image.ndim != 2 or template.ndim != 2:
        raise ValueError('template correlation requires two grayscale arrays')
    height, width = image.shape
    th, tw = template.shape
    if th > height or tw > width or min(th, tw) <= 0:
        return np.empty((0, 0), dtype=np.float64)
    shape = (1, 1) if peak_only else (height-th+1, width-tw+1)
    byte = image.dtype == template.dtype == np.uint8
    if not byte and (not np.isfinite(image).all() or not np.isfinite(template).all()):
        return np.full(shape, -1., dtype=np.float64)
    # For byte values a standard deviation >= 1 is safely above both floors.
    if not byte or (cv2.meanStdDev(template)[1][0, 0] if _native() else template.std()) < 1:
        target64 = np.asarray(template, dtype=np.float64)
        centered = target64-target64.mean()
        variance = (centered*centered).sum()
        if variance <= 1e-12:
            return np.full(shape, -1., dtype=np.float64)
        if variance < max(1., (target64*target64).sum())*1e-6:
            return None
    dtype = np.uint8 if byte else np.float32
    cache = prepared if prepared is not None else {}
    if image.flags.writeable or cache.get('image') is not image or cache.get('opencv_dtype') != dtype:
        cache.clear()
        cache.update(image=None if image.flags.writeable else image, opencv_dtype=dtype,
                     opencv_pixels=np.ascontiguousarray(image, dtype=dtype))
    pixels = cache['opencv_pixels']
    target = np.ascontiguousarray(template, dtype=dtype)
    exact_bytes = byte and template.size * 255 < 2**26
    if exact_bytes:
        lo, hi, *_ = cv2.minMaxLoc(pixels) if _native() else (pixels.min(), pixels.max())
        if lo == hi:
            return np.full(shape, -1., dtype=np.float64)
    elif not np.isfinite(pixels).all() or not np.isfinite(target).all():
        return None
    scores = cv2.matchTemplate(pixels, target, cv2.TM_CCOEFF_NORMED)
    scores[~np.isfinite(scores)] = -1.
    # TM_CCOEFF_NORMED returns 0 for constant byte patches. With exact
    # integer sums these cannot affect a positive peak above the tie margin.
    if peak_only and exact_bytes and float(scores.max()) > NUMERIC_MARGIN:
        return scores
    if cache.get('opencv_shape') != (th, tw):
        cache['opencv_flat'] = _flat_windows(pixels, th, tw, exact_bytes)
        cache['opencv_shape'] = th, tw
    scores[cache['opencv_flat']] = -1.
    return scores if peak_only else scores.astype(np.float64)


def exact_patch_score(image, template, x, y):
    """Re-evaluate the selected location in float64 before exposing its score."""
    th, tw = template.shape
    patch = np.array(image[y:y+th, x:x+tw], dtype=np.float64)
    target = np.array(template, dtype=np.float64)
    patch -= patch.sum()/patch.size
    target -= target.sum()/target.size
    denominator = float(np.sqrt((patch*patch).sum()*(target*target).sum()))
    return float((patch*target).sum()/denominator) if denominator > 1e-12 else -1.
