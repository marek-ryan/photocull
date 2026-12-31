"""Cut a video to a range without re-encoding it: ffmpeg copies the packets
into a new clip beside the original, which is only ever read.

An mp4 carries an edit list, which says where showing starts and ends, so its
cut is exact to the frame. The packets around it stay in the file, hidden. The
other formats have none: they start on a keyframe and can run a few frames over.
"""

import json
import os
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from contextlib import suppress
from math import ceil
from pathlib import Path
from typing import NamedTuple

from . import media

_MUXERS = {".mp4": "mp4", ".m4v": "mp4", ".mov": "mov", ".3gp": "3gp",
           ".mkv": "matroska", ".webm": "webm", ".avi": "avi"}

_PROBE_SECS = 20
_RUN_SECS = 60
_SLOWEST = 4 << 20        # bytes a second, a tired card in a slow reader
_SPARE = 8 << 20          # bytes left free on top of what a clip needs
_TICK = 0.001             # callers give whole milliseconds, frames fall between them
_CLOSE = 0.002
# ffmpeg seeks this much early in formats it seeks by decode time, when frames
# are stored out of order. Straight at a keyframe it would land on the one before.
_SEEK_LEAD = 0.130434


class TrimError(Exception):
    """The message goes to the status line."""


# ── running ffmpeg ────────────────────────────────────────────────────────────

def run(cmd: list[str], secs: float, cancel: threading.Event | None = None) -> bytes:
    """The output of an ffmpeg or ffprobe call. A failure, a complaint on
    stderr, the time limit or `cancel` ends it with a TrimError. It gets a
    process group, so a wrapper script on PATH ends together with what it runs."""
    tool = cmd[0]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                process_group=0)
    except FileNotFoundError:
        raise TrimError(f"{tool} is not installed") from None
    except OSError as exc:
        raise TrimError(f"{tool} did not start: {exc.strerror}") from exc
    deadline = time.monotonic() + secs
    try:
        while True:
            check(cancel)
            try:
                out, err = proc.communicate(timeout=0.05)
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() > deadline:
                    raise TrimError(f"{tool} took too long") from None
    finally:
        if proc.returncode is None:   # not reaped yet, so the id is still its own
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
    # A source cut short still exits with 0, only stderr tells.
    if proc.returncode or err.strip():
        raise TrimError(_reason(tool, err))
    return out


