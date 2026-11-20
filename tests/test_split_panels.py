import os
import threading
import time
from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QCloseEvent, QKeyEvent
from PyQt6.QtWidgets import QApplication, QMessageBox

from photocull import image_panel, session, settings, state, window as window_module
from photocull.state import AppState, Mark

from conftest import save_photo, scene

NONE = Qt.KeyboardModifier.NoModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier
BASE = time.time() - 3600


def press(win, key, mods=NONE, text=""):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, mods, text))


def wait_for(cond, secs: float = 5.0) -> bool:
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    return bool(cond())


def shots(folder: Path, prefix: str, n: int) -> list[Path]:
    """n photos, newest first in name order, so the default sort lists them by name."""
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for i in range(n):
        path = save_photo(scene(ord(prefix[0]) * 10 + i, (64, 48)), folder / f"{prefix}_{i}.jpg")
        os.utime(path, (BASE - i * 60, BASE - i * 60))
        made.append(path)
    session.forget(folder)
    return made


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    monkeypatch.setattr(settings, "dynamic_select", False)
    monkeypatch.setattr(settings, "date_source", "mtime")
    monkeypatch.setattr(settings, "show_hidden", False)
    a, b = tmp_path / "A", tmp_path / "B"
    shots(a, "a", 5)
    shots(b, "b", 2)
    return a, b


@pytest.fixture
def win(open_window, folders, monkeypatch):
    monkeypatch.setattr(settings, "last_dir", "")
    w = open_window(folders[0])
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    return w


def open_in(win, slot: int, path: Path, recursive: bool = False) -> None:
    """Shift+O on a panel, then a pick in the browser."""
    win._set_active(slot)
    press(win, Qt.Key.Key_O, SHIFT, "O")
    assert win._browser_active and win._browser_target == slot
    browser = win._embedded_browser
    (browser.tree_selected if recursive else browser.directory_selected).emit(path)


def split(win, b: Path) -> None:
    win._set_mode(2)
    open_in(win, 1, b)


def flashed(win) -> str:
    return win._status.currentMessage()


# ── opening a folder in one panel ─────────────────────────────────────────────

def test_shift_o_opens_the_pick_in_that_panel_only(win, folders):
    a, b = folders
    main = win.state_for(0)
    win._jump_panel(0, 3)
    split(win, b)
    assert not win._browser_active and win.mode == 2
    assert win.state_for(0) is main and win.panel_imgs[0] == 3
    assert win.state_for(1).directory == b and win.panel_imgs[1] == 0
    assert win.state is win.state_for(1) and win._split()
    assert settings.last_dir == ""   # a panel open never changes the folder that reopens
    assert [op.state.directory for op in win._held()] == [a, b]


def test_shift_o_with_one_panel_opens_for_the_whole_window(win, folders):
    _, b = folders
    press(win, Qt.Key.Key_O, SHIFT, "O")
    assert win._browser_target is None
    win._embedded_browser.directory_selected.emit(b)
    assert win.mode == 1 and win.state.directory == b and not win._split()
    assert settings.last_dir == str(b) and len(win._opens) == 1


def test_a_photo_picked_opens_its_folder_on_it(win, folders):
    _, b = folders
    win._set_mode(2)
    open_in(win, 1, b / "b_1.jpg")
    assert win._current_path(1) == b / "b_1.jpg"


def test_shift_o_on_the_left_panel_keeps_the_right_one(win, folders):
    a, b = folders
    split(win, b)
    open_in(win, 0, b)
    assert win.state_for(0) is win.state_for(1) and not win._split()
    open_in(win, 0, a)
    assert win.state_for(0).directory == a and win.state_for(1).directory == b
    assert all(win.state_for(s) is win.state_for(0) for s in (2, 3))   # hidden ones follow the left


def test_the_same_folder_in_two_panels_shares_one_state(win, folders):
    a, b = folders
    split(win, b)
    open_in(win, 1, a)
    assert win.state_for(1) is win.state_for(0) and not win._split()
    assert len(win._opens) == 1


