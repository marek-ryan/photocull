"""What counts as a photo or a video by name, and what an mp4 says about
itself: length, shot time, size and rotation from its header, no decoder.

Around 0.1 ms a file, so a sort or a cell can ask without starting a process.
"""

import os
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from math import atan2, degrees
from pathlib import Path

PHOTO_EXTS = frozenset({
    ".jpg", ".jpeg", ".png", ".tiff", ".tif",
    ".webp", ".bmp", ".heic", ".heif",
})
VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".3gp", ".mkv", ".webm", ".avi"})

_HEADED = frozenset({".mp4", ".mov", ".m4v", ".3gp"})   # the ones with a moov box
_EPOCH = 2_082_844_800   # seconds from 1904, where mp4 time starts, to 1970
_MOOV_MAX = 64 << 20
_BOXES_MAX = 5000   # looked at in one file; a phone's clip has a few dozen

_LOCAL_NAME = re.compile(r"(?:VID_)?(\d{8})_?(\d{6})(?!\d)")
_PIXEL_NAME = re.compile(r"PXL_(\d{8})_(\d{6})")

_ANDROID = b"com.android.version"
_APPLE_START = b"com.apple.quicktime.creationdate"


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def is_photo_name(name: str) -> bool:
    return _ext(name) in PHOTO_EXTS


def is_video_name(name: str) -> bool:
    return _ext(name) in VIDEO_EXTS


def is_media_name(name: str) -> bool:
    return is_photo_name(name) or is_video_name(name)


# ── mp4 header ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Head:
    started: int | None      # UTC epoch seconds, when the recording started
    duration: float | None   # seconds
    width: int               # as shown, 0 without a video track
    height: int
    rotation: int            # degrees clockwise the player turns the frames
    complete: bool           # the frames end inside the file, so it is all here
    local: int | None = None   # an iPhone's own local start, YYYYMMDDHHMMSS


class _TooManyBoxes(Exception):
    """No clip looks like this, and walking on would hold up the window."""


def _box(raw: bytes, pos: int, end: int, budget: Iterator[int]) -> tuple[bytes, int, int]:
    """(kind, start of the content, end) of the box at `pos`. The end may lie
    past `end` in a file cut short. The budget is one for the whole file."""
    if next(budget, None) is None:
        raise _TooManyBoxes
    size, kind = struct.unpack_from(">I4s", raw)
    head = 8
    if size == 1:
        size, head = struct.unpack_from(">Q", raw, 8)[0], 16
    elif size == 0:   # runs to the end
        size = end - pos
    if size < head:
        raise ValueError("not a box")
    return kind, pos + head, pos + size


def _boxes(buf: bytes, start: int, end: int, budget: Iterator[int]):
    while start + 8 <= end:
        try:
            kind, a, b = _box(buf[start:start + 16], start, end, budget)
        except (ValueError, struct.error):
            return
        if b > end:
            return
        yield kind, a, b
        start = b


def _find_moov(fh, total: int, budget: Iterator[int]) -> tuple[bytes | None, bool]:
    """The moov box's content, and whether every mdat ends inside the file. A
    streamable file has its moov first, so that alone says nothing about the
    frames. Some whole files carry stray bytes at the end, which are fine."""
    moov, frames = None, False
    pos = 0
    while pos + 8 <= total:
        fh.seek(pos)
        try:
            kind, a, b = _box(fh.read(16), pos, total, budget)
        except (ValueError, struct.error):
            break
        if b > total:
            if kind == b"mdat":
                frames = False
            break
        if kind == b"mdat":
            frames = True
        elif kind == b"moov" and moov is None:
            if b - a > _MOOV_MAX:
                break
            fh.seek(a)
            moov = fh.read(b - a)
        pos = b
    return moov, frames


def _track_size(buf: bytes, start: int, end: int,
                budget: Iterator[int]) -> tuple[int, int, int] | None:
    """(width, height, rotation) of a trak box, upright. None unless video."""
    boxes = {kind: (a, b) for kind, a, b in _boxes(buf, start, end, budget)}
    mdia = {kind: a for kind, a, _ in _boxes(buf, *boxes.get(b"mdia", (0, 0)), budget)}
    hdlr = mdia.get(b"hdlr")
    if hdlr is None or buf[hdlr + 8:hdlr + 12] != b"vide" or b"tkhd" not in boxes:
        return None
    tkhd = boxes[b"tkhd"][0]
    matrix = tkhd + (52 if buf[tkhd] == 1 else 40)
    a, b = struct.unpack_from(">ii", buf, matrix)
    w, h = (side >> 16 for side in struct.unpack_from(">II", buf, matrix + 36))
    rotation = round(degrees(atan2(b, a))) % 360
    return (h, w, rotation) if rotation in (90, 270) else (w, h, rotation)


def _tags(buf: bytes, start: int, end: int, budget: Iterator[int]) -> dict[bytes, bytes]:
    """The keys and values phones write in a meta box. A key's entry is built
    like a box, and a value's kind is the number of its key, from 1."""
    if buf[start:start + 4] == bytes(4):   # version and flags, which QuickTime leaves out
        start += 4
    boxes = {kind: (a, b) for kind, a, b in _boxes(buf, start, end, budget)}
    a, b = boxes.get(b"keys", (0, 0))
    names = {i: buf[x:y] for i, (_, x, y) in enumerate(_boxes(buf, a + 8, b, budget), 1)}
    return {names.get(int.from_bytes(kind), b""): buf[x + 16:y]   # past the data box's own head
            for kind, x, y in _boxes(buf, *boxes.get(b"ilst", (0, 0)), budget)}