def check(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise TrimError("canceled")


def _reason(tool: str, err: bytes) -> str:
    text = err.decode(errors="replace").strip()
    if "No space left on device" in text:
        return "the disk is full"
    if "Could not find tag for codec" in text:
        return "this kind of video can't be copied into its own format"
    if tool == "ffprobe":
        return "this video can't be read"
    line = text.splitlines()[0] if text else "failed"
    return f"{tool}: {line if len(line) <= 90 else line[:89] + '…'}"


def time_limit(size: int) -> float:
    return _RUN_SECS + size / _SLOWEST


def need_space(folder: Path, size: float) -> None:
    if shutil.disk_usage(folder).free < size + _SPARE:
        raise TrimError(f"not enough disk space, it needs {(size + _SPARE) / 1e6:,.0f} MB")


def part_file(folder: Path) -> Path:
    """An empty temp file no listing shows, hidden files on or not."""
    fd, name = tempfile.mkstemp(prefix=".photocull-", suffix=".part", dir=folder)
    os.close(fd)
    return Path(name)


# ── reading a video ───────────────────────────────────────────────────────────

class Info(NamedTuple):
    streams: list[dict]   # ffprobe's, cover art and data tracks left out
    start: float          # seconds on the file's own clock
    length: float
    tags: dict

    @property
    def picture(self) -> dict:
        return next(s for s in self.streams if s["codec_type"] == "video")

    @property
    def frame(self) -> float:
        """Seconds a frame shows, on average."""
        top, _, bottom = self.picture.get("avg_frame_rate", "").partition("/")
        try:
            return min(1.0, int(bottom) / int(top))
        except (ValueError, ZeroDivisionError):
            return 1 / 30


def probe(path: Path, cancel: threading.Event | None = None) -> Info:
    out = run(["ffprobe", "-v", "fatal", "-of", "json", "-show_format", "-show_streams",
               f"file:{path}"], _PROBE_SECS, cancel)
    try:
        found = json.loads(out)
        about = found["format"]
        streams = [s for s in found["streams"]
                   if s.get("codec_type") in ("video", "audio", "subtitle")
                   and not s.get("disposition", {}).get("attached_pic")]
        start, length = float(about.get("start_time", 0)), float(about["duration"])
        if about["format_name"].startswith("matroska"):   # counted from 0, not from the start
            length -= max(0.0, start)
        info = Info(streams, start, length, about.get("tags", {}))
        info.picture
    except (KeyError, ValueError, StopIteration):
        raise TrimError("this video can't be read") from None
    return info


class _Frame(NamedTuple):
    at: float
    size: int
    key: bool


def _frames(path: Path, info: Info, lo: float, hi: float,
            cancel: threading.Event | None = None) -> list[_Frame]:
    """The frames from the keyframe at or before `lo` up to `hi`, in the order
    they show. Reads packets only, so it takes no longer in a long file."""
    # A seek to the very start skips a first keyframe that an edit list hides
    since = f"{lo:.6f}" if lo > info.start else ""
    ahead = _reach(info)
    while True:
        # ffprobe stops at the first packet that shows past the end it is given.
        # One that shows before `hi` can still follow, until one decodes past it.
        until = f"{hi + ahead:.6f}" if hi + ahead < info.start + info.length else ""
        out = run(["ffprobe", "-v", "fatal", "-of", "json", "-select_streams", "V:0",
                   "-read_intervals", f"{since}%{until}",
                   "-show_entries", "packet=pts_time,dts_time,size,flags", f"file:{path}"],
                  _PROBE_SECS, cancel)
        packets = json.loads(out).get("packets", ())
        if not until or any(float(p.get("dts_time", "-inf")) >= hi for p in packets):
            break
        ahead *= 4
    found = []
    for packet in packets:
        at = packet.get("pts_time", packet.get("dts_time"))   # avi has gaps in its times
        flags = packet.get("flags", "")
        if at is not None and float(at) < hi and "D" not in flags:   # D: hidden by an edit list
            found.append(_Frame(float(at), int(packet.get("size", 0)), "K" in flags))
    return sorted(found)


def rotation(stream: dict) -> int:
    """Degrees clockwise a video stream is turned to show it. ffprobe counts
    the other way. Raises for a mirrored one."""
    for side in stream.get("side_data_list", ()):
        if "displaymatrix" in side:
            rows = [line.split(":")[1].split() for line in side["displaymatrix"].strip().splitlines()]
            (a, b), (c, d) = (map(int, row[:2]) for row in rows[:2])
            turn = round(side.get("rotation", 0))
            if a * d - b * c <= 0 or turn % 90:
                raise TrimError("it is mirrored or turned at an angle")
            return -turn % 360
    return 0


def _exact(path: Path) -> bool:
    return media.has_header(path.name)


def _reach(info: Info) -> float:
    """How far past a point to read for frames stored out of order."""
    return max(0.5, 4 * info.frame)


def _around(path: Path, info: Info, lo: float, hi: float,
            cancel: threading.Event | None = None) -> list[_Frame]:
    """_frames, with the one on screen at `lo` among them. A seek goes by
    decode time, and after a still stretch that can land past the picture."""
    back = lo
    while True:
        found = _frames(path, info, back, hi, cancel)
        if back <= info.start or any(f.at < lo + _TICK for f in found):
            return found
        back = min(back - _reach(info), info.start + (back - info.start) / 4)


def _landing(path: Path, info: Info, at: float,
             cancel: threading.Event | None = None) -> tuple[_Frame, _Frame]:
    """The frame on screen at `at`, and the one a cut there can start with:
    the same in an mp4, elsewhere the keyframe it hangs on. Where only sound
    plays yet, both are the first frame."""
    frames = (_around(path, info, at, at + _reach(info), cancel)
              or _frames(path, info, at, info.start + info.length, cancel))
    if not frames:
        raise TrimError("the start is past the last frame")
    shown = [f for f in frames if f.at < at + _TICK] or frames[:1]
    keys = shown if _exact(path) else [f for f in shown if f.key]
    return shown[-1], (keys or shown)[-1]


def snap_start(path: Path, ms: int, cancel: threading.Event | None = None) -> int:
    """Where a cut asked to start at `ms` really starts, in ms: the start of
    the frame on screen there, in mkv, webm and avi of the keyframe before it."""
    info = probe(path, cancel)
    _, first = _landing(path, info, info.start + max(0, ms) / 1000, cancel)
    return round((first.at - info.start) * 1000)


# ── cutting ───────────────────────────────────────────────────────────────────

def cut(src: Path, start_ms: int, end_ms: int, *,
        cancel: threading.Event | None = None) -> Path:
    """Write what shows from `start_ms` up to `end_ms` to a new clip beside
    `src`, and return its path. The frame on screen at each end is in it.

    Waits for ffmpeg, so off the GUI thread. Setting `cancel` ends it within a
    moment, with nothing left behind."""
    if src.suffix.lower() not in _MUXERS:
        raise TrimError("this is not a video")
    if start_ms >= end_ms:
        raise TrimError("the start must come before the end")
    if shutil.which("ffmpeg") is None:
        raise TrimError("ffmpeg is not installed")
    tmp = None
    try:
        st = src.stat()
        info = probe(src, cancel)
        span = _plan(src, info, max(0, start_ms) / 1000, end_ms / 1000, cancel)
        need_space(src.parent, st.st_size * min(1.0, span.length / info.length))
        tmp = part_file(src.parent)
        _copy(src, tmp, info, span, time_limit(st.st_size), cancel)
        _check_clip(tmp, src, info, span, cancel)
        if _changed(src, st):
            raise TrimError("the video changed while it was cut")
        os.chmod(tmp, stat.S_IMODE(st.st_mode))
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        check(cancel)
        return _name(tmp, src)
    except FileNotFoundError:
        raise TrimError("the video is gone") from None
    except PermissionError:
        raise TrimError("no permission to write in this folder" if os.access(src, os.R_OK)
                        else "no permission to read the video") from None
    except OSError as exc:
        raise TrimError(exc.strerror or str(exc)) from exc
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass   # the drive went away with it


class _Span(NamedTuple):
    first: _Frame     # the frames the clip shows first and last
    last: _Frame
    end: float        # on the file's own clock, like the frames

    @property
    def length(self) -> float:
        return self.end - self.first.at


def _plan(src: Path, info: Info, start: float, end: float, cancel) -> _Span:
    """Move the asked range onto whole frames."""
    if start >= info.length:
        raise TrimError("the start is past the end of the video")
    start += info.start
    end = info.start + min(end, info.length)
    shown, first = _landing(src, info, start, cancel)
    reach = _reach(info)
    tail = _around(src, info, end - reach, end + reach, cancel)
    later = [f for f in tail if f.at > end - _TICK]
    if later:
        end = later[0].at
    before = [f for f in tail if f.at < end]
    if not before or shown.at >= before[-1].at:
        raise TrimError("the range is too short")
    to_the_end = not later and end > info.start + info.length - info.frame
    if (to_the_end and min(start, first.at) < info.start + info.frame
            and first.at <= _opening(src, info, cancel)):
        raise TrimError("the range is the whole video")
    return _Span(first, before[-1], end)


def _opening(src: Path, info: Info, cancel) -> float:
    return _landing(src, info, info.start, cancel)[0].at


def _copy(src: Path, tmp: Path, info: Info, span: _Span, secs: float, cancel) -> None:
    seek = span.first.at - info.start
    if not _exact(src):
        seek += 1e-6   # a time rounded down would fall to the keyframe before
        if any(s.get("has_b_frames") for s in info.streams):
            seek += _SEEK_LEAD
    length = span.end - info.start - seek
    if length <= 0:
        raise TrimError("the range is too short")
    extra = []
    if _exact(src):
        # The phone's own tags go in as they are. That adds the date a second
        # time, which the next trim could not read, so it is given plainly.
        extra = ["-movflags", "+use_metadata_tags", "-strict", "unofficial"]
        made = info.tags.get("creation_time", "").split(";")[0]
        head = media.head(src)
        if made and "com.android.version" in info.tags and head and head.started is not None:
            # Android stamps the end, so the clip gets one that leaves the start as it was
            made = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(head.started + ceil(span.length)))
        if made:
            extra += ["-metadata", f"creation_time={made}"]
    # Capital V: no cover art. A phone's motion track (0:d) can't be copied.
    run(["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y",
         "-ss", f"{seek:.6f}", "-t", f"{length:.6f}", "-i", f"file:{src}",
         "-map", "0:V", "-map", "0:a?", "-map", "0:s?", "-c", "copy",
         "-map_metadata", "0", "-map_chapters", "0", *extra,
         "-f", _MUXERS[src.suffix.lower()], f"file:{tmp}"], secs, cancel)
    if not tmp.stat().st_size:
        raise TrimError("the clip came out empty")
    if _exact(src):
        try:
            media.clamp(tmp, span.length)
        except ValueError:
            raise TrimError("the clip came out wrong") from None


