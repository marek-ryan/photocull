import importlib
from pathlib import Path

from photocull import paths


def test_xdg_dirs_are_honored(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "c"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "d"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "r"))
    reloaded = importlib.reload(paths)
    assert reloaded.CACHE == tmp_path / "c" / "photocull"
    assert reloaded.DATA == tmp_path / "d" / "photocull"
    assert reloaded.SOCKET == tmp_path / "r" / "photocull.sock"


def test_a_relative_xdg_value_is_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", "relative/cache")
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    reloaded = importlib.reload(paths)
    assert reloaded.CACHE == Path(tmp_path) / ".cache" / "photocull"
    assert reloaded.SOCKET == reloaded.CACHE / "photocull.sock"


def teardown_module():
    importlib.reload(paths)


def test_home_is_shown_as_a_tilde(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert paths.tilde(tmp_path / "home") == "~"
    assert paths.tilde(tmp_path / "home" / "Pictures" / "Trip") == "~/Pictures/Trip"
    assert paths.tilde(tmp_path / "homework") == str(tmp_path / "homework")


def test_paths_group_by_their_folder(tmp_path):
    a, b, c = tmp_path / "r1" / "a.jpg", tmp_path / "r2" / "a.jpg", tmp_path / "r1" / "b.jpg"
    assert paths.per_folder([a, b, c]) == {tmp_path / "r1": [a, c], tmp_path / "r2": [b]}
