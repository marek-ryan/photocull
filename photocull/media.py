"""What counts as a photo or a video by name, and what an mp4 says about
itself: length, shot time, size and rotation from its header, no decoder.

Around 0.1 ms a file, so a sort or a cell can ask without starting a process.
"""

import os
import re
import struct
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

_LOCAL_NAME = re.compile(r"(?:VID_)?(\d{8})_?(\d{6})(?!\d)")
_PIXEL_NAME = re.compile(r"PXL_(\d{8})_(\d{6})")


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
    created: int | None      # UTC epoch seconds, when the recording ended
    duration: float | None   # seconds
    width: int               # as shown, 0 without a video track
    height: int
    rotation: int            # degrees clockwise the player turns the frames
    complete: bool           # the frames end inside the file, so it is all here


def _box(raw: bytes, pos: int, end: int) -> tuple[bytes, int, int]:
    """(kind, start of the content, end) of the box at `pos`. The end may lie
    past `end` in a file cut short."""
    size, kind = struct.unpack_from(">I4s", raw)
    head = 8
    if size == 1:
        size, head = struct.unpack_from(">Q", raw, 8)[0], 16
    elif size == 0:   # runs to the end
        size = end - pos
    if size < head:
        raise ValueError("not a box")
    return kind, pos + head, pos + size


def _boxes(buf: bytes, start: int, end: int):
    while start + 8 <= end:
        try:
            kind, a, b = _box(buf[start:start + 16], start, end)
        except (ValueError, struct.error):
            return
        if b > end:
            return
        yield kind, a, b
        start = b


def _find_moov(fh, total: int) -> tuple[bytes | None, bool]:
    """The moov box's content, and whether every mdat ends inside the file. A
    streamable file has its moov first, so that alone says nothing about the
    frames. Some whole files carry stray bytes at the end, which are fine."""
    moov, frames = None, False
    pos = 0
    while pos + 8 <= total:
        fh.seek(pos)
        try:
            kind, a, b = _box(fh.read(16), pos, total)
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


def _track_size(buf: bytes, start: int, end: int) -> tuple[int, int, int] | None:
    """(width, height, rotation) of a trak box, upright. None unless video."""
    boxes = {kind: (a, b) for kind, a, b in _boxes(buf, start, end)}
    mdia = {kind: a for kind, a, _ in _boxes(buf, *boxes.get(b"mdia", (0, 0)))}
    hdlr = mdia.get(b"hdlr")
    if hdlr is None or buf[hdlr + 8:hdlr + 12] != b"vide" or b"tkhd" not in boxes:
        return None
    tkhd = boxes[b"tkhd"][0]
    matrix = tkhd + (52 if buf[tkhd] == 1 else 40)
    a, b = struct.unpack_from(">ii", buf, matrix)
    w, h = (side >> 16 for side in struct.unpack_from(">II", buf, matrix + 36))
    rotation = round(degrees(atan2(b, a))) % 360
    return (h, w, rotation) if rotation in (90, 270) else (w, h, rotation)


@lru_cache(maxsize=4096)
def _read_head(path: str, mtime_ns: int, size: int) -> Head | None:
    """The mtime and size key out stale entries. A failed read raises, so it
    is not remembered; a file that makes no sense is."""
    with open(path, "rb") as fh:
        buf, complete = _find_moov(fh, size)
    if buf is None:
        return None
    created = duration = track = None
    try:
        for kind, a, b in _boxes(buf, 0, len(buf)):
            if kind == b"mvhd":
                long = buf[a] == 1
                made, _, scale, length = struct.unpack_from(">QQIQ" if long else ">IIII", buf, a + 4)
                if 0 < made - _EPOCH < 1 << 33:   # unset clocks write 0 or nonsense
                    created = made - _EPOCH
                if scale and 0 < length < (1 << 64 if long else 1 << 32) - 1:   # all ones: unknown
                    duration = length / scale
            elif kind == b"trak" and track is None:
                track = _track_size(buf, a, b)
    except (IndexError, struct.error):
        return None
    width, height, rotation = track or (0, 0, 0)
    return Head(created, duration, width, height, rotation, complete)


def head(path: Path) -> Head | None:
    """What the header of an mp4, mov, m4v or 3gp says. None for any other
    file, and for one whose header is missing, broken or still being copied."""
    if _ext(path.name) not in _HEADED:
        return None
    try:
        st = path.stat()
        return _read_head(str(path), st.st_mtime_ns, st.st_size)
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
    says so, or when the name holds the local time, which needs no offset."""
    if _named_time(_LOCAL_NAME, path.name):
        return None
    named = _named_time(_PIXEL_NAME, path.name)   # Pixel phones name clips in UTC
    if named:
        return int(named.replace(tzinfo=timezone.utc).timestamp())
    if head is None or head.created is None:
        return None
    return int(head.created - (head.duration or 0))


def shot_local(path: Path, head: Head | None, offset_minutes: int | None) -> int | None:
    """Local start of the recording as exif stores it, YYYYMMDDHHMMSS. The
    offset is the zone it was shot in; None takes this machine's."""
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
    """0:15, 12:04 or 1:02:03."""
    minutes, secs = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def counted(paths, photo: str = "image") -> str:
    """"3 images", "1 video", or "5 files" when there are both."""
    names = [Path(p).name for p in paths]
    videos = sum(map(is_video_name, names))
    word = photo if not videos else "video" if videos == len(names) else "file"
    return f"{len(names)} {word}{'' if len(names) == 1 else 's'}"
