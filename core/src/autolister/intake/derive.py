"""Derived copies of a photo: one for Vinted, one small one for the LLM.

Both are re-encoded JPEGs built from decoded pixels after applying the EXIF orientation, so
no EXIF block (GPS, device, serial numbers) survives. Originals are untouched. ``rotation`` (clockwise
degrees, 0/90/180/270) turns the copies, e.g. a flat-lay shot sideways. With a ``look``
config, the painted wall behind a worn photo goes to one colour, the object around the garment is cut out to one frame (see :mod:`.crop`), white balance and exposure are normalised first (see :mod:`.look`).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageOps

from ..config import LookCfg
from .crop import reframe
from .look import normalize, unify_wall
from .manifest import PhotoRecord
from .retouch import erase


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


_TURN = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}  # PIL turns counter-clockwise


def derive(rec: PhotoRecord, derived_root: Path, *, upload_max_px: int, llm_max_px: int,
           llm_quality: int, look: LookCfg | None = None, rotation: int = 0,
           retouch: list[dict] | None = None, worn: bool = False) -> tuple[Path, Path]:
    """Write upload/<id>.jpg and llm/<id>.jpg (skipped when already there). Returns both paths."""
    up = derived_root / "upload" / f"{rec.id}.jpg"
    small = derived_root / "llm" / f"{rec.id}.jpg"
    if up.is_file() and small.is_file():
        return up, small
    with Image.open(rec.path) as raw:
        im = _rgb(raw)
    if rotation % 360:
        im = im.transpose(_TURN[rotation % 360])
    if retouch:
        for i, region in enumerate(retouch):
            im = erase(im, region, seed=i)
    if look is not None and look.enabled:
        im = im.copy()
        im.thumbnail((upload_max_px, upload_max_px), Image.Resampling.LANCZOS)  # correct the size we keep, not the 12 MP
        if look.reframe:
            im = reframe(im, aspect=look.frame_aspect)
        im = normalize(im, look)
        if worn and look.unify_wall:
            im = unify_wall(im, look.wall_color)
    _save(im, up, upload_max_px, 90)
    _save(im, small, llm_max_px, llm_quality)
    return up, small
