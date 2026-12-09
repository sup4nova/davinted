"""One consistent look for every photo of the shop: neutral whites, a similar exposure, no clipped highlights.

Deliberately conservative, because a buyer who receives a different colour sends the item back:
- white balance only from near-neutral pixels (low saturation, not too dark or burnt), and only when
  there are enough of them; the correction is capped (``max_wb_shift``). A red dress with no neutral
  pixel keeps its red;
- exposure acts on the V channel of HSV, so hue and saturation stay exactly what the camera saw
  (every channel of a pixel is multiplied by the same factor);
- a photo is brightened toward ``target_v`` within ``max_gamma_shift``, and darkened only when burnt out;
- harmonising the shop: the backdrop (the frame of the picture: wall, carpet) is brought to one common
  brightness, so shots taken under different light sit together. It only runs when the frame looks like
  a backdrop (coloured, or light), never on a close-up of a dark garment. Removing the backdrop's warm
  cast is possible (``bg_wb_strength``) but off by default: on a yellow *painted* wall it turns white
  garments blue.

What it cannot do: remove shadows, replace a messy background, or fix a photo that is blurred or
badly framed. Those are decided when the photo is taken. Originals are never modified.
"""

from __future__ import annotations

import colorsys
import math

from PIL import Image, ImageChops, ImageDraw, ImageStat

from ..config import LookCfg

SAT_MAX = 35          # of 255: a pixel this unsaturated counts as neutral
V_RANGE = (50, 245)   # neutral pixels must be neither near black nor burnt
MIN_NEUTRAL = 0.08    # share of neutral pixels needed to trust a white balance
WHITE_FLOOR = 215     # never stretch a photo whose brightest point is below this (it would amplify noise)
BURNT = 0.93          # median V above this = overexposed
CLIP_PCT = 0.5        # the brightest 0.5 % of pixels are ignored when finding the white point
BORDER = 0.08         # the outer 8 % of the picture is taken as the backdrop
BG_BURNT = 0.97       # a backdrop brighter than this (of 255) is toned down to BG_BURNT_TO
BG_BURNT_TO = 0.94
BG_MAX_SCALE = 1.8    # largest brightening of a dim photo
WARM_HUE = (15, 75)   # degrees: the cast of tungsten light, yellow walls, beige carpets


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _gains(small: Image.Image, max_shift: float) -> tuple[float, float, float]:
    hsv = small.convert("HSV")
    sat, val = hsv.getchannel("S"), hsv.getchannel("V")
    mask = ImageChops.multiply(sat.point(lambda s: 255 if s < SAT_MAX else 0),
                               val.point(lambda v: 255 if V_RANGE[0] < v < V_RANGE[1] else 0))
    if mask.histogram()[255] < MIN_NEUTRAL * small.width * small.height:
        return 1.0, 1.0, 1.0
    means = ImageStat.Stat(small, mask).mean
    target = sum(means) / 3
    return tuple(_clamp(target / m, 1 - max_shift, 1 + max_shift) if m > 0 else 1.0 for m in means)  # type: ignore[return-value]


def _backdrop(small: Image.Image) -> tuple[float, tuple[float, float, float], float]:
    """Median brightness V (0-255), mean RGB and mean saturation (0-1) of the frame of the picture."""
    w, h = small.size
    b = max(1, int(min(w, h) * BORDER))
    mask = Image.new("L", small.size, 0)
    d = ImageDraw.Draw(mask)
    d.rectangle([0, 0, w, h], fill=255)
    d.rectangle([b, b, w - b - 1, h - b - 1], fill=0)
    hsv = small.convert("HSV")
    v = ImageStat.Stat(hsv.getchannel("V"), mask).median[0]
    sat = ImageStat.Stat(hsv.getchannel("S"), mask).mean[0] / 255
    r, g, bl = ImageStat.Stat(small, mask).mean
    return v, (r, g, bl), sat


def _backdrop_usable(v: float, sat: float) -> bool:
    """A coloured backdrop, or a light one. A dark and grey frame is a dark garment, not a wall."""
    return sat >= 0.2 or v >= 90


