import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from photocull import media
from photocull.media import Head

from conftest import save_clip, save_photo, scene

STAMPED = 1749973330   # 2025-06-15 07:42:10 UTC, the clock in the "turned" clip's header


@pytest.fixture
def machine_zone(monkeypatch):
    """Sets the zone this machine is in."""
    def set_zone(name: str):
        monkeypatch.setenv("TZ", name)
        time.tzset()
    yield set_zone
    monkeypatch.undo()
    time.tzset()


def recorded(started=None, duration=None, local=None) -> Head:
    return Head(started, duration, 160, 120, 0, True, local)


def box(kind: bytes, content: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(content), kind) + content


def tag(path: Path, tags: dict[bytes, bytes], where: str = "moov", keys: int = 0) -> Path:
    """Writes the key and value tags phones leave into a "turned" clip, in a
    plain box as they do or under udta as ffmpeg does, after `keys` others."""
    names = [b"x"] * keys + list(tags)
    listed = b"".join(box(b"mdta", name) for name in names)
    values = b"".join(box(struct.pack(">I", i), box(b"data", struct.pack(">II", 1, 0) + value))
                      for i, value in enumerate(tags.values(), keys + 1))
    meta = (box(b"hdlr", bytes(8) + b"mdta" + bytes(13))
            + box(b"keys", struct.pack(">II", 0, len(names)) + listed) + box(b"ilst", values))
    added = box(b"meta", meta) if where == "moov" else box(b"udta", box(b"meta", bytes(4) + meta))
    data = path.read_bytes()
    at = data.index(b"moov")
    size = struct.unpack_from(">I", data, at - 4)[0]
    path.write_bytes(data[:at - 4] + struct.pack(">I", size + len(added)) + b"moov"
                     + added + data[at + 4:])
    return path


# ── names ─────────────────────────────────────────────────────────────────────

def test_a_name_is_a_photo_a_video_or_neither():
    for name in ("IMG_1.JPG", "a.b.heic", "x.tif"):
        assert media.is_photo_name(name) and not media.is_video_name(name)
    for name in ("MVI_1.MOV", "a.mp4", "a.m4v", "a.3gp", "a.mkv", "a.webm", "a.avi"):
        assert media.is_video_name(name) and not media.is_photo_name(name)
    assert media.is_media_name("a.jpg") and media.is_media_name("a.mp4")
    for name in ("notes.txt", ".mp4", ".jpg", "mp4", "index.ts", ""):
        assert not media.is_media_name(name)


