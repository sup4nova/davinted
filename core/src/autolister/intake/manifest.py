"""Photo inventory of one folder: hash, stable id, size, capture time, decoding error.

Originals are only read, never modified. A photo that cannot be decoded stays in the
manifest with its error so it can be shown and excluded with a reason, never dropped.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image, UnidentifiedImageError

try:  # HEIC/HEIF from phones
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:  # pragma: no cover - listed as a dependency, kept optional for dev boxes
    pass

PHOTO_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif", ".tif", ".tiff"})
NOTES_FILE = "notes.txt"
_EXIF_IFD = 0x8769
_DATETIME_ORIGINAL = 36867


@dataclass
class PhotoRecord:
    path: Path
    sha256: str
    width: int | None = None
    height: int | None = None
    format: str | None = None
    taken_at: datetime | None = None
    error: str | None = None

    @property
    def id(self) -> str:
        return photo_id(self.sha256)

    @property
    def readable(self) -> bool:
        return self.error is None


def photo_id(sha256: str) -> str:
    """Derived from the content, so the same photo keeps its id whatever its name or folder."""
    return "ph_" + sha256[:16]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _taken_at(im: Image.Image) -> datetime | None:
    try:
        raw = im.getexif().get_ifd(_EXIF_IFD).get(_DATETIME_ORIGINAL)
        return datetime.strptime(str(raw).strip("\x00 "), "%Y:%m:%d %H:%M:%S") if raw else None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def inspect(path: Path) -> PhotoRecord:
    rec = PhotoRecord(path=path, sha256=sha256_file(path))
    try:
        with Image.open(path) as im:
            rec.width, rec.height = im.size
            rec.format = (im.format or path.suffix.lstrip(".")).upper()
            rec.taken_at = _taken_at(im)
            im.load()  # full decode: catches truncated files that verify() lets through
    except (OSError, ValueError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        rec.error = f"{type(exc).__name__}: {exc}"[:300]
    return rec


@dataclass
class FolderScan:
    folder: Path
    photos: list[PhotoRecord]
    notes_text: str | None
    other_files: list[str]  # not photos, not notes.txt: reported, never silently ignored


def scan_folder(folder: Path) -> FolderScan:
    """Inventory one item/batch folder (non-recursive), sorted by name."""
    folder = folder.resolve(strict=True)
    photos: list[PhotoRecord] = []
    other: list[str] = []
    notes = None
    for p in sorted(folder.iterdir(), key=lambda x: x.name.casefold()):
        if p.name.startswith(".") or p.is_dir():
            continue
        if p.is_symlink() and not p.resolve().is_relative_to(folder):
            other.append(f"{p.name} (link outside the folder, refused)")
            continue
        if p.name.lower() == NOTES_FILE:
            notes = p.read_text(encoding="utf-8", errors="replace")
        elif p.suffix.lower() in PHOTO_EXTENSIONS:
            photos.append(inspect(p))
        else:
            other.append(p.name)
    return FolderScan(folder, photos, notes, other)


def capture_order(recs: list[PhotoRecord]) -> list[PhotoRecord]:
    """Shooting order: capture time when known, then file name. Photos without time go last."""
    return sorted(recs, key=lambda r: (r.taken_at is None, r.taken_at or datetime.min, r.path.name.casefold()))


def folder_signature(folder: Path) -> tuple[str, float]:
    """(hash of names+sizes+mtimes, newest mtime). Same signature = nothing changed."""
    h = hashlib.sha256()
    newest = 0.0
    for p in sorted(folder.iterdir(), key=lambda x: x.name):
        if p.name.startswith(".") or not p.is_file():
            continue
        st = p.stat()
        newest = max(newest, st.st_mtime)
        h.update(f"{p.name}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest(), newest
