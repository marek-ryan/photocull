"""Stage 3 of a folder per panel: the layout comes back after a restart, a
tree and its own subfolder open side by side and share their marks, and a
rename moves the photo's saved flags in every record holding it."""

import os
import shutil
import sys
from pathlib import Path

import pytest
from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import QApplication, QMessageBox

from photocull import browser as browser_module, cli, session, settings, state
from photocull import window as window_module
from photocull.jumps import Jumps
from photocull.paths import tilde
from photocull.state import AppState, Mark

import test_split_panels
from conftest import save_photo, scene
from test_split_panels import (
    BASE, CTRL, NONE, SHIFT, _Box, flashed, open_in, press, prompt_text, shots, split, wait_for,
)
from test_split_panels_2 import pick_dest

folders, win, live = test_split_panels.folders, test_split_panels.win, test_split_panels.live


@pytest.fixture(autouse=True)
def reopened(monkeypatch):
    """The folder that reopens is set by most tests here; it goes back after."""
    monkeypatch.setattr(settings, "last_dir", "")
    monkeypatch.setattr(settings, "last_recursive", False)


def stored() -> object:
    return QSettings("photocull", "photocull").value("layout")


def restart(monkeypatch) -> None:
    """Read the layout and the folder that reopens back from disk, as a new
    process does. Every other setting stays as the test has it."""
    for name, value in (("layout", None), ("last_dir", ""), ("last_recursive", False)):
        monkeypatch.setattr(settings, name, value)
    names = ("show_hidden", "dynamic_select", "date_source", "persist_marks", "group_mode",
             "group_similar", "browser_sort", "browser_sort_reverse", "live_refresh",
             "link_names")
    kept = {name: getattr(settings, name) for name in names}
    settings.load_persisted()
    for name, value in kept.items():
        setattr(settings, name, value)


def close(win) -> QCloseEvent:
    event = QCloseEvent()
    win.closeEvent(event)
    return event


def panel(path: Path, photo: Path | None = None, view: str = "image", tree: bool = False) -> dict:
    return {"dir": str(path), "tree": tree, "photo": photo and str(photo), "view": view}


def save_layout(mode_active: tuple[int, int], *panels: dict) -> None:
    """A layout saved at the last close, its left folder the one that reopens."""
    mode, active = mode_active
    settings.set_layout({"mode": mode, "active": active, "panels": list(panels)})
    settings.set_last_dir(Path(panels[0]["dir"]), panels[0]["tree"])


def started(open_window, monkeypatch, recursive: bool = False):
    """A plain `photocull` launch: the layout read back, the window on its
    left folder, then the panels put back."""
    restart(monkeypatch)
    st, plan, active, gone = cli._last_layout(recursive)
    w = open_window(st.directory, st.recursive)
    assert w.state.images == st.images
    if plan:
        w.restore_layout(plan, active, gone)
    return w, plan


@pytest.fixture
def three(tmp_path, folders):
    """A, B and C, a tree with its photos in sub/."""
    c = tmp_path / "C"
    shots(c / "sub", "c", 3)
    session.forget(c, True)
    return (*folders, c)


# ── saving the layout ─────────────────────────────────────────────────────────

def test_a_split_close_saves_the_layout(win, folders, monkeypatch):
    a, b = folders
    win._jump_panel(0, 3)
    win._set_mode(2)
    open_in(win, 1, b, recursive=True)
    win._enter_grid(1)
    win._grid_panels[1].set_selection(1)
    assert win.active_panel == 1
    assert close(win).isAccepted()
    expected = {"mode": 2, "active": 1, "panels": [
        panel(a, a / "a_3.jpg"), panel(b, b / "b_1.jpg", "grid", tree=True)]}
    assert settings.layout == expected
    restart(monkeypatch)
    assert settings.layout == expected
    assert (settings.last_dir, settings.last_recursive) == (str(a), False)


def test_a_one_folder_close_clears_the_layout(win, folders):
    a, b = folders
    save_layout((2, 1), panel(a), panel(b))
    win._set_mode(2)   # two panels, one folder
    assert close(win).isAccepted()
    assert settings.layout is None and stored() is None


@pytest.mark.parametrize("key", ["v", "p"])
def test_a_focus_close_saves_the_split_it_returns_to(win, folders, key):
    a, b = folders
    win._jump_panel(0, 2)
    split(win, b)
    win._jump_panel(1, 1)
    win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V if key == "v" else Qt.Key.Key_P, text=key)
    assert win._split_return is not None and not win._split()
    assert close(win).isAccepted()
    assert settings.layout == {"mode": 2, "active": 1, "panels": [
        panel(a, a / "a_2.jpg"), panel(b, b / "b_1.jpg")]}