def test_a_subfolder_of_the_tree_in_another_panel_opens_beside_it(open_window, folders,
                                                                   monkeypatch):
    a, _ = folders
    shots(a / "sub", "s", 2)
    monkeypatch.setattr(settings, "last_dir", "")
    win = open_window(a, recursive=True)
    win._set_mode(2)
    open_in(win, 1, a / "sub")
    tree, sub = win.state_for(0), win.state_for(1)
    assert win._split() and sub.directory == a / "sub" and not sub.recursive
    assert sub.marks is tree.marks and sub.selections is tree.selections
    assert tree.shared and sub.shared and len(win._opens) == 2


def test_a_tree_holding_another_panels_folder_opens_beside_it(win, folders):
    a, _ = folders
    win._set_mode(2)
    open_in(win, 1, a.parent, recursive=True)
    flat, tree = win.state_for(0), win.state_for(1)
    assert win._split() and tree.directory == a.parent and tree.recursive
    assert flat.marks is tree.marks and len(win._opens) == 2


def test_sibling_folders_open_beside_a_tree(open_window, folders, monkeypatch):
    a, b = folders
    shots(a / "sub", "s", 2)
    monkeypatch.setattr(settings, "last_dir", "")
    win = open_window(a, recursive=True)
    win._set_mode(2)
    open_in(win, 1, b, recursive=True)
    assert win.state_for(1).directory == b and win.state_for(1).recursive
    assert len(win.state_for(0).images) == 7 and len(win.state_for(1).images) == 2


def test_a_photo_in_another_panels_tree_opens_in_that_tree(open_window, folders, monkeypatch):
    a, b = folders
    sub = shots(a / "sub", "s", 2)
    monkeypatch.setattr(settings, "last_dir", "")
    win = open_window(a, recursive=True)
    win._set_mode(2)
    open_in(win, 1, b)
    open_in(win, 1, sub[1])   # shared, not refused as inside the tree
    assert win.state_for(1) is win.state_for(0) and win._current_path(1) == sub[1]
    assert not win._split() and len(win._opens) == 1


# ── moving around ─────────────────────────────────────────────────────────────

def test_each_panel_steps_through_its_own_folder(win, folders):
    split(win, folders[1])
    for _ in range(4):
        press(win, Qt.Key.Key_L, text="l")
    assert win.panel_imgs[1] == 1 and win.panel_imgs[0] == 0
    press(win, Qt.Key.Key_Tab)
    press(win, Qt.Key.Key_G, SHIFT, "G")
    assert win.active_panel == 0 and win.panel_imgs == [4, 1, None, None]


def test_the_strip_follows_the_active_panels_folder(win, folders):
    a, b = folders
    split(win, b)
    assert win.thumb_bar.shown() == win.state_for(1).images
    assert win.thumb_bar.selected_paths() == {b / "b_0.jpg"}
    press(win, Qt.Key.Key_Tab)
    assert win.thumb_bar.shown() == win.state_for(0).images
    assert win.thumb_bar.selected_paths() == {a / "a_0.jpg"}


def test_name_pills_carry_their_folder_while_split(win, folders, monkeypatch):
    a, b = folders
    split(win, b)
    painted = []
    real = image_panel._fit_name
    monkeypatch.setattr(image_panel, "_fit_name",
                        lambda fm, rel, room: painted.append(rel) or real(fm, rel, room))
    for slot in (0, 1):
        win._img_panels[slot].resize(400, 300)
        win._img_panels[slot].grab()
    assert painted == ["A/a_0.jpg", "B/b_0.jpg"]
    open_in(win, 1, a)   # one folder again: the names alone
    painted.clear()
    win._img_panels[1].grab()
    assert painted == ["a_0.jpg"]