def _cast_gains(rgb: tuple[float, float, float], sat: float, strength: float, max_shift: float) -> tuple[float, float, float]:
    """Pull a warm backdrop toward neutral. Other hues (green, red, blue...) are left alone: that is the garment."""
    if sat < 0.08 or min(rgb) <= 0:
        return 1.0, 1.0, 1.0
    hue = colorsys.rgb_to_hsv(*(c / 255 for c in rgb))[0] * 360
    if not WARM_HUE[0] <= hue <= WARM_HUE[1]:
        return 1.0, 1.0, 1.0
    target = sum(rgb) / 3
    return tuple(_clamp(1 + strength * (target / c - 1), 1 - max_shift, 1 + max_shift) for c in rgb)  # type: ignore[return-value]


def _apply_gains(im: Image.Image, gains: tuple[float, float, float]) -> Image.Image:
    if gains == (1.0, 1.0, 1.0):
        return im
    return im.point([min(255, round(i * g)) for g in gains for i in range(256)])


def _percentile(hist: list[int], pct: float) -> int:
    total, acc = sum(hist), 0
    for i, n in enumerate(hist):
        acc += n
        if acc >= total * pct / 100:
            return i
    return 255


def _anchored_lut(hist: list[int], bg_v: float, cfg: LookCfg) -> list[int]:
    """V curve that brings the backdrop to ``target_bg_v``: a gain first (no more than 2 % of pixels clip), then a gamma."""
    target = cfg.target_bg_v * 255
    if bg_v > BG_BURNT * 255:
        scale, gamma = BG_BURNT_TO * 255 / bg_v, 1.0
    elif bg_v < target:
        white = max(_percentile(hist, 100 - CLIP_PCT), WHITE_FLOOR)
        cap = min(BG_MAX_SCALE, 255 / max(_percentile(hist, 98), 1))
        scale = max(255 / white, min(target / max(bg_v, 1), cap))
        m = _clamp(bg_v * scale / 255, 0.01, 0.99)
        gamma = max(math.log(cfg.target_bg_v) / math.log(m), 1 / (1 + cfg.max_gamma_shift)) if m < cfg.target_bg_v else 1.0
    else:
        scale, gamma = 1.0, 1.0
    return [round(255 * (min(255.0, i * scale) / 255) ** gamma) for i in range(256)]


def _v_lut(small_hsv: Image.Image, cfg: LookCfg, bg_v: float | None = None) -> list[int]:
    hist = small_hsv.getchannel("V").histogram()
    if bg_v is not None:
        return _anchored_lut(hist, bg_v, cfg)
    white = max(_percentile(hist, 100 - CLIP_PCT), WHITE_FLOOR)
    scaled = [min(255.0, i * 255 / white) for i in range(256)]
    total = sum(hist)
    acc, med = 0, 0
    for i, n in enumerate(hist):
        acc += n
        if acc >= total / 2:
            med = i
            break
    m = _clamp(scaled[med] / 255, 0.01, 0.99)
    gamma = 1.0
    if m < cfg.target_v:
        gamma = max(math.log(cfg.target_v) / math.log(m), 1 / (1 + cfg.max_gamma_shift))
    elif m > BURNT:
        gamma = min(math.log(0.8) / math.log(m), 1.2)
    return [round(255 * (v / 255) ** gamma) for v in scaled]


def normalize(im: Image.Image, cfg: LookCfg) -> Image.Image:
    """The photo with white balance and exposure normalised (RGB in, RGB out)."""
    small = im.copy()
    small.thumbnail((256, 256))
    gains = _gains(small, cfg.max_wb_shift)
    if cfg.harmonize:
        v, rgb, sat = _backdrop(_apply_gains(small, gains))
        if _backdrop_usable(v, sat):
            cast = _cast_gains(rgb, sat, cfg.bg_wb_strength, cfg.max_wb_shift)
            gains = tuple(_clamp(g * c, 1 - cfg.max_wb_shift, 1 + cfg.max_wb_shift)  # type: ignore[assignment]
                          for g, c in zip(gains, cast, strict=True))
    if gains != (1.0, 1.0, 1.0):
        small, im = _apply_gains(small, gains), _apply_gains(im, gains)
    bg_v = None
    if cfg.harmonize:
        v, _, sat = _backdrop(small)
        bg_v = v if _backdrop_usable(v, sat) else None
    v_lut = _v_lut(small.convert("HSV"), cfg, bg_v)
    h, s, v = im.convert("HSV").split()
    return Image.merge("HSV", (h, s, v.point(v_lut))).convert("RGB")