def test_a_focus_close_saves_the_photo_the_focus_gives_back(win, folders):
    a, b = folders
    split(win, b)
    win._jump_panel(1, 0)
    for photo in (b / "b_0.jpg", b / "b_1.jpg"):
        win.state.toggle_select(photo, Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    assert win._current_path(win.active_panel) == b / "b_1.jpg"
    assert close(win).isAccepted()
    saved = settings.layout["panels"][1]["photo"]
    press(win, Qt.Key.Key_V, text="v")   # leaving the focus gives the split back
    assert win._split() and win._current_path(1) == b / "b_1.jpg"
    assert saved == str(b / "b_1.jpg")


def test_a_preview_close_saves_the_photo_the_preview_gives_back(win, folders):
    a, b = folders
    split(win, b)
    win._jump_panel(1, 0)
    press(win, Qt.Key.Key_P, text="p")
    assert win._preview_mode
    win._grid_panels[0].set_selection(1)
    assert win._current_path(0) == b / "b_1.jpg"
    assert close(win).isAccepted()
    saved = settings.layout["panels"][1]["photo"]
    press(win, Qt.Key.Key_P, text="p")
    assert win._split() and win._current_path(1) == b / "b_1.jpg"
    assert saved == str(b / "b_1.jpg")


def test_a_canceled_quit_writes_no_layout(win, folders, monkeypatch):
    a, b = folders

    class Cancel(_Box):
        def clickedButton(self):
            return self._buttons[QMessageBox.StandardButton.Cancel]

    monkeypatch.setattr(window_module, "QMessageBox", Cancel)
    win.state.toggle_delete(a / "a_1.jpg")
    split(win, b)
    assert not close(win).isAccepted()
    assert settings.layout is None and stored() is None

    def refuse(_path):
        raise OSError("no trash here")

    monkeypatch.setattr(window_module, "QMessageBox", _Box)   # yes, and the trash fails
    monkeypatch.setattr(state, "send2trash", refuse)
    assert not close(win).isAccepted()
    assert settings.layout is None and stored() is None


# ── putting it back ───────────────────────────────────────────────────────────

def test_a_plain_start_restores_the_layout(open_window, three, monkeypatch):
    a, b, c = three
    save_layout((3, 2), panel(a, a / "a_3.jpg"), panel(b, b / "b_1.jpg", "grid"),
                panel(c, c / "sub" / "c_1.jpg", tree=True))
    w, plan = started(open_window, monkeypatch)
    assert plan and settings.layout is None and stored() is None   # read once
    assert w.mode == 3 and w.active_panel == 2
    assert [(w.state_for(s).directory, w.state_for(s).recursive) for s in range(3)] == [
        (a, False), (b, False), (c, True)]
    assert w._slot_mode[:3] == ["image", "grid", "image"]
    assert [w._current_path(s) for s in range(3)] == [
        a / "a_3.jpg", b / "b_1.jpg", c / "sub" / "c_1.jpg"]
    assert w.state is w.state_for(2) and w.thumb_bar.state is w.state_for(2)
    assert flashed(w) == "Restored 3 panels"


def in_view(bar) -> list[Path]:
    strip = bar.widget()
    return [p for i, p in enumerate(bar.shown())
            if bar.cell_rect(i).translated(strip.pos()).intersects(bar.viewport().rect())]


def test_a_restored_grid_keeps_its_cursor_in_view_once_shown(open_window, folders, monkeypatch):
    a, b = folders
    last = shots(b, "b", 40)[-1]
    save_layout((2, 1), panel(a, a / "a_3.jpg"), panel(b, last, "grid"))
    w, _ = started(open_window, monkeypatch)
    w.resize(1366, 768)
    w.show()
    QApplication.processEvents()
    grid = w._grid_panels[1]
    row, _ = grid._pos[grid.selection]
    assert w._current_path(1) == last
    assert grid._scroll_row <= row < grid._scroll_row + grid._visible_rows()
    assert last in in_view(w.thumb_bar)


def test_linked_panels_keep_the_photos_they_were_saved_on(open_window, folders, monkeypatch):
    a, b = folders
    shots(b, "a", 5)   # the same names as A's
    monkeypatch.setattr(settings, "link_names", True)
    save_layout((2, 1), panel(a, a / "a_1.jpg"), panel(b, b / "a_3.jpg", "grid"))
    w, _ = started(open_window, monkeypatch)
    assert w._current_path(0) == a / "a_1.jpg" and w._current_path(1) == b / "a_3.jpg"


def test_a_photo_gone_since_lands_its_panel_on_the_first_one(open_window, folders, monkeypatch):
    a, b = folders
    save_layout((2, 1), panel(a, a / "a_3.jpg"), panel(b, b / "b_9.jpg"))
    w, _ = started(open_window, monkeypatch)
    assert w._current_path(0) == a / "a_3.jpg" and w._current_path(1) == b / "b_0.jpg"


def test_a_gone_or_empty_panel_folder_takes_the_left_folder(open_window, three, monkeypatch):
    a, b, c = three
    save_layout((4, 1), panel(a, a / "a_3.jpg"), panel(b), panel(c, tree=True), panel(b))
    shutil.rmtree(b)
    for photo in (c / "sub").iterdir():
        photo.unlink()
    w, _ = started(open_window, monkeypatch)
    assert w.mode == 4 and all(w.state_for(s) is w.state_for(0) for s in range(4))
    assert w.panel_imgs == [3, 3, 3, 3] and len(w._opens) == 1
    assert flashed(w) == "Restored 4 panels  ·  gone: B/, C/"


def test_a_gone_left_folder_hands_panel_1_to_the_next(open_window, folders, tmp_path,
                                                      monkeypatch):
    a, b = folders
    save_layout((2, 0), panel(a, a / "a_3.jpg"), panel(b, b / "b_1.jpg"))
    shutil.rmtree(a)
    w, plan = started(open_window, monkeypatch)
    assert plan[1] is None and settings.last_dir == str(b)
    assert w.mode == 2 and w.state_for(0).directory == b and w.state_for(1) is w.state_for(0)
    assert w._current_path(0) == w._current_path(1) == b / "b_1.jpg"
    assert flashed(w) == "Restored 2 panels  ·  gone: A/"

    # With no panel left the last folder's nearest parent opens in the browser.
    monkeypatch.setenv("HOME", str(tmp_path))
    save_layout((2, 0), panel(a), panel(b))
    shutil.rmtree(b)
    restart(monkeypatch)
    st, plan, _, _ = cli._last_layout()
    assert plan is None and st.directory == tmp_path and st.images == []


def test_a_layout_not_matching_last_dir_is_ignored(folders, monkeypatch):
    a, b = folders
    save_layout((2, 1), panel(b), panel(a))
    settings.set_last_dir(a)
    restart(monkeypatch)
    st, plan, _, _ = cli._last_layout()
    assert plan is None and st.directory == a and settings.layout is None and stored() is None

    save_layout((2, 1), panel(a), panel(b))
    restart(monkeypatch)
    st, plan, _, _ = cli._last_layout(recursive=True)   # photocull -r: the left panel was flat
    assert plan is None and st.recursive


def run_main(monkeypatch, argv: list[str]) -> list:
    """cli.main with stand-ins for the app, the window and the socket.
    Returns what happened, in order."""
    calls = []

    class App:
        aboutToQuit = type("Sig", (), {"connect": lambda *_: None})()

        def __init__(self, _argv): pass
        def setOrganizationName(self, _): pass
        def setApplicationName(self, _): pass
        def exec(self): return 0

    class Window:
        def __init__(self, st, _loader, initial_idx=None):
            calls.append(("window", st.directory, initial_idx))

        def restore_layout(self, plan, active, gone):
            calls.append(("restore", len(plan), active))

        def show(self):
            calls.append(("show",))

        load_path_str = bring_forward = lambda *_: None

    class Server:
        open_path = raise_window = type("Sig", (), {"connect": lambda *_: None})()
        stop = lambda *_: None

        def start(self):
            calls.append(("socket",))

    monkeypatch.setattr(sys, "argv", ["photocull", *argv])
    monkeypatch.setattr(cli, "try_send", lambda *_: False)
    monkeypatch.setattr(cli, "QApplication", App)
    monkeypatch.setattr(cli, "MainWindow", Window)
    monkeypatch.setattr(cli, "IPCServer", Server)
    monkeypatch.setattr(cli, "ImageLoader", lambda: None)
    monkeypatch.setattr(settings, "load_persisted", lambda: None)
    monkeypatch.setattr(cli._theme, "load_persisted", lambda: None)
    with pytest.raises(SystemExit):
        cli.main()
    return calls


def test_a_plain_start_puts_the_panels_back_once_the_socket_is_up(folders, monkeypatch):
    a, b = folders
    save_layout((2, 1), panel(a), panel(b))
    assert run_main(monkeypatch, []) == [("window", a, None), ("socket",), ("restore", 2, 1),
                                         ("show",)]


def test_a_path_launch_clears_the_layout(folders, monkeypatch):
    a, b = folders
    save_layout((2, 1), panel(a), panel(b))
    assert run_main(monkeypatch, [str(a)]) == [("window", a, None), ("socket",), ("show",)]
    assert settings.layout is None and stored() is None


# ── the photo each folder was left on ─────────────────────────────────────────

def test_a_panel_reopening_a_folder_lands_on_its_photo(win, folders):
    a, b = folders
    split(win, b)
    win._jump_panel(1, 1)
    open_in(win, 1, a)   # B closes
    open_in(win, 1, b)
    assert win._current_path(1) == b / "b_1.jpg" and win._current_path(0) == a / "a_0.jpg"


def test_a_panel_opening_a_folder_another_shows_lands_on_that_ones_photo(win, folders):
    a, b = folders
    win._jump_panel(0, 2)
    split(win, b)
    win._set_active(0)
    win._jump_panel(0, 4)
    open_in(win, 1, a)
    assert win._current_path(1) == win._current_path(0) == a / "a_4.jpg"


def test_a_panel_closed_by_a_layout_change_comes_back_at_its_photo(win, folders):
    a, b = folders
    win._jump_panel(0, 2)
    split(win, b)
    win._jump_panel(1, 1)
    win._set_active(0)
    win._set_split_mode(1, "main")
    assert win.mode == 1 and [op.state.directory for op in win._held()] == [a]
    win._set_mode(2)
    open_in(win, 1, b)
    assert win._current_path(1) == b / "b_1.jpg" and win._current_path(0) == a / "a_2.jpg"


def test_a_folder_a_preview_hides_comes_back_at_its_photo(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 2)
    split(win, b)
    win._set_active(0)
    win._jump_panel(0, 3)
    win._set_active(1)
    press(win, Qt.Key.Key_P, text="p")
    assert win._preview_mode and win._split_return is not None
    win.load_path(c)   # closes A, parked behind the preview
    win.load_path(a)
    assert win._current_path(0) == a / "a_3.jpg"


def test_a_plain_start_lands_on_the_last_photo(win, folders, open_window, monkeypatch):
    _, b = folders
    win.load_path(b)
    win._jump_panel(0, 1)
    assert close(win).isAccepted()
    w, plan = started(open_window, monkeypatch)
    assert plan is None and w._current_path(0) == b / "b_1.jpg"


def test_a_restored_layout_keeps_each_panels_photo_and_the_memory(open_window, three,
                                                                    monkeypatch):
    a, b, c = three
    memory = Jumps()
    memory.remember((a, False), a / "a_4.jpg")
    memory.remember((c, True), c / "sub" / "c_2.jpg")
    memory.save()
    save_layout((2, 1), panel(a, a / "a_3.jpg"), panel(b, b / "b_1.jpg"))
    w, _ = started(open_window, monkeypatch)
    assert [w._current_path(s) for s in range(2)] == [a / "a_3.jpg", b / "b_1.jpg"]
    w.load_path(c, recursive=True)
    assert w._current_path(0) == c / "sub" / "c_2.jpg"


# ── '' and '{c} in one panel ──────────────────────────────────────────────────

def jump(win, ch: str) -> None:
    """' then `ch`, typed: Shift first for a capital."""
    press(win, Qt.Key.Key_Apostrophe, text="'")
    if ch.isupper():
        press(win, Qt.Key.Key_Shift, SHIFT)
    press(win, Qt.Key(ord(ch.upper())), SHIFT if ch.isupper() else NONE, ch)


def back(win) -> None:
    press(win, Qt.Key.Key_O, CTRL)


def forward(win) -> None:
    press(win, Qt.Key.Key_I, CTRL)


def test_a_jump_moves_only_the_active_panel(win, three, monkeypatch):
    a, b, c = three
    monkeypatch.setattr(browser_module, "_MARKS", {"c": c / "sub"})
    win._jump_panel(0, 3)
    split(win, b)
    jump(win, "c")
    assert win.state_for(1).directory == c / "sub" and flashed(win) == "sub/"
    jump(win, "'")
    assert win.state_for(1).directory == b and win.mode == 2 and win.active_panel == 1
    assert win._current_path(0) == a / "a_3.jpg"


def test_each_panel_has_its_own_quote_quote(win, three):
    a, b, c = three
    split(win, b)
    open_in(win, 1, c, recursive=True)   # panel 2 left B
    open_in(win, 0, b)                   # panel 1 left A
    jump(win, "'")
    assert [win.state_for(s).directory for s in range(2)] == [a, c]
    win._set_active(1)
    jump(win, "'")
    assert [win.state_for(s).directory for s in range(2)] == [a, b]


def test_quote_quote_follows_each_panel_from_three_to_two(win, three, tmp_path):
    a, b, c = three
    d = tmp_path / "D"
    shots(d, "d", 2)
    win._set_mode(3)
    open_in(win, 0, b)
    open_in(win, 0, a)                   # panel 1 left B
    open_in(win, 2, d)
    open_in(win, 2, c, recursive=True)   # panel 3 left D
    open_in(win, 1, b)
    win._set_active(2)
    win._set_split_mode(2, "side")
    assert [win.state_for(s).directory for s in range(2)] == [a, c] and win.active_panel == 1
    jump(win, "'")
    assert win.state_for(1).directory == d
    win._set_active(0)
    jump(win, "'")
    assert [win.state_for(s).directory for s in range(2)] == [b, d]


def test_a_new_panel_goes_back_where_the_active_one_does(win, folders):
    a, b = folders
    split(win, b)
    win._set_mode(3)
    win._set_active(2)
    jump(win, "'")
    assert [win.state_for(s).directory for s in range(3)] == [a, b, a]
    win._set_mode(2)
    assert win._jumps.previous(2) is None   # a panel dropped takes its '' along


def test_a_whole_window_open_goes_on_from_the_active_panel(win, three):
    _, b, c = three
    split(win, b)
    win.load_path(c, recursive=True)
    assert win.mode == 1
    jump(win, "'")
    assert win.state.directory == b
    jump(win, "'")
    assert win.state.directory == c and win.state.recursive


def test_one_panel_keeping_this_folder_goes_back_to_the_left_one(win, folders):
    a, b = folders
    split(win, b)
    win._set_split_mode(1, "this")
    assert win.state.directory == b
    jump(win, "'")
    assert win.state.directory == a


def test_a_jump_from_a_preview_gives_the_split_back_first(win, folders):
    a, b = folders
    split(win, b)
    press(win, Qt.Key.Key_P, text="p")
    assert win._preview_mode and win._split_return is not None
    press(win, Qt.Key.Key_Apostrophe, text="'")   # names the way back of the panel it moves
    assert [(c.key, c.text) for c in win._chord_menu._cells][:1] == [("'", tilde(a))]
    press(win, Qt.Key.Key_Apostrophe, text="'")
    assert not win._preview_mode and win.mode == 2 and win.active_panel == 1
    assert [win.state_for(s).directory for s in range(2)] == [a, a]


def test_a_split_focus_refuses_a_jump(win, folders):
    a, b = folders
    split(win, b)
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    jump(win, "'")
    assert flashed(win) == "Leave the focus first: v"
    assert win.state.focused and [op.state.directory for op in win._held()] == [b, a]


def test_number_keys_in_a_split_focus_keep_each_panels_quote_quote(win, folders):
    a, b = folders
    split(win, b)
    for photo in (b / "b_0.jpg", b / "b_1.jpg"):
        win.state.toggle_select(photo, Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    press(win, Qt.Key.Key_1, text="1")
    press(win, Qt.Key.Key_V, text="v")
    assert win._split() and win.active_panel == 1
    jump(win, "'")
    assert [win.state_for(s).directory for s in range(2)] == [a, a]


def test_a_mark_with_no_photos_opens_the_browser_in_the_panel(win, folders, tmp_path,
                                                              monkeypatch):
    a, b = folders
    c = tmp_path / "C"
    shots(c / "sub", "c", 2)
    monkeypatch.setattr(browser_module, "_MARKS", {"c": c})
    win.resize(1366, 768)
    win.show()
    split(win, b)
    QApplication.processEvents()
    jump(win, "c")
    assert win._browser_target == 1 and win._browser_slot == 1
    assert win._embedded_browser._current == c
    assert [win.state_for(s).directory for s in range(2)] == [a, b]


def test_a_restored_layout_starts_with_no_last_folders(open_window, folders, monkeypatch):
    a, b = folders
    save_layout((2, 1), panel(a), panel(b))
    w, _ = started(open_window, monkeypatch)
    assert w._split() and [w._jumps.previous(s) for s in range(4)] == [None] * 4
    assert w._jumps.spots == []
    jump(w, "'")
    assert flashed(w) == "No last folder" and w.state_for(1).directory == b
    back(w)
    assert flashed(w) == "No older folder in the jump list" and w.state_for(1).directory == b


def test_ctrl_o_on_one_panel_steps_back_from_its_own_folder(win, three, tmp_path):
    a, b, c = three
    d, e = tmp_path / "D", tmp_path / "E"
    shots(d, "d", 2)
    shots(e, "e", 2)
    win.load_path(e)
    win.load_path(a)
    split(win, b)
    open_in(win, 1, c, recursive=True)
    open_in(win, 1, d)
    back(win)
    assert win.state_for(1).directory == c and win.state_for(1).recursive
    win._set_active(0)
    back(win)   # from A, not from where panel 2 left the list
    assert [win.state_for(s).directory for s in range(2)] == [e, c]
    win._set_active(1)
    back(win)
    assert [win.state_for(s).directory for s in range(2)] == [e, b]
    forward(win)
    assert win.state_for(1).directory == c and win.state_for(0).directory == e


def test_a_file_operation_holds_ctrl_o_back_in_its_place(win, folders, tmp_path):
    a, b = folders
    c, d = tmp_path / "C", tmp_path / "D"
    shots(c, "c", 2)
    shots(d, "d", 2)
    split(win, b)
    open_in(win, 1, c)
    win._ops_busy = True
    back(win)
    assert flashed(win) == "A file operation is still running."
    win._ops_busy = False
    open_in(win, 1, d)   # B stays behind C on the list
    back(win)
    back(win)
    assert [win.state_for(s).directory for s in range(2)] == [a, b]


def test_ctrl_o_past_a_folder_under_another_path_goes_on_the_next_press(open_window, tree,
                                                                         folders, tmp_path,
                                                                         monkeypatch):
    a, b = folders
    (tmp_path / "L").symlink_to(tree)
    w = open_window(tree, recursive=True)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    w.load_path(a)
    split(w, tmp_path / "L" / "sub")
    open_in(w, 1, b)
    back(w)
    forward(w)
    w._set_active(0)
    back(w)
    assert w.state_for(0).directory == tree and w.state_for(0).recursive
    w._set_active(1)
    back(w)   # L/sub, inside the tree panel 1 shows now under another path
    assert flashed(w) == "sub/ is panel 1's folder under another path"
    assert w.state_for(1).directory == b
    back(w)
    assert w.state_for(1).directory == a


# ── rename across records ─────────────────────────────────────────────────────

def test_a_rename_moves_every_saved_tree_record(tmp_path):
    root = tmp_path / "shots"
    sub = root / "proj" / "round-2"
    sub.mkdir(parents=True)
    (root / "proj" / "round-1").mkdir()
    photo = save_photo(scene(1, (64, 48)), sub / "a.jpg")
    namesake = save_photo(scene(2, (64, 48)), root / "proj" / "round-1" / "a.jpg")
    flat = AppState.from_directory(sub)
    flat.toggle_delete(photo)
    session.save(flat)
    for top in (sub, root / "proj", root):
        tree = AppState.from_directory(top, True)
        tree.toggle_select(photo, Mark.SELECT_B)
        tree.toggle_select(namesake, Mark.SELECT_A)
        session.save(tree)
    beside = AppState.from_directory(namesake.parent)
    beside.toggle_delete(namesake)
    session.save(beside)
    dirs = session._load()
    dirs[session._key(sub)]["files"]["b.jpg"] = ["A", 1, 1]   # left by a file gone from that name
    session._save(dirs)

    new = photo.with_name("b.jpg")
    os.rename(photo, new)
    session.rename(photo, new)
    assert list(session.saved(sub)) == ["b.jpg"] and session.saved(sub)["b.jpg"][0] == "x"
    assert list(session.saved(sub, True)) == ["b.jpg"]
    assert sorted(session.saved(root / "proj", True)) == ["round-1/a.jpg", "round-2/b.jpg"]
    assert sorted(session.saved(root, True)) == ["proj/round-1/a.jpg", "proj/round-2/b.jpg"]
    assert list(session.saved(namesake.parent)) == ["a.jpg"]
    again = AppState.from_directory(root, True)
    session.restore(again)
    assert again.selections == {new: Mark.SELECT_B, namesake: Mark.SELECT_A}


def test_undo_of_a_rename_moves_the_tree_records_back(open_window, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    monkeypatch.setattr(settings, "last_dir", "")
    tree_root = tmp_path / "rounds"
    sub = tree_root / "round-2"
    photos = shots(sub, "s", 3)
    tree = AppState.from_directory(tree_root, True)   # saved by an earlier open of the tree
    tree.toggle_delete(photos[1])
    session.save(tree)
    w = open_window(sub)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    w.state.toggle_select(photos[1], Mark.SELECT_A)
    w._save_session()
    w._start_rename(photos[1])
    w._rename_prompt._edit.setText("s_renamed.jpg")
    press(w, Qt.Key.Key_Return)
    assert (sub / "s_renamed.jpg").exists()
    assert list(session.saved(tree_root, True)) == ["round-2/s_renamed.jpg"]
    assert list(session.saved(sub)) == ["s_renamed.jpg"]
    press(w, Qt.Key.Key_U, CTRL)
    assert wait_for(lambda: not w._ops_busy and photos[1].exists())
    assert list(session.saved(tree_root, True)) == ["round-2/s_1.jpg"]
    assert list(session.saved(sub)) == ["s_1.jpg"]
    w.state.toggle_delete(photos[0])
    w._save_session()
    assert "Another window" not in flashed(w)
    assert session.saved(tree_root, True)["round-2/s_1.jpg"][0] == "x"


def test_a_rename_moves_a_carried_record_of_an_open_folder(win, folders, tmp_path):
    a, _ = folders
    t = tmp_path / "T"
    shots(t / "sub", "t", 2)
    win._set_mode(2)
    open_in(win, 1, t, recursive=True)
    late_a = save_photo(scene(70, (64, 48)), a / "late.jpg")   # after the listing: no live refresh
    late_t = save_photo(scene(71, (64, 48)), t / "sub" / "late.jpg")
    left, right = win._open_of(win.state_for(0)), win._open_of(win.state_for(1))
    left.carried["late.jpg"] = session.record_for(late_a, Mark.DELETE, None)
    right.carried["sub/late.jpg"] = session.record_for(late_t, None, Mark.SELECT_B)
    right.carried["late.jpg"] = ["x", 1, 1]   # T's own late.jpg, gone since

    for photo in (late_t, late_a):
        win._start_rename(photo)
        win._rename_prompt._edit.setText("late2.jpg")
        press(win, Qt.Key.Key_Return)
        assert photo.with_name("late2.jpg").exists()
    assert sorted(left.carried) == ["late2.jpg"]
    assert sorted(right.carried) == ["late.jpg", "sub/late2.jpg"]
    for st in (win.state_for(0), win.state_for(1)):
        st.toggle_delete(st.images[0])
    win._save_session()
    assert sorted(session.saved(a)) == ["a_0.jpg", "late2.jpg"]
    assert sorted(session.saved(t, True)) == ["late.jpg", "sub/late2.jpg", "sub/t_0.jpg"]


def marked_copy_gone(sub: Path, root: Path) -> tuple[Path, Path]:
    """a_0.jpg and b.jpg, a copy with the same size and time. b.jpg is marked
    in the subfolder's record and the tree's, then goes outside the app."""
    a = shots(sub, "a", 2)[0]
    dup = sub / "b.jpg"
    shutil.copy2(a, dup)
    for st in (AppState.from_directory(sub), AppState.from_directory(root, True)):
        st.toggle_delete(dup)
        session.save(st)
    dup.unlink()
    return a, dup


def test_a_rename_onto_a_name_left_by_a_gone_photo_takes_no_mark(tmp_path):
    root = tmp_path / "root"
    sub = root / "sub"
    a, dup = marked_copy_gone(sub, root)
    new = a.with_name(dup.name)
    os.rename(a, new)
    session.rename(a, new)   # a browser rename, neither folder open
    for st in (AppState.from_directory(sub), AppState.from_directory(root, True)):
        session.restore(st)
        assert st.marks == {}, st.directory


def test_a_rename_in_the_open_subfolder_drops_the_trees_stale_record_too(open_window, folders,
                                                                         tmp_path, monkeypatch):
    root = tmp_path / "root"
    sub = root / "sub"
    a, dup = marked_copy_gone(sub, root)
    w = open_window(sub)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    w._start_rename(a)
    w._rename_prompt._edit.setText(dup.name)
    press(w, Qt.Key.Key_Return)
    assert dup.exists() and not a.exists()
    assert "b.jpg" not in flags(sub)
    tree = AppState.from_directory(root, True)
    session.restore(tree)
    assert tree.marks == {}


def test_a_mark_renamed_by_another_window_survives_this_windows_next_saves(open_window, folders,
                                                                           tmp_path):
    t = tmp_path / "T"
    photos = shots(t / "sub", "s", 3)
    w = open_window(t, recursive=True)
    w.state.toggle_delete(photos[1])
    w._save_session()
    new = photos[1].with_name("z.jpg")
    os.rename(photos[1], new)
    session.rename(photos[1], new)   # the other window's browser rename
    w.state.toggle_delete(photos[0])
    w._save_session()   # merges: the other window wrote since
    assert flags(t, True) == {"sub/s_0.jpg": "x", "sub/z.jpg": "x"}
    w.state.toggle_delete(photos[2])
    w._save_session()
    assert flags(t, True) == {"sub/s_0.jpg": "x", "sub/s_2.jpg": "x", "sub/z.jpg": "x"}


# ── a tree beside its own subfolder ───────────────────────────────────────────

@pytest.fixture
def tree(tmp_path, folders):
    """T, a tree whose own photos have the names of those in its subfolder."""
    t = tmp_path / "T"
    shots(t, "a", 2)
    shots(t / "sub", "a", 3)
    session.forget(t, True)
    return t


def beside(open_window, t: Path, monkeypatch):
    """T as a tree in the left panel, T/sub flat in the right, active."""
    w = open_window(t, recursive=True)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    w._set_mode(2)
    open_in(w, 1, t / "sub")
    return w, w.state_for(0), w.state_for(1)


def flags(directory: Path, recursive: bool = False) -> dict:
    return {name: rec[0] for name, rec in session.saved(directory, recursive).items()}


def test_a_mark_in_either_shows_in_both(open_window, tree, monkeypatch):
    sub = tree / "sub"
    w, t, s = beside(open_window, tree, monkeypatch)
    assert s.marks is t.marks and s.selections is t.selections and t.shared and s.shared
    assert w._current_path(1) == sub / "a_0.jpg"
    press(w, Qt.Key.Key_X, text="x")
    t.toggle_delete(tree / "a_1.jpg")
    t.toggle_select(sub / "a_1.jpg", Mark.SELECT_A)
    t.toggle_select(tree / "a_0.jpg", Mark.SELECT_A)
    assert t.is_delete(sub / "a_0.jpg") and s.is_delete(sub / "a_0.jpg")
    assert (s.delete_count(), t.delete_count()) == (1, 2)
    assert s.get_selection(Mark.SELECT_A) == [sub / "a_1.jpg"] and t.selection_count(Mark.SELECT_A) == 2
    w._refresh_file_selection()
    w._flash_until = None
    w._update_status()
    assert "1 marked x" in flashed(w) and "also marked 1 in T/" in flashed(w)
    assert "sel A:1 " in flashed(w)
    assert w._grid_panels[0]._file_marks is w._grid_panels[1]._file_marks is s.selections


def test_each_folder_saves_its_own_records(open_window, tree, monkeypatch):
    sub = tree / "sub"
    w, t, s = beside(open_window, tree, monkeypatch)
    t.toggle_select(tree / "a_0.jpg", Mark.SELECT_C)   # a name its subfolder has too
    s.toggle_delete(sub / "a_1.jpg")
    w._save_session()
    assert flags(tree, True) == {"a_0.jpg": "C", "sub/a_1.jpg": "x"}
    assert flags(sub) == {"a_1.jpg": "x"}
    alone = AppState.from_directory(sub)
    session.restore(alone)
    assert alone.marks == {sub / "a_1.jpg": Mark.DELETE} and not alone.selections


def test_a_folder_flat_and_as_a_tree_share_their_marks(open_window, tree, monkeypatch):
    sub = tree / "sub"
    w = open_window(tree)
    w._set_mode(2)
    open_in(w, 1, tree, recursive=True)
    flat, t = w.state_for(0), w.state_for(1)
    assert flat is not t and flat.marks is t.marks and len(w._opens) == 2
    t.toggle_delete(tree / "a_1.jpg")
    t.toggle_delete(sub / "a_1.jpg")
    assert flat.is_delete(tree / "a_1.jpg") and (flat.delete_count(), t.delete_count()) == (1, 2)
    w._save_session()
    assert flags(tree) == {"a_1.jpg": "x"} and flags(tree, True) == {"a_1.jpg": "x", "sub/a_1.jpg": "x"}


def test_the_open_in_the_window_wins_on_join(open_window, tree, monkeypatch):
    sub = tree / "sub"
    solo = AppState.from_directory(sub)   # the subfolder's last session on its own
    solo.toggle_delete(sub / "a_0.jpg")
    solo.toggle_select(sub / "a_1.jpg", Mark.SELECT_A)
    solo.toggle_select(sub / "a_2.jpg", Mark.SELECT_C)
    session.save(solo)
    w = open_window(tree, recursive=True)
    t = w.state
    t.toggle_delete(sub / "a_1.jpg")
    t.toggle_select(sub / "a_2.jpg", Mark.SELECT_B)
    w._set_mode(2)
    open_in(w, 1, sub)
    assert w.state_for(1).marks is t.marks
    assert t.marks == {sub / "a_1.jpg": Mark.DELETE}   # no x added, the live one stays
    assert t.selections == {sub / "a_1.jpg": Mark.SELECT_A, sub / "a_2.jpg": Mark.SELECT_B}
    assert flags(sub) == {"a_1.jpg": "xA", "a_2.jpg": "B"}   # written again at once
    assert flashed(w) == ("Restored 1 selected from last time  ·  "
                          "sub/: 2 marks saved only there, not restored")


def test_the_joiners_dropped_mark_stays_dropped_after_a_merge(open_window, tree, monkeypatch):
    sub = tree / "sub"
    solo = AppState.from_directory(sub)
    solo.toggle_delete(sub / "a_0.jpg")
    session.save(solo)
    w, t, s = beside(open_window, tree, monkeypatch)
    assert not t.is_delete(sub / "a_0.jpg")
    other = AppState.from_directory(sub)   # another window on the subfolder
    session.restore(other)
    other.toggle_select(sub / "a_1.jpg", Mark.SELECT_B)
    session.save(other)
    s.toggle_delete(sub / "a_2.jpg")
    w._save_session()
    assert "Another window" in flashed(w)
    assert flags(sub) == {"a_1.jpg": "B", "a_2.jpg": "x"}
    again = AppState.from_directory(sub)
    session.restore(again)
    assert again.marks == {sub / "a_2.jpg": Mark.DELETE}


def test_quit_ctrl_d_and_fewer_panels_count_a_photo_once(open_window, tree, monkeypatch):
    sub = tree / "sub"
    w, t, s = beside(open_window, tree, monkeypatch)
    asked = []
    monkeypatch.setattr(w, "_ask", lambda *args: asked.append(args) or False)
    s.toggle_delete(sub / "a_0.jpg")
    t.toggle_delete(tree / "a_1.jpg")
    press(w, Qt.Key.Key_Q, text="q")
    press(w, Qt.Key.Key_D, CTRL)
    assert asked == [("Quit", "Quit photocull?", "2 image(s) still marked for deletion: 2 in T/."),
                     ("Confirm deletion", "Move 1 image(s) in sub/ to trash?",
                      "The other folders keep their marks: 1 in T/.")]
    monkeypatch.setattr(settings, "persist_marks", False)
    press(w, Qt.Key.Key_1, text="1")
    assert prompt_text(w)[1:3] == ["This folder   sub/  ·  forgets 1 marked", "Main folder   T/"]


def test_ctrl_d_in_the_subfolder_drops_it_from_the_tree(open_window, tree, monkeypatch):
    sub = tree / "sub"
    gone = sub / "a_0.jpg"
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())
    w, t, s = beside(open_window, tree, monkeypatch)
    s.toggle_delete(gone)
    t.toggle_delete(tree / "a_1.jpg")
    w._save_session()
    press(w, Qt.Key.Key_D, CTRL)
    assert wait_for(lambda: not w._ops_busy)
    assert not gone.exists() and gone not in t.images and gone not in s.images
    assert len(t.images) == 4 and t.marks == {tree / "a_1.jpg": Mark.DELETE}
    assert w._current_path(1) == sub / "a_1.jpg" and w._current_path(0) == tree / "a_0.jpg"
    assert flashed(w) == "Deleted 1 image(s)."
    assert flags(tree, True) == {"a_1.jpg": "x"} and flags(sub) == {}
    monkeypatch.setattr(settings, "live_refresh", True)
    for op in w._opens:
        op.dirty = True
    w._relist()   # the tree's list no longer holds it, so nothing is gone from the folder
    assert flashed(w) == "Deleted 1 image(s)."


def trash_focus_of(w, s, photos) -> None:
    """Select `photos` in the subfolder panel, focus them and trash the lot."""
    for path in photos:
        s.toggle_select(path, Mark.SELECT_A)
    w._set_active(1)
    w._enter_focus(Mark.SELECT_A)
    assert s.focused and w._parked
    w._confirm_delete_selected(Mark.SELECT_A)
    assert wait_for(lambda: not w._ops_busy)
    assert not any(p.exists() for p in photos)
    assert not s.focused and w._split()   # the focus went empty: the split is back


def test_trashing_a_focus_in_the_subfolder_keeps_the_tree_panel_on_its_photo(open_window, tree,
                                                                             monkeypatch):
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())
    w, t, s = beside(open_window, tree, monkeypatch)
    shown = t.images[-1]
    trashed = [p for p in s.images if p != shown and t.images.index(p) < len(t.images) - 1][:2]
    assert len(trashed) == 2
    w.panel_imgs[0] = t.images.index(shown)
    w._refresh_all()
    assert w._current_path(0) == shown
    trash_focus_of(w, s, trashed)
    assert w.state_for(0) is t and w._current_path(0) == shown


def test_trashing_the_photo_a_parked_tree_panel_shows_lands_it_on_the_next(open_window, tree,
                                                                           monkeypatch):
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())
    last = save_photo(scene(80, (64, 48)), tree / "sub" / "z.jpg")
    os.utime(last, (BASE - 600, BASE - 600))
    w, t, s = beside(open_window, tree, monkeypatch)
    ours = [p for p in t.images if p.parent == tree / "sub"]
    shown, trashed = ours[1], ours[:2]   # it and a photo before it in the tree's list
    rest = t.images[t.images.index(shown) + 1:]
    landing = rest[0]
    assert landing not in trashed and rest[-1] == last != landing
    w.panel_imgs[0] = t.images.index(shown)
    w._refresh_all()
    trash_focus_of(w, s, trashed)
    assert w.state_for(0) is t and w._current_path(0) == landing