def _check_clip(tmp: Path, src: Path, info: Info, span: _Span, cancel) -> None:
    """The clip must hold what the range did, or it never gets its name."""
    made = probe(tmp, cancel)
    if _pictures(made) != _pictures(info) or not _sounds_kept(info, made, span):
        raise TrimError("the clip lost a track")
    length, last, reach = span.length, span.last.at - span.first.at, _reach(info)
    opening = _frames(tmp, made, made.start, made.start + reach, cancel)
    if _exact(src):
        closing = _around(tmp, made, last - reach, last + reach, cancel)
        good = (opening and closing
                and abs(opening[0].at) <= _CLOSE and abs(closing[-1].at - last) <= _CLOSE
                # Shorter when the picture stood still at the end: a copy has
                # no next frame to say for how long
                and last < made.length <= length + _CLOSE)
    else:
        over = made.length - length
        key = next((f for f in opening if f.key), None)
        good = (key and key.size == span.first.size
                and -0.1 - 2 * info.frame <= over <= 0.1 + 8 * info.frame)
    if not good:
        raise TrimError("the clip came out wrong")


def _pictures(info: Info) -> list[tuple]:
    return [(s.get("codec_name"), s.get("width"), s.get("height"),
             [side.get("rotation") for side in s.get("side_data_list", ()) if "rotation" in side])
            for s in info.streams if s["codec_type"] == "video"]


