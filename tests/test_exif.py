import json
import os
import time
from datetime import date
from pathlib import Path

import pytest
from PIL import Image

from photocull import exif, media, settings

from conftest import DATETIME_ORIGINAL, EXIF_IFD, save_photo, scene

OFFSET_TIME_ORIGINAL = 0x9011


@pytest.fixture(autouse=True)
def shot_time(monkeypatch):
    """The days here are shooting days."""
    monkeypatch.setattr(settings, "date_source", "capture")


@pytest.fixture(autouse=True)
def home_zone(monkeypatch):
    """This machine sits five hours behind UTC, whatever the real one does."""
    monkeypatch.setenv("TZ", "EST5")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def zoned_photo(path: Path, taken: str, zone: str) -> Path:
    """A photo that says which zone it was taken in, as phones write it."""
    tags = Image.Exif()
    tags.get_ifd(EXIF_IFD).update({DATETIME_ORIGINAL: taken, OFFSET_TIME_ORIGINAL: zone})
    scene(1, (64, 48)).save(path, "JPEG", exif=tags.tobytes())
    return path


def later_session(paths: list[Path]) -> None:
    exif.forget(paths[0].parent)
    exif.load_dir(paths)


def test_capture_time_is_read_and_cached(folder: Path, monkeypatch):
    shot = save_photo(scene(1), folder / "shot.jpg", taken="2025:06:15 07:42:10")
    exif.forget(folder)
    exif.load_dir([shot])
    assert exif.stamp(shot) == 20250615074210
    assert exif.day_of(shot) == date(2025, 6, 15)

    # A later session reads the cache file instead of decoding again.
    exif.forget(folder)
    monkeypatch.setattr(exif, "_read", lambda path: (_ for _ in ()).throw(AssertionError))
    exif.load_dir([shot])
    assert exif.stamp(shot) == 20250615074210


def test_a_photo_without_exif_falls_back_to_its_file_date(folder: Path):
    plain = save_photo(scene(2), folder / "plain.png")
    os.utime(plain, (1_750_000_000, 1_750_000_000))
    exif.forget(folder)
    exif.load_dir([plain])
    assert exif.stamp(plain) is None
    assert exif.day_of(plain) == date.fromtimestamp(1_750_000_000)


def test_an_edited_file_is_read_again(folder: Path):
    shot = save_photo(scene(1), folder / "shot.jpg", taken="2025:06:15 07:42:10")
    exif.forget(folder)
    exif.load_dir([shot])
    save_photo(scene(1), shot, taken="2024:01:02 03:04:05")
    os.utime(shot, (1_800_000_000, 1_800_000_000))
    exif.forget(folder)
    exif.load_dir([shot])
    assert exif.stamp(shot) == 20240102030405


def test_photos_below_the_root_are_read_per_folder(folder: Path):
    for rnd, taken in (("round-1", "2025:06:15 07:42:10"), ("round-2", "2025:06:16 08:00:00")):
        (folder / rnd).mkdir()
        save_photo(scene(1), folder / rnd / "shot.jpg", taken=taken)
    top = save_photo(scene(2), folder / "top.jpg", taken="2025:06:14 06:00:00")
    shots = [folder / "round-1" / "shot.jpg", folder / "round-2" / "shot.jpg", top]
    exif.load_dir(shots)
    assert [exif.stamp(p) for p in shots] == [20250615074210, 20250616080000, 20250614060000]
    assert exif.day_of(shots[1]) == date(2025, 6, 16)


def test_the_day_follows_the_date_sort(folder: Path, monkeypatch):
    shot = save_photo(scene(1), folder / "shot.jpg", taken="2025:06:15 07:42:10")
    os.utime(shot, (1_800_000_000, 1_800_000_000))
    exif.forget(folder)
    exif.load_dir([shot])
    assert exif.day_of(shot) == date(2025, 6, 15)
    monkeypatch.setattr(settings, "date_source", "mtime")
    assert exif.day_of(shot) == date.fromtimestamp(1_800_000_000)


# The "turned" clip starts at 07:42:10 UTC on 15 June 2025.

def test_a_clip_takes_its_offset_from_the_photo_shot_nearest_to_it(folder: Path, clip):
    shot = clip("a.mp4", "turned")
    # By the local clock the first one looks nearer; in UTC it is ten hours off.
    far = zoned_photo(folder / "far.jpg", "2025:06:15 07:42:00", "+10:00")
    near = zoned_photo(folder / "near.jpg", "2025:06:15 13:20:00", "+05:30")
    exif.load_dir([shot, far, near])   # listed ahead of the photos it needs
    assert exif.stamp(shot) == 20250615131210
    assert exif.day_of(shot) == date(2025, 6, 15)


@pytest.mark.parametrize("taken, zone, stamp", [
    ("2025:06:16 09:42:10", "+02:00", 20250615094210),   # 24 h later to the second
    ("2025:06:16 09:42:11", "+02:00", 20250615024210),   # one second too far
    ("2025:06:14 09:42:09", "+02:00", 20250615024210),
    ("2025:06:15 07:42:08", "local", 20250615024210),    # near, but no usable zone
])
def test_only_a_photo_within_a_day_lends_its_offset(folder: Path, clip, taken, zone, stamp):
    shot = clip("a.mp4", "turned")
    exif.load_dir([shot, zoned_photo(folder / "a.jpg", taken, zone)])
    assert exif.stamp(shot) == stamp


def test_a_photo_below_or_beside_the_folder_lends_nothing(folder: Path, clip):
    (folder / "other").mkdir()
    shot = clip("a.mp4", "turned")
    other = zoned_photo(folder / "other" / "a.jpg", "2025:06:15 09:42:00", "+02:00")
    exif.load_dir([other, shot])
    assert exif.stamp(shot) == 20250615024210