def test_quit_trash_trashes_a_shared_photo_once(open_window, tree, monkeypatch):
    sub = tree / "sub"
    trashed = []

    def trash(path):
        trashed.append(Path(path))
        Path(path).unlink()

    monkeypatch.setattr(state, "send2trash", trash)
    monkeypatch.setattr(window_module, "QMessageBox", _Box)
    _Box.shown = []
    w, t, s = beside(open_window, tree, monkeypatch)
    s.toggle_delete(sub / "a_0.jpg")
    t.toggle_delete(tree / "a_1.jpg")
    assert close(w).isAccepted()
    assert sorted(trashed) == [tree / "a_1.jpg", sub / "a_0.jpg"]
    assert _Box.shown[:2] == ["2 image(s) marked for deletion.",
                              "2 in T/\nMove them to trash before quitting?"]
    assert flags(tree, True) == {} and flags(sub) == {}


def test_a_move_out_of_the_subfolder_leaves_the_tree(open_window, tree, folders, monkeypatch):
    _, b = folders
    sub = tree / "sub"
    (tree / "other").mkdir()
    w, t, s = beside(open_window, tree, monkeypatch)
    s.toggle_delete(sub / "a_1.jpg")
    s.toggle_select(sub / "a_1.jpg", Mark.SELECT_A)
    w._save_session()
    pick_dest(w, b)
    assert (b / "a_1.jpg").exists()
    assert sub / "a_1.jpg" not in t.images and sub / "a_1.jpg" not in s.images
    assert not t.marks and not t.selections
    assert flags(tree, True) == {} and flags(sub) == {}

    s.toggle_select(sub / "a_2.jpg", Mark.SELECT_A)   # into another subfolder of the tree
    pick_dest(w, tree / "other")
    assert tree / "other" / "a_2.jpg" in t.images and sub / "a_2.jpg" not in t.images
    assert s.images == [sub / "a_0.jpg"] and len(t.images) == 4
    assert flashed(w) == "Moved 1 image. In panel 1.  Ctrl+U undoes it."


