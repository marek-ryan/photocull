import random
import shutil
from pathlib import Path

import pytest

from photocull import dupes, similar

from conftest import cache_thumb, next_frame, save_photo, scene


def find(folder: Path, marked=None) -> list[list[str]]:
    paths = sorted(folder.iterdir())
    for path in paths:
        if not path.is_symlink():
            cache_thumb(path)
    return [[p.name for p in group] for group in dupes.find(paths, marked)]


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


def test_a_byte_identical_clip_is_found(folder, clip):
    clip("beach.mp4", "turned")
    clip("beach (1).mp4", "turned")
    clip("other.mp4")
    assert find(folder) == [["beach.mp4", "beach (1).mp4"]]


@pytest.mark.parametrize("size, at", [
    (100_000, 90_000), (131_072, 100_000),   # past the head of a small file
    (5_000_000, 200_000),                    # between two samples
])
def test_files_of_one_size_that_differ_in_one_byte_are_not_copies(folder, size, at):
    data = bytearray(random.Random(1).randbytes(size))
    (folder / "a.mp4").write_bytes(data)
    (folder / "b.mp4").write_bytes(data)
    data[at] ^= 1
    (folder / "c.mp4").write_bytes(data)
    assert find(folder) == [["a.mp4", "b.mp4"]]


def test_files_too_big_to_read_in_full_still_differ_in_the_middle(folder, monkeypatch):
    monkeypatch.setattr(dupes, "WHOLE_MAX", 1_000_000)
    data = bytearray(random.Random(1).randbytes(5_000_000))
    (folder / "a.mp4").write_bytes(data)
    (folder / "b.mp4").write_bytes(data)
    data[2_000_000:3_000_000] = bytes(1_000_000)
    (folder / "c.mp4").write_bytes(data)
    assert find(folder) == [["a.mp4", "b.mp4"]]


def test_a_file_of_a_size_no_other_has_is_not_read(folder, clip, monkeypatch):
    clip("a.mp4", "turned")
    clip("b.mp4")
    opened = []
    monkeypatch.setattr(Path, "open", lambda self, *a: opened.append(self.name))
    assert find(folder) == [] and not opened


def test_a_clip_sharing_its_still_with_another_is_not_a_copy(folder, clip, monkeypatch):
    # Even fingerprinted and measured like photos, a trim must never pass for a copy.
    clip("full.mp4", "turned")
    clip("trim.mp4")
    photo = save_photo(scene(0), folder / "still.jpg")
    cache_thumb(photo)
    similar.load_dir([photo])
    bits = similar.hash_of(photo)
    monkeypatch.setattr(similar, "hash_of", lambda path: bits)
    monkeypatch.setattr(dupes, "_dimensions", lambda path: (640, 480))
    assert find(folder) == []