def test_the_module_needs_neither_qt_nor_the_rest_of_the_app():
    code = ("import sys, photocull.media; "
            "print([m for m in sys.modules if m.startswith(('PyQt6', 'PIL', 'photocull.'))])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=Path(__file__).parent.parent, check=True).stdout
    assert out.strip() == "['photocull.media']"


# ── header ────────────────────────────────────────────────────────────────────

def test_a_header_gives_length_size_and_shot_time(clip):
    assert media.head(clip()) == Head(None, 1.0, 64, 48, 0, True)


def test_a_turned_clip_gives_the_size_as_shown(clip):
    assert media.head(clip("a.MOV", "turned")) == Head(STAMPED, 2.0, 120, 160, 90, True)


def test_a_clip_still_being_copied_is_not_complete(clip):
    path = clip(kind="turned")   # its header comes first, so it reads from early on
    data = path.read_bytes()
    path.write_bytes(data[:len(data) // 2])
    found = media.head(path)
    assert found is not None and found.duration == 2.0 and not found.complete
    path.write_bytes(data[:data.index(b"mdat") - 4])   # not one frame yet
    assert not media.head(path).complete
    path.write_bytes(data)
    assert media.head(path).complete


def test_a_clip_with_its_header_last_has_none_until_the_end(clip):
    path = clip()
    data = path.read_bytes()
    path.write_bytes(data[:-20])
    assert media.head(path) is None
    path.write_bytes(data)
    assert media.head(path).complete


def test_fragments_after_the_header_are_seen(clip):
    path = clip()
    assert not media.head(path).fragmented
    path.write_bytes(path.read_bytes() + box(b"moof", b""))
    assert media.head(path).fragmented and media.head(path).complete


def test_stray_bytes_after_a_whole_clip_do_no_harm(clip):
    path = clip()
    whole = media.head(path)
    path.write_bytes(path.read_bytes() + b"\0\0\0\3junkjunkjunk")
    assert media.head(path) == whole


def test_files_that_are_no_clip_have_no_header(folder, clip):
    empty, text, folder_like = folder / "a.mp4", folder / "b.mp4", folder / "c.mp4"
    empty.touch()
    text.write_text("not a video at all, only text " * 9)
    folder_like.mkdir()
    photo = save_photo(scene(1), folder / "d.jpg")
    for path in (empty, text, folder_like, photo, folder / "gone.mp4", clip("e.mkv")):
        assert media.head(path) is None and media.duration(path) is None


def test_a_damaged_header_never_raises(clip):
    path = clip(kind="turned")
    data = path.read_bytes()
    start = data.index(b"moov")
    for at in range(start, data.index(b"mdat"), 7):
        for junk in (b"\0\0\0\0", b"\xff\xff\xff\xff", b"\0\0\0\1"):
            path.write_bytes(data[:at] + junk + data[at + 4:])
            os.utime(path, ns=(at, int.from_bytes(junk) + 1))   # never the cached one
            found = media.head(path)
            media.shot_local(path, found, None)
            assert found is None or found.width >= 0


@pytest.mark.parametrize("where", ["the file", "the header", "a track"])
def test_a_file_of_countless_tiny_boxes_is_given_up_on(clip, monkeypatch, where):
    path = clip(kind="turned")
    data, tiny = path.read_bytes(), struct.pack(">I4s", 8, b"free") * 200_000
    if where == "the file":
        data = tiny + data
    else:
        at = data.index(b"moov" if where == "the header" else b"trak") + 4
        data = data[:at] + tiny + data[at:]
        for kind in (b"moov", b"trak")[:1 if where == "the header" else 2]:
            size = data.index(kind) - 4
            grown = struct.unpack_from(">I", data, size)[0] + len(tiny)
            data = data[:size] + struct.pack(">I", grown) + data[size + 4:]
    path.write_bytes(data)
    looked = []
    real = media._box
    monkeypatch.setattr(media, "_box", lambda *a: looked.append(1) or real(*a))
    assert media.head(path) is None and len(looked) < 10_000
    looked.clear()
    assert media.head(path) is None and not looked   # and remembered


@pytest.mark.parametrize("made, length", [(0, 0), (5, 0xFFFFFFFF)])
def test_an_unset_clock_or_length_reads_as_unknown(clip, made, length):
    path = clip(kind="turned")
    data = bytearray(path.read_bytes())
    at = data.index(b"mvhd") + 8
    scale = struct.unpack_from(">I", data, at + 8)[0]
    struct.pack_into(">IIII", data, at, made, 0, scale, length)
    path.write_bytes(data)
    found = media.head(path)
    assert (found.started, found.duration) == (None, None) and found.width == 120


def test_a_header_is_read_once_until_the_file_changes(clip, monkeypatch):
    path = clip()
    reads = []
    real = media._find_moov
    monkeypatch.setattr(media, "_find_moov", lambda *a: reads.append(1) or real(*a))
    assert media.duration(path) == media.duration(path) == 1.0
    assert len(reads) == 1
    save_clip(path, "turned")
    assert media.duration(path) == 2.0 and len(reads) == 2


def test_a_file_that_takes_the_name_is_read_even_when_it_looks_the_same(clip, monkeypatch):
    path, other = clip(), clip("other.mp4")
    for p in (path, other):
        os.utime(p, ns=(7, 7))
    media.head(path)
    reads = []
    real = media._find_moov
    monkeypatch.setattr(media, "_find_moov", lambda *a: reads.append(1) or real(*a))
    os.replace(other, path)
    assert media.head(path) and len(reads) == 1


def test_a_failed_read_is_tried_again(clip, monkeypatch):
    path = clip()

    def fail(*_):
        raise OSError("card pulled")

    with monkeypatch.context() as m:
        m.setattr(media, "_find_moov", fail)
        assert media.head(path) is None
    assert media.head(path) is not None


# ── shot time ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "VID_20250614_101500.mp4", "20250614101500.mp4", "20250614_101500.mp4",
    "VID_20250614_101500_01.mp4",
])
def test_a_local_time_in_the_name_is_taken_as_it_is(name):
    head = recorded(STAMPED, 2.0)
    assert media.shot_local(Path(name), head, 540) == 20250614101500
    assert media.shot_local(Path(name), None, None) == 20250614101500
    assert media.shot_utc(Path(name), head) is None


def test_a_pixel_name_is_utc_and_beats_the_header():
    path = Path("PXL_20250614_231500123.mp4")
    assert media.shot_local(path, recorded(STAMPED, 2.0), 120) == 20250615011500
    assert media.shot_local(path, None, -60) == 20250614221500
    assert media.shot_utc(path, None) == 1749942900


def test_the_header_of_a_camera_marks_the_start(clip):
    path = clip(kind="turned")
    assert media.shot_utc(path, media.head(path)) == STAMPED
    assert media.shot_local(path, media.head(path), 60) == 20250615084210


@pytest.mark.parametrize("where", ["moov", "udta"])
def test_android_marks_the_end_so_the_length_comes_off(clip, where):
    path = tag(clip(kind="turned"), {b"com.android.version": b"14"}, where)
    assert media.shot_utc(path, media.head(path)) == STAMPED - 2
    assert media.shot_local(path, media.head(path), 60) == 20250615084208


@pytest.mark.parametrize("where", ["moov", "udta"])
def test_an_iphone_says_the_local_start_itself(clip, where):
    path = tag(clip("IMG_1.MOV", "turned"),
               {b"com.apple.quicktime.make": b"Apple",
                b"com.apple.quicktime.creationdate": b"2025-06-15T16:42:03+0900"}, where)
    head = media.head(path)
    assert head.duration == 2.0 and head.complete
    assert media.shot_local(path, head, 60) == media.shot_local(path, head, None) == 20250615164203
    assert media.shot_utc(path, head) is None   # it needs no offset


@pytest.mark.parametrize("value", [b"", b"\xff\xfe", b"2025-13-99T00:00:00+0200",
                                   b"2025-06-15T01:02:03", b"2025-06-15T01:02:03Z"])
def test_a_start_that_is_no_local_time_is_left_to_the_header(clip, value):
    path = tag(clip(kind="turned"), {b"com.apple.quicktime.creationdate": value})
    assert media.shot_local(path, media.head(path), 0) == 20250615074210


def test_countless_tags_are_given_up_on(clip, monkeypatch):
    path = tag(clip(kind="turned"), {b"com.android.version": b"14"}, keys=100_000)
    looked = []
    real = media._box
    monkeypatch.setattr(media, "_box", lambda *a: looked.append(1) or real(*a))
    assert media.head(path) is None and len(looked) < 10_000


def test_without_an_offset_the_zone_of_the_machine_counts(machine_zone):
    path = Path("clip.mp4")
    machine_zone("Europe/London")
    assert media.shot_local(path, recorded(STAMPED), None) == 20250615084210   # summer time
    winter = STAMPED + 184 * 86400
    assert media.shot_local(path, recorded(winter), None) == 20251216074210
    assert media.shot_local(path, recorded(STAMPED), 0) == 20250615074210


def test_a_clip_that_says_nothing_has_no_shot_time():
    for name in ("VID-20250614-WA0001.mp4", "clip.avi", "20251399999999.mp4", "PXL_20259999_999999.mp4"):
        assert media.shot_local(Path(name), None, None) is None
        assert media.shot_local(Path(name), recorded(None, 3.0), 60) is None


# ── wording ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("seconds, text", [
    (0, "0:00"), (-1, "0:00"), (15.9, "0:15"), (60, "1:00"), (724, "12:04"),
    (3599.9, "59:59"), (3723, "1:02:03"), (0.04, "0:01"), (0.99, "0:01"),
])
def test_a_length_reads_as_a_clock(seconds, text):
    assert media.length_text(seconds) == text


def test_files_are_counted_by_what_they_are():
    photo, video = Path("/p/a.jpg"), Path("/p/b.mp4")
    assert media.counted([]) == "0 images"
    assert media.counted([photo]) == "1 image"
    assert media.counted([photo] * 3, "photo") == "3 photos"
    assert media.counted([video]) == "1 video"
    assert media.counted([video, video]) == "2 videos"
    assert media.counted([photo, video, "c.jpg"], "photo") == "3 files"
