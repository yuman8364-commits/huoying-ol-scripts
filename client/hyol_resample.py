"""Sampling on the measured display grid, independent of native libraries."""
from __future__ import annotations

from functools import lru_cache
from math import ceil, floor

import numpy as np
from PIL import Image

from hyol_opencv import exact_patch_score
from hyol_numpy_ops import INTER_AREA, INTER_CUBIC, resample_window


def _eligible(native, target):
    if native is None or not (959 <= native.width <= 1918 and 481 <= native.height <= 962):
        return False
    h, w = target.shape
    return (min(w, h) >= 12 and w*h <= 65536 and target.std() >= 12
            and min(w*native.width/1918, h*native.height/962) >= 8)


@lru_cache(maxsize=48)
def _nearest_axis(source, measured):
    """Native integer centers and the rasterizer's accumulated pixel positions."""
    direct = (2*np.arange(measured)+1)*source//(2*measured)
    ramp = Image.fromarray(np.arange(source, dtype=np.int32)[None, :])
    sampled = np.asarray(ramp.resize((measured, 1), Image.Resampling.NEAREST)).ravel()
    direct.setflags(write=False)
    return direct, direct if np.array_equal(direct, sampled) else sampled


def _nearest_grids(native):
    xs, px = _nearest_axis(1918, native.width)
    ys, py = _nearest_axis(962, native.height)
    yield xs, ys
    if px is not xs or py is not ys:
        yield px, py


def _sample_axis(offset, size, extent, source, positions):
    origins = np.arange(max(0, offset), min(offset+size, source)-extent+1)
    start = np.searchsorted(positions, origins)
    end = np.searchsorted(positions, origins+extent)
    return origins, start, end


def exact_origins(native, target, roi):
    """Find all bit-exact nearest renders, including different sampling phases.

    Four necessary equalities cheaply eliminate impossible origins. Every
    survivor must match the full physical rectangle. Ambiguity fails closed.
    """
    if not _eligible(native, target) or not all(isinstance(n, (int, np.integer)) for n in roi):
        return ()
    found = ()
    for columns, rows in _nearest_grids(native):
        hits = _exact_grid_origins(native, target, roi, columns, rows)
        if hits is None or (found and hits and hits != found):
            return None
        found = hits or found
    return found


def _exact_grid_origins(native, target, roi, columns, rows):
    h, w = target.shape
    x0, y0, x1, y1 = roi
    ox, oy = x0-1, y0-69
    xs, left, right = _sample_axis(ox, x1-x0, w, 1918, columns)
    ys, top, bottom = _sample_axis(oy, y1-y0, h, 962, rows)
    if not xs.size or not ys.size:
        return ()
    pixels = np.asarray(native.crop((int(left[0]), int(top[0]), int(right[-1]), int(bottom[-1]))))
    possible = np.ones((ys.size, xs.size), dtype=bool)
    for dx, dy in ((2, 2), (5, 5), (2, 5), (5, 2)):
        u = left + (right-left)*dx//8
        v = top + (bottom-top)*dy//8
        actual = pixels[np.ix_(v-top[0], u-left[0])]
        required = target[np.ix_(rows[v]-ys, columns[u]-xs)]
        possible &= actual == required
        if not possible.any():
            return ()
    if np.count_nonzero(possible) > 64:
        return None
    hits = []
    for j, i in zip(*np.nonzero(possible)):
        u, v = slice(left[i], right[i]), slice(top[j], bottom[j])
        actual = pixels[top[j]-top[0]:bottom[j]-top[0], left[i]-left[0]:right[i]-left[0]]
        if np.array_equal(actual, target[np.ix_(rows[v]-ys[j], columns[u]-xs[i])]):
            if hits:
                return None
            hits.append((int(xs[i]-ox), int(ys[j]-oy)))
    return tuple(hits)


def _surround(crop, target, x, y, pad):
    """Only read exterior strips. Every pixel inside comes from the asset."""
    h, w = target.shape
    image = np.empty((h+2*pad, w+2*pad), np.uint8)
    image[pad:pad+h, pad:pad+w] = target
    image[:pad] = crop[y-pad:y, x-pad:x+w+pad]
    image[pad+h:] = crop[y+h:y+h+pad, x-pad:x+w+pad]
    image[pad:pad+h, :pad] = crop[y:y+h, x-pad:x]
    image[pad:pad+h, pad+w:] = crop[y:y+h, x+w:x+w+pad]
    return image


def _check_core(measured, predicted, inside, minimum):
    """Check every uncontaminated physical sample, including its perimeter."""
    inner = predicted[inside]
    return (inner.size > 0 and inner.std() >= 12
            and exact_patch_score(measured[inside], inner, 0, 0) >= minimum)


def _check_extremes(measured, centers, render, target, pad, distance, minimum):
    """Require at least 64 central samples with both black and white surrounds.

    With a wide Lanczos kernel fewer than 64 taps may be fully interior.
    Include the next concentric samples by geometry alone. The reference
    must still pass at both extremes, independently of the observed border.
    """
    if distance.size < 64:
        return False
    radius = np.partition(distance.ravel(), -64)[-64]
    if radius < 2:
        return False
    core = distance >= radius
    observed = measured[core][None, :]
    for fill in (0, 255):
        projected = render(np.pad(target, pad, constant_values=fill))[centers][core][None, :]
        if projected.std() < 12 or exact_patch_score(observed, projected, 0, 0) < minimum:
            return False
    return True


