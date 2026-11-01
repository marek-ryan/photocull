import time
from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication

from photocull import session, state
from photocull.state import Mark

from conftest import save_photo, scene

CTRL = Qt.KeyboardModifier.ControlModifier


@pytest.fixture
def win(open_window, folder, monkeypatch):
    for i in range(8):
        save_photo(scene(i), folder / f"IMG_{i}.jpg")
    session.forget(folder)
    w = open_window(folder)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())   # no trash dir in /tmp
    w._enter_grid(0)
    return w


def settle(win) -> None:
    """Lets the trash worker finish and its done signal land."""
    deadline = time.monotonic() + 10
    while win._ops_busy and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    assert not win._ops_busy


def ctrl_d(win, paths) -> None:
    for path in paths:
        win.state.toggle_delete(path)
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_D, CTRL))
    settle(win)


def cursor(win, slot: int = 0):
    return win.state.images[win._grid_panels[slot].selection]


@pytest.mark.parametrize("on, trashed, lands", [
    (5, [1, 2], 5),   # photos before the cursor go: it keeps its photo
    (3, [2, 3], 4),   # its own photo goes: the next one left
    (7, [7], 6),      # the last photo goes: the one before
])
def test_ctrl_d_in_the_grid_stays_in_the_grid(win, on, trashed, lands):
    shots = list(win.state.images)
    win._grid_panels[0].set_selection(on)
    ctrl_d(win, [shots[i] for i in trashed])
    assert win._slot_mode[0] == "grid" and len(win.state.images) == 8 - len(trashed)
    assert cursor(win) == shots[lands]


def test_ctrl_d_in_preview_stays_in_preview(win):
    shots = list(win.state.images)
    win._enter_preview_mode()
    win._grid_panels[0].set_selection(4)
    ctrl_d(win, [shots[4]])
    assert win._preview_mode and cursor(win) == shots[5]
    assert win.state.images[win.panel_imgs[1]] == shots[5]


def test_trashing_a_selection_from_the_grid_keeps_the_cursor(win):
    shots = list(win.state.images)
    for path in shots[:3]:
        win.state.toggle_select(path, Mark.SELECT_A)
    win._grid_panels[0].set_selection(6)
    win._confirm_delete_selected(Mark.SELECT_A)
    settle(win)
    assert win._slot_mode[0] == "grid" and cursor(win) == shots[6]


def test_moving_a_selection_out_keeps_the_grid_cursor(win, tmp_path):
    shots = list(win.state.images)
    moved = shots[1:3]
    for path in moved:
        win.state.toggle_select(path, Mark.SELECT_A)
        path.rename(tmp_path / path.name)
    win._grid_panels[0].set_selection(4)
    win._op_dest = tmp_path
    win._on_file_op_done(2, [], "move", Mark.SELECT_A, moved, set(), win.state)
    assert win._slot_mode[0] == "grid" and cursor(win) == shots[4]