def test_the_browser_header_names_the_panel_it_opens_in(win, folders):
    win._set_mode(2)
    win._set_active(1)
    press(win, Qt.Key.Key_O, SHIFT, "O")
    assert win._embedded_browser._mode_lbl.text() == "BROWSE  →  PANEL 2"
    press(win, Qt.Key.Key_Escape)
    press(win, Qt.Key.Key_O, text="o")
    assert win._embedded_browser._mode_lbl.text() == "BROWSE" and win._browser_target is None


def test_grid_and_info_open_on_the_panels_own_folder(win, folders):
    _, b = folders
    split(win, b)
    press(win, Qt.Key.Key_Return)
    assert win._slot_mode[1] == "grid" and win._grid_panels[1].state is win.state_for(1)
    press(win, Qt.Key.Key_I, text="i")
    rows = {k.text(): v.text().replace("​", "")
            for k, v, _ in win._info_overlays[1]._rows}
    assert rows["Folder"] == "B" and rows["File"] == "b_0.jpg"


def test_gj_while_split_moves_only_the_active_panel(win, folders, monkeypatch):
    a, b = folders
    monkeypatch.setattr(settings, "browser_sort", "name")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    c = b.parent / "C"
    shots(c, "c", 3)
    split(win, b)
    press(win, Qt.Key.Key_G, text="g")
    press(win, Qt.Key.Key_J, text="j")
    assert win.state_for(1).directory == c and win.state_for(0).directory == a
    assert win.mode == 2 and [op.state.directory for op in win._held()] == [a, c]


def test_a_sidebar_pick_while_split_opens_in_the_active_panel(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 2)
    split(win, b)
    win._sidebar.directory_selected.emit(c / "c_1.jpg")
    assert win.state_for(1).directory == c and win._current_path(1) == c / "c_1.jpg"
    assert win.state_for(0).directory == a and win.mode == 2


def test_a_panel_open_held_back_by_a_drag_opens_in_that_panel(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 1)
    split(win, b)
    win._dragging = True
    win._load_into(1, c)
    assert win._ipc_pending == (c, False, 1) and win.state_for(1).directory == b
    win._dragging = False
    win._load_pending()
    assert wait_for(lambda: win.state_for(1).directory == c)
    assert win.state_for(0).directory == a and win.mode == 2


# ── marks and file ops ────────────────────────────────────────────────────────

def test_marks_save_under_each_folders_own_key(win, folders):
    a, b = folders
    split(win, b)
    press(win, Qt.Key.Key_X, text="x")
    press(win, Qt.Key.Key_E, text="e")
    win._save_session()
    assert list(session.saved(b)) == ["b_0.jpg"]
    assert session.saved(b)["b_0.jpg"][0] == "xB" and session.saved(a) == {}
    press(win, Qt.Key.Key_X, text="x")   # an unmark in B is no merge with what B saved
    press(win, Qt.Key.Key_E, text="e")
    win._save_session()
    assert session.saved(b) == {}
    win.state_for(0).toggle_delete(a / "a_3.jpg")   # A saw B's writes as this window's own
    win._save_session()
    assert list(session.saved(a)) == ["a_3.jpg"] and session.saved(b) == {}
    assert "Another window" not in flashed(win)


def test_an_unmark_stays_after_another_window_saves_another_folder(win, folders):
    """Another window's save of another folder is no merge here, so the x
    just cleared does not come back from this window's own earlier save."""
    a, b = folders
    photo = a / "a_1.jpg"
    win.state.toggle_delete(photo)
    win._save_session()
    other = AppState.from_directory(b)   # another window, on another folder
    other.toggle_delete(other.images[0])
    session.save(other)
    win.state.toggle_delete(photo)
    win._save_session()
    assert session.saved(a) == {} and "Another window" not in flashed(win)
    again = AppState.from_directory(a)
    session.restore(again)
    assert not again.marks


