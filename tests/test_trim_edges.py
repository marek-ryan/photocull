"""Clips that are cut wrong when their packets are taken at face value, broken
headers, and a cancel that must reach everything a turn or a look-up waits for."""

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

import pytest

from photocull import media, rotate, trim
from photocull.rotate import RotateError, rotate_file
from photocull.trim import TrimError
from test_trim import keyframes

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(not (FFMPEG and shutil.which("ffprobe")), reason="ffmpeg is not installed")

X264 = ["-c:v", "libx264", "-bf", "3", "-pix_fmt", "yuv420p"]


def ffmpeg(*args) -> bytes:
    return subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", "-threads", "2", *map(str, args)],
                          capture_output=True, check=True, timeout=60).stdout


def pictures(path: Path) -> list[tuple[float, str]]:
    """When each decoded frame shows, in ms, and its hash."""
    lines = ffmpeg("-i", path, "-map", "0:v:0", "-fps_mode", "passthrough", "-enc_time_base", "1:90000",
                   "-f", "framehash", "-").decode().splitlines()
    rows = [line.split(",") for line in lines if line[0] != "#"]
    return [(int(row[2]) / 90, row[-1].strip()) for row in rows]


def wanted(path: Path, start: int, end: int) -> list[str]:
    """The frames on screen from `start` to `end`, the one at each included."""
    found = pictures(path)
    first = max(i for i, (at, _) in enumerate(found) if at < start + 1)
    return [frame for at, frame in found[first:] if at <= end - 1]


# ── uneven frame times, stored out of order ───────────────────────────────────

@pytest.fixture(scope="module")
def screen(tmp_path_factory) -> Path:
    """A second at 30 fps, then a frame every two seconds, and again from 6 s,
    as a screen recorder writes when nothing moves."""
    path = tmp_path_factory.mktemp("made") / "screen.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x120:r=30:d=8",
           "-vf", "select='lt(mod(t,6),1)+eq(mod(n,60),0)'", "-fps_mode", "passthrough", *X264, path)
    return path


@needs_ffmpeg
@pytest.mark.parametrize("start, end", [
    (968, 6002),    # from the last frame of the burst
    (2001, 6035),   # from one that stands still, stored after a much later one
    (3000, 6500),
    (934, 2002),    # to one
    (968, 4002),
    (500, 3000),    # to a point where one is on screen
    (0, 968),
])
def test_a_still_stretch_loses_no_frame_and_adds_none(screen, folder, start, end):
    path = shutil.copy(screen, folder / "a.mp4")
    clip = trim.cut(path, start, end)
    assert [frame for _, frame in pictures(clip)] == wanted(path, start, end)


@needs_ffmpeg
def test_a_start_in_a_still_stretch_is_the_frame_on_screen(screen):
    assert [trim.snap_start(screen, ms) for ms in (968, 1900, 2001, 3999, 4001, 5999)] == [
        967, 967, 2000, 2000, 4000, 4000]


# ── sound that starts late ────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def plain(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("made") / "plain.mp4"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x120:r=30:d=3", "-f", "lavfi", "-i", "sine=440:r=48000:d=3",
           *X264, "-g", "30", "-c:a", "aac", path)
    return path


@needs_ffmpeg
@pytest.mark.parametrize("late", [0.03, 0.05, 0.2])
def test_sound_that_starts_late_ends_with_the_picture(plain, folder, late):
    path = folder / "late.mp4"
    ffmpeg("-i", plain, "-itsoffset", late, "-i", plain, "-map", "0:v", "-map", "1:a", "-c", "copy", path)
    for end in (669, 2002):
        clip = trim.cut(path, 0, end)
        want = wanted(path, 0, end)
        assert [frame for _, frame in pictures(clip)] == want
        made = trim.probe(clip)
        assert abs(made.length - len(want) / 30) < 0.002
        sound = made.streams[1]
        assert abs(float(sound["start_time"]) - late) < 0.025   # give or take a packet, 21 ms
        heard = len(ffmpeg("-i", clip, "-map", "0:a", "-f", "s16le", "-")) / 2 / 48000
        assert abs(float(sound["start_time"]) + heard - made.length) < 0.025


# ── too short for an mkv ──────────────────────────────────────────────────────

@needs_ffmpeg
@pytest.mark.parametrize("nth, after", [(0, 0), (1, 10)])
def test_an_end_right_after_the_keyframe_of_an_mkv_is_too_short(plain, folder, nth, after):
    path = folder / "a.mkv"
    ffmpeg("-i", plain, "-c", "copy", path)
    key = keyframes(path)[nth]
    with pytest.raises(TrimError, match="^the range is too short$"):
        trim.cut(path, key + after, key + 60)
    assert os.listdir(folder) == ["a.mkv"]


# ── boxes too short for what they should hold ─────────────────────────────────

def shorten(path: Path, kind: bytes, length: int) -> bytes:
    """Cut the first box of a kind to `length` bytes, the rest made a free box."""
    data = bytearray(path.read_bytes())
    at = data.index(kind) - 4
    size = int.from_bytes(data[at:at + 4])
    data[at:at + 4] = (8 + length).to_bytes(4)
    rest = at + 8 + length
    data[rest:rest + 8] = (size - 8 - length).to_bytes(4) + b"free"
    path.write_bytes(data)
    return bytes(data)


