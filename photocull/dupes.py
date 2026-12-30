"""Find copies of the same photo or video in a folder.

Two kinds: byte-identical files (the usual result of sharing a photo and
downloading it back), and files that are visually the same picture but
re-encoded or resized. The first is settled by hashing, the second by the
perceptual fingerprints already computed for grouping. Videos only ever match
byte for byte.
"""

import hashlib
from pathlib import Path

from PIL import Image

from . import media, similar

CHUNK = 65536
NEAR_DISTANCE = 4       # fingerprint prefilter
NEAR_PIXEL_DIFF = 3.0   # mean abs difference of the thumbnails, 0-255. A re-encode
                        # sits near 1; the next frame of a burst is well above 10.


def _identity(path: Path) -> tuple | None:
    """Device and inode — a symlink or hardlink to a file already in the folder
    is the same file, not a copy of it."""
    try:
        st = path.stat()
        return st.st_dev, st.st_ino
    except OSError:
        return None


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


def _keeper(group: list[Path], marked: set[Path]) -> Path:
    """The copy worth keeping: a real file over a link, one the user has not
    already condemned, then the biggest, then the plainest name."""
    def rank(path: Path):
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        return path.is_symlink(), path in marked, -size, len(path.name), path.name.lower()
    return sorted(group, key=rank)[0]


def find(paths: list[Path], marked: set[Path] | None = None) -> list[list[Path]]:
    """Duplicate sets, each ordered with the keeper first. Sets of one are
    dropped, and no photo appears in two sets. `marked` names files the user has
    already condemned, so they are never chosen as the survivor."""
    marked = marked or set()

    # One file reached through two names is not two files.
    by_identity: dict[tuple, Path] = {}
    unique: list[Path] = []
    for path in sorted(paths, key=lambda p: (p.is_symlink(), p.name)):
        ident = _identity(path)
        if ident is not None:
            if ident in by_identity:
                continue          # same file, reached by another name
            by_identity[ident] = path
        unique.append(path)

    parent: dict[Path, Path] = {p: p for p in unique}

    def root(path: Path) -> Path:
        while parent[path] != path:
            parent[path] = parent[parent[path]]
            path = parent[path]
        return path

    def union(a: Path, b: Path) -> None:
        ra, rb = root(a), root(b)
        if ra != rb:
            parent[rb] = ra

    # Byte-identical files.
    by_content: dict[tuple, list[Path]] = {}
    for path in unique:
        key = _content_key(path)
        if key is not None:
            by_content.setdefault(key, []).append(path)
    for group in by_content.values():
        for other in group[1:]:
            union(group[0], other)

    # Re-encoded copies: the same picture, different bytes. A fingerprint match
    # only means "same scene", which is not enough to mark a file for deletion,
    # so the dimensions have to agree and the thumbnails have to actually match.
    # A clip and its own trim share a still and a size, so videos stay out of it.
    similar.load_dir(unique)
    candidates = [p for p in unique if not media.is_video_name(p.name)
                  and similar.informative(similar.hash_of(p))]
    dims = {p: _dimensions(p) for p in candidates}
    pixels: dict[Path, object] = {}

    def thumb(path: Path):
        if path not in pixels:
            pixels[path] = similar.thumb_pixels(path)
        return pixels[path]

    for i, first in enumerate(candidates):
        if dims[first] is None:
            continue
        for other in candidates[i + 1:]:
            if dims[other] != dims[first] or root(first) == root(other):
                continue
            if similar.distance(similar.hash_of(first), similar.hash_of(other)) > NEAR_DISTANCE:
                continue
            pa, pb = thumb(first), thumb(other)
            if pa is None or pb is None or pa[0] != pb[0]:
                continue
            diff = sum(abs(x - y) for x, y in zip(pa[1], pb[1])) / len(pa[1])
            if diff <= NEAR_PIXEL_DIFF:
                union(first, other)

    clusters: dict[Path, list[Path]] = {}
    for path in unique:
        clusters.setdefault(root(path), []).append(path)

    out = []
    for group in clusters.values():
        if len(group) < 2:
            continue
        keep = _keeper(group, marked)
        out.append([keep] + sorted(p for p in group if p != keep))
    return out
