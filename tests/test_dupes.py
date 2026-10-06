import shutil
from pathlib import Path

from photocull import dupes

from conftest import cache_thumb, next_frame, save_photo, scene


def find(folder: Path, marked=None) -> list[list[str]]:
    paths = sorted(folder.iterdir())
    for path in paths:
        if not path.is_symlink():
            cache_thumb(path)
    return [[p.name for p in group] for group in dupes.find(paths, folder, marked)]


def test_a_byte_identical_copy_is_found_and_the_plainer_name_kept(folder):
    original = save_photo(scene(1), folder / "IMG_1.jpg")
    shutil.copy(original, folder / "IMG_1 (1).jpg")
    save_photo(scene(2), folder / "IMG_2.jpg")
    assert find(folder) == [["IMG_1.jpg", "IMG_1 (1).jpg"]]


def test_a_reencoded_copy_is_found_and_the_bigger_file_kept(folder):
    img = scene(4)
    save_photo(img, folder / "full.jpg", quality=95)
    save_photo(img, folder / "shared.jpg", quality=70)
    assert find(folder) == [["full.jpg", "shared.jpg"]]


def test_the_next_frame_of_a_burst_is_not_a_copy(folder):
    img = scene(5)
    save_photo(img, folder / "1.jpg")
    save_photo(next_frame(img), folder / "2.jpg")
    assert find(folder) == []


def test_a_link_to_a_file_is_not_a_second_copy(folder):
    save_photo(scene(6), folder / "photo.jpg")
    (folder / "link.jpg").symlink_to(folder / "photo.jpg")
    assert find(folder) == []


def test_a_condemned_copy_is_never_the_keeper(folder):
    original = save_photo(scene(1), folder / "IMG_1.jpg")
    copy = folder / "IMG_1 (1).jpg"
    shutil.copy(original, copy)
    assert find(folder, marked={original}) == [["IMG_1 (1).jpg", "IMG_1.jpg"]]
