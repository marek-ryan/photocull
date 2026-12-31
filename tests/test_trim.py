"""Cuts are proven on decoded frames: each clip's framehash must be the
source's own, over exactly the range asked for."""

import errno
import json
import os
import shutil
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest

from photocull import media, state, trim
from photocull.history import History, Item, OpRecord
from photocull.trim import TrimError, cut, snap_start

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                reason="ffmpeg is not installed")

FFMPEG = shutil.which("ffmpeg")   # the real one, where a test puts a stub before it
X264 = ["-c:v", "libx264", "-bf", "3", "-g", "30", "-pix_fmt", "yuv420p"]
X265 = ["-c:v", "libx265", "-x265-params", "log-level=error:keyint=30:pools=2", "-pix_fmt", "yuv420p"]
PICTURE = ["-f", "lavfi", "-i", "testsrc2=s=160x120:r=30:d=4"]
SOUND = ["-f", "lavfi", "-i", "sine=440:d=4"]


def ffmpeg(*args) -> None:
    subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", "-threads", "2", *map(str, args)],
                   check=True, timeout=60)


RECIPES = {
    "plain.mp4": lambda out: ffmpeg(*PICTURE, *SOUND, *X264, "-c:a", "aac", out),
    "hevc.mp4": lambda out: ffmpeg(*PICTURE, *SOUND, *X265, "-c:a", "aac", out),
    "silent.mp4": lambda out: ffmpeg(*PICTURE, *X264, out),
    "uneven.mp4": lambda out: ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x120:r=60:d=4",
                                     "-vf", "select='mod(n,3)*mod(n,7)'", "-fps_mode", "vfr", *X264, out),
    "still.mp4": lambda out: ffmpeg(*PICTURE, "-vf", "select='lt(n,30)+gte(n,90)'",
                                    "-fps_mode", "vfr", *X264, out),
    "vp9.webm": lambda out: ffmpeg(*PICTURE, *SOUND, "-c:v", "libvpx-vp9", "-deadline", "realtime",
                                   "-cpu-used", "8", "-g", "30", "-c:a", "libopus", out),
    "mjpeg.avi": lambda out: ffmpeg(*PICTURE, "-c:v", "mjpeg", "-pix_fmt", "yuvj420p", out),
}


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """Clips made once and copied into each test's folder."""
    store = tmp_path_factory.mktemp("made")

    def get(name: str) -> Path:
        path = store / name
        if path.exists():
            return path
        if name in RECIPES:
            RECIPES[name](path)
        elif name == "turned.mp4":
            ffmpeg("-display_rotation", "-90", "-i", get("plain.mp4"), "-c", "copy", path)
        elif name == "two_sounds.mp4":
            ffmpeg("-i", get("plain.mp4"), "-map", "0:v", "-map", "0:a", "-map", "0:a", "-c", "copy", path)
        elif name == "late.mkv":   # the picture after the sound, as ffmpeg 8.0 writes every mkv
            ffmpeg("-itsoffset", "0.023", "-i", get("plain.mp4"), "-i", get("plain.mp4"),
                   "-map", "0:v", "-map", "1:a", "-c", "copy", path)
        else:   # the same streams in another container
            ffmpeg("-i", get("plain.mp4"), "-c", "copy", path)
        return path
    return get


@pytest.fixture
def source(made, folder):
    def copy(name: str = "plain.mp4", called: str | None = None) -> Path:
        path = folder / (called or name)
        shutil.copyfile(made(name), path)
        os.utime(path, (1000, 2000))
        return path
    return copy


@pytest.fixture
def ffmpeg_stub(tmp_path, monkeypatch):
    """Runs a line of shell in place of ffmpeg, "$REAL" being the real one and
    "$OUT" the file it writes. ffprobe stays as it is."""
    def put(script: str) -> None:
        folder = tmp_path / "bin"
        folder.mkdir()
        stub = folder / "ffmpeg"
        stub.write_text('#!/bin/bash\nREAL=%s\nOUT="${@: -1}"; OUT="${OUT#file:}"\n%s\n'
                        % (FFMPEG, script))
        stub.chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    return put