def test_ctrl_d_trashes_the_active_folders_marks_only(win, folders, monkeypatch):
    a, b = folders
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())
    asked = []
    monkeypatch.setattr(win, "_ask", lambda *args: asked.append(args) or True)
    win.state.toggle_delete(a / "a_2.jpg")
    split(win, b)
    win.state.toggle_delete(b / "b_1.jpg")
    press(win, Qt.Key.Key_D, CTRL)
    assert asked == [("Confirm deletion", "Move 1 image(s) in B/ to trash?",
                      "The other folders keep their marks: 1 in A/.")]
    assert wait_for(lambda: not win._ops_busy)
    assert not (b / "b_1.jpg").exists() and (a / "a_2.jpg").exists()
    assert win.state_for(1).images == [b / "b_0.jpg"]
    assert win.state_for(0).is_delete(a / "a_2.jpg") and len(win.state_for(0).images) == 5


def test_d_trashes_the_active_folders_selection_only(win, folders, monkeypatch):
    a, b = folders
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())
    asked = []
    monkeypatch.setattr(win, "_ask", lambda *args: asked.append(args) or True)
    win.state.toggle_select(a / "a_0.jpg", Mark.SELECT_A)
    split(win, b)
    win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_D, text="d")
    assert asked == [("Trash selected", "Move the 1 image of B/ in selection A to trash?")]
    assert wait_for(lambda: not win._ops_busy)
    assert not (b / "b_1.jpg").exists() and (a / "a_0.jpg").exists()
    assert win.state_for(1).images == [b / "b_0.jpg"] and not win.state_for(1).selections
    assert win.state_for(0).selections == {a / "a_0.jpg": Mark.SELECT_A}


def test_the_status_bar_counts_marks_waiting_in_other_folders(win, folders):
    a, b = folders
    win.state.toggle_delete(a / "a_1.jpg")
    split(win, b)
    win._flash_until = None
    win._update_status()
    assert "also marked 1 in A/" in flashed(win) and "Ctrl+D confirms" not in flashed(win)
    press(win, Qt.Key.Key_Tab)
    win._flash_until = None
    win._update_status()
    assert "also marked" not in flashed(win) and "1 marked x" in flashed(win)


def test_a_trash_lands_on_its_folder_after_a_switch_of_panel(win, folders, monkeypatch):
    a, b = folders
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())
    split(win, b)
    win.state.toggle_delete(b / "b_0.jpg")
    press(win, Qt.Key.Key_D, CTRL)
    press(win, Qt.Key.Key_Tab)   # to A while B's trash runs
    assert win.state.directory == a
    assert wait_for(lambda: not win._ops_busy)
    assert win.state_for(1).images == [b / "b_1.jpg"] and win.panel_imgs[1] == 0
    assert len(win.state_for(0).images) == 5 and win.panel_imgs[0] == 0


def test_rename_in_the_second_folder_swaps_its_path_there(win, folders):
    a, b = folders
    split(win, b)
    old = b / "b_1.jpg"
    win.state.toggle_delete(old)
    win._rename_photo(old, "b_kept.jpg")
    new = b / "b_kept.jpg"
    assert new in win.state_for(1).images and win.state_for(1).is_delete(new)
    assert list(session.saved(b)) == ["b_kept.jpg"] and session.saved(a) == {}
    assert len(win.state_for(0).images) == 5


def test_rotate_refreshes_every_panel_on_that_photo_only(win, folders, monkeypatch):
    a, b = folders
    split(win, b)
    win._set_mode(3)   # the new panel copies the active one, on b_0
    refreshed = []
    real = win._refresh_panel
    monkeypatch.setattr(win, "_refresh_panel", lambda slot: (refreshed.append(slot), real(slot)))
    before = (b / "b_0.jpg").read_bytes()
    press(win, Qt.Key.Key_R, SHIFT, "R")
    assert refreshed == [1, 2] and (b / "b_0.jpg").read_bytes() != before
    assert win._open_of(win.state_for(1)).sig is None and (a / "a_0.jpg").exists()


# ── layout changes ────────────────────────────────────────────────────────────