def test_a_local_time_in_the_name_is_used_as_it_is(folder: Path, clip):
    shot = clip("VID_20250615_094208.mp4", "turned")
    exif.load_dir([shot, zoned_photo(folder / "a.jpg", "2025:06:15 07:42:00", "+00:00")])
    assert exif.stamp(shot) == 20250615094208


def test_a_clip_that_knows_no_time_falls_back_to_its_file_date(clip):
    shot = clip("clip.mkv")
    os.utime(shot, (1_750_000_000, 1_750_000_000))
    exif.load_dir([shot])
    assert exif.stamp(shot) is None
    assert exif.day_of(shot) == date.fromtimestamp(1_750_000_000)


def test_a_later_session_reads_no_clip_again(folder: Path, clip, monkeypatch):
    paths = [clip("a.mp4", "turned"), clip("b.mkv"),
             zoned_photo(folder / "a.jpg", "2025:06:15 09:42:00", "+02:00")]
    exif.load_dir(paths)
    monkeypatch.setattr(media, "head", lambda path: (_ for _ in ()).throw(AssertionError))
    later_session(paths)
    assert exif.stamp(paths[0]) == 20250615094210
    assert exif.stamp(paths[1]) is None


def test_photos_that_arrive_after_a_clip_still_set_its_offset(folder: Path, clip):
    shot = clip("a.mp4", "turned")
    exif.load_dir([shot])
    assert exif.stamp(shot) == 20250615024210
    photo = zoned_photo(folder / "a.jpg", "2025:06:15 09:42:00", "+02:00")
    exif.load_dir([shot, photo])
    assert exif.stamp(shot) == 20250615094210


def test_culling_the_photos_leaves_the_clip_where_it_was(folder: Path, clip):
    shot = clip("a.mp4", "turned")
    photo = zoned_photo(folder / "a.jpg", "2025:06:15 09:42:00", "+02:00")
    exif.load_dir([shot, photo])
    photo.unlink()
    later_session([shot])
    assert exif.stamp(shot) == 20250615094210
    # Nor does a new photo from another trip pull it back to this machine's zone.
    trip = zoned_photo(folder / "b.jpg", "2025:09:01 12:00:00", "+09:00")
    later_session([shot, trip])
    assert exif.stamp(shot) == 20250615094210


def test_hidden_clips_keep_the_zone_of_photos_culled_since(folder: Path, clip, monkeypatch):
    shot = clip("a.mp4", "turned")
    photo = zoned_photo(folder / "a.jpg", "2025:06:15 09:42:00", "+02:00")
    other = save_photo(scene(1), folder / "b.jpg")
    exif.load_dir([shot, photo, other])
    monkeypatch.setattr(settings, "show_videos", False)
    photo.unlink()
    later_session([other])
    monkeypatch.setattr(settings, "show_videos", True)
    later_session([shot, other])
    assert exif.stamp(shot) == 20250615094210


def test_a_hidden_clip_takes_the_zone_of_a_photo_that_arrives(folder: Path, clip, monkeypatch):
    shot = clip("a.mp4", "turned")
    exif.load_dir([shot])
    monkeypatch.setattr(settings, "show_videos", False)
    photo = zoned_photo(folder / "a.jpg", "2025:06:15 09:42:00", "+02:00")
    later_session([photo])
    monkeypatch.setattr(settings, "show_videos", True)
    later_session([shot, photo])
    assert exif.stamp(shot) == 20250615094210


def test_a_clip_deleted_while_hidden_leaves_the_store(folder: Path, clip, monkeypatch):
    shot, photo = clip("a.mp4", "turned"), save_photo(scene(1), folder / "b.jpg")
    exif.load_dir([shot, photo])
    monkeypatch.setattr(settings, "show_videos", False)
    shot.unlink()
    later_session([photo])
    assert list(json.loads(exif._cache_file(folder).read_text())["files"]) == ["b.jpg"]


def test_a_load_names_the_clips_a_new_photo_moved(folder: Path, clip):
    shot, named = clip("a.mp4", "turned"), clip("VID_20250615_094208.mp4", "turned")
    assert exif.load_dir([shot, named]) == []   # neither had a time before
    photo = zoned_photo(folder / "a.jpg", "2025:06:15 09:42:00", "+02:00")
    assert exif.load_dir([shot, named, photo]) == [shot]
    assert exif.load_dir([shot, named, photo]) == []


def test_a_clip_that_cannot_be_read_is_tried_again(clip, monkeypatch):
    shot = clip("a.mp4", "turned")
    with monkeypatch.context() as yanked:
        yanked.setattr(media, "head", lambda path: None)
        yanked.setattr(Path, "open", lambda *a, **k: (_ for _ in ()).throw(OSError))
        exif.load_dir([shot])
        assert exif.stamp(shot) is None
    exif.load_dir([shot])
    assert exif.stamp(shot) == 20250615024210


def test_a_cache_from_before_videos_is_read_afresh(folder: Path, clip):
    paths = [clip("a.mp4", "turned"),
             zoned_photo(folder / "a.jpg", "2025:06:15 09:42:00", "+02:00")]
    old = {p.name: [*exif._stat(p), None] for p in paths}
    exif._CACHE_DIR.mkdir(parents=True, exist_ok=True)
    exif._cache_file(folder).write_text(json.dumps({"v": 1, "files": old}))
    exif.load_dir(paths)
    assert [exif.stamp(p) for p in paths] == [20250615094210, 20250615094200]