def _apple_local(value: bytes) -> int | None:
    """2025-06-15T09:42:08+0200 as 20250615094208. A time in plain UTC, as
    other apps write it, says nothing about the zone."""
    try:
        at = datetime.fromisoformat(value.decode())
    except ValueError:
        return None
    if at.tzinfo is None or value.endswith(b"Z"):
        return None
    return int(at.strftime("%Y%m%d%H%M%S"))


@lru_cache(maxsize=4096)
def _read_head(path: str, mtime_ns: int, size: int, inode: int) -> Head | None:
    """All but the path only key out stale entries. A failed read raises, so
    it is not remembered; a file that makes no sense is."""
    budget = iter(range(_BOXES_MAX))
    with open(path, "rb") as fh:
        try:
            buf, complete = _find_moov(fh, size, budget)
        except _TooManyBoxes:
            return None
    if buf is None:
        return None
    created = duration = track = None
    tags: dict[bytes, bytes] = {}
    try:
        for kind, a, b in _boxes(buf, 0, len(buf), budget):
            if kind == b"mvhd":
                long = buf[a] == 1
                made, _, scale, length = struct.unpack_from(">QQIQ" if long else ">IIII", buf, a + 4)
                if 0 < made - _EPOCH < 1 << 33:   # unset clocks write 0 or nonsense
                    created = made - _EPOCH
                if scale and 0 < length < (1 << 64 if long else 1 << 32) - 1:   # all ones: unknown
                    duration = length / scale
            elif kind == b"trak" and track is None:
                track = _track_size(buf, a, b, budget)
            elif kind == b"meta":
                tags |= _tags(buf, a, b, budget)
            elif kind == b"udta":
                for inner, x, y in _boxes(buf, a, b, budget):
                    if inner == b"meta":
                        tags |= _tags(buf, x, y, budget)
    except (IndexError, struct.error, _TooManyBoxes):
        return None
    width, height, rotation = track or (0, 0, 0)
    # Android stamps the end of a recording, everything else the start.
    if created is not None and duration and _ANDROID in tags:
        created = int(created - duration)
    return Head(created, duration, width, height, rotation, complete,
                _apple_local(tags.get(_APPLE_START, b"")))


def head(path: Path) -> Head | None:
    """What the header of an mp4, mov, m4v or 3gp says. None for any other
    file, and for one whose header is missing, broken or still being copied."""
    if _ext(path.name) not in _HEADED:
        return None
    try:
        st = path.stat()
        return _read_head(str(path), st.st_mtime_ns, st.st_size, st.st_ino)
    except Exception:
        return None


def duration(path: Path) -> float | None:
    """Length in seconds, when the header has it."""
    found = head(path)
    return found.duration if found else None


# ── shot time ─────────────────────────────────────────────────────────────────

def _named_time(rx: re.Pattern, name: str) -> datetime | None:
    m = rx.match(name)
    try:
        return datetime.strptime(m[1] + m[2], "%Y%m%d%H%M%S") if m else None
    except ValueError:
        return None


def shot_utc(path: Path, head: Head | None) -> int | None:
    """When the recording started, in UTC epoch seconds. None when nothing
    says so, or when the header or the name holds the local time, which needs
    no offset."""
    if (head and head.local) or _named_time(_LOCAL_NAME, path.name):
        return None
    named = _named_time(_PIXEL_NAME, path.name)   # Pixel phones name clips in UTC
    if named:
        return int(named.replace(tzinfo=timezone.utc).timestamp())
    return head.started if head else None


def shot_local(path: Path, head: Head | None, offset_minutes: int | None) -> int | None:
    """Local start of the recording as exif stores it, YYYYMMDDHHMMSS. The
    offset is the zone it was shot in; None takes this machine's."""
    if head and head.local:
        return head.local
    local = _named_time(_LOCAL_NAME, path.name)
    if local is None:
        utc = shot_utc(path, head)
        if utc is None:
            return None
        zone = None if offset_minutes is None else timezone(timedelta(minutes=offset_minutes))
        try:
            local = datetime.fromtimestamp(utc, timezone.utc).astimezone(zone)
        except (ValueError, OverflowError, OSError):
            return None
    return int(local.strftime("%Y%m%d%H%M%S"))


# ── wording ───────────────────────────────────────────────────────────────────

def length_text(seconds: float) -> str:
    """0:15, 12:04 or 1:02:03. Under a second still counts as one."""
    if 0 < seconds < 1:
        seconds = 1
    minutes, secs = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def counted(paths, photo: str = "image") -> str:
    """"3 images", "1 video", or "5 files" when there are both."""
    names = [Path(p).name for p in paths]
    videos = sum(map(is_video_name, names))
    word = photo if not videos else "video" if videos == len(names) else "file"
    return f"{len(names)} {word}{'' if len(names) == 1 else 's'}"
