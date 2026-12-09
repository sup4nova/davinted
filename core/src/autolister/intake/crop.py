"""One framing for the whole shop: the same shape of picture, centred on the garment, clutter removed.

Flat-lay photos show whatever lies around the garment (cushions, other clothes, the floor). The garment is
the main blob that differs from the backdrop colour (the most common colour along the picture's edge).
A frame of a fixed shape (``aspect``, width/height) is placed around it with a margin. Objects that are not
the garment but stay inside the frame are painted over with the backdrop. If the garment needs more room
than the picture has, the frame goes a little beyond it (``max_pad``) and the gap is filled with the
backdrop colour; past that the frame is kept inside the picture. A close-up (the subject touches three
sides) just gets the largest frame of that shape, centred.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

from .retouch import _blur, fill_masked

THUMB = 160
EDGE = 0.08            # width of the picture's edge band, used to find the backdrop colour
MIN_AREA = 0.012       # smallest blob (share of the picture) that can be the garment
CENTRAL = 0.8          # blobs whose centre is further than this (0 = centre, 1 = corner) are not the garment
OBJECT_DIFF = 70       # a blob must differ this much from the backdrop to be painted over (not just a shadow)
GRAIN = 0.8


def backdrop_color(arr: np.ndarray) -> np.ndarray:
    """The dominant colour along the edge of the picture (the wall, the carpet), as RGB."""
    h, w = arr.shape[:2]
    b = max(1, int(min(h, w) * EDGE))
    band = np.ones((h, w), dtype=bool)
    band[b:h - b, b:w - b] = False
    px = arr[band]
    q = (px // 24).astype(np.int32)
    key = (q[:, 0] * 16 + q[:, 1]) * 16 + q[:, 2]
    vals, counts = np.unique(key, return_counts=True)
    first = np.median(px[key == vals[counts.argmax()]], axis=0)
    near = np.linalg.norm(px - first, axis=-1) < 30
    return np.median(px[near], axis=0) if near.sum() > 20 else first


def _otsu(values: np.ndarray, bins: int = 64) -> float:
    hist, edges = np.histogram(values, bins=bins, range=(0, float(values.max()) + 1e-6))
    total, centers = hist.sum(), (edges[:-1] + edges[1:]) / 2
    best, thr, w0, s0 = -1.0, float(centers[0]), 0.0, 0.0
    mean_all = (hist * centers).sum() / total
    for h, c in zip(hist, centers, strict=True):
        w0, s0 = w0 + h, s0 + h * c
        if w0 == 0 or w0 == total:
            continue
        m0, m1 = s0 / w0, (mean_all * total - s0) / (total - w0)
        var = w0 * (total - w0) * (m0 - m1) ** 2
        if var > best:
            best, thr = var, float(c)
    return thr


@dataclass
class Blob:
    area: int
    box: tuple[int, int, int, int]
    centroid: tuple[float, float]
    pixels: np.ndarray       # (n, 2) of (y, x)


def _components(mask: np.ndarray) -> list[Blob]:
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    out = []
    for sy, sx in zip(*np.nonzero(mask), strict=True):
        if seen[sy, sx]:
            continue
        dq, seen[sy, sx] = deque([(sy, sx)]), True
        pts = []
        while dq:
            y, x = dq.popleft()
            pts.append((y, x))
            for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= ny < h and 0 <= nx < w and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    dq.append((ny, nx))
        p = np.array(pts)
        out.append(Blob(len(pts), (int(p[:, 1].min()), int(p[:, 0].min()), int(p[:, 1].max()) + 1, int(p[:, 0].max()) + 1),
                        (float(p[:, 1].mean()), float(p[:, 0].mean())), p))
    return out


@dataclass
class Subject:
    box: tuple[float, float, float, float] | None     # garment bounding box (0-1); None = fills the picture
    clutter: np.ndarray                               # THUMB-sized boolean mask of the other objects
    backdrop: tuple[int, int, int]


def find_subject(im: Image.Image) -> Subject:
    small = im.convert("RGB")
    small.thumbnail((THUMB, THUMB))
    arr = np.asarray(small).astype(np.float32)
    h, w = arr.shape[:2]
    bg = backdrop_color(arr)
    diff = np.linalg.norm(arr - bg, axis=-1)
    fg = diff > float(np.clip(_otsu(diff.reshape(-1)), 28, 90))
    mask = np.asarray(Image.fromarray((fg * 255).astype(np.uint8)).filter(ImageFilter.MedianFilter(5))) > 0
    blobs = [b for b in _components(mask) if b.area >= MIN_AREA * w * h]
    half = float(np.hypot(w / 2, h / 2))

    def dist(b: Blob) -> float:
        return float(np.hypot(b.centroid[0] - w / 2, b.centroid[1] - h / 2)) / half

    central = [b for b in blobs if dist(b) <= CENTRAL]
    colour = tuple(int(c) for c in bg)
    if not central:
        return Subject(None, np.zeros((h, w), dtype=bool), colour)
    best = max(central, key=lambda b: b.area * (1 - 0.8 * dist(b)))
    x0, y0, x1, y1 = best.box
    mine = [best]
    pad_x, pad_y = 0.08 * w, 0.08 * h
    for b in central:   # pieces of the same garment that the threshold cut apart
        if b is not best and b.box[0] < x1 + pad_x and b.box[2] > x0 - pad_x and b.box[1] < y1 + pad_y and b.box[3] > y0 - pad_y:
            mine.append(b)
            x0, y0, x1, y1 = min(x0, b.box[0]), min(y0, b.box[1]), max(x1, b.box[2]), max(y1, b.box[3])
    clutter = np.zeros((h, w), dtype=bool)
    for b in blobs:
        inside = b.box[0] < x1 and b.box[2] > x0 and b.box[1] < y1 and b.box[3] > y0   # touches the garment: part of it, not clutter
        if all(b is not m for m in mine) and not inside and diff[b.pixels[:, 0], b.pixels[:, 1]].mean() >= OBJECT_DIFF:
            clutter[b.pixels[:, 0], b.pixels[:, 1]] = True
    touching = (x0 <= 1) + (y0 <= 1) + (x1 >= w - 1) + (y1 >= h - 1)
    box = None if touching >= 3 else (x0 / w, y0 / h, x1 / w, y1 / h)
    if box is None:                 # the subject was not isolated: do not guess what is clutter
        clutter[:] = False
    return Subject(box, clutter, colour)


def _axis(lo: float, hi: float, need: float, total: float) -> tuple[float, float]:
    """A window of length ``need`` that contains [lo, hi] and stays in [0, total] when it can."""
    start = (lo + hi) / 2 - need / 2
    if need <= total:
        low, high = max(hi - need, 0.0), min(lo, total - need)
        if low <= high:
            start = min(max(start, low), high)
    return start, start + need


def frame(size: tuple[int, int], box: tuple[float, float, float, float] | None, aspect: float = 0.75,
          margin: float = 0.03, max_pad: float = 0.0) -> tuple[float, float, float, float]:
    """The crop window (0-1, may go slightly beyond the picture) of shape ``aspect`` around the subject."""
    W, H = size
    if box is None:                               # close-up or nothing found: largest centred frame
        h = min(H, W / aspect)
        w = h * aspect
        return ((W - w) / 2 / W, (H - h) / 2 / H, (W + w) / 2 / W, (H + h) / 2 / H)
    bx0, by0, bx1, by1 = box[0] * W, box[1] * H, box[2] * W, box[3] * H
    sw, sh = bx1 - bx0, by1 - by0
    m = margin * max(sw, sh)
    need_h = max(sh + 2 * m, (sw + 2 * m) / aspect)
    limit_h = min(H * (1 + max_pad), W * (1 + max_pad) / aspect)
    need_h = min(need_h, limit_h)                 # no more room: the frame stays inside the picture (no bands), edges may be trimmed
    need_w = need_h * aspect
    x0, x1 = _axis(bx0 - m, bx1 + m, need_w, W)
    y0, y1 = _axis(by0 - m, by1 + m, need_h, H)
    return (x0 / W, y0 / H, x1 / W, y1 / H)


def trim_borders(im: Image.Image, tol: float = 5.0, max_share: float = 0.12) -> Image.Image:
    """Cut off the flat bands some pictures carry along their edges (rows/columns of one colour)."""
    a = np.asarray(im.convert("RGB").resize((min(im.width, 400), min(im.height, 400)), Image.Resampling.BILINEAR)).astype(np.float32)
    h, w = a.shape[:2]
    rows = a.std(axis=1).mean(axis=1) < tol      # a row is flat when its pixels barely differ
    cols = a.std(axis=0).mean(axis=1) < tol

    def run(flat: np.ndarray, limit: int) -> tuple[int, int]:
        lo = hi = 0
        while lo < min(limit, len(flat)) and flat[lo]:
            lo += 1
        while hi < min(limit, len(flat)) and flat[len(flat) - 1 - hi]:
            hi += 1
        return lo, hi

    top, bot = run(rows, int(h * max_share))
    left, right = run(cols, int(w * max_share))
    if not (top or bot or left or right):
        return im
    sx, sy = im.width / w, im.height / h
    return im.crop((round(left * sx), round(top * sy), im.width - round(right * sx), im.height - round(bot * sy)))


def reframe(im: Image.Image, aspect: float = 0.75, margin: float = 0.03, max_pad: float = 0.0,
            seed: int = 0) -> Image.Image:
    """``im`` cropped to the shop's frame, with the objects around the garment painted over."""
    rgb = trim_borders(im.convert("RGB"))
    sub = find_subject(rgb)
    x0f, y0f, x1f, y1f = frame(rgb.size, sub.box, aspect, margin, max_pad)
    W, H = rgb.size
    x0, y0, x1, y1 = round(x0f * W), round(y0f * H), round(x1f * W), round(y1f * H)
    canvas = Image.new("RGB", (x1 - x0, y1 - y0), sub.backdrop)
    canvas.paste(rgb.crop((max(x0, 0), max(y0, 0), min(x1, W), min(y1, H))), (max(0, -x0), max(0, -y0)))
    if sub.clutter.any():
        canvas = _paint_over(canvas, rgb, sub, (x0, y0, x1, y1), seed)
    return canvas


