"""How loud a video is over its length, for the trim bar to draw.

Runs a process and waits for it, about a second for a ten-minute clip, so off
the GUI thread.
"""

import os
import selectors
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import suppress
from math import ceil, log10
from pathlib import Path

from . import trim, video
from .trim import TrimError

BUCKET_MS = 20

_RATE = 8000                               # samples a second, enough to see speech by
_BUCKET = _RATE * BUCKET_MS // 1000        # samples in each channel
_CHUNK = 1 << 16
_POLL = 0.05
_MOST = 24 * 3600 * 1000 // BUCKET_MS      # a broken header can claim centuries
_FLOOR = -50                               # dB under full, about where a phone's hiss is
_FULL = 32124                              # the loudest a mu-law sample gets


def peaks(path: Path, cancel: threading.Event | None = None) -> bytes | None:
    """The loudest moment of every BUCKET_MS from the start of the clip to its
    end, in any channel, 0..255. None without a sound track or without ffmpeg.
    A file cut short is flat from where its sound stops."""
    trim.check(cancel)
    if not video.available():
        return None
    info = trim.probe(path, cancel)
    tracks = [s for s in info.streams if s["codec_type"] == "audio"]
    if not tracks:
        return None
    # The one the player picks: the first marked as default, else the first
    track = max(tracks, key=lambda s: s.get("disposition", {}).get("default", 0))
    size = _BUCKET * max(1, track.get("channels", 1))
    try:
        limit = trim.time_limit(path.stat().st_size)
    except OSError:
        raise TrimError("the video is gone") from None
    count = min(_MOST, max(0, ceil(info.length * 1000 / BUCKET_MS)))
    found, rest = bytearray(), b""
    for data in _sound(path, track["index"], count * BUCKET_MS / 1000, limit, cancel):
        data = rest + data
        whole = len(data) - len(data) % size
        found += _heights(data[:whole], size)
        rest = data[whole:]
    found += _heights(rest, size)
    return bytes(found[:count].ljust(count, b"\0"))


def _height(code: int) -> int:
    # Even steps in dB from the floor up to full scale, the same in every clip:
    # speech shows beside a bang, hiss stays low.
    power, step = divmod(~code & 127, 16)
    peak = (step * 8 + 132 << power) - 132
    if not peak:
        return 0
    return max(0, round(255 * (1 - 20 * log10(peak / _FULL) / _FLOOR)))


_HEIGHTS = bytes(map(_height, range(256)))


def _heights(raw: bytes, size: int) -> bytes:
    # Runs beside the GUI thread, which waits meanwhile. On bytes C does the work.
    heights = raw.translate(_HEIGHTS)
    return bytes(max(heights[i:i + size]) for i in range(0, len(heights), size))


def _sound(path: Path, track: int, secs: float, limit: float,
           cancel: threading.Event | None) -> Iterator[bytes]:
    """A sound track as mu-law, its channels side by side, piece by piece. ffmpeg
    counts from the container's start, and aresample fills what comes late or is
    missing. Without a flush after every packet it comes in fewer, larger pieces."""
    try:
        proc = subprocess.Popen(
            ["ffmpeg", "-nostdin", "-v", "error", "-i", f"file:{path}",
             "-map", f"0:{track}", "-vn", "-sn", "-dn", "-t", f"{secs:.3f}",
             "-af", "aresample=async=1:min_hard_comp=0.02:first_pts=0",
             "-ar", str(_RATE), "-f", "mulaw", "-flush_packets", "0", "-"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            process_group=0)
    except OSError as exc:
        raise TrimError(f"ffmpeg did not start: {exc.strerror}") from exc
    deadline = time.monotonic() + limit

    def check() -> None:
        trim.check(cancel)
        if time.monotonic() > deadline:
            raise TrimError("ffmpeg took too long")

    came = complained = False
    with proc, selectors.DefaultSelector() as pipes:
        try:
            for pipe in (proc.stdout, proc.stderr):
                pipes.register(pipe, selectors.EVENT_READ)
            while pipes.get_map():
                check()
                for key, _ in pipes.select(_POLL):
                    data = os.read(key.fd, _CHUNK)
                    if not data:
                        pipes.unregister(key.fileobj)
                    elif key.fileobj is proc.stderr:
                        complained = True
                    else:
                        came = True
                        yield data
            while proc.returncode is None:
                check()
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(_POLL)
        finally:
            if proc.returncode is None:   # not reaped yet, so the id is still its own
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
    # A few bad packets are no harm. A track with nothing in it is no error either.
    if proc.returncode or (complained and not came):
        raise TrimError("the sound can't be read")