WALL_HUE = (32.0, 72.0)  # degrees: a yellow/olive painted wall, from deep to washed out by the light
WALL_SAT = 0.10          # lowest saturation of a lit wall; below, it is white or grey
WALL_CORE = 0.30         # a picture counts as "worn on a wall" when this share of it is wall-coloured
WALL_SKIN = 0.55         # share of the wall's own brightness kept (the gradient stays, only flattened)


def _hsv(a):  # a: (H, W, 3) floats 0-255 -> hue (deg), sat, value (0-1)
    import numpy as np

    a = a / 255.0
    mx, mn = a.max(-1), a.min(-1)
    d = mx - mn
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    h = np.zeros_like(mx)
    nz = d > 1e-6
    h = np.where(nz & (mx == r), ((g - b) / np.where(nz, d, 1)) % 6, h)
    h = np.where(nz & (mx == g), (b - r) / np.where(nz, d, 1) + 2, h)
    h = np.where(nz & (mx == b), (r - g) / np.where(nz, d, 1) + 4, h)
    return h * 60.0, np.where(mx > 1e-6, d / np.where(mx > 1e-6, mx, 1), 0), mx


def unify_wall(im: Image.Image, target: tuple[int, int, int]) -> Image.Image:
    """Bring the painted wall behind a worn garment to ``target``'s hue and saturation, flattening its lighting.

    Wall pixels are those with a yellow/olive hue, deep or washed out by the light. Skin (pink/lavender),
    denim, black and coloured clothes are outside that hue range and stay as they are. A picture where little
    is wall-coloured (a flat-lay on a carpet, a close-up) is left alone.
    """
    import colorsys

    import numpy as np

    small = im.convert("RGB")
    small.thumbnail((240, 240))
    h, sat, _ = _hsv(np.asarray(small).astype(np.float32))
    if ((h >= WALL_HUE[0]) & (h <= WALL_HUE[1]) & (sat >= WALL_SAT)).mean() < WALL_CORE:
        return im
    full = np.asarray(im.convert("RGB")).astype(np.float32)
    hh, ss, vv = _hsv(full)
    # soft edges on hue and saturation
    w = (np.clip((hh - WALL_HUE[0] + 6) / 6, 0, 1) * np.clip((WALL_HUE[1] - hh + 6) / 6, 0, 1)
         * np.clip((ss - WALL_SAT + 0.04) / 0.08, 0, 1) * np.clip((vv - 0.28) / 0.1, 0, 1))
    core = w > 0.9
    if core.sum() < 200:
        return im
    t_h, t_s, t_v = colorsys.rgb_to_hsv(*(np.array(target) / 255.0))
    v_med = float(np.median(vv[core]))
    new_v = np.clip(t_v + (vv - v_med) * WALL_SKIN, 0.05, 1.0)
    new_s = np.clip(t_s + (ss - float(np.median(ss[core]))) * 0.5, 0, 1)
    new_h = t_h * 360.0
    # hsv -> rgb
    c = new_v * new_s
    x = c * (1 - np.abs((new_h / 60.0) % 2 - 1))
    m = new_v - c
    sector = int(new_h // 60) % 6
    rgb = [(c, x, 0), (x, c, 0), (0, c, x), (0, x, c), (x, 0, c), (c, 0, x)][sector]
    target_rgb = np.stack([np.zeros_like(c) + q if np.isscalar(q) else q for q in rgb], axis=-1) + m[..., None]
    out = full * (1 - w[..., None]) + target_rgb * 255.0 * w[..., None]
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))