def _paint_over(canvas: Image.Image, src: Image.Image, sub: Subject, box: tuple[int, int, int, int], seed: int) -> Image.Image:
    """Replace the clutter inside ``canvas`` with the backdrop, interpolated from the clear backdrop around it."""
    W, H = src.size
    grown = Image.fromarray((sub.clutter * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(5))
    full = grown.resize((W, H), Image.Resampling.BILINEAR)
    placed = Image.new("L", canvas.size, 0)
    x0, y0, x1, y1 = box
    placed.paste(full.crop((max(x0, 0), max(y0, 0), min(x1, W), min(y1, H))), (max(0, -x0), max(0, -y0)))
    mask = np.asarray(placed) > 127
    if not mask.any():
        return canvas
    scale = max(1, max(canvas.size) // 400)                           # work on a smaller copy, it is a smooth fill
    small = canvas.resize((max(1, canvas.width // scale), max(1, canvas.height // scale)), Image.Resampling.BILINEAR)
    arr = np.asarray(small).astype(np.float32)
    msk = np.asarray(placed.resize(small.size, Image.Resampling.BILINEAR)) > 127
    bg = np.array(sub.backdrop, dtype=np.float32)
    clear = (np.linalg.norm(arr - bg, axis=-1) < 38) & ~msk           # backdrop pixels only: never a garment or an object
    if clear.sum() < 50:
        return canvas
    fill = fill_masked(arr, msk, clear, max(8.0, 0.12 * max(small.size)))
    grain = np.array([(arr[..., c] - _blur(arr[..., c] * clear, 2.0) / np.maximum(_blur(clear.astype(np.float32), 2.0), 1e-6))[clear].std()
                      for c in range(3)], dtype=np.float32)
    fill = fill + np.random.default_rng(seed).normal(0, 1, fill.shape).astype(np.float32) * grain * GRAIN
    fill_img = Image.fromarray(np.clip(fill, 0, 255).astype(np.uint8)).resize(canvas.size, Image.Resampling.BICUBIC)
    alpha = placed.filter(ImageFilter.GaussianBlur(2))
    return Image.composite(fill_img, canvas, alpha)
