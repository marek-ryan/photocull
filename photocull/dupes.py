"""Find copies of the same photo in a folder.

Two kinds: byte-identical files (the usual result of sharing a photo and
downloading it back), and files that are visually the same picture but
re-encoded or resized. The first is settled by hashing, the second by the
perceptual fingerprints already computed for grouping.
"""

import hashlib
from pathlib import Path

from PIL import Image

from . import similar

CHUNK = 65536
NEAR_DISTANCE = 4       # bits out of 64 — the same picture, not just the same scene


def _content_key(path: Path) -> tuple | None:
    """Size plus the head and tail of the file. Cheap, and no two photos of a
    different scene collide on all three."""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            head = fh.read(CHUNK)
            if size > CHUNK * 2:
                fh.seek(-CHUNK, 2)
                tail = fh.read(CHUNK)
            else:
                tail = b""
        return size, hashlib.sha1(head).digest(), hashlib.sha1(tail).digest()
    except OSError:
        return None


def _dimensions(path: Path) -> tuple[int, int] | None:
    try:
        with Image.open(path) as img:
            return img.size
    except Exception:
        return None


def _keeper(group: list[Path]) -> Path:
    """The copy worth keeping: biggest file, then the plainest name."""
    def rank(path: Path):
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return -size, len(path.name), path.name.lower()
    return sorted(group, key=rank)[0]


def find(paths: list[Path], directory: Path) -> list[list[Path]]:
    """Duplicate sets, each ordered with the keeper first. Sets of one are
    dropped, and no photo appears in two sets."""
    by_content: dict[tuple, list[Path]] = {}
    for path in paths:
        key = _content_key(path)
        if key is not None:
            by_content.setdefault(key, []).append(path)

    sets = [group for group in by_content.values() if len(group) > 1]
    seen = {p for group in sets for p in group}

    # Re-encoded copies: same picture, different bytes. Matching on the
    # fingerprint alone is not enough to mark a file for deletion, so the
    # dimensions have to agree too and featureless frames are skipped.
    similar.load_dir(directory, [p for p in paths if p not in seen])
    remaining = [p for p in paths
                 if p not in seen and similar.informative(similar.hash_of(p))]
    dims = {p: _dimensions(p) for p in remaining}
    used: set[Path] = set()
    for i, first in enumerate(remaining):
        if first in used or dims[first] is None:
            continue
        group = [first]
        for other in remaining[i + 1:]:
            if other in used or dims[other] != dims[first]:
                continue
            a, b = similar.hash_of(first), similar.hash_of(other)
            if bin(a ^ b).count("1") <= NEAR_DISTANCE:
                group.append(other)
                used.add(other)
        if len(group) > 1:
            used.add(first)
            sets.append(group)

    return [[_keeper(g)] + sorted(p for p in g if p != _keeper(g)) for g in sets]
