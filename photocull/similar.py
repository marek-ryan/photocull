"""Perceptual fingerprints, used to group shots of the same thing.

A dHash in both directions: shrink to 9x8 grayscale and compare each pixel
with its right-hand neighbor, then to 8x9 and compare with the one below.
64 bits each. Two photos of the same scene differ in only a handful of bits
in both halves. One direction alone is not enough: unrelated photos with the
same left-right shading (a bright center, dark edges) hash alike across but
not down. No model, no network — it is arithmetic on a thumbnail.
"""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from PIL import Image

from . import media, paths
from .paths import per_folder
from .loader import _disk_key

_CACHE_DIR = paths.CACHE / "phash"

HASH_W, HASH_H = 9, 8
MAX_DISTANCE = 12       # bits out of 64, in each direction — same scene, different frame
_HALF = (1 << 64) - 1

# directory -> {filename: [mtime_ms, size, hash | None]}
_LOADED: dict[Path, dict[str, list]] = {}


def _cache_file(directory: Path) -> Path:
    return _CACHE_DIR / (hashlib.md5(str(directory).encode()).hexdigest() + ".json")


def _stat(path: Path) -> tuple[int, int]:
    st = path.stat()
    return int(st.st_mtime * 1000), st.st_size


def _fingerprint(path: Path) -> tuple[bool, int | None]:
    if media.is_video_name(path.name):
        return True, None   # a clip ends a run: its still may match the photos around it
    # Hash the cached thumbnail, never the original: it is ~100x cheaper and
    # the fingerprint is the same. No thumbnail yet means no grouping yet —
    # it fills in as the grid decodes what is on screen.
    source = _disk_key(path)
    if not source.exists():
        return False, None
    try:
        with Image.open(source) as img:
            img.draft("L", (HASH_W * 4, HASH_W * 4))   # let the JPEG decoder shrink
            gray = img.convert("L")
            across = gray.resize((HASH_W, HASH_H), Image.Resampling.BILINEAR).load()
            down = gray.resize((HASH_H, HASH_W), Image.Resampling.BILINEAR).load()
            bits = 0
            for y in range(HASH_H):
                for x in range(HASH_W - 1):
                    bits = (bits << 1) | int(across[x, y] > across[x + 1, y])
            for y in range(HASH_W - 1):
                for x in range(HASH_H):
                    bits = (bits << 1) | int(down[x, y] > down[x, y + 1])
        return True, bits
    except Exception:
        return False, None


def load_dir(paths: list[Path]) -> None:
    """Fingerprint every photo of `paths` that already has a cached thumbnail.
    They may sit in several folders; each folder keeps its own store."""
    for folder, group in per_folder(paths).items():
        _load_folder(folder, group)


def _stored(directory: Path) -> dict[str, list]:
    try:
        data = json.loads(_cache_file(directory).read_text())
        if data.get("v") == 2:   # v1 held the across hash only
            return data.get("files", {})
    except Exception:
        pass
    return {}


def _load_folder(directory: Path, paths: list[Path]) -> None:
    cached = _LOADED.get(directory)
    if cached is not None and all(p.name in cached for p in paths):
        return
    stored = _stored(directory)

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
        ok, bits = _fingerprint(path)
        if ok:
            entries[path.name] = [mtime_ms, size, bits]
            dirty = True

    # Keep anything already hashed for this directory, so a later call with a
    # different candidate set does not throw away work.
    merged = {**(cached or {}), **entries}
    _LOADED[directory] = merged
    if dirty:
        _write(directory, {**stored, **merged})


def _write(directory: Path, entries: dict[str, list]) -> None:
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(_CACHE_DIR))
        with os.fdopen(fd, "w") as fh:
            json.dump({"v": 2, "files": entries}, fh)
        os.replace(tmp, _cache_file(directory))
    except Exception:
        pass


def hash_of(path: Path) -> int | None:
    entry = _LOADED.get(path.parent, {}).get(path.name)
    return entry[2] if entry else None


def _halves(bits: int) -> tuple[int, int]:
    return bits >> 64, bits & _HALF


def informative(bits: int | None) -> bool:
    """A flat image — a blank wall, a black frame — hashes to almost all zeros
    or all ones and would match every other flat image. Refuse to compare those.
    Both directions have to carry detail."""
    if bits is None:
        return False
    return all(8 <= bin(half).count("1") <= 56 for half in _halves(bits))


def distance(a: int, b: int) -> int:
    """How many bits two fingerprints differ by, in the worse direction."""
    return max(bin(x ^ y).count("1") for x, y in zip(_halves(a), _halves(b)))


def alike(a: Path, b: Path) -> bool:
    """True when two photos look like the same shot."""
    ha, hb = hash_of(a), hash_of(b)
    if not informative(ha) or not informative(hb):
        return False
    return distance(ha, hb) <= MAX_DISTANCE


def runs(images: list[Path], days: list | None = None) -> list[tuple[int, int]]:
    """(first, last) index of each run of two or more consecutive lookalikes.
    A run never crosses into another folder, nor with days given into the
    next day."""
    found, start = [], 0
    for i in range(1, len(images) + 1):
        if (i < len(images) and (days is None or days[i] == days[i - 1])
                and images[i].parent == images[i - 1].parent
                and alike(images[i - 1], images[i])):
            continue
        if i - 1 > start:
            found.append((start, i - 1))
        start = i
    return found


def thumb_pixels(path: Path) -> tuple[tuple[int, int], bytes] | None:
    """The cached thumbnail as grayscale bytes, for an exact visual compare."""
    source = _disk_key(path)
    if not source.exists():
        return None
    try:
        with Image.open(source) as img:
            gray = img.convert("L")
            return gray.size, gray.tobytes()
    except Exception:
        return None


def pixel_diff(a: Path, b: Path) -> float | None:
    """Mean absolute difference between two thumbnails, 0-255. A re-encode of
    the same picture lands near zero; the next frame of the same scene does not."""
    pa, pb = thumb_pixels(a), thumb_pixels(b)
    if pa is None or pb is None or pa[0] != pb[0]:
        return None
    ba, bb = pa[1], pb[1]
    return sum(abs(x - y) for x, y in zip(ba, bb)) / len(ba)


def rename(old: Path, new: Path) -> None:
    """Carry a fingerprint over to the name its file was renamed to. The
    thumbnail it was taken from moves with the file, so it still holds. One
    still held for that name was a file's that left it, and goes."""
    entries = _LOADED.get(old.parent)
    if not entries or (old.name not in entries and new.name not in entries):
        return
    entries.pop(new.name, None)
    if old.name in entries:
        entries[new.name] = entries.pop(old.name)
    stored = _stored(old.parent)
    stored.pop(old.name, None)
    stored.pop(new.name, None)
    _write(old.parent, {**stored, **entries})


def invalidate(path: Path) -> None:
    """Drop a fingerprint after the file behind it was rewritten."""
    entry = _LOADED.get(path.parent)
    if entry:
        entry.pop(path.name, None)


def forget(directory: Path) -> None:
    _LOADED.pop(directory, None)
