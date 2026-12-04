"""Numbered contact sheets: one image per group of photos, for the grouping LLM and for humans.

Numbers are 1-based and local to the sheet. Sheets are cut so that one item's photos rarely
straddle two sheets: near the size limit, the cut goes where the gap between capture times is
largest (people shoot one item, pause, then the next).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

TILE = 240
LABEL_H = 34


def plan_sheets(taken_at: Sequence[datetime | None], size: int, slack: float = 0.25) -> list[range]:
    """Split ``len(taken_at)`` ordered photos into sheets of at most ``size``.

    Within the last ``slack`` part of each window, cut after the photo followed by the longest
    pause. Without capture times, cut at ``size``.
    """
    n = len(taken_at)
    out: list[range] = []
    start = 0
    while start < n:
        end = min(start + size, n)
        if end < n:
            lo = max(start + 1, end - max(1, int(size * slack)))
            best, best_gap = end, -1.0
            for cut in range(lo, end + 1):  # cut = index of the first photo of the next sheet
                a, b = taken_at[cut - 1], taken_at[cut]
                if a and b:
                    gap = abs((b - a).total_seconds())
                    if gap > best_gap:
                        best, best_gap = cut, gap
            end = best
        out.append(range(start, end))
        start = end
    return out


def _font(px: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=px)
    except TypeError:  # pragma: no cover - Pillow < 10.1
        return ImageFont.load_default()


def render_sheet(paths: Sequence[Path], cols: int | None = None) -> Image.Image:
    """Grid of thumbnails, each with a large number 1..N underneath."""
    n = len(paths)
    cols = cols or max(1, math.ceil(math.sqrt(n * 1.5)))
    rows = math.ceil(n / cols)
    sheet = Image.new("RGB", (cols * TILE, rows * (TILE + LABEL_H)), "white")
    draw = ImageDraw.Draw(sheet)
    font = _font(28)
    for i, p in enumerate(paths):
        x, y = (i % cols) * TILE, (i // cols) * (TILE + LABEL_H)
        with Image.open(p) as im:
            im = im.convert("RGB")
            im.thumbnail((TILE - 8, TILE - 8))
            sheet.paste(im, (x + (TILE - im.width) // 2, y + (TILE - im.height) // 2))
        draw.rectangle([x, y, x + TILE - 1, y + TILE + LABEL_H - 1], outline="#bbbbbb")
        label = str(i + 1)
        w = draw.textlength(label, font=font)
        draw.rectangle([x, y + TILE, x + TILE - 1, y + TILE + LABEL_H - 1], fill="black")
        draw.text((x + (TILE - w) / 2, y + TILE + 2), label, fill="white", font=font)
    return sheet