def test_a_rename_in_the_subfolder_keeps_the_mark_in_both(open_window, tree, monkeypatch):
    sub = tree / "sub"
    old, new = sub / "a_1.jpg", sub / "z.jpg"
    w, t, s = beside(open_window, tree, monkeypatch)
    s.toggle_delete(old)
    s.toggle_select(old, Mark.SELECT_B)
    w._save_session()
    w._start_rename(old)
    w._rename_prompt._edit.setText("z.jpg")
    press(w, Qt.Key.Key_Return)
    assert new.exists()
    assert new in t.images and new in s.images and old not in t.images + s.images
    assert s.marks is t.marks and t.marks == {new: Mark.DELETE} and t.selections == {new: Mark.SELECT_B}
    assert flags(sub) == {"z.jpg": "xB"} and flags(tree, True) == {"sub/z.jpg": "xB"}
    press(w, Qt.Key.Key_U, CTRL)
    assert wait_for(lambda: not w._ops_busy and old.exists())
    assert t.marks == {old: Mark.DELETE} and t.selections == {old: Mark.SELECT_B}
    assert flags(sub) == {"a_1.jpg": "xB"} and flags(tree, True) == {"sub/a_1.jpg": "xB"}


def test_closing_one_of_the_pair_splits_the_marks(open_window, tree, monkeypatch):
    sub = tree / "sub"
    w, t, s = beside(open_window, tree, monkeypatch)
    t.toggle_delete(tree / "a_0.jpg")
    s.toggle_delete(sub / "a_0.jpg")
    s.toggle_select(sub / "a_1.jpg", Mark.SELECT_A)
    w._set_mode(1, "this")   # the subfolder's panel is active: the tree closes
    assert w.state is s and len(w._opens) == 1 and not s.shared
    assert s.marks == {sub / "a_0.jpg": Mark.DELETE} and s.selections == {sub / "a_1.jpg": Mark.SELECT_A}
    assert w._grid_panels[0]._file_marks is s.selections and w.thumb_bar._marks == s.selections
    assert flashed(w) == "Closed T/ (1 marked, kept)"
    assert flags(tree, True) == {"a_0.jpg": "x", "sub/a_0.jpg": "x", "sub/a_1.jpg": "A"}

    w._set_mode(2)   # the tree beside it again, then the subfolder closes
    open_in(w, 1, tree, recursive=True)
    t = w.state_for(1)
    assert t.marks is s.marks and t.marks == {tree / "a_0.jpg": Mark.DELETE,
                                              sub / "a_0.jpg": Mark.DELETE}
    w._set_mode(1, "this")
    assert w.state is t and not t.shared and t.selections == {sub / "a_1.jpg": Mark.SELECT_A}
    assert t.marks == {tree / "a_0.jpg": Mark.DELETE, sub / "a_0.jpg": Mark.DELETE}
    assert flashed(w) == "Closed sub/"


