import pytest
from PyQt6.QtCore import Qt, QThread
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication

from photocull import session, settings
from photocull.state import Mark

from conftest import save_photo, scene

SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier


def press(win, key, mods=Qt.KeyboardModifier.NoModifier, text=""):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, mods, text))


@pytest.fixture
def win(open_window, folder, monkeypatch):
    for i in range(3):
        save_photo(scene(i), folder / f"IMG_{i}.jpg")
    session.forget(folder)
    w = open_window(folder)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    for path, mark in zip(w.state.images, (Mark.SELECT_A, Mark.SELECT_B, Mark.SELECT_C)):
        w.state.toggle_select(path, mark)
    return w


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


def test_ctrl_hjkl_moves_between_the_four_panels(win):
    press(win, Qt.Key.Key_4, text="4")
    win._set_active(0)
    seen = []
    for key in (Qt.Key.Key_L, Qt.Key.Key_J, Qt.Key.Key_H, Qt.Key.Key_K):
        press(win, key, CTRL)
        seen.append(win.active_panel)
    assert seen == [1, 3, 2, 0]


def test_ctrl_l_leaves_a_grid_without_moving_its_cursor(win):
    press(win, Qt.Key.Key_2, text="2")
    win._set_active(0)
    win._enter_grid(0)
    win._grid_panels[0].set_selection(1)
    press(win, Qt.Key.Key_L, CTRL)
    assert win.active_panel == 1 and win._grid_panels[0].selection == 1
    press(win, Qt.Key.Key_H, CTRL)
    assert win.active_panel == 0


def test_ctrl_h_over_the_panels_leaves_hidden_files_alone(win):
    shown = settings.show_hidden
    press(win, Qt.Key.Key_2, text="2")
    press(win, Qt.Key.Key_H, CTRL)
    assert win.active_panel == 0 and settings.show_hidden == shown


def send(widget, key, mods=Qt.KeyboardModifier.NoModifier):
    """Delivers a key the way Qt does, so a widget that ignores it passes it up."""
    QApplication.sendEvent(widget, QKeyEvent(QKeyEvent.Type.KeyPress, key, mods))


@pytest.fixture
def shown(win, folder):
    win.show()
    win.activateWindow()
    QApplication.processEvents()
    return win


@pytest.mark.parametrize("where", ["sidebar", "overlay"])
def test_ctrl_h_in_a_browser_toggles_hidden_files(shown, folder, where):
    (folder / ".trips").mkdir()
    if where == "sidebar":
        shown._open_sidebar()
        browser = shown._sidebar
    else:
        shown._open_overlay("open")
        browser = shown._embedded_browser
    QApplication.processEvents()
    listed = lambda: any(e.path.name == ".trips" for e in browser._entries)
    hidden = settings.show_hidden
    send(browser, Qt.Key.Key_H, CTRL)
    assert settings.show_hidden != hidden and browser._current == folder
    assert listed() != hidden and browser.isVisible()
    send(browser, Qt.Key.Key_H, CTRL)
    assert settings.show_hidden == hidden and listed() == hidden


def test_ctrl_h_and_l_step_in_and_out_of_the_sidebar(shown):
    shown._open_sidebar()
    shown.setFocus()
    QApplication.processEvents()
    press(shown, Qt.Key.Key_H, CTRL)
    assert shown._sidebar_has_focus()
    send(shown._sidebar, Qt.Key.Key_L, CTRL)
    assert not shown._sidebar_has_focus() and shown._sidebar.isVisible()


@pytest.mark.parametrize("size", [(1366, 768), (1920, 1080)])
def test_the_help_sheet_fits_the_window_width(win, size):
    win.resize(*size)
    win.show()
    QApplication.processEvents()
    sheet = win._help_overlay
    sheet.show_centered()
    QApplication.processEvents()
    assert sheet._body.minimumSizeHint().width() <= sheet._scroll.viewport().width()


@pytest.mark.parametrize("size", [(1366, 768), (1920, 1080)])
def test_the_help_sheet_shows_every_binding_without_scrolling(win, size):
    win.resize(*size)
    win.show()
    QApplication.processEvents()
    sheet = win._help_overlay
    sheet.show_centered()
    QApplication.processEvents()
    assert sheet._body.sizeHint().height() <= sheet._scroll.viewport().height()
    assert sheet._scroll.verticalScrollBar().maximum() == 0


def _one_selection(win):
    win.state.clear_selection(Mark.SELECT_B)
    win.state.clear_selection(Mark.SELECT_C)


@pytest.mark.parametrize("key", [Qt.Key.Key_Escape, Qt.Key.Key_Q])
def test_closing_the_pick_overlay_drops_the_pending_move(win, key):
    _one_selection(win)
    press(win, Qt.Key.Key_M, text="m")
    assert win._browser_active and win._pending_op == "move"
    press(win, key)
    assert not win._browser_active
    assert win._pending_op is None and win._pending_sel is None
    win._update_status()
    assert "picking" not in win._status.currentMessage()


def test_a_destination_picked_in_the_overlay_ends_the_pick(win, tmp_path):
    _one_selection(win)
    dest = tmp_path / "out"
    dest.mkdir()
    press(win, Qt.Key.Key_C, text="c")
    win._embedded_browser.destination_picked.emit(dest)
    assert win._pending_op is None and win._pending_sel is None
    deadline = 200
    while win._ops_busy and deadline:
        QApplication.processEvents()
        QThread.msleep(10)
        deadline -= 1
    assert not win._ops_busy
    win._flash_until = None
    win._update_status()
    assert "picking" not in win._status.currentMessage()


def test_each_binding_is_listed_once():
    from photocull.window import HelpOverlay
    rows = [row for _, items in HelpOverlay._SECTIONS for row in items]
    assert len({desc for _, desc in rows}) == len(rows)
