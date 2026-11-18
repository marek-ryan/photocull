"""Capture times read from EXIF, cached per folder.

Reading DateTimeOriginal costs ~0.4 ms per JPEG, so a directory is scanned
synchronously on first sort and the result cached on disk keyed by mtime+size.
"""

import hashlib
import json
import os
import tempfile
from datetime import date, datetime
from pathlib import Path

from PIL import Image

from . import paths, settings
from .paths import per_folder

_CACHE_DIR = paths.CACHE / "exif"

# PNG/BMP omitted on purpose: getexif() on them forces a full decode.
_EXIF_EXTS = {".jpg", ".jpeg", ".heic", ".heif", ".tif", ".tiff", ".webp"}

_EXIF_IFD  = 0x8769
_DTO       = 0x9003   # DateTimeOriginal, lives in the Exif sub-IFD
_DATETIME  = 0x0132   # IFD0 DateTime, fallback

# directory -> {filename: [mtime_ms, size, stamp | None]}
_LOADED: dict[Path, dict[str, list]] = {}


def _cache_file(directory: Path) -> Path:
    return _CACHE_DIR / (hashlib.md5(str(directory).encode()).hexdigest() + ".json")


def _stat(path: Path) -> tuple[int, int]:
    st = path.stat()
    return int(st.st_mtime * 1000), st.st_size


def _read(path: Path) -> tuple[bool, int | None]:
    """(parsed_ok, stamp). A raised error returns (False, None) and is not
    cached, so a yanked card can't poison a directory permanently."""
    if path.suffix.lower() not in _EXIF_EXTS:
        return True, None
    try:
        with Image.open(path) as img:
            ex = img.getexif()
            raw = ex.get_ifd(_EXIF_IFD).get(_DTO) or ex.get(_DATETIME)
    except Exception:
        return False, None
    if not isinstance(raw, str):
        return True, None
    try:
        dt = datetime.strptime(raw.replace("\x00", "").strip()[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return True, None
    return True, int(dt.strftime("%Y%m%d%H%M%S"))


def load_dir(paths: list[Path]) -> None:
    """Fill the cache for `paths`, which may sit in several folders. Each
    folder keeps its own store. Cheap to call repeatedly."""
    for folder, group in per_folder(paths).items():
        _load_folder(folder, group)


def _load_folder(directory: Path, paths: list[Path]) -> None:
    cached = _LOADED.get(directory)
    if cached is not None and all(p.name in cached for p in paths):
        return   # a file added since the first scan must not be left undated
    stored: dict[str, list] = {}
    try:
        data = json.loads(_cache_file(directory).read_text())
        if data.get("v") == 1:
            stored = data.get("files", {})
    except Exception:
        pass

    entries: dict[str, list] = {}
    dirty = False
    for path in paths:
        try:
            mtime_ms, size = _stat(path)
        except OSError:
            continue
        hit = stored.get(path.name)
        if hit and len(hit) == 3 and hit[0] == mtime_ms and hit[1] == size:
            entries[path.name] = hit
            continue
        ok, stamp = _read(path)
        if ok:
            entries[path.name] = [mtime_ms, size, stamp]
            dirty = True

    _LOADED[directory] = entries
    if dirty or len(entries) != len(stored):
        _write(directory, entries)


def _write(directory: Path, entries: dict[str, list]) -> None:
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(_CACHE_DIR))
        with os.fdopen(fd, "w") as fh:
            json.dump({"v": 1, "files": entries}, fh)
        os.replace(tmp, _cache_file(directory))
    except Exception:
        pass


def stamp(path: Path) -> int | None:
    """Cached capture time, or None. Pure lookup — no stat, no decode."""
    entry = _LOADED.get(path.parent, {}).get(path.name)
    return entry[2] if entry else None


def day_of(path: Path) -> date:
    """The photo's day by the date sort's clock: the file date, or with the
    shot-time sort the day it was taken, falling back to the file date."""
    s = stamp(path) if settings.date_source == "capture" else None
    if s is not None:
        y, m, d = s // 10 ** 10, (s // 10 ** 8) % 100, (s // 10 ** 6) % 100
        try:
            return date(y, m, d)
        except ValueError:
            pass
    try:
        return date.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return date.min


def rename(old: Path, new: Path) -> None:
    """Carry a capture time over to the name its file was renamed to. One
    still held for that name was a file's that left it, and goes."""
    entries = _LOADED.get(old.parent)
    if not entries or (old.name not in entries and new.name not in entries):
        return
    entries.pop(new.name, None)
    if old.name in entries:
        entries[new.name] = entries.pop(old.name)
    _write(old.parent, entries)


def invalidate(path: Path) -> None:
    """Drop a capture time after another file took the name."""
    entry = _LOADED.get(path.parent)
    if entry:
        entry.pop(path.name, None)


def forget(directory: Path) -> None:
    _LOADED.pop(directory, None)