def test_a_tree_joining_two_rounds_keeps_both_rounds_marks(open_window, folders, tmp_path,
                                                          monkeypatch):
    rounds = tmp_path / "rounds"
    r1, r2 = shots(rounds / "r1", "p", 2), shots(rounds / "r2", "p", 2)   # one set of names
    session.forget(rounds, True)
    w = open_window(rounds / "r1")
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    w._set_mode(3)
    open_in(w, 1, rounds / "r2")
    s1, s2 = w.state_for(0), w.state_for(1)
    s1.toggle_delete(r1[0])
    s2.toggle_select(r2[1], Mark.SELECT_B)
    open_in(w, 2, rounds, recursive=True)
    t = w.state_for(2)
    assert s1.marks is s2.marks is t.marks and s1.selections is s2.selections is t.selections
    assert t.marks == {r1[0]: Mark.DELETE} and t.selections == {r2[1]: Mark.SELECT_B}
    assert (s1.delete_count(), s2.delete_count(), t.delete_count()) == (1, 0, 1)

    w._set_active(0)
    w._set_mode(2, "side")   # the tree closes
    assert len(w._opens) == 2 and s1.marks is not s2.marks and not (s1.shared or s2.shared)
    assert s1.marks == {r1[0]: Mark.DELETE} and not s1.selections
    assert not s2.marks and s2.selections == {r2[1]: Mark.SELECT_B}
    assert flashed(w) == "Closed rounds/"
    assert flags(rounds, True) == {"r1/p_0.jpg": "x", "r2/p_1.jpg": "B"}