def frames(path: Path) -> list[str]:
    out = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-i", f"file:{path}", "-map", "0:v:0",
                          "-fps_mode", "passthrough", "-f", "framehash", "-"],
                         capture_output=True, text=True, check=True, timeout=60).stdout
    return [line.split(",")[-1].strip() for line in out.splitlines() if line[0] != "#"]


def keyframes(path: Path) -> list[int]:
    """When they show, in ms from the start of the file."""
    out = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-of", "json",
         "-show_entries", "packet=pts_time,flags:format=start_time", f"file:{path}"],
        capture_output=True, check=True, timeout=60).stdout)
    start = float(out["format"]["start_time"])
    return [round((float(p["pts_time"]) - start) * 1000) for p in out["packets"] if "K" in p["flags"]]


def names(folder: Path) -> list[str]:
    return sorted(os.listdir(folder))


# ── exact to the frame ────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["plain.mp4", "hevc.mp4"])
@pytest.mark.parametrize("start, end, first, last", [
    (1500, 2700, 45, 80),    # between keyframes, on frame times
    (1516, 2716, 45, 81),    # as the player gives them, halfway through a frame
    (0, 2000, 0, 59),
    (1033, 4000, 31, 119),   # to the end; 33.3 ms frames never fall on whole ms
])
def test_a_clip_shows_exactly_the_frames_of_its_range(source, name, start, end, first, last):
    path = source(name)
    clip = cut(path, start, end)
    assert frames(clip) == frames(path)[first:last + 1]


@pytest.mark.parametrize("name", ["turned.mp4", "silent.mp4", "two_sounds.mp4",
                                  "plain.mov", "plain.m4v", "plain.3gp"])
def test_every_kind_of_mp4_cuts_as_exactly(source, name):
    path = source(name)
    clip = cut(path, 1516, 2716)
    assert frames(clip) == frames(path)[45:82]
    tracks = [s["codec_type"] for s in trim.probe(path).streams]
    assert [s["codec_type"] for s in trim.probe(clip).streams] == tracks


@pytest.mark.parametrize("start, end", [(500, 2500), (1016, 3016), (0, 1700)])
def test_uneven_frame_times_cut_as_exactly(source, start, end):
    path = source("uneven.mp4")
    info = trim.probe(path)
    times = [(f.at - info.start) * 1000 for f in trim._frames(path, info, 0, 9)]
    first = max(i for i, t in enumerate(times) if t < start + 1)
    last = max(i for i, t in enumerate(times) if t <= end - 1)
    assert frames(cut(path, start, end)) == frames(path)[first:last + 1]


def test_two_cuts_that_meet_share_no_frame_and_lose_none(source):
    path = source()
    head, tail = cut(path, 0, 1767), cut(path, 1767, 4000)
    assert frames(head) + frames(tail) == frames(path)


def test_a_cut_of_a_cut_is_exact_too(source):
    path = source()
    clip = cut(path, 1500, 3500)
    assert frames(cut(clip, 0, 1000)) == frames(path)[45:75]
    assert frames(cut(clip, 500, 2000)) == frames(path)[60:105]


def test_the_sound_is_cut_with_the_picture(source, tmp_path):
    clip = cut(source(), 1500, 2700)
    raw = tmp_path / "sound.raw"
    ffmpeg("-i", clip, "-map", "0:a", "-f", "s16le", "-ac", "1", raw)
    assert abs(raw.stat().st_size / 2 / 44100 - 1.2) < 0.03


def test_a_picture_that_stands_still_starts_on_the_frame_on_screen(source):
    path = source("still.mp4")   # frame 29 stays up from 0.97 to 3 s
    assert snap_start(path, 2000) == 967
    assert frames(cut(path, 2000, 3500)) == frames(path)[29:45]
    assert frames(cut(path, 500, 2000)) == frames(path)[15:30]


