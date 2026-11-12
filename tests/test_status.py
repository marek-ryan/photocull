import os

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication, QLabel

from photocull import session, settings
from photocull.state import Mark

from conftest import save_photo, scene

LONG = ("Documents/Data (Sync)/Design rounds/a project with a rather long name/"
        "and another level for good measure")


def press(win, key, text=""):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text))


@pytest.fixture
def deep(tmp_path, monkeypatch):
    """A project folder deep below home, its photos in round folders, round-2's the newest."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(settings, "show_hidden", False)
    monkeypatch.setattr(settings, "persist_marks", True)
    root = tmp_path / "home" / LONG / "Atlas"
    for r in (1, 2):
        (root / f"2026-11-0{r}-pull-popup-round-{r}").mkdir(parents=True)
        for i in range(2):
            path = save_photo(scene(r * 10 + i, (64, 48)),
                              root / f"2026-11-0{r}-pull-popup-round-{r}" / f"A-{i}.jpg")
            os.utime(path, (1_750_000_000 + (r * 10 + i) * 60,) * 2)
    session.forget(root, recursive=True)
    return root


@pytest.fixture
def shown(open_window, deep):
    win = open_window(deep, recursive=True)
    win.resize(1366, 768)
    win.show()
    QApplication.processEvents()
    return win


def status(win) -> str:
    win._flash_until = None
    win._update_status()
    return win._status.currentMessage()


def test_the_status_bar_shows_home_as_a_tilde(open_window, deep):
    win = open_window(deep, recursive=True)
    assert status(win).startswith(f"~/{LONG}/Atlas  (+ subfolders)   |   ")


def test_a_long_folder_leaves_the_rest_of_the_status_bar_in_view(shown, deep):
    st = shown.state
    st.toggle_select(st.images[0], Mark.SELECT_A)
    st.toggle_delete(st.images[1])
    settings.dynamic_select = not settings.dynamic_select
    try:
        msg = status(shown)
    finally:
        settings.dynamic_select = not settings.dynamic_select
    assert msg.startswith("…") and "Atlas  (+ subfolders)" in msg
    for part in ("pull-popup-round-2/", "1/4", "sort:", "sel A:1", "1 marked x", "? help"):
        assert part in msg
    assert shown._status.fontMetrics().horizontalAdvance(msg) <= shown._status.width()


@pytest.mark.parametrize("which", ["overlay", "sidebar"])
def test_the_browser_header_shows_the_end_of_the_path_and_never_widens(shown, deep, which):
    if which == "overlay":
        press(shown, Qt.Key.Key_O, "o")
        browser = shown._embedded_browser
    else:
        shown._open_sidebar()
        browser = shown._sidebar
    QApplication.processEvents()
    assert shown.grab().width() == 1366
    text = QLabel.text(browser._path_lbl)   # what it paints; text() keeps the whole path
    full = browser._path_lbl.text()
    assert full.endswith("/Atlas/" + shown._current_path(0).parent.name)   # the photo's round
    assert full.endswith(text.removeprefix("…")) and (text.startswith("~/") or text.startswith("…"))
    assert browser._path_lbl.fontMetrics().horizontalAdvance(text) <= browser._path_lbl.width()