def test_more_panels_copy_the_active_one_and_keep_the_rest(win, folders):
    a, b = folders
    win._jump_panel(0, 2)
    split(win, b)
    win._jump_panel(1, 1)
    win._set_mode(4)
    assert [win.state_for(s).directory for s in range(4)] == [a, b, b, b]
    assert win.panel_imgs == [2, 1, 1, 1] and win.active_panel == 1
    win._set_mode(2)   # every folder still shows: nothing to ask, nothing moves
    assert not win._layout_prompt.is_up()
    assert win.mode == 2 and win.panel_imgs[:2] == [2, 1] and win._split()


def prompt_text(win) -> list[str]:
    """The prompt's title, rows and hint as shown."""
    assert win._layout_prompt.is_up()
    return [label.text() for label in win._layout_prompt._wraps]


def test_one_panel_asks_and_enter_keeps_the_active_folder(win, folders):
    a, b = folders
    split(win, b)
    win._jump_panel(1, 1)
    press(win, Qt.Key.Key_1, text="1")
    assert win.mode == 2 and prompt_text(win) == [
        "PICK FOLDER  →  1 PANEL", "This folder   B/", "Main folder   A/",
        "Enter  this folder    Esc  cancel"]
    press(win, Qt.Key.Key_Return)
    assert not win._layout_prompt.is_up()
    assert win.mode == 1 and win.state.directory == b and win.panel_imgs[0] == 1
    assert len(win._opens) == 1 and settings.last_dir == str(b)
    assert flashed(win) == "Closed A/"


def test_m_in_the_prompt_keeps_the_main_folder(win, folders):
    a, b = folders
    win._jump_panel(0, 3)
    split(win, b)
    press(win, Qt.Key.Key_1, text="1")
    press(win, Qt.Key.Key_M, text="m")
    assert win.state.directory == a and win.panel_imgs[0] == 3 and len(win._opens) == 1
    assert settings.last_dir == ""   # the main folder stays the one that reopens


def test_esc_in_the_prompt_changes_nothing(win, folders):
    a, b = folders
    split(win, b)
    press(win, Qt.Key.Key_1, text="1")
    for key, text in ((Qt.Key.Key_D, ""), (Qt.Key.Key_X, "x"), (Qt.Key.Key_Escape, "")):
        press(win, key, CTRL if key == Qt.Key.Key_D else NONE, text)   # its keys are its own
    assert not win._layout_prompt.is_up() and win.mode == 2 and win._split()
    assert not win.state.marks and len(win._opens) == 2
    press(win, Qt.Key.Key_L, text="l")   # the panels have the keys back
    assert win.panel_imgs[1] == 1


def test_the_prompt_keeps_the_folder_its_row_named_after_a_click(win, folders):
    a, b = folders
    split(win, b)
    press(win, Qt.Key.Key_1, text="1")
    assert "This folder   B/" in prompt_text(win)
    win._set_active(0)   # a click on the left panel while the prompt is up
    press(win, Qt.Key.Key_Return)
    assert win.mode == 1 and win.state.directory == b and len(win._opens) == 1


def test_two_panels_side_by_side_from_four(win, folders):
    a, b = folders
    win._set_mode(4)
    open_in(win, 3, b)
    win._set_mode(2)
    assert prompt_text(win)[:4] == [
        "PICK FOLDERS  →  2 PANELS", "Side by side   A/ · B/",
        "This folder in both   B/", "Main folder in both   A/"]
    press(win, Qt.Key.Key_Enter)
    assert [win.state_for(s).directory for s in range(2)] == [a, b]
    assert win.active_panel == 1 and all(win.state_for(s) is win.state_for(0) for s in (2, 3))


def test_this_folder_in_both_closes_the_others(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 3)
    win._set_mode(4)
    open_in(win, 1, b)
    open_in(win, 3, c)
    win._jump_panel(3, 2)
    press(win, Qt.Key.Key_2, text="2")
    assert prompt_text(win)[1] == "Side by side   A/ · C/"
    press(win, Qt.Key.Key_T, text="t")
    assert win.mode == 2 and win.state_for(0) is win.state_for(1)
    assert win.state.directory == c and win.panel_imgs[:2] == [2, 2]
    assert [op.name for op in win._opens] == ["C"] and settings.last_dir == str(c)
    assert flashed(win) == "Closed A/, B/"


