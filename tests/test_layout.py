import os
import time
from pathlib import Path

import pytest
from PyQt6.QtCore import QPoint, QRect, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication

from photocull import session, similar, state
from photocull.state import Mark

from conftest import burst, cache_thumb, save_photo, scene

SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier


def press(win, key, mods=Qt.KeyboardModifier.NoModifier):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, mods))


@pytest.fixture
def win(open_window, folder, monkeypatch):
    for i in range(8):
        save_photo(scene(i, (160, 120)), folder / f"IMG_{i}.jpg")
    session.forget(folder)
    w = open_window(folder)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())   # no trash dir in /tmp
    return w


@pytest.fixture
def shown(win):
    win.resize(1366, 768)
    win.show()
    win.activateWindow()
    QApplication.processEvents()
    return win


def three_up(win, photos=(2, 4, 6), active=1):
    press(win, Qt.Key.Key_3)
    win.panel_imgs[:3] = photos
    win._set_active(active)
    win._refresh_all()


def on_screen(win):
    return [win.state.images[win.panel_imgs[s]] for s in range(3)]


def settle(win) -> None:
    deadline = time.monotonic() + 10
    while win._ops_busy and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    assert not win._ops_busy


def test_3_puts_three_panels_side_by_side(shown):
    press(shown, Qt.Key.Key_3)
    QApplication.processEvents()
    assert shown.mode == 3 and shown.panel_imgs == [0, 0, 0, None]
    assert shown.active_panel == 1
    boxes = [QRect(s.mapTo(shown, QPoint()), s.size()) for s in shown._stacks[:3]]
    assert all(s.isVisible() for s in shown._stacks[:3]) and not shown._stacks[3].isVisible()
    assert len({b.top() for b in boxes}) == 1 and len({b.height() for b in boxes}) == 1
    assert boxes[0].right() < boxes[1].left() and boxes[1].right() < boxes[2].left()
    widths = [b.width() for b in boxes]
    assert max(widths) - min(widths) <= 2 and sum(widths) > shown.width() - 20


def test_3_from_the_grid(win):
    win._enter_grid(0)
    win._grid_panels[0].set_selection(5)
    press(win, Qt.Key.Key_3)
    assert win.mode == 3 and win._slot_mode[0] == "grid"


def test_3_in_preview_leaves_it_for_3_up(win):
    win._enter_preview_mode()
    win._grid_panels[0].set_selection(5)
    press(win, Qt.Key.Key_3)
    assert win.mode == 3 and not win._preview_mode
    assert win.panel_imgs[:3] == [5, 5, 5] and win._slot_mode[:3] == ["image"] * 3


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_layout_keys_on_the_preview_photo_leave_preview(win, n):
    win._enter_preview_mode()
    win._grid_panels[0].set_selection(5)
    press(win, Qt.Key.Key_Tab)
    assert win.active_panel == 1 and win._slot_mode[1] == "image"
    press(win, getattr(Qt.Key, f"Key_{n}"))
    assert win.mode == n and not win._preview_mode
    assert win.panel_imgs == [5 if s < n else None for s in range(4)]
    assert win._slot_mode[:n] == ["image"] * n


@pytest.mark.parametrize("start, end",[(2, 4), (4, 2), (1, 4), (4, 1)])
def test_switching_between_layouts(win, start, end):
    press(win, getattr(Qt.Key, f"Key_{start}"))
    win._move_panel(win.active_panel, 3)
    press(win, Qt.Key.Key_3)
    assert win.mode == 3 and win.panel_imgs == [3, 3, 3, None]
    press(win, getattr(Qt.Key, f"Key_{end}"))
    assert win.mode == end
    assert win.panel_imgs == [3 if s < end else None for s in range(4)]


@pytest.mark.parametrize("mods", [CTRL, SHIFT])
def test_h_and_l_walk_the_row(win, mods):
    three_up(win, active=0)
    seen = []
    for key in (Qt.Key.Key_L, Qt.Key.Key_L, Qt.Key.Key_L, Qt.Key.Key_H, Qt.Key.Key_H, Qt.Key.Key_H):
        press(win, key, mods)
        seen.append(win.active_panel)
    assert seen == [1, 2, 2, 1, 0, 0]
    assert win.panel_imgs[:3] == [2, 4, 6]   # nothing paged


@pytest.mark.parametrize("mods", [CTRL, SHIFT])
def test_j_and_k_stay_in_the_row(win, mods):
    three_up(win, active=2)
    for key in (Qt.Key.Key_J, Qt.Key.Key_K):
        press(win, key, mods)
        assert win.active_panel == 2


def test_tab_cycles_the_three(win):
    three_up(win, active=0)
    seen = []
    for key in (Qt.Key.Key_Tab,) * 3 + (Qt.Key.Key_Backtab,):
        press(win, key)
        seen.append(win.active_panel)
    assert seen == [1, 2, 0, 2]


def test_ctrl_hl_leave_a_grid_in_the_row(win):
    three_up(win, active=1)
    win._enter_grid(1)
    win._grid_panels[1].set_selection(6)
    press(win, Qt.Key.Key_L, CTRL)
    assert win.active_panel == 2
    press(win, Qt.Key.Key_H, CTRL)
    press(win, Qt.Key.Key_J, SHIFT)   # a row has nothing below
    assert win.active_panel == 1 and win._grid_panels[1].selection == 6


