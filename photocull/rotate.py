"""Rotate image files on disk, preserving quality where possible.

JPEGs go through jpegtran (lossless block transform) when it is available;
anything else falls back to a Pillow re-encode. Existing EXIF orientation is
folded into the pixel data and the tag reset, so the result looks the same in
every viewer regardless of whether it honors EXIF.

A video keeps its frames as they are. Only the turn its header asks players
for changes: in place for an mp4, by copying the streams for mkv and webm.
"""

import fcntl
import os
import shutil
import stat
import subprocess
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageOps

from . import media, trim

_JPEG_EXTS = {".jpg", ".jpeg"}

# EXIF orientation values that are pure rotations -> clockwise degrees.
# The mirrored ones (2, 4, 5, 7) fall back to Pillow.
_ORIENT_CW = {1: 0, 3: 180, 6: 90, 8: 270}


class RotateError(Exception):
    pass


def rotate_file(path: Path, degrees: int, cancel: threading.Event | None = None) -> None:
    """Rotate `path` clockwise by 90, 180 or 270 degrees, in place. It keeps
    its permissions and modified time, and so its place in a newest-first sort.
    Setting `cancel` ends a video's turn within a moment, the file as it was."""
    if degrees % 90 or not 0 < degrees < 360:
        raise RotateError(f"unsupported angle: {degrees}")
    if media.is_video_name(path.name):
        _rotate_video(path, degrees, cancel)
        return

    orientation = _read_orientation(path)
    if path.suffix.lower() in _JPEG_EXTS and orientation in _ORIENT_CW:
        jpegtran = shutil.which("jpegtran")
        if jpegtran:
            total = (_ORIENT_CW[orientation] + degrees) % 360
            _rotate_jpegtran(path, total, jpegtran)
            return
    _rotate_pillow(path, degrees)


def _read_orientation(path: Path) -> int:
    try:
        with Image.open(path) as img:
            return int(img.getexif().get(0x0112, 1))
    except Exception:
        return 1


# ── lossless JPEG path ────────────────────────────────────────────────────────

def _rotate_jpegtran(path: Path, total_cw: int, jpegtran: str) -> None:
    st = path.stat()
    tmp = _temp_path(path)
    try:
        if total_cw:
            cmd = [jpegtran, "-rotate", str(total_cw), "-copy", "all",
                   "-outfile", str(tmp), str(path)]
            result = subprocess.run(cmd, capture_output=True)
            if result.returncode != 0 or not tmp.exists():
                raise RotateError(result.stderr.decode(errors="replace").strip()
                                  or "jpegtran failed")
            data = tmp.read_bytes()
        else:
            # Stored pixels are already correct; only the EXIF tag is stale.
            data = path.read_bytes()
        tmp.write_bytes(_clear_orientation(data))
        _swap_in(tmp, path, st)
    finally:
        tmp.unlink(missing_ok=True)


def _clear_orientation(data: bytes) -> bytes:
    """Reset the EXIF orientation tag to 1 without touching anything else."""
    located = _orientation_offset(data)
    if located is None:
        return data
    offset, byte_order = located
    buf = bytearray(data)
    buf[offset:offset + 2] = (1).to_bytes(2, byte_order)
    return bytes(buf)


def _orientation_offset(data: bytes) -> tuple[int, str] | None:
    """Byte offset of the orientation value inside a JPEG, plus TIFF byte order."""
    if data[:2] != b"\xff\xd8":
        return None
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xDA:            # start of scan — no metadata past here
            return None
        if marker == 0x01 or 0xD0 <= marker <= 0xD9:
            i += 2
            continue
        seg_len = int.from_bytes(data[i + 2:i + 4], "big")
        if marker == 0xE1 and data[i + 4:i + 10] == b"Exif\x00\x00":
            return _ifd0_orientation(data, i + 10)
        i += 2 + seg_len
    return None


def _ifd0_orientation(data: bytes, tiff: int) -> tuple[int, str] | None:
    byte_order = "little" if data[tiff:tiff + 2] == b"II" else "big"
    ifd = tiff + int.from_bytes(data[tiff + 4:tiff + 8], byte_order)
    if ifd + 2 > len(data):
        return None
    count = int.from_bytes(data[ifd:ifd + 2], byte_order)
    for e in range(count):
        entry = ifd + 2 + e * 12
        if entry + 12 > len(data):
            return None
        if int.from_bytes(data[entry:entry + 2], byte_order) == 0x0112:
            return entry + 8, byte_order
    return None


# ── Pillow fallback ───────────────────────────────────────────────────────────

def _rotate_pillow(path: Path, degrees: int) -> None:
    st = path.stat()
    tmp = _temp_path(path)
    try:
        with Image.open(path) as src:
            fmt = src.format
            img = ImageOps.exif_transpose(src)
            img = img.rotate(-degrees, expand=True)  # Pillow rotates CCW
            params = {}
            if fmt == "JPEG":
                params.update(quality=95)
            exif = img.info.get("exif")
            if exif:
                params["exif"] = exif
            if "icc_profile" in img.info:
                params["icc_profile"] = img.info["icc_profile"]
            try:
                img.save(tmp, format=fmt, **params)
            except (OSError, ValueError) as exc:
                raise RotateError(str(exc)) from exc
        _swap_in(tmp, path, st)
    finally:
        tmp.unlink(missing_ok=True)


