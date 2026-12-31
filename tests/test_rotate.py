import os
import shutil
import stat
import struct
import subprocess

import pytest
from PIL import Image

from photocull import browser, loader, media, rotate, similar, trim
from photocull.rotate import RotateError, rotate_file

from conftest import ORIENTATION, save_photo, scene


def orientation(path) -> int:
    with Image.open(path) as img:
        return int(img.getexif().get(ORIENTATION, 1))


def size(path) -> tuple[int, int]:
    with Image.open(path) as img:
        return img.size


def test_a_png_turns_a_quarter(folder):
    path = save_photo(scene(1, (300, 200)), folder / "wide.png")
    rotate_file(path, 90)
    assert size(path) == (200, 300)


@pytest.mark.parametrize("name", ["wide.png", "wide.jpg"])
def test_a_rotated_photo_keeps_its_modified_time_and_permissions(folder, name):
    path = save_photo(scene(3, (300, 200)), folder / name)
    os.chmod(path, 0o644)
    os.utime(path, (1000, 2000))
    before = path.stat()
    rotate_file(path, 90)
    after = path.stat()
    assert size(path) == (200, 300)
    assert after.st_size != before.st_size
    assert after.st_mtime_ns == before.st_mtime_ns
    assert stat.S_IMODE(after.st_mode) == 0o644


def test_a_rotation_of_the_same_size_moves_the_time_a_hair(folder, monkeypatch):
    # Tagged a quarter turn and turned back: only the tag changes, so the size
    # stays, and a sync tool or cache that goes by size and mtime needs the nudge
    monkeypatch.setattr(rotate.shutil, "which", lambda _: "jpegtran")
    path = save_photo(scene(5, (320, 240)), folder / "tagged.jpg", orientation=6)
    os.utime(path, (1000, 2000))
    before = path.stat()
    thumb, entry = loader._disk_key(path), similar._stat(path)
    assert browser._pixel_size(path, before.st_mtime_ns, before.st_size) == "240 × 320"
    rotate_file(path, 270)
    after = path.stat()
    assert after.st_size == before.st_size
    assert after.st_mtime_ns - before.st_mtime_ns in rotate._NUDGES_NS
    assert loader._disk_key(path) != thumb
    assert similar._stat(path) != entry
    assert browser._pixel_size(path, after.st_mtime_ns, after.st_size) == "320 × 240"


def test_a_resized_rotation_refreshes_the_pixel_size(folder):
    path = save_photo(scene(4, (300, 200)), folder / "wide.png")
    before = path.stat()
    assert browser._pixel_size(path, before.st_mtime_ns, before.st_size) == "300 × 200"
    rotate_file(path, 90)
    after = path.stat()
    assert after.st_mtime_ns == before.st_mtime_ns
    assert browser._pixel_size(path, after.st_mtime_ns, after.st_size) == "200 × 300"


def test_exif_orientation_is_folded_into_the_pixels(folder):
    # Stored landscape, tagged "rotate 90 CW to display": it shows as portrait.
    path = save_photo(scene(2, (320, 240)), folder / "tagged.jpg", orientation=6)
    rotate_file(path, 90)
    # One more quarter turn from how it displayed: landscape again, tag reset.
    assert size(path) == (320, 240)
    assert orientation(path) == 1


def test_the_orientation_tag_is_found_and_reset_in_place(folder):
    path = save_photo(scene(3), folder / "tagged.jpg", orientation=8)
    data = path.read_bytes()
    offset, order = rotate._orientation_offset(data)
    assert int.from_bytes(data[offset:offset + 2], order) == 8
    cleared = rotate._clear_orientation(data)
    assert len(cleared) == len(data)
    assert int.from_bytes(cleared[offset:offset + 2], order) == 1


def test_a_file_without_exif_has_no_tag_to_find(folder):
    path = folder / "bare.jpg"
    scene(4).save(path, "JPEG")
    assert rotate._orientation_offset(path.read_bytes()) is None


@pytest.mark.parametrize("degrees", [0, 45, 360])
def test_only_quarter_turns_are_accepted(folder, degrees):
    path = save_photo(scene(5), folder / "x.png")
    with pytest.raises(RotateError):
        rotate_file(path, degrees)