def test_zh_while_shared_keeps_one_dict_and_every_record(open_window, tree, monkeypatch):
    sub = tree / "sub"
    hid = shots(tree / ".hid", "h", 1)[0]
    dot = save_photo(scene(77, (64, 48)), sub / ".dot.jpg")
    w, t, s = beside(open_window, tree, monkeypatch)
    t.toggle_select(tree / "a_0.jpg", Mark.SELECT_C)   # a name its subfolder has too
    s.toggle_delete(sub / "a_0.jpg")
    s.toggle_select(sub / "a_1.jpg", Mark.SELECT_B)
    w._toggle_hidden()
    t, s = w.state_for(0), w.state_for(1)   # listed again
    assert s.marks is t.marks and s.selections is t.selections and t.shared and s.shared
    assert dot in s.images and dot in t.images and hid in t.images
    t.toggle_delete(hid)
    s.toggle_delete(dot)
    assert (s.delete_count(), t.delete_count()) == (2, 3)

    w._toggle_hidden()
    t, s = w.state_for(0), w.state_for(1)
    assert s.marks is t.marks and t.marks == {sub / "a_0.jpg": Mark.DELETE}
    assert t.selections == {tree / "a_0.jpg": Mark.SELECT_C, sub / "a_1.jpg": Mark.SELECT_B}
    assert w._grid_panels[0]._file_marks is w._grid_panels[1]._file_marks is t.selections
    w._save_session()
    assert flags(tree, True) == {"a_0.jpg": "C", "sub/a_0.jpg": "x", "sub/a_1.jpg": "B",
                                 ".hid/h_0.jpg": "x", "sub/.dot.jpg": "x"}
    assert flags(sub) == {"a_0.jpg": "x", "a_1.jpg": "B", ".dot.jpg": "x"}