def test_four_to_three_asks_only_for_a_folder_it_would_hide(win, folders):
    a, b = folders
    win._set_mode(4)
    open_in(win, 2, b)
    press(win, Qt.Key.Key_3, text="3")   # B stays in panel 3
    assert not win._layout_prompt.is_up() and win.mode == 3 and win._split()
    win._set_mode(4)
    open_in(win, 3, b)   # the same B: shared, nothing to hide
    assert win.state_for(3) is win.state_for(2) and len(win._opens) == 2
    win._set_mode(3)
    assert not win._layout_prompt.is_up() and win.mode == 3


def test_the_prompt_counts_marks_it_forgets_with_saving_off(win, folders, monkeypatch):
    a, b = folders
    split(win, b)
    win.state_for(0).toggle_delete(a / "a_1.jpg")
    win.state_for(0).toggle_delete(a / "a_2.jpg")
    monkeypatch.setattr(settings, "persist_marks", False)
    press(win, Qt.Key.Key_1, text="1")
    assert prompt_text(win)[1:3] == ["This folder   B/  ·  forgets 2 marked", "Main folder   A/"]
    press(win, Qt.Key.Key_Escape)
    monkeypatch.setattr(settings, "persist_marks", True)
    press(win, Qt.Key.Key_1, text="1")
    assert prompt_text(win)[1] == "This folder   B/"


@pytest.mark.parametrize("width", [300, 480])
def test_the_prompt_fits_a_narrow_window(win, folders, width):
    a, b = folders
    long = b.parent / ("2026-11-18-" + "screenshots-of-the-rename-prompt-" * 2)
    shots(long, "l", 1)
    win._set_mode(2)
    open_in(win, 1, long)
    win.resize(width, 500)
    win.show()
    QApplication.processEvents()
    win._set_mode(1)
    QApplication.processEvents()
    prompt = win._layout_prompt
    assert prompt.x() >= 0 and prompt.geometry().right() < win.width()
    assert prompt.height() >= prompt.layout().totalHeightForWidth(prompt.width())
    for label in prompt._wraps:
        assert label.height() >= label.heightForWidth(label.width())   # wrapped, not cut


def test_an_open_for_the_whole_window_drops_the_prompt(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 1)
    split(win, b)
    press(win, Qt.Key.Key_1, text="1")
    win.load_path_str(str(c))
    assert not win._layout_prompt.is_up()
    assert win.mode == 1 and win.state.directory == c and len(win._opens) == 1


def test_fewer_panels_wait_for_a_trash_on_a_folder_they_would_close(win, folders, monkeypatch):
    a, b = folders
    release = threading.Event()

    def slow_trash(p):
        release.wait(5)
        Path(p).unlink()

    monkeypatch.setattr(state, "send2trash", slow_trash)
    split(win, b)
    win.state.toggle_delete(b / "b_0.jpg")
    press(win, Qt.Key.Key_D, CTRL)
    assert win._ops_busy
    press(win, Qt.Key.Key_1, text="1")   # B would close while its trash runs
    assert not win._layout_prompt.is_up() and win.mode == 2 and len(win._opens) == 2
    assert flashed(win) == "A file operation is still running."
    win._set_mode(1, "main")
    assert win.mode == 2 and len(win._opens) == 2
    release.set()
    assert wait_for(lambda: not win._ops_busy)
    win._save_session()
    assert not (b / "b_0.jpg").exists() and "b_0.jpg" not in session.saved(b)
    press(win, Qt.Key.Key_1, text="1")
    assert win._layout_prompt.is_up()


