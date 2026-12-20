"""NumPy implementation of the small set of image operations used by the matcher.

Arrays are single channel unless stated otherwise. Correlation and box sums
only expose valid windows. The dense matcher tiles its output so a 4K source
does not require multiple full-desktop float64 transforms.
"""
from __future__ import annotations

import numpy as np

TM_CCOEFF_NORMED = 5


def integral(pixels):
    """Exclusive summed-area table, with a zero row and column."""
    h, w = pixels.shape
    dtype = np.int32 if pixels.dtype == np.uint8 and pixels.size <= (2**31-1)//255 else np.float64
    data = np.zeros((h+1, w+1), dtype=dtype)
    body = data[1:, 1:]
    np.cumsum(pixels, axis=1, dtype=dtype, out=body)
    np.cumsum(body, axis=0, dtype=dtype, out=body)
    return data


def window_sums(pixels, size):
    h, w = size
    table = integral(pixels)
    return (table[h:, w:] - table[:-h, w:]) - (table[h:, :-w] - table[:-h, :-w])


def valid_correlation(pixels, kernel):
    """Cross-correlate without padding the valid output with border pixels."""
    h, w = kernel.shape
    rows, cols = pixels.shape[0]-h+1, pixels.shape[1]-w+1
    if min(rows, cols, h, w) < 1:
        raise ValueError('kernel must fit inside the image')
    if rows*cols*h*w <= 2_000_000:
        patches = np.lib.stride_tricks.sliding_window_view(pixels, (h, w))
        return np.einsum('ijkl,kl->ij', patches, kernel, dtype=np.float64)
    # At valid origins the entire kernel falls inside the image. A cyclic
    # correlation is identical there, so an image-sized transform suffices.
    shape = pixels.shape
    spectrum = np.fft.rfft2(pixels)
    spectrum *= np.fft.rfft2(kernel, shape).conj()
    return np.fft.irfft2(spectrum, shape)[:rows, :cols].copy()


def matchTemplate(image, template, method):
    """Normalized mean-centered coefficient, with the native float32 map API.

    The caller still verifies every selected peak in float64, rejects uniform
    patches, and sends ambiguous or threshold-adjacent results to the reference.
    """
    if method != TM_CCOEFF_NORMED or image.ndim != 2 or template.ndim != 2:
        raise ValueError('expected grayscale normalized correlation')
    h, w = template.shape
    rows, cols = image.shape[0]-h+1, image.shape[1]-w+1
    if min(h, w, rows, cols) < 1:
        raise ValueError('template must fit inside the image')
    target = np.array(template, dtype=np.float64)
    target -= target.mean()
    energy = np.sum(target*target)
    result = np.zeros((rows, cols), np.float32)
    if energy <= 1e-12:
        return result
    for y in range(0, rows, 512):
        for x in range(0, cols, 512):
            source = image[y:y+511+h, x:x+511+w]
            if source.max() == source.min():
                continue
            data = source.astype(np.float64, copy=False)
            sums = window_sums(data, (h, w))
            variance = window_sums(data*data, (h, w)) - sums*sums/(h*w)
            np.maximum(variance, 0., out=variance)
            scale = np.sqrt(variance*energy)
            scores = valid_correlation(data, target)
            np.divide(scores, scale, out=result[y:y+512, x:x+512], where=scale > 1e-12)
    np.clip(result, -1., 1., out=result)
    return result


# Interpolation modes used by the offline display probe and template renderer.
INTER_LINEAR, INTER_CUBIC, INTER_AREA = 1, 2, 3
_AREA_TWO_TAPS = 'area-two-taps'


def _axis(length, scale, offset, mode):
    """Return source indices and weights for a block of destination pixels."""
    start = np.arange(length, dtype=np.float64)*scale+offset
    if mode == INTER_AREA:
        indices = np.floor(start).astype(int)[:, None] + np.arange(int(np.ceil(scale))+1)
        overlap = np.minimum(indices+1, (start+scale)[:, None]) - np.maximum(indices, start[:, None])
        return indices, np.maximum(0, overlap)/scale
    center = start+(scale-1)*.5
    if mode == _AREA_TWO_TAPS:
        center = start
    base = np.floor(center).astype(int)
    if mode == INTER_CUBIC:
        indices = base[:, None]+np.arange(-1, 3)
        z = np.abs(center[:, None]-indices)
        a = -.75
        weights = np.where(z <= 1, ((a+2)*z-(a+3))*z*z+1, ((a*z-5*a)*z+8*a)*z-4*a)
        return indices, weights
    frac = center-base
    if mode == _AREA_TWO_TAPS:
        frac = np.maximum(0, frac+scale-1)/scale
    return base[:, None]+np.arange(2), np.column_stack((1-frac, frac))


def _interpolate(source, axis, length, scale, offset, mode):
    positions, weights = _axis(length, scale, offset, mode)
    data = np.moveaxis(source, axis, 0)
    np.clip(positions, 0, data.shape[0]-1, out=positions)
    out = np.empty((length, *data.shape[1:]), dtype=np.float32)
    # Keep the intermediate gather bounded on high-DPI RGB frames.
    chunk = max(1, 524288 // (positions.shape[1]*data[0].size))
    for start in range(0, length, chunk):
        rows = slice(start, start+chunk)
        np.einsum('ij...,ij->i...', data[positions[rows]], weights[rows].astype(np.float32),
                  out=out[rows], dtype=np.float32)
    return np.moveaxis(out, 0, axis)


def resample_window(source, size, mode, step, origin):
    """Sample a region at its actual fractional phase on the source grid."""
    if mode not in (INTER_LINEAR, INTER_AREA, INTER_CUBIC):
        raise ValueError('unsupported interpolation')
    # When either dimension grows, INTER_AREA uses a two-tap phase
    # calculation on both axes, even on the shrinking axis.
    if mode == INTER_AREA and min(step) < 1:
        mode = _AREA_TWO_TAPS
    x = _interpolate(source, 1, size[0], step[0], origin[0], mode)
    output = _interpolate(x, 0, size[1], step[1], origin[1], mode)
    np.rint(output, out=output)
    np.clip(output, 0, 255, out=output)
    return output.astype(np.uint8)


def resize(source, size, *, interpolation=INTER_LINEAR):
    """Resample a complete byte image for the offline compatibility probe."""
    if source.dtype != np.uint8 or source.ndim not in (2, 3) or min(*size, *source.shape) < 1:
        raise ValueError('expected a nonempty byte image and positive output size')
    step = source.shape[1]/size[0], source.shape[0]/size[1]
    return resample_window(source, size, interpolation, step, (0., 0.))
