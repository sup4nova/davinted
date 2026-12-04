"""Derived copies of a photo: one for Vinted, one small one for the LLM.

Both are re-encoded JPEGs built from decoded pixels after applying the EXIF orientation, so
no EXIF block (GPS, device, serial numbers) survives. Originals are untouched.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageOps

from .manifest import PhotoRecord


def _rgb(im: Image.Image) -> Image.Image:
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, "white")
        bg.paste(im, mask=im.getchannel("A"))
        return bg
    return im.convert("RGB")


def _save(im: Image.Image, dest: Path, max_px: int, quality: int) -> None:
    out = im.copy()
    out.thumbnail((max_px, max_px), Image.Resampling.LANCZOS)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp.jpg")
    out.save(tmp, "JPEG", quality=quality, optimize=True)  # no exif= argument: nothing copied
    tmp.replace(dest)


def derive(rec: PhotoRecord, derived_root: Path, *, upload_max_px: int, llm_max_px: int,
           llm_quality: int) -> tuple[Path, Path]:
    """Write upload/<id>.jpg and llm/<id>.jpg (skipped when already there). Returns both paths."""
    up = derived_root / "upload" / f"{rec.id}.jpg"
    small = derived_root / "llm" / f"{rec.id}.jpg"
    if up.is_file() and small.is_file():
        return up, small
    with Image.open(rec.path) as raw:
        im = _rgb(raw)
    _save(im, up, upload_max_px, 90)
    _save(im, small, llm_max_px, llm_quality)
    return up, small