# ── formats without an edit list ──────────────────────────────────────────────

@pytest.mark.parametrize("name", ["plain.mkv", "late.mkv", "vp9.webm"])
def test_mkv_and_webm_start_on_the_keyframe_before(source, name):
    path = source(name)
    first, key = keyframes(path)[:2]
    assert snap_start(path, 1500) == key
    assert snap_start(path, key) == key
    assert snap_start(path, key - 1) == first
    got, want = frames(cut(path, 1500, key + 1700)), frames(path)[30:81]
    assert got[:len(want)] == want
    assert len(got) - len(want) <= 5


def test_an_mjpeg_avi_starts_on_any_frame(source):
    path = source("mjpeg.avi")
    assert snap_start(path, 1516) == 1500
    assert frames(cut(path, 1516, 2700)) == frames(path)[45:81]


def test_an_mp4_starts_on_the_frame_on_screen(source):
    path = source()
    assert [snap_start(path, ms) for ms in (0, 33, 50, 1499, 1516)] == [0, 33, 33, 1467, 1500]


# ── the new file ──────────────────────────────────────────────────────────────

def test_the_original_is_untouched_and_the_clip_takes_after_it(source, folder):
    path = source("turned.mp4")
    path.chmod(0o640)
    before, st = path.read_bytes(), path.stat()
    clip = cut(path, 1500, 2700)
    assert path.read_bytes() == before
    assert (path.stat().st_mtime_ns, path.stat().st_ino) == (st.st_mtime_ns, st.st_ino)
    assert clip == folder / "turned_trim.mp4"
    assert clip.stat().st_mtime_ns == st.st_mtime_ns
    assert stat.S_IMODE(clip.stat().st_mode) == 0o640
    assert media.head(clip).rotation == media.head(path).rotation == 90
    assert abs(media.head(clip).duration - 1.2) < 0.002
    assert names(folder) == ["turned.mp4", "turned_trim.mp4"]


@pytest.mark.parametrize("ext", [".mp4", ".mov"])
def test_date_place_and_the_phones_tags_survive_two_cuts(made, folder, ext):
    path = folder / f"phone{ext}"
    ffmpeg("-i", made("plain.mp4"), "-c", "copy", "-movflags", "+use_metadata_tags",
           "-metadata", "creation_time=2026-12-01T10:00:00Z", "-metadata", "location=+48.1000+017.1000/",
           "-metadata", "com.android.version=14", path)
    clip = cut(cut(path, 500, 3500), 500, 2200)
    # Android stamps the end, so a shorter clip needs an earlier stamp
    assert media.head(clip).started == media.head(path).started == 1796119200 - 4
    tags = trim.probe(clip).tags
    assert tags["location"] == "+48.1000+017.1000/" and tags["com.android.version"] == "14"


@pytest.mark.parametrize("name", ["a b.mp4", "it's \"it\".mp4", "-dash.mp4", "100%d %s.mp4",
                                  "žltý kôň 日本.mp4", "a:b,c;d$e.mp4", "UP.MP4", os.fsdecode(b"bad\xff.mp4")])
def test_odd_names_are_only_names(source, folder, name):
    path = source(called=name)
    clip = cut(path, 1500, 2700)
    assert clip == folder / f"{path.stem}_trim{path.suffix}"
    assert snap_start(clip, 0) == 0


def test_a_relative_path_with_a_leading_dash_is_no_option(source, folder, monkeypatch):
    source(called="-y.mp4")
    monkeypatch.chdir(folder)
    assert cut(Path("-y.mp4"), 1500, 2700) == Path("-y_trim.mp4")


