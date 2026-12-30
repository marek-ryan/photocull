import sys

import pytest

from photocull import cli, settings
from photocull.cli import _last_state, _reopen_dir, _target

from conftest import save_photo, scene


@pytest.fixture
def launch(monkeypatch):
    """Runs main() on the given arguments with no app, window or socket, and
    returns the state and photo index the window would open on."""
    opened = []

    class App:
        aboutToQuit = type("Sig", (), {"connect": lambda *_: None})()

        def __init__(self, _argv): pass
        def setOrganizationName(self, _): pass
        def setApplicationName(self, _): pass
        def exec(self): return 0

    class Window:
        def __init__(self, state, _loader, initial_idx=0):
            opened.append((state, initial_idx))
        load_path_str = bring_forward = show = lambda *_: None

    class Server:
        open_path = raise_window = type("Sig", (), {"connect": lambda *_: None})()
        start = stop = lambda *_: None

    monkeypatch.setattr(cli, "try_send", lambda *_: False)
    monkeypatch.setattr(cli, "QApplication", App)
    monkeypatch.setattr(cli, "MainWindow", Window)
    monkeypatch.setattr(cli, "IPCServer", Server)
    monkeypatch.setattr(cli, "ImageLoader", lambda: None)
    monkeypatch.setattr(settings, "set_last_dir", lambda *_: None)
    monkeypatch.setattr(settings, "load_persisted", lambda: None)
    monkeypatch.setattr(cli._theme, "load_persisted", lambda: None)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["photocull", *map(str, args)])
        with pytest.raises(SystemExit) as done:
            cli.main()
        assert done.value.code == 0
        return opened[-1]
    return run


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


def test_r_opens_a_folder_with_its_subfolders(folder):
    shot = save_photo(scene(1), folder / "a.jpg")
    assert _target(["-r", str(folder)]) == (folder, None, True)
    assert _target([str(folder), "--recursive"]) == (folder, None, True)
    assert _target([str(folder)]) == (folder, None, False)
    assert _target(["-r", str(shot)]) == (folder, shot, False)   # a file opens its folder flat
    assert _target(["-r"]) == (None, None, True)
    assert _target([]) == (None, None, False)


def test_a_subfolder_open_reopens_with_its_subfolders(folder, monkeypatch):
    (folder / "round-1").mkdir()
    save_photo(scene(1), folder / "round-1" / "a.png")
    monkeypatch.setattr(settings, "last_dir", "")
    monkeypatch.setattr(settings, "last_recursive", False)
    settings.set_last_dir(folder, recursive=True)
    settings.last_dir, settings.last_recursive = "", False
    settings.load_persisted()
    assert settings.last_recursive is True

    st = _last_state()
    assert st.recursive and [st.rel(p) for p in st.images] == ["round-1/a.png"]
    settings.set_last_dir(folder)
    assert not _last_state().recursive


def test_a_fallback_parent_never_opens_with_subfolders(folder, monkeypatch):
    (folder / "round-1").mkdir()
    save_photo(scene(1), folder / "round-1" / "a.png")
    monkeypatch.setenv("HOME", str(folder.parent))
    monkeypatch.setattr(settings, "last_dir", "")
    monkeypatch.setattr(settings, "last_recursive", False)
    settings.set_last_dir(folder / "gone", recursive=True)
    st = _last_state()
    assert st.directory == folder and not st.recursive and st.images == []


def test_r_with_a_missing_path_opens_the_current_folder_flat(folder, monkeypatch):
    monkeypatch.chdir(folder)
    (folder / "round-1").mkdir()
    assert _target(["-r", str(folder / "Tirp")]) == (folder, None, False)
    assert _target(["-r", str(folder / "round-1"), str(folder / "Tirp")]) == (folder, None, False)
    assert _target(["-r", "."]) == (folder, None, True)


def test_a_named_folder_with_photos_only_below_opens_in_the_browser(folder, launch, capsys):
    (folder / "round-1").mkdir()
    save_photo(scene(1), folder / "round-1" / "a.png")
    st, _ = launch(folder)
    assert "No supported images" not in capsys.readouterr().out
    assert st.directory == folder and st.images == []


def test_a_video_named_while_videos_are_hidden_shows_them_again(folder, clip, launch, monkeypatch):
    photo, video = save_photo(scene(1), folder / "a.jpg"), clip("b.mp4")
    monkeypatch.setattr(settings, "show_videos", False)
    st, _ = launch(photo)
    assert st.images == [photo] and not settings.show_videos
    for args in ((video,), (video, photo)):
        monkeypatch.setattr(settings, "show_videos", False)
        st, idx = launch(*args)
        assert settings.show_videos and st.images[idx] == video and photo in st.images