def test_ctrl_h_reaches_the_sidebar_from_the_left_panel_only(shown):
    shown._open_sidebar()
    three_up(shown, active=2)
    shown.setFocus()
    QApplication.processEvents()
    press(shown, Qt.Key.Key_H, CTRL)
    assert shown.active_panel == 1 and not shown._sidebar_has_focus()
    press(shown, Qt.Key.Key_H, CTRL)
    assert shown.active_panel == 0 and not shown._sidebar_has_focus()
    press(shown, Qt.Key.Key_H, CTRL)
    assert shown._sidebar_has_focus()


def test_ctrl_h_reaches_the_sidebar_from_the_left_column_of_4_up(shown):
    shown._open_sidebar()
    press(shown, Qt.Key.Key_4)
    shown._set_active(2)
    shown.setFocus()
    QApplication.processEvents()
    press(shown, Qt.Key.Key_H, CTRL)
    assert shown._sidebar_has_focus()


def test_p_from_3_up_drops_to_2_up(shown):
    three_up(shown, active=2)
    press(shown, Qt.Key.Key_P)
    QApplication.processEvents()
    assert shown._preview_mode and shown.mode == 2
    assert shown.panel_imgs[1:] == [6, None, None] and shown._grid_panels[0].selection == 6
    assert not shown._stacks[2].isVisible()


def test_v_focus_goes_back_to_3_up(win):
    shots = list(win.state.images)
    for path in shots[:2]:
        win.state.toggle_select(path, Mark.SELECT_A)
    three_up(win, active=1)
    press(win, Qt.Key.Key_V)
    assert win.state.focused and win.mode == 2
    press(win, Qt.Key.Key_V)
    assert not win.state.focused and win.mode == 3 and win.active_panel == 1
    # The two panels used in focus keep their photo, the third gets its own back.
    assert on_screen(win) == [shots[0], shots[1], shots[6]] and win.panel_imgs[3] is None


def test_esc_leaves_a_selection_focus_before_it_clears_anything(win):
    shots = list(win.state.images)
    for path in shots[:2]:
        win.state.toggle_select(path, Mark.SELECT_A)
    three_up(win, active=1)
    press(win, Qt.Key.Key_V)
    press(win, Qt.Key.Key_Return)
    press(win, Qt.Key.Key_Escape)   # out of the grid, still focused
    assert win.state.focused and "grid" not in win._slot_mode
    press(win, Qt.Key.Key_Escape)
    assert not win.state.focused and win.mode == 3
    assert win.state.selection_count(Mark.SELECT_A) == 2
    press(win, Qt.Key.Key_Escape)
    assert not win.state.active_selections()


def test_a_photo_trashed_from_a_panel_keeps_3_up(win):
    three_up(win, active=2)
    shots = list(win.state.images)
    win.state.toggle_delete(shots[6])
    press(win, Qt.Key.Key_D, CTRL)
    settle(win)
    assert win.mode == 3 and len(win.state.images) == 7
    assert on_screen(win) == [shots[2], shots[4], shots[7]]


def test_the_strip_and_hjkl_page_the_active_panel(win):
    three_up(win, active=2)
    win._on_thumb_clicked(0)
    press(win, Qt.Key.Key_J)
    assert win.mode == 3 and win.panel_imgs[:3] == [2, 4, 0]
    press(win, Qt.Key.Key_K)
    assert win.panel_imgs[:3] == [2, 4, 1]


def test_grid_and_back_keeps_3_up(win):
    three_up(win, active=2)
    press(win, Qt.Key.Key_Return)
    assert win._slot_mode[2] == "grid" and win._stacks[2].currentIndex() == 1
    win._grid_panels[2].set_selection(7)
    press(win, Qt.Key.Key_Return)
    assert win.mode == 3 and win._slot_mode[2] == "image" and win.panel_imgs[:3] == [2, 4, 7]
    press(win, Qt.Key.Key_Return)
    press(win, Qt.Key.Key_Escape)
    assert win.mode == 3 and win._slot_mode == ["image"] * 4


def test_a_run_from_3_up_goes_back_to_3_up(open_window, folder):
    for i, img in enumerate(burst(7, 3) + [scene(1), scene(2)]):
        path = save_photo(img, folder / f"{i}.jpg", taken=f"2025:06:14 10:00:{i:02d}")
        os.utime(path, (1_750_000_000 + i * 60,) * 2)   # file time agrees with the shot time
        cache_thumb(path)
    session.forget(folder)
    similar.forget(folder)
    win = open_window(folder)
    shots = list(win.state.images)
    at = {p.name: i for i, p in enumerate(shots)}
    three_up(win, photos=(at["4.jpg"], at["3.jpg"], at["1.jpg"]), active=2)
    press(win, Qt.Key.Key_V, SHIFT)
    assert win.state.focus_run and win.mode == 3 and win.panel_imgs[3] is None
    assert win.state.images[win.panel_imgs[win.active_panel]].name == "1.jpg"
    press(win, Qt.Key.Key_V, SHIFT)
    assert not win.state.focused and win.mode == 3 and win.active_panel == 2
    assert [p.name for p in on_screen(win)] == ["4.jpg", "3.jpg", "1.jpg"]


def test_help_search_finds_the_3_key(win):
    hits = win._help_overlay._filtered("3")
    assert [e[1] for _, entries in hits for e in entries] == ["single / two / three / quad"]