def test_a_track_header_too_short_for_its_matrix_is_not_turned(clip, folder):
    path = clip()
    before = shorten(path, b"tkhd", 60)
    with pytest.raises(ValueError, match="broken header"):
        media.turn(path, 90)
    with pytest.raises(RotateError, match="damaged"):
        rotate_file(path, 90)
    assert path.read_bytes() == before and os.listdir(folder) == [path.name]


@pytest.mark.parametrize("kind, length", [(b"mvhd", 16), (b"tkhd", 20), (b"elst", 8), (b"elst", 4)])
def test_a_clip_with_a_box_too_short_is_not_clamped(clip, kind, length):
    path = clip()
    before = shorten(path, kind, length)
    with pytest.raises(ValueError, match="broken header"):
        media.clamp(path, 0.5)
    assert path.read_bytes() == before


def test_a_clip_without_its_main_header_is_not_clamped(clip):
    path = clip()
    path.write_bytes(path.read_bytes().replace(b"mvhd", b"free"))
    with pytest.raises(ValueError, match="broken header"):
        media.clamp(path, 0.5)


# ── canceling ─────────────────────────────────────────────────────────────────

class After(threading.Event):
    """Set from the nth look on."""

    def __init__(self, looks: int):
        super().__init__()
        self.looks = looks

    def is_set(self) -> bool:
        self.looks -= 1
        return self.looks < 0


def test_a_cancel_ends_the_plain_copy_halfway(clip, folder, monkeypatch):
    path = clip()
    before, st = path.read_bytes(), path.stat()
    monkeypatch.setattr(rotate, "_clone", lambda *_: False)
    monkeypatch.setattr(rotate, "_CHUNK", 1000)
    monkeypatch.setattr(media, "turn", lambda *_: pytest.fail("copied to the end"))
    with pytest.raises(RotateError, match="^canceled$"):
        rotate_file(path, 90, After(2))
    assert path.read_bytes() == before and path.stat() == st
    assert os.listdir(folder) == [path.name]


def test_the_swap_is_the_point_of_no_return(clip, folder, monkeypatch):
    path, cancel = clip(), threading.Event()
    before, turn, swap = path.read_bytes(), media.turn, rotate._swap_in
    monkeypatch.setattr(media, "turn", lambda *a: (turn(*a), cancel.set()))
    with pytest.raises(RotateError, match="^canceled$"):
        rotate_file(path, 90, cancel)
    assert path.read_bytes() == before and os.listdir(folder) == [path.name]
    cancel.clear()
    monkeypatch.setattr(media, "turn", turn)
    monkeypatch.setattr(rotate, "_swap_in", lambda *a: (cancel.set(), swap(*a)))
    rotate_file(path, 90, cancel)
    assert media.head(path).rotation == 90


@pytest.fixture
def wrapper(tmp_path, monkeypatch):
    """Puts a script in place of a tool, that leaves the work to a child as a
    wrapper on PATH does. Returns where the child's id goes."""
    def put(tool: str, last: str = "wait") -> Path:
        folder, pid = tmp_path / "bin", tmp_path / "pid"
        folder.mkdir()
        script = folder / tool
        script.write_text(f'#!/bin/bash\nsleep 6 &\necho $! > "{pid}.new"\nmv "{pid}.new" "{pid}"\n{last}\n')
        script.chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
        return pid
    return put


def gone(pid: int, secs: float = 2) -> bool:
    deadline = time.monotonic() + secs
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.01)
    return False


def canceled(work, pid: Path) -> Exception:
    """What `work(cancel)` raises once its child runs and the cancel is set.
    It must be back well before the child would end by itself."""
    cancel, caught = threading.Event(), []

    def run():
        try:
            work(cancel)
        except Exception as exc:
            caught.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    deadline = time.monotonic() + 20
    while not pid.exists() and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    cancel.set()
    thread.join(2)
    late = thread.is_alive()
    thread.join()
    assert not late and gone(int(pid.read_text()))
    return caught[0]


@pytest.mark.parametrize("last", ["wait", "exit 0"])   # the wrapper still there, or gone ahead
def test_a_cancel_ends_a_wrapper_and_its_child(wrapper, last):
    pid = wrapper("ffmpeg", last)
    assert str(canceled(lambda cancel: trim.run(["ffmpeg"], 60, cancel), pid)) == "canceled"


def test_a_cancel_reaches_the_look_up_of_a_keyframe(wrapper, folder):
    pid = wrapper("ffprobe")
    exc = canceled(lambda cancel: trim.snap_start(folder / "a.mkv", 500, cancel), pid)
    assert isinstance(exc, TrimError) and str(exc) == "canceled"


@needs_ffmpeg
def test_a_cancel_reaches_the_turn_of_an_mkv(wrapper, plain, folder):
    path = folder / "a.mkv"
    ffmpeg("-i", plain, "-c", "copy", path)
    before, pid = path.read_bytes(), wrapper("ffmpeg")
    exc = canceled(lambda cancel: rotate_file(path, 90, cancel), pid)
    assert isinstance(exc, RotateError) and str(exc) == "canceled"
    assert path.read_bytes() == before and os.listdir(folder) == ["a.mkv"]
