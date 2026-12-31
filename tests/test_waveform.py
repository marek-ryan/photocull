"""The sound reader behind the trim bar: what is heard must land where it is
heard, whatever the container does with its times."""

import os
import shutil
import subprocess
import threading
import time
import tracemalloc
from pathlib import Path

import pytest

from photocull import trim, waveform
from photocull.trim import TrimError
from photocull.waveform import BUCKET_MS, peaks

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                reason="ffmpeg is not installed")

FFMPEG = shutil.which("ffmpeg")   # the real one, where a test puts a stub before it
PICTURE = ["-f", "lavfi", "-i", "testsrc2=s=64x48:r=30:d=4"]
X264 = ["-c:v", "libx264", "-preset", "ultrafast", "-g", "30", "-pix_fmt", "yuv420p"]
SLACK = 2 * BUCKET_MS + 1   # codecs and ffmpeg versions differ by about a sound frame


def ffmpeg(*args) -> None:
    subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", "-threads", "2", *map(str, args)],
                   check=True, timeout=60)


def sound(expr: str, secs: float = 4) -> list[str]:
    return ["-f", "lavfi", "-i", f"aevalsrc='{expr}':s=44100:d={secs}"]


def beep(start: float, end: float, level: float = 0.5) -> str:
    return f"between(t,{start},{end})*{level}*sin(2*PI*440*t)"


def loud(values: bytes, over: int = 60) -> list[tuple[int, int]]:
    """The stretches above `over`, in ms."""
    found, since = [], None
    for i, value in enumerate(values + b"\0"):
        if value > over and since is None:
            since = i * BUCKET_MS
        elif value <= over and since is not None:
            found.append((since, i * BUCKET_MS))
            since = None
    return found


def near(found: list[tuple[int, int]], *wanted: tuple[int, int]) -> bool:
    return len(found) == len(wanted) and all(
        abs(a - b) <= SLACK for got, want in zip(found, wanted) for a, b in zip(got, want))