def _sounds_kept(info: Info, made: Info, span: _Span) -> bool:
    """Every sound track is still there. One with nothing in the range may be
    missing, an mp4 drops an empty track."""
    left = [s.get("codec_name") for s in made.streams if s["codec_type"] == "audio"]
    for s in info.streams:
        if s["codec_type"] != "audio":
            continue
        if s.get("codec_name") in left:
            left.remove(s["codec_name"])
            continue
        begin = float(s.get("start_time", 0))
        ends = begin + float(s.get("duration", info.length))
        if begin < span.end - 0.1 and ends > span.first.at + 0.1:
            return False
    return True


def _changed(src: Path, st: os.stat_result) -> bool:
    """A source trashed meanwhile is no harm: ffmpeg had it open to the end."""
    try:
        now = src.stat()
    except FileNotFoundError:
        return False
    return (now.st_size, now.st_mtime_ns) != (st.st_size, st.st_mtime_ns)


def _name(tmp: Path, src: Path) -> Path:
    """Give the finished clip the first free name. A name taken since is
    passed over, never written over."""
    n = 1
    while True:
        dst = src.with_name(f"{src.stem}_trim{'' if n == 1 else f'_{n}'}{src.suffix}")
        n += 1
        try:
            _claim(tmp, dst)
            return dst
        except FileExistsError:
            continue


def _claim(tmp: Path, dst: Path) -> None:
    try:
        os.link(tmp, dst)   # fails on a taken name, where a rename would replace it
        return
    except FileExistsError:
        raise
    except OSError:
        pass   # no hard links on a card's exFAT
    os.close(os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    try:
        os.replace(tmp, dst)
    except BaseException:
        dst.unlink(missing_ok=True)
        raise