def test_o_while_split_opens_for_the_whole_window(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 1)
    split(win, b)
    win.state.toggle_delete(b / "b_0.jpg")
    win.load_path_str(str(c))   # as the IPC hands it over
    assert win.mode == 1 and win.state.directory == c and len(win._opens) == 1
    assert flashed(win) == "Closed A/, B/ (1 marked, kept)"
    assert session.saved(b)["b_0.jpg"][0] == "x"


def test_o_while_split_closes_the_other_folders_and_names_them(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 2)
    win.state.toggle_delete(a / "a_0.jpg")
    split(win, b)
    press(win, Qt.Key.Key_O, text="o")
    assert win._browser_target is None
    win._embedded_browser.directory_selected.emit(c / "c_1.jpg")
    assert win.mode == 1 and win.state.directory == c and win._current_path(0) == c / "c_1.jpg"
    assert flashed(win) == "Closed A/ (1 marked, kept), B/"
    assert session.saved(a)["a_0.jpg"][0] == "x" and settings.last_dir == str(c)


def test_a_whole_window_open_of_a_photo_in_the_left_tree_stays_in_it(open_window, folders,
                                                                      tmp_path, monkeypatch):
    _, b = folders
    root = tmp_path / "Root"
    shots(root, "r", 2)
    sub = shots(root / "sub", "s", 2)
    monkeypatch.setattr(settings, "last_dir", "")
    win = open_window(root, recursive=True)
    win.state.toggle_delete(sub[1])
    win._save_session()
    win._set_mode(2)
    open_in(win, 1, b)
    assert win.state_for(0).recursive and win.state is win.state_for(1)
    win.load_path(sub[1])   # IPC: `photocull Root/sub/s_1.jpg` while running
    assert win.mode == 1 and win.state.directory == root and win.state.recursive
    assert win._current_path(0) == sub[1] and win.state.is_delete(sub[1])
    assert len(win._opens) == 1


def test_a_whole_window_open_of_a_photo_in_the_right_tree_stays_in_it(win, folders, tmp_path,
                                                                       monkeypatch):
    monkeypatch.setattr(settings, "last_recursive", False)
    root = tmp_path / "Root"
    sub = shots(root / "sub", "s", 2)
    win._set_mode(2)
    open_in(win, 1, root, recursive=True)
    win.state.toggle_delete(sub[0])
    win._set_active(0)
    win.load_path(sub[0])
    assert win.state.directory == root and win.state.recursive
    assert win._current_path(0) == sub[0] and win.state.is_delete(sub[0])
    assert settings.last_dir == str(root) and settings.last_recursive


# ── sort and the global toggles ───────────────────────────────────────────────

def test_s_sorts_the_active_folder_only(win, folders):
    a, b = folders
    split(win, b)
    press(win, Qt.Key.Key_S, text="s")
    assert win.state_for(1).sort_key != win.state_for(0).sort_key
    assert win._current_path(0) == a / "a_0.jpg" and win._current_path(1) == b / "b_0.jpg"


def test_hidden_files_toggle_clamps_each_panel_to_its_own_list(win, folders):
    a, b = folders
    hidden = save_photo(scene(77, (64, 48)), b / ".b_hidden.jpg")
    os.utime(hidden, (BASE + 60, BASE + 60))   # newest: lists first
    win._jump_panel(0, 4)
    split(win, b)
    win._jump_panel(1, 1)
    press(win, Qt.Key.Key_Z, text="z")
    press(win, Qt.Key.Key_H, text="h")
    assert len(win.state_for(1).images) == 3 and win._current_path(1) == b / "b_0.jpg"
    win._jump_panel(1, 2)
    press(win, Qt.Key.Key_Z, text="z")
    press(win, Qt.Key.Key_H, text="h")
    assert win.panel_imgs[:2] == [4, 1] and win._current_path(1) == b / "b_1.jpg"
    assert [op.state for op in win._held()] == [win.state_for(0), win.state_for(1)]
    assert win.thumb_bar.state is win.state_for(1)


# ── quit ──────────────────────────────────────────────────────────────────────