def gone(group: int) -> bool:
    """Nothing of a process group is left, once init has reaped it."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.killpg(group, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.01)
    return False


@pytest.fixture(scope="module")
def beeping(tmp_path_factory) -> Path:
    """4 s of picture, a beep from 2.0 to 2.2 s in silence."""
    path = tmp_path_factory.mktemp("made") / "beep.mp4"
    ffmpeg(*PICTURE, *sound(beep(2, 2.2)), *X264, "-c:a", "aac", path)
    return path


@pytest.fixture
def heard(folder):
    """The values of a clip that plays the given sound, stored as it is."""
    def read(expr: str, secs: float = 1) -> bytes:
        path = folder / "heard.mkv"
        ffmpeg(*PICTURE, *sound(expr, secs), *X264, "-c:a", "pcm_s16le", "-t", secs, path)
        return peaks(path)
    return read


@pytest.fixture
def ffmpeg_stub(tmp_path, monkeypatch):
    """Runs a line of shell in place of ffmpeg, "$REAL" being the real one."""
    def put(script: str) -> None:
        folder = tmp_path / "bin"
        folder.mkdir()
        stub = folder / "ffmpeg"
        stub.write_text(f"#!/bin/bash\nREAL={FFMPEG}\n{script}\n")
        stub.chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    return put


# ── in line with the picture ──────────────────────────────────────────────────

@pytest.mark.parametrize("ext", ["mp4", "mov", "mkv", "avi"])
def test_a_beep_in_silence_lands_where_it_is_heard(beeping, folder, ext):
    path = folder / f"beep.{ext}"
    ffmpeg("-i", beeping, "-c", "copy", path)
    values = peaks(path)
    assert near(loud(values), (2000, 2200))
    assert max(values[:95]) == max(values[-80:]) == 0


@pytest.mark.parametrize("ext", ["mp4", "mkv"])
def test_sound_that_starts_late_shows_late(beeping, folder, ext):
    path = folder / f"late.{ext}"
    ffmpeg("-i", beeping, "-itsoffset", "1", "-i", beeping,
           "-map", "0:v", "-map", "1:a", "-c", "copy", path)
    assert near(loud(peaks(path)), (3000, 3200))


def test_the_clock_starts_where_the_container_does(beeping, folder):
    path = folder / "from5.mkv"
    ffmpeg("-i", beeping, "-itsoffset", "1", "-i", beeping, "-map", "0:v", "-map", "1:a",
           "-c", "copy", "-output_ts_offset", "5", path)
    assert abs(trim.probe(path).start - 5) < 0.1
    assert near(loud(peaks(path)), (3000, 3200))


def test_sound_that_starts_before_the_picture_counts_from_its_own_start(beeping, folder):
    path = folder / "early.mkv"
    ffmpeg("-itsoffset", "1", "-i", beeping, "-i", beeping,
           "-map", "0:v", "-map", "1:a", "-c", "copy", path)
    assert near(loud(peaks(path)), (2000, 2200))


@pytest.mark.parametrize("until", [1.09, 2])
def test_a_gap_moves_nothing_after_it(folder, until):
    whole, path = folder / "whole.mkv", folder / "gap.mkv"
    ffmpeg(*PICTURE, *sound(f"{beep(0.5, 0.7)}+{beep(3, 3.2)}"), *X264, "-c:a", "aac", whole)
    ffmpeg("-i", whole, "-c", "copy", "-bsf:a", f"noise=drop='between(pts*tb,1,{until})'", path)
    assert near(loud(peaks(path)), (500, 700), (3000, 3200))


def test_a_trimmed_clip_shows_the_sound_of_its_range(beeping, folder):
    path = folder / "beep.mp4"
    shutil.copyfile(beeping, path)
    values = peaks(trim.cut(path, 1500, 3500))
    assert near(loud(values), (500, 700)) and abs(len(values) - 100) <= 1


@pytest.mark.parametrize("secs", [1, 6])
def test_the_values_run_as_long_as_the_clip(folder, secs):
    path = folder / "uneven.mp4"
    ffmpeg(*PICTURE, *sound(beep(0, 9), secs), *X264, "-c:a", "aac", path)
    values = peaks(path)
    assert abs(len(values) - max(4, secs) * 1000 / BUCKET_MS) <= 2
    assert near(loud(values), (0, secs * 1000))


@pytest.mark.parametrize("ext, flags, wanted", [
    ("mkv", ["default", "0"], (1000, 1200)),
    ("mkv", ["0", "default"], (3000, 3200)),
    ("mp4", ["0", "default"], (3000, 3200)),
    ("mkv", ["default", "default"], (1000, 1200)),
    ("mkv", ["0", "0"], (1000, 1200)),
])
def test_of_two_sound_tracks_the_one_that_plays_is_read(folder, ext, flags, wanted):
    path = folder / f"two.{ext}"
    ffmpeg(*PICTURE, *sound(beep(1, 1.2)), *sound(beep(3, 3.2)), "-map", "0", "-map", "1",
           "-map", "2", *X264, "-c:a", "aac", "-disposition:a:0", flags[0],
           "-disposition:a:1", flags[1],
           *(["-default_mode", "passthrough"] if ext == "mkv" else []), path)
    sounds = [s for s in trim.probe(path).streams if s["codec_type"] == "audio"]
    assert [s["disposition"]["default"] for s in sounds] == [f == "default" for f in flags]
    assert near(loud(peaks(path)), wanted)


# ── how high ──────────────────────────────────────────────────────────────────

def test_quiet_speech_shows_beside_a_bang(heard):
    values = heard(f"{beep(0.2, 0.4, 0.03)}+{beep(0.6, 0.8, 1)}")
    assert 50 < max(values[:25]) < 130
    assert max(values[25:]) >= 250


def test_silence_is_flat_and_hiss_stays_low(heard):
    assert not any(heard("0"))
    assert not any(heard("0.002*(2*random(0)-1)"))
    assert max(heard("0.01*(2*random(0)-1)")) < 60


@pytest.mark.parametrize("left, right", [("{}", "-1*{}"), ("0", "{}"), ("{}", "0")])
def test_the_loudest_channel_counts(heard, left, right):
    one = beep(0.4, 0.6, 0.9)
    values = heard(f"{left.format(one)}|{right.format(one)}")
    assert near(loud(values), (400, 600))
    assert abs(max(values) - max(heard(one))) <= 1


def test_the_deepest_sample_counts_as_full(heard):
    assert max(heard("-1")) == 255


# ── when there is nothing to read ─────────────────────────────────────────────

def test_a_clip_without_sound_gives_none(clip):
    assert peaks(clip()) is None


def test_without_ffmpeg_there_is_none(clip, tmp_path, monkeypatch):
    path = clip(kind="turned")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert peaks(path) is None


def test_a_sound_track_with_nothing_in_it_is_flat(folder):
    whole, path = folder / "whole.mkv", folder / "empty.mkv"
    ffmpeg(*PICTURE, *sound(beep(0, 1), 1), *X264, "-c:a", "aac", whole)
    ffmpeg("-ss", "2.5", "-i", whole, "-map", "0", "-c", "copy", path)
    values = peaks(path)
    assert values and not any(values)


def test_a_file_that_is_no_video_says_so(folder):
    path = folder / "junk.mp4"
    path.write_bytes(b"junk" * 1000)
    with pytest.raises(TrimError, match="can't be read"):
        peaks(path)


def test_a_file_that_is_gone_says_so(folder):
    with pytest.raises(TrimError, match="can't be read"):
        peaks(folder / "gone.mp4")


@pytest.mark.parametrize("keep, junk", [(0, True), (0.01, False)])
def test_a_header_without_its_sound_says_so(beeping, folder, keep, junk):
    path = folder / "broken.mp4"
    ffmpeg("-i", beeping, "-c", "copy", "-movflags", "+faststart", path)
    whole = path.read_bytes()
    body = whole.index(b"mdat") + 4
    size = len(whole) - body
    path.write_bytes(whole[:body + int(size * keep)] + (b"\xa5" * size if junk else b""))
    with pytest.raises(TrimError, match="the sound can't be read"):
        peaks(path)


def test_a_file_cut_short_shows_the_sound_it_has(folder):
    whole, path = folder / "whole.mkv", folder / "short.mkv"
    ffmpeg(*PICTURE, *sound(beep(0, 4)), *X264, "-c:a", "aac", whole)
    path.write_bytes(whole.read_bytes()[:whole.stat().st_size // 2])
    values = peaks(path)
    assert loud(values)[0][0] <= SLACK and not any(values[-20:])


@pytest.mark.parametrize("name", ["a b.mp4", "it's \"it\".mp4", "-dash.mp4", "100%d %s.mp4",
                                  "žltý kôň 日本.mp4", "a:b,c;d$e.mp4", os.fsdecode(b"bad\xff.mp4")])
def test_odd_names_are_only_names(beeping, folder, monkeypatch, name):
    shutil.copyfile(beeping, folder / name)
    monkeypatch.chdir(folder)
    assert near(loud(peaks(Path(name))), (2000, 2200))


# ── ending it ─────────────────────────────────────────────────────────────────

def test_a_cancel_set_before_it_starts_runs_nothing(beeping, monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **_: pytest.fail(f"ran {cmd[0]}"))
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(TrimError, match="canceled"):
        peaks(beeping, cancel)


@pytest.mark.parametrize("script", [
    "exec sleep 60",                         # says nothing
    "sleep 60",                              # behind a wrapper
    "exec cat /dev/zero",                    # never stops talking
    "exec >&- 2>&-; exec sleep 60",          # done talking, never ends
])
def test_a_cancel_ends_its_ffmpeg_soon(beeping, tmp_path, ffmpeg_stub, script):
    pid = tmp_path / "pid"
    ffmpeg_stub(f'echo $$ > "{pid}.new"; mv "{pid}.new" "{pid}"; {script}')
    cancel, caught = threading.Event(), []

    def work():
        try:
            peaks(beeping, cancel)
        except TrimError as exc:
            caught.append(str(exc))

    thread = threading.Thread(target=work)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not pid.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        asked = time.monotonic()
        cancel.set()
        thread.join(5)
        assert time.monotonic() - asked < 1
        assert not thread.is_alive() and caught == ["canceled"]
        assert gone(int(pid.read_text()))
    finally:
        cancel.set()


def test_a_run_that_hangs_is_given_up(beeping, monkeypatch, ffmpeg_stub):
    ffmpeg_stub("exec sleep 60")
    monkeypatch.setattr(trim, "time_limit", lambda size: 0.3)
    with pytest.raises(TrimError, match="took too long"):
        peaks(beeping)


def test_many_complaints_do_not_block_it(beeping, ffmpeg_stub):
    ffmpeg_stub('head -c 1000000 /dev/zero >&2; exec "$REAL" "$@"')
    assert near(loud(peaks(beeping)), (2000, 2200))


def test_reading_leaves_python_to_the_window(beeping, ffmpeg_stub):
    """The GUI thread can't run while this one does: ten minutes cost less than
    a loop that only counts the samples."""
    samples = 600 * waveform._RATE
    ffmpeg_stub(f"yes | head -c {samples}")

    def cost(work) -> float:
        since = time.thread_time()
        work()
        return time.thread_time() - since

    def loop():
        for i in range(samples):
            i * 3

    assert min(cost(lambda: peaks(beeping)) for _ in range(3)) < min(cost(loop) for _ in range(3))


def test_a_long_clip_is_read_piece_by_piece(beeping, monkeypatch, ffmpeg_stub):
    size = 1800 * waveform._RATE
    ffmpeg_stub(f"exec head -c {size} /dev/zero")
    info = trim.probe(beeping)._replace(length=1800.0)
    monkeypatch.setattr(trim, "probe", lambda *_: info)
    tracemalloc.start()
    try:
        values = peaks(beeping)
        most = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert values == b"\xff" * (1800 * 1000 // BUCKET_MS)
    assert most < 4 << 20 < size


def test_a_header_that_claims_centuries_costs_no_memory(beeping, monkeypatch):
    info = trim.probe(beeping)._replace(length=1e10)
    monkeypatch.setattr(trim, "probe", lambda *_: info)
    assert len(peaks(beeping)) == 24 * 3600 * 1000 // BUCKET_MS
