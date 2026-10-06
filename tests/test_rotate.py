import pytest
from PIL import Image

from photocull import rotate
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
