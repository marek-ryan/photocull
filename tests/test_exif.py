import os
from datetime import date
from pathlib import Path

import pytest

from photocull import exif, settings

from conftest import save_photo, scene


@pytest.fixture(autouse=True)
def shot_time(monkeypatch):
    """The days here are shooting days."""
    monkeypatch.setattr(settings, "date_source", "capture")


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
