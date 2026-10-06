"""Perceptual fingerprints, used to group shots of the same thing.

A dHash: shrink to 9x8 greyscale, compare each pixel with its right-hand
neighbour, keep the 64 comparison bits. Two photos of the same scene differ in
only a handful of bits. No model, no network — it is arithmetic on a thumbnail.
"""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from PIL import Image

from . import paths
from .loader import _disk_key

_CACHE_DIR = paths.CACHE / "phash"

HASH_W, HASH_H = 9, 8
MAX_DISTANCE = 12       # bits out of 64 — same scene, different frame

# directory -> {filename: [mtime_ms, size, hash | None]}
_LOADED: dict[Path, dict[str, list]] = {}


def _cache_file(directory: Path) -> Path:
    return _CACHE_DIR / (hashlib.md5(str(directory).encode()).hexdigest() + ".json")


def _stat(path: Path) -> tuple[int, int]:
    st = path.stat()
    return int(st.st_mtime * 1000), st.st_size


def _fingerprint(path: Path) -> tuple[bool, int | None]:
    # Hash the cached thumbnail, never the original: it is ~100x cheaper and
    # the fingerprint is the same. No thumbnail yet means no grouping yet —
    # it fills in as the grid decodes what is on screen.
    source = _disk_key(path)
    if not source.exists():
        return False, None
    try:
        with Image.open(source) as img:
            img.draft("L", (HASH_W * 4, HASH_H * 4))   # let the JPEG decoder shrink
            small = img.convert("L").resize((HASH_W, HASH_H), Image.Resampling.BILINEAR)
            px = small.load()
            bits = 0
            for y in range(HASH_H):
                for x in range(HASH_W - 1):
                    bits = (bits << 1) | int(px[x, y] > px[x + 1, y])
        return True, bits
    except Exception:
        return False, None


def load_dir(directory: Path, paths: list[Path]) -> None:
    """Fingerprint every photo that already has a cached thumbnail."""
    cached = _LOADED.get(directory)
    if cached is not None and all(p.name in cached for p in paths):
        return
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
            json.dump({"v": 1, "files": entries}, fh)
        os.replace(tmp, _cache_file(directory))
    except Exception:
        pass


def hash_of(path: Path) -> int | None:
    entry = _LOADED.get(path.parent, {}).get(path.name)
    return entry[2] if entry else None


def informative(bits: int | None) -> bool:
    """A flat image — a blank wall, a black frame — hashes to almost all zeros
    or all ones and would match every other flat image. Refuse to compare those."""
    if bits is None:
        return False
    ones = bin(bits).count("1")
    return 8 <= ones <= 56


def alike(a: Path, b: Path) -> bool:
    """True when two photos look like the same shot."""
    ha, hb = hash_of(a), hash_of(b)
    if not informative(ha) or not informative(hb):
        return False
    return bin(ha ^ hb).count("1") <= MAX_DISTANCE


def thumb_pixels(path: Path) -> tuple[tuple[int, int], bytes] | None:
    """The cached thumbnail as greyscale bytes, for an exact visual compare."""
    source = _disk_key(path)
    if not source.exists():
        return None
    try:
        with Image.open(source) as img:
            grey = img.convert("L")
            return grey.size, grey.tobytes()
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


def invalidate(path: Path) -> None:
    """Drop a fingerprint after the file behind it was rewritten."""
    entry = _LOADED.get(path.parent)
    if entry:
        entry.pop(path.name, None)


def forget(directory: Path) -> None:
    _LOADED.pop(directory, None)