def _refine_surround(padded, pad, render, sample, scale, size):
    """Reconstruct a one-pixel exterior ring. Never fit any part of the label."""
    w, h = size
    sx, sy = scale
    x1, y1, x2, y2 = sample
    bounds = x1-sx, y1-sy, x2+sx, y2+sy
    source = padded.copy()
    ring = np.s_[pad-1:pad+h+1, pad-1:pad+w+1]
    actual = padded[ring].astype(np.int16)
    # Two fixed back-projection steps compensate for blur on the *outside*
    # only. Restrict the updates to a one-pixel border at every iteration.
    for _ in range(2):
        blurred = Image.fromarray(render(source)).resize((w+2, h+2), Image.Resampling.BILINEAR, bounds)
        delta = actual - np.asarray(blurred)
        delta[1:-1, 1:-1] = 0
        source[ring] = np.rint(source[ring] + 1.6*delta).clip(0, 255).astype(np.uint8)
    return render(source)


def native_projections(crop, target, roi, native, x, y, *, nearest_only, cutoff):
    """Verify against physical samples before scoring a whole normalized label.

    Only downsampled navigation assets are eligible. Unknown surroundings
    can affect the renderer at the edge. The entire stored label replaces
    the estimated surroundings, including its first and last rows/columns.
    """
    if not _eligible(native, target) or not all(isinstance(n, (int, np.integer)) for n in roi):
        return
    sx, sy = native.width/1918, native.height/962
    h, w = target.shape
    pad = 12
    if x < pad or y < pad or x+w+pad > crop.shape[1] or y+h+pad > crop.shape[0]:
        return
    ox, oy = x+roi[0]-1, y+roi[1]-69
    left, top = floor(ox*sx)-2, floor(oy*sy)-2
    right, bottom = ceil((ox+w)*sx)+2, ceil((oy+h)*sy)+2
    if not (0 <= left < right <= native.width and 0 <= top < bottom <= native.height):
        return
    observed = np.asarray(native.crop((left, top, right, bottom)))
    sample = (ox*sx-left, oy*sy-top, (ox+w)*sx-left, (oy+h)*sy-top)
    def normalize(pixels):
        return np.asarray(Image.fromarray(pixels).resize((w, h), Image.Resampling.BILINEAR, sample))

    # A stale physical crop cannot validate a new screenshot. RGB resize
    # followed by luminance conversion can round two levels differently.
    if np.max(np.abs(normalize(observed).astype(np.int16)-crop[y:y+h, x:x+w])) > 2:
        return

    cx = (np.arange(left, right)+.5)/sx-ox
    cy = (np.arange(top, bottom)+.5)/sy-oy
    px, py = cx[(cx >= 0) & (cx < w)], cy[(cy >= 0) & (cy < h)]
    if min(px.size, py.size) < 8:
        return
    centers = np.ix_((cy >= 0) & (cy < h), (cx >= 0) & (cx < w))
    measured = observed[centers]
    padded = _surround(crop, target, x, y, pad)
    # Every physical sample within the sprite must agree byte for byte.
    # The subsequent full normalized score uses only the predicted image.
    for cols, rows in _nearest_grids(native):
        u, v = cols[left:right]-ox, rows[top:bottom]-oy
        nearest = padded[np.ix_(v+pad, u+pad)]
        footprint = np.ix_((v >= 0) & (v < h), (u >= 0) & (u < w))
        pixels = observed[footprint]
        if (min(pixels.shape) >= 8 and np.array_equal(pixels, nearest[footprint])
                and pixels.std() >= 12):
            yield normalize(nearest)
    if nearest_only:
        return

    size = right-left, bottom-top
    origin = left/sx-ox+pad, top/sy-oy+pad
    box = (*origin, right/sx-ox+pad, bottom/sy-oy+pad)
    minimum = max(.995, cutoff)
    # Area integrates pixel cells to their edges. Cubic and Lanczos sample
    # discrete centers, so the first exterior tap is at -0.5, not at 0.
    for mode, rx, ry in ((INTER_AREA, .5/sx, .5/sy), (INTER_CUBIC, 1.5, 1.5),
                         (Image.Resampling.BILINEAR, 1/sx-.5, 1/sy-.5),
                         (Image.Resampling.LANCZOS, 3/sx-.5, 3/sy-.5)):
        def render(image, method=mode):
            if isinstance(method, Image.Resampling):
                return np.asarray(Image.fromarray(image).resize(size, method, box))
            return resample_window(image, size, method, (1/sx, 1/sy), origin)

        predicted = render(padded)[centers]
        if exact_patch_score(measured, predicted, 0, 0) < .93:
            continue
        inside = np.ix_((py >= ry) & (py <= h-ry), (px >= rx) & (px <= w-rx))
        if not _check_core(measured, predicted, inside, minimum):
            continue
        if predicted[inside].size < 64:
            dx = (np.minimum(px, w-px)+.5)*sx
            dy = (np.minimum(py, h-py)+.5)*sy
            distance = np.minimum(dx[None, :], dy[:, None])
            if not _check_extremes(measured, centers, render, target, pad, distance, minimum):
                continue
        physical = _refine_surround(padded, pad, render, sample, (sx, sy), (w, h))
        if exact_patch_score(measured, physical[centers], 0, 0) >= max(.98, cutoff):
            yield normalize(physical)
