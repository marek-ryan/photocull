import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent

from photocull import session
from photocull.loader import ImageLoader
from photocull.state import AppState, Mark
from photocull.window import MainWindow

from conftest import save_photo, scene

SHIFT = Qt.KeyboardModifier.ShiftModifier


def press(win, key, mods=Qt.KeyboardModifier.NoModifier, text=""):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, mods, text))


@pytest.fixture
def win(qapp, folder, monkeypatch):
    for i in range(3):
        save_photo(scene(i), folder / f"IMG_{i}.jpg")
    session.forget(folder)
    w = MainWindow(AppState.from_directory(folder), ImageLoader())
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    for path, mark in zip(w.state.images, (Mark.SELECT_A, Mark.SELECT_B, Mark.SELECT_C)):
        w.state.toggle_select(path, mark)
    yield w
    w.deleteLater()


def test_shift_u_clears_every_selection(win):
    press(win, Qt.Key.Key_U, SHIFT, "U")
    assert not win.state.selections


def test_shift_u_clears_every_selection_in_the_grid(win):
    win._enter_grid(0)
    press(win, Qt.Key.Key_U, SHIFT, "U")
    assert not win.state.selections


def test_plain_u_still_asks_which_selection(win):
    press(win, Qt.Key.Key_U, text="u")
    assert len(win.state.selections) == 3
    assert win._pending_op == "clear"
