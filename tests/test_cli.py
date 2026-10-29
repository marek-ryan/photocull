from photocull import settings
from photocull.cli import _reopen_dir


def test_nothing_stored_means_nothing_to_reopen():
    assert _reopen_dir("") is None
    assert _reopen_dir("relative/photos") is None


def test_the_last_folder_reopens(folder):
    assert _reopen_dir(str(folder)) == folder


def test_a_vanished_folder_falls_back_to_its_nearest_parent(folder, monkeypatch):
    monkeypatch.setenv("HOME", str(folder.parent))
    assert _reopen_dir(str(folder / "Trip" / "Day 2")) == folder


def test_a_vanished_folder_outside_home_falls_back_to_nothing(folder, monkeypatch):
    # an unmounted card under /run/media must not land on an empty system dir
    monkeypatch.setenv("HOME", str(folder))
    assert _reopen_dir(str(folder.parent / "CARD" / "DCIM")) is None


def test_the_last_folder_survives_a_restart(folder, monkeypatch):
    monkeypatch.setattr(settings, "last_dir", "")
    settings.set_last_dir(folder)
    settings.last_dir = ""
    settings.load_persisted()
    assert settings.last_dir == str(folder)