class _Box:
    """A quit prompt answered yes without a modal loop."""
    StandardButton = QMessageBox.StandardButton
    shown: list = []

    def __init__(self, _parent):
        self._box = QMessageBox()   # owns the buttons the window sets shortcuts on
        self._buttons = {}

    def addButton(self, which):
        button = self._box.addButton(which)
        self._buttons[which] = button
        return button

    def setText(self, text):
        _Box.shown.append(text)

    def setInformativeText(self, text):
        _Box.shown.append(text)

    def clickedButton(self):
        return self._buttons[QMessageBox.StandardButton.Yes]

    def __getattr__(self, _name):
        return lambda *_: None


def test_quit_trashes_and_saves_every_folder(win, folders, monkeypatch):
    a, b = folders
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())
    monkeypatch.setattr(window_module, "QMessageBox", _Box)
    _Box.shown = []
    win.state.toggle_delete(a / "a_1.jpg")
    split(win, b)
    win.state.toggle_delete(b / "b_0.jpg")
    event = QCloseEvent()
    win.closeEvent(event)
    assert event.isAccepted()
    assert _Box.shown[0] == "2 image(s) marked for deletion."
    assert _Box.shown[1].startswith("1 in A/, 1 in B/")
    assert not (a / "a_1.jpg").exists() and not (b / "b_0.jpg").exists()
    assert session.saved(a) == {} and session.saved(b) == {}
    assert settings.last_dir == str(a)


def test_q_names_where_the_marks_wait(win, folders, monkeypatch):
    a, b = folders
    asked = []
    monkeypatch.setattr(win, "_ask", lambda *args: asked.append(args) or False)
    win.state.toggle_delete(a / "a_1.jpg")
    split(win, b)
    press(win, Qt.Key.Key_Q, text="q")
    assert asked == [("Quit", "Quit photocull?",
                      "1 image(s) still marked for deletion: 1 in A/.")]


# ── live refresh ──────────────────────────────────────────────────────────────

@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(settings, "live_refresh", True)
    monkeypatch.setattr(window_module, "RELIST_MS", 30)
    monkeypatch.setattr(window_module, "FOLDER_CHECK_MS", 30)


def watched(win) -> tuple[set, set]:
    return set(win._folder_watch.directories()), set(win._folder_watch.files())


def test_a_photo_landing_in_the_second_folder_shows_there(live, win, folders):
    a, b = folders
    win._jump_panel(0, 2)
    split(win, b)
    new = save_photo(scene(99, (64, 48)), b / "b_new.jpg")
    assert wait_for(lambda: new in win.state_for(1).images)
    assert win.thumb_bar.shown() == win.state_for(1).images
    assert len(win.state_for(0).images) == 5 and win.panel_imgs[0] == 2
    dirs, files = watched(win)
    assert {str(a), str(b)} <= dirs and str(new) in files and str(a / "a_0.jpg") in files


def test_a_relist_of_one_folder_keeps_the_others_watches(live, win, folders):
    a, b = folders
    split(win, b)
    win._jump_panel(1, 1)
    (a / "a_4.jpg").unlink()
    assert wait_for(lambda: len(win.state_for(0).images) == 4)
    dirs, files = watched(win)
    assert str(b) in dirs and {str(p) for p in win.state_for(1).images} <= files
    assert all(p in win._sigs for p in win.state_for(1).images)
    assert win.panel_imgs[1] == 1
    shots(b, "z", 1)
    assert wait_for(lambda: len(win.state_for(1).images) == 3)
    assert {str(p) for p in win.state_for(0).images} <= watched(win)[1]
    assert all(p in win._sigs for p in win.state_for(0).images)


def test_a_closed_folder_is_no_longer_watched(live, win, folders):
    a, b = folders
    split(win, b)
    open_in(win, 1, a)
    dirs, files = watched(win)
    assert str(b) not in dirs and not any(f.startswith(str(b)) for f in files)
    assert not any(p.parent == b for p in win._sigs)