def test_taken_names_are_passed_over(source, folder):
    path = source()
    (folder / "plain_trim.mp4").write_text("mine")
    (folder / "plain_trim_2.mp4").mkdir()
    (folder / "plain_trim_3.mp4").symlink_to(folder / "nowhere")
    assert cut(path, 1500, 2700).name == "plain_trim_4.mp4"
    assert (folder / "plain_trim.mp4").read_text() == "mine"
    assert (folder / "plain_trim_3.mp4").is_symlink() and not (folder / "nowhere").exists()


def test_a_name_taken_while_it_runs_is_passed_over(source, folder, ffmpeg_stub):
    path = source()
    ffmpeg_stub(f'echo mine > "{folder}/plain_trim.mp4"; exec "$REAL" "$@"')
    assert cut(path, 1500, 2700).name == "plain_trim_2.mp4"
    assert (folder / "plain_trim.mp4").read_text() == "mine\n"


def test_a_card_without_hard_links_gets_the_clip_all_the_same(source, folder, monkeypatch):
    def refuse(*_):
        raise OSError(errno.EPERM, "Operation not permitted")
    monkeypatch.setattr(trim.os, "link", refuse)
    path = source()
    (folder / "plain_trim.mp4").write_text("mine")
    clip = cut(path, 1500, 2700)
    assert clip.name == "plain_trim_2.mp4" and len(frames(clip)) == 36
    assert (folder / "plain_trim.mp4").read_text() == "mine"
    assert names(folder) == ["plain.mp4", "plain_trim.mp4", "plain_trim_2.mp4"]


# ── when it can't be done ─────────────────────────────────────────────────────

@pytest.mark.parametrize("start, end, reason", [
    (2000, 2000, "start must come before"),
    (2000, 1000, "start must come before"),
    (1500, 1533, "too short"),
    (3980, 4000, "too short"),
    (5000, 6000, "past the end"),
    (0, 4000, "whole video"),
    (0, 9000, "whole video"),
])
def test_ranges_that_make_no_clip_are_refused(source, folder, start, end, reason):
    path = source()
    with pytest.raises(TrimError, match=reason):
        cut(path, start, end)
    assert names(folder) == ["plain.mp4"]


def test_two_frames_are_enough(source):
    path = source()
    assert frames(cut(path, 1500, 1567)) == frames(path)[45:47]


def test_a_range_that_snaps_back_to_the_whole_mkv_is_refused(source):
    with pytest.raises(TrimError, match="whole video"):
        cut(source("plain.mkv"), 500, 4100)


def test_without_ffmpeg_it_says_so(source, tmp_path, monkeypatch):
    path = source()
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(TrimError, match="ffmpeg is not installed"):
        cut(path, 1500, 2700)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere")
def test_a_read_only_folder_is_left_as_it_is(source, folder):
    path = source()
    folder.chmod(0o555)
    try:
        with pytest.raises(TrimError, match="no permission to write"):
            cut(path, 1500, 2700)
        assert names(folder) == ["plain.mp4"]
    finally:
        folder.chmod(0o755)


def test_a_full_disk_is_seen_before_it_starts(source, folder, monkeypatch, ffmpeg_stub):
    path = source()
    ffmpeg_stub(f'touch "{folder}/ran"')
    usage = shutil.disk_usage(folder)
    monkeypatch.setattr(trim.shutil, "disk_usage", lambda _: usage._replace(free=1 << 20))
    with pytest.raises(TrimError, match="not enough disk space"):
        cut(path, 1500, 2700)
    assert names(folder) == ["plain.mp4"]


@pytest.mark.parametrize("script, reason", [
    ('echo "No space left on device" >&2; exit 1', "disk is full"),
    ("exit 3", "ffmpeg: failed"),
    ("exit 0", "empty"),
    ('echo junk > "$OUT"', "came out wrong"),
    ('"$REAL" "$@"; echo "corrupt input" >&2', "corrupt input"),
    ('"$REAL" "${@:1:$#-1}" -map -0:a "${@: -1}"', "lost a track"),
    # ffmpeg stops early and says nothing
    ('a=("$@"); for i in "${!a[@]}"; do [ "${a[$i]}" = -t ] && a[$((i+1))]=0.3; done; "$REAL" "${a[@]}"',
     "came out wrong"),
])
def test_a_clip_that_is_not_right_never_gets_a_name(source, folder, ffmpeg_stub, script, reason):
    path = source()
    ffmpeg_stub(script)
    with pytest.raises(TrimError, match=reason):
        cut(path, 1500, 2700)
    assert names(folder) == ["plain.mp4"]


