"""Remove a small mark (a tattoo, a spot) from a photo by filling it with the skin around it.

A region is ``{"polygon": [[x, y], ...], "skin": [x, y]}`` in coordinates relative to the photo (0-1),
``skin`` being a point on plain skin that gives the reference colour. The fill is an interpolation of the
nearby skin pixels only (pixels of the wall, the garment or a dark dress are never used as a source and
are never painted over), plus the grain of the picture so the patch does not look smooth. Originals are
never modified: this runs on the decoded copy.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

SKIN_DISTANCE = 45     # RGB distance under which a pixel counts as the same skin as the reference
WALL_BIAS = 25         # a pixel whose red exceeds its blue by this much is the (yellow) wall, not skin
CONTEXT = 1.0          # context around the polygon, in times its size
GRAIN = 0.8            # share of the local grain that is put back
DARK = 0.42            # a pixel darker than this share of the skin's brightness is clothing: never painted, never a source


def _blur(a: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur of a 2-D array by FFT (zeros outside the array)."""
    pad = math.ceil(3 * sigma)
    h, w = a.shape
    shape = (h + 2 * pad, w + 2 * pad)
    fy, fx = np.fft.fftfreq(shape[0])[:, None], np.fft.rfftfreq(shape[1])[None, :]
    kernel = np.exp(-2 * (math.pi * sigma) ** 2 * (fx**2 + fy**2))
    out = np.fft.irfft2(np.fft.rfft2(a, s=shape) * kernel, s=shape)
    return out[:h, :w]


def fill_masked(arr: np.ndarray, mask: np.ndarray, valid: np.ndarray, sigma: float) -> np.ndarray:
    """``arr`` (H, W, 3 floats) interpolated from its ``valid`` pixels (normalised Gaussian convolution).

    ``sigma`` grows until every masked pixel has enough sources around it.
    """
    w = valid.astype(np.float32)
    fill = np.zeros_like(arr)
    for _ in range(5):
        den = _blur(w, sigma)
        num = np.stack([_blur(arr[..., c] * w, sigma) for c in range(3)], axis=-1)
        fill = num / np.maximum(den[..., None], 1e-6)
        if (den[mask] > 1e-3).all():
            break
        sigma *= 2
    return fill


def _polygon_mask(size: tuple[int, int], points: list[tuple[float, float]]) -> np.ndarray:
    img = Image.new("L", size, 0)
    ImageDraw.Draw(img).polygon(points, fill=255)
    return np.asarray(img) > 0


def erase(im: Image.Image, region: dict[str, Any], seed: int = 0) -> Image.Image:
    """A copy of ``im`` without the marked region (see the module docstring)."""
    W, H = im.size
    pts = [(x * W, y * H) for x, y in region["polygon"]]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    bw, bh = max(xs) - min(xs), max(ys) - min(ys)
    ctx = int(max(bw, bh) * CONTEXT) + 8
    box = (max(0, int(min(xs)) - ctx), max(0, int(min(ys)) - ctx), min(W, int(max(xs)) + ctx), min(H, int(max(ys)) + ctx))
    patch = im.convert("RGB").crop(box)
    arr = np.asarray(patch).astype(np.float32)
    local = [(x - box[0], y - box[1]) for x, y in pts]

    sx, sy = int(region["skin"][0] * W) - box[0], int(region["skin"][1] * H) - box[1]
    ref = np.median(arr[max(0, sy - 3):sy + 4, max(0, sx - 3):sx + 4].reshape(-1, 3), axis=0)

    poly = _polygon_mask(patch.size, local)
    luma = arr @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    not_wall = ~(arr[..., 0] > arr[..., 2] + WALL_BIAS) & (luma > DARK * float(ref @ np.array([0.299, 0.587, 0.114])))
    mask = poly & not_wall                       # inside the polygon, never over the wall
    if not mask.any():
        return im.copy()

    near_skin = np.linalg.norm(arr - ref, axis=-1) < SKIN_DISTANCE
    around = np.asarray(Image.fromarray((mask * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(7))) > 0
    valid = near_skin & ~around                  # skin only, and not the ink's own halo
    if valid.sum() < 50:
        return im.copy()  # nothing reliable to copy from: leave the photo alone rather than invent

    w = valid.astype(np.float32)
    fill = fill_masked(arr, mask, valid, max(6.0, 0.35 * max(bw, bh)))

    smooth = np.stack([_blur(arr[..., c] * w, 2.0) / np.maximum(_blur(w, 2.0), 1e-6) for c in range(3)], axis=-1)
    grain = np.array([(arr[..., c] - smooth[..., c])[valid].std() for c in range(3)], dtype=np.float32)
    rng = np.random.default_rng(seed)
    fill = fill + rng.normal(0.0, 1.0, fill.shape).astype(np.float32) * grain * GRAIN

    alpha = np.clip(_blur(mask.astype(np.float32), 1.5) * 1.6, 0, 1)[..., None]
    alpha = np.maximum(alpha, mask[..., None].astype(np.float32))
    out = arr * (1 - alpha) + np.clip(fill, 0, 255) * alpha
    result = im.convert("RGB").copy()
    result.paste(Image.fromarray(np.clip(out, 0, 255).astype(np.uint8)), box[:2])
    return result