def test_a_hidden_subfolder_shares_once_hidden_files_show(open_window, tree, monkeypatch):
    hid = tree / ".hid"
    photos = shots(hid, "h", 2)
    w = open_window(tree, recursive=True)
    w._set_mode(2)
    open_in(w, 1, hid)
    t, s = w.state_for(0), w.state_for(1)
    assert s.directory == hid and s.marks is t.marks and s.shared
    assert not set(photos) & set(t.images)
    s.toggle_delete(photos[0])
    assert (s.delete_count(), t.delete_count()) == (1, 0)
    w._toggle_hidden()
    t, s = w.state_for(0), w.state_for(1)
    assert s.marks is t.marks and t.is_delete(photos[0]) and t.delete_count() == 1
    w._save_session()
    assert flags(tree, True) == {".hid/h_0.jpg": "x"} and flags(hid) == {"h_0.jpg": "x"}


def test_zh_hide_and_show_again_keeps_a_mark_both_list(open_window, tree, monkeypatch):
    sub = tree / "sub"
    dot = save_photo(scene(77, (64, 48)), sub / ".dot.jpg")
    w, t, s = beside(open_window, tree, monkeypatch)
    w._toggle_hidden()   # shown
    s = w.state_for(1)
    s.toggle_delete(dot)
    w._save_session()
    assert flags(sub) == {".dot.jpg": "x"} and flags(tree, True) == {"sub/.dot.jpg": "x"}
    w._toggle_hidden()   # hidden: both folders carry its mark
    notes = []
    monkeypatch.setattr(w, "_flash", lambda msg, *_: notes.append(msg))
    w._toggle_hidden()   # shown again, in both at once: the first restored puts its x back
    t, s = w.state_for(0), w.state_for(1)
    assert dot in s.images and dot in t.images
    assert not [n for n in notes if "not restored" in n]
    assert s.is_delete(dot) and t.is_delete(dot)
    w._save_session()
    assert flags(sub) == {".dot.jpg": "x"} and flags(tree, True) == {"sub/.dot.jpg": "x"}


