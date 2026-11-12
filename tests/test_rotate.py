import os
import stat

import pytest
from PIL import Image

from photocull import browser, loader, rotate, similar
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
