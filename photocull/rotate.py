"""Rotate image files on disk, preserving quality where possible.

JPEGs go through jpegtran (lossless block transform) when it is available;
anything else falls back to a Pillow re-encode. Existing EXIF orientation is
folded into the pixel data and the tag reset, so the result looks the same in
every viewer regardless of whether it honors EXIF.
"""

import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

_JPEG_EXTS = {".jpg", ".jpeg"}

# EXIF orientation values that are pure rotations -> clockwise degrees.
# The mirrored ones (2, 4, 5, 7) fall back to Pillow.
_ORIENT_CW = {1: 0, 3: 180, 6: 90, 8: 270}


class RotateError(Exception):
    pass


def rotate_file(path: Path, degrees: int) -> None:
    """Rotate `path` clockwise by 90, 180 or 270 degrees, in place. It keeps
    its permissions and modified time, and so its place in a newest-first sort."""
    if degrees % 90 or not 0 < degrees < 360:
        raise RotateError(f"unsupported angle: {degrees}")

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