# ── videos ────────────────────────────────────────────────────────────────────

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="ffmpeg is not installed")
QUARTERS = [(1, 0, 0, 1), (0, 1, -1, 0), (-1, 0, 0, -1), (0, -1, 1, 0)]


def ffmpeg(*args) -> bytes:
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)],
                          check=True, capture_output=True, timeout=60).stdout


def matrix_at(path) -> int:
    """Where the display matrix of the checked-in clips' only video track is."""
    data = path.read_bytes()
    tkhds = [i + 4 for i in range(len(data)) if data[i:i + 4] == b"tkhd"]
    return next(at + (52 if data[at] == 1 else 40) for at in tkhds
                if any(data[at + (88 if data[at] == 1 else 76):][:8]))   # sound has no size


def set_matrix(path, a, b, c, d, x=0, y=0) -> None:
    data = bytearray(path.read_bytes())
    one = 1 << 16
    struct.pack_into(">9i", data, matrix_at(path),
                     a * one, b * one, 0, c * one, d * one, 0, x * one, y * one, 1 << 30)
    path.write_bytes(data)


@pytest.mark.parametrize("name", ["a.mp4", "a.mov", "a.m4v", "a.3gp", "A.MP4"])
@pytest.mark.parametrize("kind, upright", [("silent", 0), ("turned", 90)])
def test_a_video_turns_in_its_header_and_back_to_the_same_bytes(clip, name, kind, upright):
    path = clip(name, kind)
    before, at = path.read_bytes(), matrix_at(path)
    size = media.head(path).width, media.head(path).height
    assert media.head(path).rotation == upright
    rotate_file(path, 90)
    head, after = media.head(path), path.read_bytes()
    assert head.rotation == upright + 90 and (head.height, head.width) == size
    assert after[:at] == before[:at] and after[at + 36:] == before[at + 36:]
    rotate_file(path, 270)
    assert path.read_bytes() == before
    for degrees in (180, 90, 90):
        rotate_file(path, degrees)
    assert path.read_bytes() == before


@pytest.mark.parametrize("start", [1, 2, 3])
def test_a_clip_that_shifts_its_turned_picture_keeps_doing_so(clip, start):
    # As an iPhone writes it: the picture is moved back to the corner
    path = clip("phone.mov", "silent")   # 64 x 48
    data = bytearray(path.read_bytes().replace(b"Lavf", b"none"))
    data[8:12] = b"qt  "
    path.write_bytes(data)
    shifts = [(0, 0), (48, 0), (64, 48), (0, 64)]
    set_matrix(path, *QUARTERS[start], *shifts[start])
    before = path.read_bytes()
    for step in range(1, 4):
        rotate_file(path, 90)
        x, y = struct.unpack_from(">ii", path.read_bytes(), matrix_at(path) + 24)
        assert (x >> 16, y >> 16) == shifts[(start + step) % 4]
    rotate_file(path, 90)
    assert path.read_bytes() == before


def test_a_turned_video_keeps_its_permissions_and_moves_its_time_a_hair(clip, folder):
    path = clip()
    path.chmod(0o640)
    os.utime(path, (1000, 2000))
    rotate_file(path, 90)
    after = path.stat()
    assert stat.S_IMODE(after.st_mode) == 0o640
    assert after.st_mtime_ns - 2000 * 10 ** 9 in rotate._NUDGES_NS
    assert os.listdir(folder) == ["clip.mp4"]


@pytest.mark.parametrize("matrix", [(-1, 0, 0, 1), (1, 0, 0, -1), (2, 0, 0, 2), (1, 1, -1, 1), (1, 0, 0, 1, 5, 0)])
def test_a_mirrored_or_odd_video_is_left_alone(clip, folder, matrix):
    path = clip()
    set_matrix(path, *matrix)
    before, st = path.read_bytes(), path.stat()
    with pytest.raises(RotateError, match="mirrored"):
        rotate_file(path, 90)
    assert path.read_bytes() == before and path.stat().st_mtime_ns == st.st_mtime_ns
    assert os.listdir(folder) == ["clip.mp4"]


def test_a_video_still_being_copied_is_left_alone(clip, folder):
    path = clip("a.mp4", "turned")   # header first, so it reads before it is all here
    path.write_bytes(path.read_bytes()[:-500])
    with pytest.raises(RotateError, match="still being copied"):
        rotate_file(path, 90)
    assert os.listdir(folder) == ["a.mp4"]


