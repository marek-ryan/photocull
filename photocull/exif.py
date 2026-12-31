"""Capture times read from EXIF and from video headers, cached per folder.

Reading DateTimeOriginal costs ~0.4 ms per JPEG and a video header ~0.1 ms, so
a directory is scanned synchronously on first sort and the result cached on
disk keyed by mtime+size.
"""

import hashlib
import json
import os
import re
import tempfile
from bisect import bisect_left
from datetime import date, datetime, timezone
from pathlib import Path

from PIL import Image

from . import media, paths, settings
from .paths import per_folder

_CACHE_DIR = paths.CACHE / "exif"

# PNG/BMP omitted on purpose: getexif() on them forces a full decode.
_EXIF_EXTS = {".jpg", ".jpeg", ".heic", ".heif", ".tif", ".tiff", ".webp"}

_EXIF_IFD  = 0x8769
_DTO       = 0x9003   # DateTimeOriginal, lives in the Exif sub-IFD
_DTO_ZONE  = 0x9011   # OffsetTimeOriginal, beside it
_DATETIME  = 0x0132   # IFD0 DateTime, fallback

_ZONE = re.compile(r"([+-])([01]\d):([0-5]\d)")
_NEAR = 24 * 3600     # a photo further off than this may be from another zone

# directory -> {filename: [mtime_ms, size, stamp | None, offset_minutes | None]}
# A photo's offset is the zone it was taken in, a video's the one lent to it.
_LOADED: dict[Path, dict[str, list]] = {}


def _cache_file(directory: Path) -> Path:
    return _CACHE_DIR / (hashlib.md5(str(directory).encode()).hexdigest() + ".json")


def _stat(path: Path) -> tuple[int, int]:
    st = path.stat()
    return int(st.st_mtime * 1000), st.st_size


def _read(path: Path) -> tuple[bool, int | None, int | None]:
    """(parsed_ok, stamp, offset_minutes) of a photo. A raised error returns
    False and is not cached, so a yanked card can't poison a directory
    permanently."""
    if path.suffix.lower() not in _EXIF_EXTS:
        return True, None, None
    try:
        with Image.open(path) as img:
            ex = img.getexif()
            shot = ex.get_ifd(_EXIF_IFD)
            raw = shot.get(_DTO) or ex.get(_DATETIME)
            zone = shot.get(_DTO_ZONE) if shot.get(_DTO) else None
    except Exception:
        return False, None, None
    if not isinstance(raw, str):
        return True, None, None
    try:
        dt = datetime.strptime(raw.replace("\x00", "").strip()[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return True, None, None
    return True, int(dt.strftime("%Y%m%d%H%M%S")), _minutes(zone)


def _minutes(zone) -> int | None:
    m = _ZONE.match(zone.strip()) if isinstance(zone, str) else None
    if m is None:
        return None
    minutes = int(m[2]) * 60 + int(m[3])
    return -minutes if m[1] == "-" else minutes


def _zones(entries: dict[str, list]) -> list[tuple[int, int]]:
    """(UTC second, offset_minutes) of the photos that say which zone they
    were taken in, oldest first."""
    found = []
    for name, (_, _, taken, offset) in entries.items():
        if taken is None or offset is None or media.is_video_name(name):
            continue
        try:
            local = datetime.strptime(str(taken), "%Y%m%d%H%M%S")
        except ValueError:
            continue   # a year like 1 lost its zeros as a number
        utc = int(local.replace(tzinfo=timezone.utc).timestamp()) - offset * 60
        found.append((utc, offset))
    return sorted(found)


def _offset_near(zones: list[tuple[int, int]], utc: int) -> int | None:
    """The offset of the photo taken nearest to `utc`, if one is near at all."""
    i = bisect_left(zones, (utc,))
    gap, offset = min(((abs(at - utc), offset) for at, offset in zones[max(0, i - 1):i + 1]),
                      default=(_NEAR + 1, None))
    return offset if gap <= _NEAR else None


def _read_clip(path: Path, zones: list[tuple[int, int]],
               hit: list | None) -> tuple[bool, int | None, int | None]:
    """What _read gives, for a video. Its header holds UTC, so the offset comes
    from the photos around it, else from this machine's zone. The `hit` it had
    stands unless a photo now says otherwise: culling the photos must not move
    the clips shot with them."""
    head = media.head(path)
    if head is None:
        try:
            with path.open("rb") as fh:
                fh.read(1)
        except OSError:
            return False, None, None
    utc = media.shot_utc(path, head)
    offset = None if utc is None else _offset_near(zones, utc)
    if hit and offset in (None, hit[3]):
        return True, hit[2], hit[3]
    return True, media.shot_local(path, head, offset), offset


def load_dir(paths: list[Path]) -> list[Path]:
    """Fill the cache for `paths`, which may sit in several folders. Each
    folder keeps its own store. Cheap to call repeatedly. Returns the files
    already held whose time is another now: a photo that arrives can set the
    zone of the clips around it."""
    return [path for folder, group in per_folder(paths).items()
            for path in _load_folder(folder, group)]


def _load_folder(directory: Path, paths: list[Path]) -> list[Path]:
    cached = _LOADED.get(directory)
    if cached is not None and all(p.name in cached for p in paths):
        return []   # a file added since the first scan must not be left undated
    stored: dict[str, list] = {}
    try:
        data = json.loads(_cache_file(directory).read_text())
        if data.get("v") == 2:   # v1 held no offsets, and no time for a video
            stored = data.get("files", {})
    except Exception:
        pass

    if not settings.show_videos:
        # Hidden clips stay in the store: the photos that lent one its offset
        # may be culled by the time it shows again.
        names = {p.name for p in paths}
        paths = paths + [directory / name for name in stored
                         if media.is_video_name(name) and name not in names]

    entries: dict[str, list] = {}
    dirty = False
    zones = fresh = None
    # Photos first: the clips take their offset from them, and are looked at
    # again whenever a photo was read anew.
    for path in sorted(paths, key=lambda p: media.is_video_name(p.name)):
        try:
            mtime_ms, size = _stat(path)
        except OSError:
            continue
        clip = media.is_video_name(path.name)
        if clip and fresh is None:
            fresh = dirty
        hit = stored.get(path.name)
        if not (hit and len(hit) == 4 and hit[0] == mtime_ms and hit[1] == size):
            hit = None
        if hit and not (clip and fresh):
            entries[path.name] = hit
            continue
        if clip and zones is None:
            zones = _zones(entries)
        ok, stamp, offset = _read_clip(path, zones, hit) if clip else _read(path)
        if ok:
            entries[path.name] = [mtime_ms, size, stamp, offset]
            dirty = True

    _LOADED[directory] = entries
    if dirty or len(entries) != len(stored):
        _write(directory, entries)
    return [directory / name for name, entry in entries.items()
            if cached and name in cached and cached[name][2] != entry[2]]


def _write(directory: Path, entries: dict[str, list]) -> None:
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(_CACHE_DIR))
        with os.fdopen(fd, "w") as fh:
            json.dump({"v": 2, "files": entries}, fh)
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