def test_a_cancel_ends_its_ffmpeg_at_once_and_leaves_nothing(source, folder, tmp_path, ffmpeg_stub):
    path, pid = source(), tmp_path / "pid"
    ffmpeg_stub(f'echo half > "$OUT"; echo $$ > "{pid}.new"; mv "{pid}.new" "{pid}"; exec sleep 60')
    other = subprocess.Popen(["sleep", "60"])   # someone else's
    cancel, caught = threading.Event(), []

    def work():
        try:
            cut(path, 1500, 2700, cancel=cancel)
        except TrimError as exc:
            caught.append(str(exc))

    thread = threading.Thread(target=work)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not pid.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        during = [n for n in names(folder) if n != "plain.mp4"]
        cancel.set()
        thread.join(3)
        assert not thread.is_alive() and caught == ["canceled"]
        assert len(during) == 1 and not state.listed_name(during[0])
        assert names(folder) == ["plain.mp4"]
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid.read_text()), 0)
        assert other.poll() is None
    finally:
        cancel.set()
        other.kill()
        other.wait()


def test_a_run_that_hangs_is_given_up(source, folder, monkeypatch, ffmpeg_stub):
    path = source()
    assert trim.time_limit(4 << 30) > 10 * trim.time_limit(1 << 20)
    ffmpeg_stub("exec sleep 60")
    monkeypatch.setattr(trim, "time_limit", lambda size: 0.3)
    with pytest.raises(TrimError, match="took too long"):
        cut(path, 1500, 2700)
    assert names(folder) == ["plain.mp4"]


def test_a_source_that_is_gone_before_ffmpeg_opens_it_leaves_nothing(source, folder, ffmpeg_stub):
    path = source()
    ffmpeg_stub(f'rm "{path}"; exec "$REAL" "$@"')
    with pytest.raises(TrimError):
        cut(path, 1500, 2700)
    assert names(folder) == []
    with pytest.raises(TrimError, match="gone"):
        cut(path, 1500, 2700)


def test_a_source_trashed_once_ffmpeg_has_read_it_still_gives_its_clip(source, made, ffmpeg_stub):
    path = source()
    ffmpeg_stub(f'"$REAL" "$@"; rm "{path}"')
    assert frames(cut(path, 1500, 2700)) == frames(made("plain.mp4"))[45:81]


def test_a_source_written_to_meanwhile_gives_no_clip(source, folder, ffmpeg_stub):
    path = source()
    ffmpeg_stub(f'"$REAL" "$@"; echo more >> "{path}"')
    with pytest.raises(TrimError, match="changed"):
        cut(path, 1500, 2700)
    assert names(folder) == ["plain.mp4"]


def test_a_file_that_is_no_video_is_refused(folder):
    path = folder / "junk.mp4"
    path.write_bytes(b"junk" * 1000)
    with pytest.raises(TrimError, match="can't be read"):
        cut(path, 0, 1000)
    assert names(folder) == ["junk.mp4"]


# ── history ───────────────────────────────────────────────────────────────────

def test_a_trim_on_the_undo_stack_can_be_cut_again(source):
    path, history = source(), History()
    clip = cut(path, 1500, 2700)
    history.push(OpRecord(kind="trim", items=[Item(src=path, dst=clip)], start_ms=1500, end_ms=2700))
    before = frames(clip)
    clip.unlink()
    record = history.pop_undo()
    item = record.items[0]
    assert cut(item.src, record.start_ms, record.end_ms) == item.dst
    assert frames(item.dst) == before