@pytest.mark.parametrize("kind", [b"mvex", b"moof"])
def test_a_video_in_fragments_is_left_alone(clip, folder, kind):
    path = clip()   # its header comes last, so a box added there shifts no frames
    data, box = path.read_bytes(), struct.pack(">I4s", 8, kind)
    if kind == b"mvex":
        at = data.index(b"moov") - 4
        box = struct.pack(">I", len(data) - at + 8) + data[at + 4:] + box
        data = data[:at]
    path.write_bytes(data + box)
    before = path.read_bytes()
    with pytest.raises(RotateError, match="in fragments and may still be recording"):
        rotate_file(path, 90)
    assert path.read_bytes() == before and os.listdir(folder) == ["clip.mp4"]


@pytest.mark.parametrize("how", ["replaced", "written over"])
def test_a_video_that_only_looks_the_same_is_not_overwritten(clip, folder, monkeypatch, how):
    path, turn = clip(), media.turn
    st, other = path.stat(), bytes(path.stat().st_size)

    def meanwhile(tmp, degrees):
        turn(tmp, degrees)
        new = folder / "new" if how == "replaced" else path
        new.write_bytes(other)
        os.utime(new, ns=(st.st_atime_ns, st.st_mtime_ns))
        new.replace(path)

    monkeypatch.setattr(media, "turn", meanwhile)
    with pytest.raises(RotateError, match="changed meanwhile"):
        rotate_file(path, 90)
    assert path.stat().st_mtime_ns == st.st_mtime_ns and path.read_bytes() == other
    assert os.listdir(folder) == ["clip.mp4"]


def test_an_avi_says_it_cannot_turn(folder):
    path = folder / "a.avi"
    path.write_bytes(b"RIFF")
    with pytest.raises(RotateError, match="avi videos can't be rotated"):
        rotate_file(path, 90)


def test_without_clones_a_video_is_copied_if_there_is_room(clip, folder, monkeypatch):
    monkeypatch.setattr(rotate, "_clone", lambda *_: False)
    path = clip()
    rotate_file(path, 90)
    assert media.head(path).rotation == 90
    usage = shutil.disk_usage(folder)
    monkeypatch.setattr(rotate.shutil, "disk_usage", lambda _: usage._replace(free=1000))
    with pytest.raises(RotateError, match="not enough disk space"):
        rotate_file(path, 90)
    assert media.head(path).rotation == 90 and os.listdir(folder) == ["clip.mp4"]


@needs_ffmpeg
@pytest.mark.parametrize("ext, codec", [(".mkv", "libx264"), (".webm", "libvpx-vp9")])
def test_mkv_and_webm_turn_with_every_packet_as_it_was(folder, ext, codec):
    path = folder / f"a{ext}"
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=160x120:r=10:d=1", "-c:v", codec, "-pix_fmt", "yuv420p", path)
    os.utime(path, (1000, 2000))

    def packets():
        lines = ffmpeg("-i", path, "-map", "0", "-c", "copy", "-f", "framemd5", "-").splitlines()
        return [line.split(b",")[:6] for line in lines if line[:1] != b"#"]

    before = packets()
    for turned in (90, 180, 270, 0):
        rotate_file(path, 90)
        assert trim.rotation(trim.probe(path).picture) == turned
    assert packets() == before
    assert int(path.stat().st_mtime) == 2000 and os.listdir(folder) == [path.name]


@needs_ffmpeg
def test_a_mirrored_mkv_is_left_alone(clip, folder):
    path = folder / "a.mkv"
    ffmpeg("-display_hflip", "-i", clip(), "-c", "copy", path)
    before = path.read_bytes()
    with pytest.raises(RotateError, match="mirrored"):
        rotate_file(path, 90)
    assert path.read_bytes() == before


@needs_ffmpeg
def test_a_turned_mp4_plays_the_same_frames(clip):
    path = clip("a.mp4", "turned")
    def frames():
        return ffmpeg("-noautorotate", "-i", path, "-f", "framehash", "-")
    before = frames()
    rotate_file(path, 90)
    assert frames() == before
    assert trim.rotation(trim.probe(path).picture) == 180