def test_a_mark_cleared_in_the_tree_stays_cleared_once_zh_shows_it_again(open_window, tree,
                                                                         monkeypatch):
    sub = tree / "sub"
    dot = save_photo(scene(77, (64, 48)), sub / ".dot.jpg")
    monkeypatch.setattr(settings, "show_hidden", True)
    w, t, s = beside(open_window, tree, monkeypatch)
    s.toggle_delete(dot)
    w._save_session()
    w._set_active(0)
    w._set_mode(1, "this")   # sub closes, its record keeps the x
    t = w.state
    t.toggle_delete(dot)
    w._save_session()
    assert "sub/.dot.jpg" not in flags(tree, True) and flags(sub) == {".dot.jpg": "x"}
    w._toggle_hidden()   # hidden
    w._set_mode(2)
    open_in(w, 1, sub)   # sub lists no hidden photo, so its x is carried
    notes = []
    monkeypatch.setattr(w, "_flash", lambda msg, *_: notes.append(msg))
    w._toggle_hidden()   # shown in both at once: the tree restores first
    t, s = w.state_for(0), w.state_for(1)
    assert dot in t.images and dot in s.images
    assert not t.is_delete(dot) and not t.marks
    assert "sub/: 1 mark saved only there, not restored" in notes
    assert flags(sub) == {}


def test_linked_stepping_goes_to_the_same_photo_first(open_window, tree, monkeypatch):
    sub = tree / "sub"
    monkeypatch.setattr(settings, "link_names", True)
    w, t, s = beside(open_window, tree, monkeypatch)
    press(w, Qt.Key.Key_L, text="l")
    assert w._current_path(1) == sub / "a_1.jpg"
    assert w._current_path(0) == sub / "a_1.jpg"   # not the tree's own a_1.jpg


def test_a_pick_in_the_subfolder_panel_stays_there(open_window, tree, monkeypatch):
    sub = tree / "sub"
    w, t, s = beside(open_window, tree, monkeypatch)
    open_in(w, 1, sub / "a_2.jpg")
    assert w.state_for(1) is s and w.state_for(0) is t
    assert w._current_path(1) == sub / "a_2.jpg" and w._current_path(0) == tree / "a_0.jpg"


def test_two_spellings_of_one_folder_are_refused(open_window, tree, folders, tmp_path, monkeypatch):
    _, b = folders
    shots(tree / "other", "o", 1)
    (tree / "link").symlink_to(tree / "other")
    (tree / "out").symlink_to(b)
    (tmp_path / "L").symlink_to(tree)
    w = open_window(tree, recursive=True)
    w._set_mode(2)
    for path in (tmp_path / "L" / "sub", tree / "link"):
        open_in(w, 1, path)
        assert w.state_for(1) is w.state_for(0) and len(w._opens) == 1
        assert flashed(w) == f"{path.name}/ is panel 1's folder under another path"
    open_in(w, 1, tree / "out")   # a symlink out of the tree, which never walks it
    out = w.state_for(1)
    assert out.directory == tree / "out" and not out.shared and out.marks is not w.state_for(0).marks


def test_a_restart_brings_back_a_tree_beside_its_subfolder_shared(open_window, tree, monkeypatch):
    sub = tree / "sub"
    w, t, s = beside(open_window, tree, monkeypatch)
    t.toggle_select(tree / "a_0.jpg", Mark.SELECT_C)
    s.toggle_select(sub / "a_1.jpg", Mark.SELECT_B)
    assert close(w).isAccepted()
    solo = AppState.from_directory(sub)   # a session of the subfolder on its own since
    session.restore(solo)
    solo.toggle_delete(sub / "a_2.jpg")
    session.save(solo)

    w, _ = started(open_window, monkeypatch)
    t, s = w.state_for(0), w.state_for(1)
    assert (t.directory, t.recursive, s.directory, s.recursive) == (tree, True, sub, False)
    assert s.marks is t.marks and s.selections is t.selections
    assert not t.marks   # the tree restored first, and its flags stand
    assert t.selections == {tree / "a_0.jpg": Mark.SELECT_C, sub / "a_1.jpg": Mark.SELECT_B}
    assert flashed(w) == "Restored 2 panels  ·  sub/: 1 mark saved only there, not restored"
    assert flags(sub) == {"a_1.jpg": "B"}


def test_a_photo_gone_or_new_outside_shows_in_both(live, open_window, tree, monkeypatch):
    sub = tree / "sub"
    w, t, s = beside(open_window, tree, monkeypatch)
    s.toggle_delete(sub / "a_2.jpg")
    (sub / "a_2.jpg").unlink()
    assert wait_for(lambda: sub / "a_2.jpg" not in t.images + s.images)
    assert flashed(w) == "1 image gone from the folder." and not t.marks
    new = save_photo(scene(98, (64, 48)), sub / "a_new.jpg")
    assert wait_for(lambda: new in s.images and new in t.images)


def test_a_rewrite_seen_by_the_tree_and_its_subfolder_reloads_once(live, open_window, tree,
                                                                    monkeypatch):
    photo = tree / "sub" / "a_1.jpg"
    w, _, _ = beside(open_window, tree, monkeypatch)
    save_photo(scene(55, (64, 48)), photo)   # written over under its own name
    dropped = []
    monkeypatch.setattr(w.loader, "invalidate", dropped.append)
    for _ in range(2):   # seen, then settled
        relist(w)
    assert dropped == [photo]


def relist(w) -> None:
    for op in w._opens:
        op.dirty = True
    w._relist()


def test_an_unmounted_subfolder_keeps_its_photos_and_records_beside_its_tree(live, open_window,
                                                                               tree, monkeypatch):
    """The subfolder's own relist skips the bare mount point an unmount
    leaves, as on its own. The tree's relist leaves it to that."""
    sub = tree / "sub"
    w, t, s = beside(open_window, tree, monkeypatch)
    s.toggle_delete(sub / "a_1.jpg")
    w._save_session()
    os.rename(sub, tree.parent / "card")
    sub.mkdir()
    relist(w)
    assert s.images == [sub / f"a_{i}.jpg" for i in range(3)] and s.is_delete(sub / "a_1.jpg")
    assert not [p for p in t.images if p.parent == sub] and t.delete_count() == 0
    assert flags(sub) == {"a_1.jpg": "x"}
    w._save_session()
    assert flags(sub) == {"a_1.jpg": "x"}


def test_a_card_swapped_in_at_the_subfolder_keeps_its_records_beside_its_tree(live, open_window,
                                                                              tree, monkeypatch):
    sub = tree / "sub"
    card = tree.parent / "card"
    w, t, s = beside(open_window, tree, monkeypatch)
    s.toggle_delete(sub / "a_1.jpg")
    w._save_session()
    os.rename(sub, card)
    sub.mkdir()
    save_photo(scene(91, (64, 48)), sub / "z_0.jpg")   # another card at the path
    relist(w)
    assert sub / "a_1.jpg" not in s.images + t.images
    assert flags(sub) == {"a_1.jpg": "x"}   # kept for when the card comes back
    shutil.rmtree(sub)
    os.rename(card, sub)
    for _ in range(2):   # seen, then settled
        relist(w)
    assert sub / "a_1.jpg" in s.images and sub / "a_1.jpg" in t.images
    assert s.is_delete(sub / "a_1.jpg")
