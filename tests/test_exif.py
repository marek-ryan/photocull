import os
from datetime import date
from pathlib import Path

from photocull import exif

from conftest import save_photo, scene


def test_capture_time_is_read_and_cached(folder: Path, monkeypatch):
    shot = save_photo(scene(1), folder / "shot.jpg", taken="2025:06:15 07:42:10")
    exif.forget(folder)
    exif.load_dir(folder, [shot])
    assert exif.stamp(shot) == 20250615074210
    assert exif.day_of(shot) == date(2025, 6, 15)

    # A later session reads the cache file instead of decoding again.
    exif.forget(folder)
    monkeypatch.setattr(exif, "_read", lambda path: (_ for _ in ()).throw(AssertionError))
    exif.load_dir(folder, [shot])
    assert exif.stamp(shot) == 20250615074210


def test_a_photo_without_exif_falls_back_to_its_file_date(folder: Path):
    plain = save_photo(scene(2), folder / "plain.png")
    os.utime(plain, (1_750_000_000, 1_750_000_000))
    exif.forget(folder)
    exif.load_dir(folder, [plain])
    assert exif.stamp(plain) is None
    assert exif.day_of(plain) == date.fromtimestamp(1_750_000_000)


def test_an_edited_file_is_read_again(folder: Path):
    shot = save_photo(scene(1), folder / "shot.jpg", taken="2025:06:15 07:42:10")
    exif.forget(folder)
    exif.load_dir(folder, [shot])
    save_photo(scene(1), shot, taken="2024:01:02 03:04:05")
    os.utime(shot, (1_800_000_000, 1_800_000_000))
    exif.forget(folder)
    exif.load_dir(folder, [shot])
    assert exif.stamp(shot) == 20240102030405