# ── videos ────────────────────────────────────────────────────────────────────

_FICLONE = 0x40049409
_REMUXED = {".mkv": "matroska", ".webm": "webm"}
_CHUNK = 1 << 20   # copied between two looks at the cancel event


def _rotate_video(path: Path, degrees: int, cancel: threading.Event | None) -> None:
    ext = path.suffix.lower()
    if not media.has_header(path.name) and ext not in _REMUXED:
        raise RotateError(f"{ext[1:]} videos can't be rotated without loss")
    st = path.stat()
    tmp = trim.part_file(path.parent)
    try:
        if ext in _REMUXED:
            _remux_turned(path, tmp, degrees, _REMUXED[ext], st.st_size, cancel)
        else:
            _copy_turned(path, tmp, degrees, st.st_size, cancel)
        trim.check(cancel)
        if _identity(path.stat()) != _identity(st):
            raise RotateError("the video changed meanwhile")
        _swap_in(tmp, path, st)
    except trim.TrimError as exc:
        raise RotateError(str(exc)) from exc
    finally:
        tmp.unlink(missing_ok=True)


def _identity(st: os.stat_result) -> tuple[int, ...]:
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _copy_turned(path: Path, tmp: Path, degrees: int, size: int, cancel) -> None:
    """Only the header changes, 36 bytes a video track, and turning back
    restores them."""
    head = media.head(path)
    if head is None or not head.complete:
        raise RotateError("the video is damaged or still being copied")
    if head.fragmented:
        raise RotateError("the video is in fragments and may still be recording")
    if not _clone(path, tmp):
        trim.need_space(path.parent, size)
        with open(path, "rb") as src, open(tmp, "wb") as dst:
            while chunk := src.read(_CHUNK):
                trim.check(cancel)
                dst.write(chunk)
    try:
        media.turn(tmp, degrees)
    except media.BrokenHeader:
        raise RotateError("the video is damaged") from None
    except ValueError:
        raise RotateError("the video is mirrored or turned at an angle") from None


def _clone(path: Path, tmp: Path) -> bool:
    """A copy that shares its blocks with the original: instant, on btrfs and xfs."""
    with open(path, "rb") as src, open(tmp, "r+b") as dst:
        try:
            fcntl.ioctl(dst, _FICLONE, src.fileno())
            return True
        except OSError:
            return False


def _remux_turned(path: Path, tmp: Path, degrees: int, muxer: str, size: int, cancel) -> None:
    """The turn sits among the stream headers here, with no room kept for it.
    So ffmpeg copies the streams, and they must hash the same as before."""
    info, secs = trim.probe(path, cancel), trim.time_limit(size)
    total = (trim.rotation(info.picture) + degrees) % 360
    trim.need_space(path.parent, size)
    trim.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-display_rotation:v:0", str(-total),
              "-i", f"file:{path}", "-map", "0", "-c", "copy", "-map_metadata", "0",
              "-map_chapters", "0", "-f", muxer, f"file:{tmp}"], secs, cancel)
    made = trim.probe(tmp, cancel)
    if (trim.rotation(made.picture) != total or abs(made.length - info.length) > 0.1
            or _stream_hashes(tmp, secs, cancel) != _stream_hashes(path, secs, cancel)):
        raise RotateError("the copy came out different, nothing changed")


def _stream_hashes(path: Path, secs: float, cancel) -> list[bytes]:
    """Track, size and hash of each stream and of its setup data, or of what is
    attached. The turn itself follows on the line as side data, left out here."""
    out = trim.run(["ffmpeg", "-nostdin", "-v", "error", "-i", f"file:{path}", "-map", "0",
                    "-c", "copy", "-f", "streamhash", "-hash", "md5", "-"], secs, cancel)
    return [b",".join(line.split(b",")[:3]) for line in out.splitlines()
            if line[:1] != b"#" or line.startswith(b"#extradata")]


# ── swapping the rewrite in ───────────────────────────────────────────────────

# A rewrite of the same size gets its mtime moved this much, the first step the
# filesystem keeps: sync tools such as Syncthing take same size and mtime for unchanged
_NUDGES_NS = (10 ** 6, 10 ** 7, 2 * 10 ** 9)


def _swap_in(tmp: Path, path: Path, st: os.stat_result) -> None:
    """Put the rewrite in place with the original's permissions and times."""
    try:
        os.chmod(tmp, stat.S_IMODE(st.st_mode))
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        nudges = _NUDGES_NS if path.stat().st_size == st.st_size else (0,)
        for nudge in nudges:
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + nudge))
            if not nudge or path.stat().st_mtime_ns != st.st_mtime_ns:
                break
    except OSError:
        pass   # the rotation itself is done


def _temp_path(path: Path) -> Path:
    fd, name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=path.suffix,
                                dir=str(path.parent))
    os.close(fd)
    return Path(name)
