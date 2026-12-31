"""What ffmpeg knows about a video: one picture of it, and its info rows.

Each call runs a process and waits for it, 0.1 to 0.7 s, so off the GUI thread.
"""

import io
import json
import os
import shutil
import signal
import subprocess
from contextlib import suppress
from pathlib import Path

from PIL import Image

from . import exif, media

_TIMEOUT = 10        # seconds; the slowest whole file measured took under one
_POSTER_AT = (1, 0)  # past the shake of pressing record, else the first frame

_CODECS = {"h264": "H.264", "hevc": "HEVC", "mpeg4": "MPEG-4", "mjpeg": "MJPEG", "opus": "Opus"}

_running: set[subprocess.Popen] = set()


def available() -> bool:
    return shutil.which("ffmpeg") is not None


def _output(cmd: list[str]) -> bytes:
    """What a command prints. It gets a process group, so a wrapper script on
    PATH ends together with what it runs."""
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, process_group=0) as proc:
        _running.add(proc)
        try:
            return proc.communicate(timeout=_TIMEOUT)[0]
        finally:
            _running.discard(proc)
            _end(proc)


def _end(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)


def stop() -> None:
    """End what runs now. A poster may still go on to its next try."""
    for proc in list(_running):
        _end(proc)


# ── poster ────────────────────────────────────────────────────────────────────

def poster(path: Path, box: tuple[int, int]) -> Image.Image:
    """The first keyframe a second in, upright, shrunk to fit `box`. Raises
    when there is none to be had."""
    for second in _POSTER_AT:
        raw = _frame(path, box, second)
        if raw:   # a clip whose last keyframe is earlier gives nothing, and no error
            img = Image.open(io.BytesIO(raw))
            img.load()
            return img
    raise ValueError(f"no picture in {path.name}")


def _frame(path: Path, box: tuple[int, int], second: int) -> bytes:
    # Only keyframes are decoded: seeking to the exact frame takes seconds in
    # 4K. PPM since a JPEG would drop the clip's color matrix and shift its colors,
    # in 8 bits since Pillow takes seconds over the 16 a 10-bit clip would get.
    width, height = box
    fit = (f"scale='min({width},iw)':'min({height},ih)'"
           ":force_original_aspect_ratio=decrease:force_divisible_by=2")
    return _output(
        ["ffmpeg", "-nostdin", "-v", "error", "-threads", "2", "-skip_frame", "nokey",
         "-ss", str(second), "-i", f"file:{path}", "-frames:v", "1", "-an", "-sn",
         "-vf", fit, "-c:v", "ppm", "-pix_fmt", "rgb24", "-f", "image2pipe", "-"])


# ── info ──────────────────────────────────────────────────────────────────────

def _probe(path: Path) -> dict:
    """ffprobe's report, empty when it is missing or can't read the file."""
    try:
        found = json.loads(_output(
            ["ffprobe", "-v", "error", "-of", "json", "-show_format", "-show_streams", f"file:{path}"]))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {}


def _number(value) -> float:
    """ffprobe's numbers come as text, a rate as "30000/1001". 0 when unknown."""
    top, _, bottom = str(value).partition("/")
    try:
        return float(top) / float(bottom or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _shown_size(stream: dict) -> tuple[int, int]:
    w, h = int(_number(stream.get("width"))), int(_number(stream.get("height")))
    turned = any(_number(side.get("rotation")) % 180 == 90
                 for side in stream.get("side_data_list", ()))
    return (h, w) if turned else (w, h)


def _codec(stream: dict) -> str:
    name = stream.get("codec_name") or "unknown"
    return _CODECS.get(name, name.upper())


def _rate_text(bits: float) -> str:
    return f"{bits / 1e6:.1f} Mbps" if bits >= 1e6 else f"{bits / 1e3:.0f} kbps"


def _camera(tags: dict) -> str:
    for make, model in (("com.android.manufacturer", "com.android.model"),
                        ("com.apple.quicktime.make", "com.apple.quicktime.model"),
                        ("make", "model")):
        maker, name = (str(tags.get(key, "")).strip() for key in (make, model))
        if name:
            return name if name.startswith(maker) else f"{maker} {name}"
    return ""


def describe(path: Path) -> list[tuple[str, str]]:
    """The info overlay's rows after Size, those that are known. The header
    alone still gives the length, dimensions and date."""
    found, head = _probe(path), media.head(path)
    streams = found.get("streams", [])
    # Sound comes first in some files, and cover art counts as a video stream.
    picture = next((s for s in streams if s.get("codec_type") == "video"
                    and not s.get("disposition", {}).get("attached_pic")), None)
    sound = next((s for s in streams if s.get("codec_type") == "audio"), None)
    about = found.get("format", {})

    rows: list[tuple[str, str]] = []
    length = _number(about.get("duration")) or (head and head.duration)
    if length:
        rows.append(("Length", media.length_text(length)))
    width, height = _shown_size(picture) if picture else (head.width, head.height) if head else (0, 0)
    if width and height:
        rows.append(("Dimensions", f"{width} × {height}"))
    if picture:
        # The average: phones record at a varying rate, and the nominal one is off.
        fps = _number(picture.get("avg_frame_rate"))
        if fps:
            rows.append(("FPS", f"{fps:.0f}"))
        rows.append(("Codec", _codec(picture)))
        rows.append(("Audio", _codec(sound) if sound else "none"))
    bits = _number(about.get("bit_rate"))
    if bits:
        rows.append(("Bitrate", _rate_text(bits)))
    # The sort's own time when it has one: it knows the zone the clip was shot in.
    taken = exif.stamp(path) or media.shot_local(path, head, None)
    if taken:
        s = f"{taken:014d}"
        rows.append(("Date", f"{s[:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}"))
    camera = _camera(about.get("tags", {}))
    if camera:
        rows.append(("Camera", camera))
    return rows
