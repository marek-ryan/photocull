"""The photo each folder was left on: kept per folder, across restarts, and
landed on whenever the folder opens again without a photo asked for. And
'' and '{c} over the photos: the folder this panel left, or a browser mark,
and Ctrl+O / Ctrl+I through the folders the window left."""

import json
import os
import shutil
from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication

from photocull import browser as browser_module, jumps, settings, state, window as window_module
from photocull.jumps import Jumps
from photocull.paths import tilde
from photocull.state import Mark

import test_split_panels
from test_sibling_folders import g
from test_split_panels import CTRL, NONE, SHIFT, _Box, flashed, open_in, press, shots, split
from test_split_panels_3 import back, close, forward, jump, run_main

folders, win = test_split_panels.folders, test_split_panels.win


# ── the memory ────────────────────────────────────────────────────────────────

def test_the_photo_memory_forgets_the_oldest_folder_past_its_cap():
    memory = Jumps()
    folders = [Path(f"/photos/{i}") for i in range(Jumps.PHOTOS + 1)]
    for folder in folders[:-1]:
        memory.remember((folder, False), folder / "a.jpg")
    memory.remember((folders[0], False), folders[0] / "b.jpg")   # seen again: newest now
    memory.remember((folders[-1], True), folders[-1] / "a.jpg")
    assert memory.photo(folders[0]) == folders[0] / "b.jpg"
    assert memory.photo(folders[1]) is None and memory.tree(folders[1]) is None
    assert memory.photo(folders[-1]) == folders[-1] / "a.jpg" and memory.tree(folders[-1])


def test_places_json_keeps_each_folders_photo_and_tree_in_order(tmp_path, monkeypatch):
    a, b, c = (tmp_path / name for name in "abc")
    for folder in (a, b, c):
        folder.mkdir()
    memory = Jumps()
    memory.remember((a, False), a / "a_2.jpg")
    memory.remember((b, True), None)
    memory.remember((a, False), a / "a_3.jpg")
    memory.save()
    assert json.loads(jumps._FILE.read_text())["folders"] == {
        str(b): [True, None], str(a): [False, str(a / "a_3.jpg")]}
    back = Jumps.load()
    assert (back.photo(a), back.tree(a)) == (a / "a_3.jpg", False)
    assert (back.photo(b), back.tree(b)) == (None, True)
    monkeypatch.setattr(Jumps, "PHOTOS", 2)
    back.remember((c, False), None)
    assert back.tree(b) is None and back.tree(a) is False   # b was the oldest


@pytest.mark.parametrize("text", [
    "{not json", json.dumps({"version": 2, "folders": {}}), json.dumps([1, 2]),
    json.dumps({"version": 1, "folders": {"/x": "bad"}}),
])
def test_a_corrupt_places_file_starts_with_no_memory(folders, open_window, text):
    a, _ = folders
    jumps._FILE.parent.mkdir(parents=True, exist_ok=True)
    jumps._FILE.write_text(text)
    assert Jumps.load().photo(Path("/x")) is None
    assert open_window(a).panel_imgs[0] == 0


def test_a_folder_gone_since_is_dropped_on_load(tmp_path):
    kept, gone = tmp_path / "kept", tmp_path / "gone"
    kept.mkdir()
    gone.mkdir()
    memory = Jumps()
    memory.remember((gone, False), gone / "a.jpg")
    memory.remember((kept, False), kept / "a.jpg")
    memory.save()
    shutil.rmtree(gone)
    back = Jumps.load()
    assert back.photo(gone) is None and back.tree(gone) is None
    assert back.photo(kept) == kept / "a.jpg"


def test_one_bad_folder_in_places_json_costs_only_itself(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    jumps._FILE.parent.mkdir(parents=True, exist_ok=True)
    jumps._FILE.write_text(json.dumps({"version": 1, "folders": {
        str(a): [False, str(a / "a.jpg")], "/x": [True], "/y": [False, 5],
        str(b): [True, str(b / "b.jpg")]}}))
    back = Jumps.load()
    assert back.photo(a) == a / "a.jpg" and back.photo(b) == b / "b.jpg" and back.tree(b)


def test_no_places_file_starts_with_no_memory(tmp_path):
    assert not jumps._FILE.exists()
    assert Jumps.load().photo(tmp_path) is None


# ── landing on it ─────────────────────────────────────────────────────────────

def test_gj_then_gk_lands_on_the_photo_left_there(win, folders, monkeypatch):
    a, b = folders
    monkeypatch.setattr(settings, "browser_sort", "name")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    win._jump_panel(0, 3)
    g(win, "j")
    assert win.state.directory == b and win.panel_imgs[0] == 0
    win._jump_panel(0, 1)
    g(win, "k")
    assert win.state.directory == a and win._current_path(0) == a / "a_3.jpg"
    g(win, "j")
    assert win._current_path(0) == b / "b_1.jpg"


def test_a_file_from_another_launch_beats_the_memory(win, folders):
    a, b = folders
    win._jump_panel(0, 3)
    win.load_path(b)
    win.load_path_str(str(a / "a_1.jpg"))
    assert win._current_path(0) == a / "a_1.jpg"
    win.load_path(b)
    win.load_path_str(str(a))
    assert win._current_path(0) == a / "a_1.jpg"


def test_l_on_a_photo_beats_the_memory_and_a_folder_pick_lands_on_it(win, folders):
    a, b = folders
    win._jump_panel(0, 3)
    win.load_path(b)
    press(win, Qt.Key.Key_O, text="o")
    win._embedded_browser.follow(a / "a_1.jpg")
    press(win, Qt.Key.Key_L, text="l")
    assert not win._browser_active and win._current_path(0) == a / "a_1.jpg"
    win.load_path(b)
    press(win, Qt.Key.Key_O, text="o")
    win._embedded_browser.directory_selected.emit(a)
    assert win._current_path(0) == a / "a_1.jpg"


def test_the_memory_takes_the_grid_cursor(win, folders):
    a, b = folders
    win._enter_grid(0)
    win._grid_panels[0].set_selection(2)
    win.load_path(b)
    win.load_path(a)
    assert win._slot_mode[0] == "image" and win._current_path(0) == a / "a_2.jpg"


def test_a_tree_is_remembered_as_a_tree(win, folders):
    a, b = folders
    shots(a / "sub", "s", 2)
    win.load_path(a, recursive=True)
    win._jump_panel(0, win.state.images.index(a / "sub" / "s_1.jpg"))
    win.load_path(b)
    assert win._jumps.tree(a) is True and win._jumps.tree(b) is None
    win.load_path(a, recursive=True)
    assert win._current_path(0) == a / "sub" / "s_1.jpg"
    win.load_path(b)
    win.load_path(a)   # flat, where the tree's photo is not listed
    assert win._current_path(0) == a / "a_0.jpg"


def test_the_strip_scrolls_to_the_landing_photo(open_window, tmp_path, monkeypatch):
    many, few = tmp_path / "many", tmp_path / "few"
    shots(many, "m", 40)
    shots(few, "f", 2)
    monkeypatch.setattr(settings, "last_dir", "")
    w = open_window(many)
    w.resize(1200, 800)
    w.show()
    w._jump_panel(0, 35)
    w.load_path(few)
    QApplication.processEvents()
    bar = w.thumb_bar.horizontalScrollBar()
    assert bar.value() == 0
    w.load_path(many)
    QApplication.processEvents()
    assert w.panel_imgs[0] == 35 and bar.value() > 0


def test_a_launch_on_a_deep_photo_scrolls_the_strip_to_it(open_window, tmp_path):
    many = tmp_path / "many"
    shots(many, "m", 40)
    memory = Jumps()
    memory.remember((many, False), many / "m_35.jpg")
    memory.save()
    w = open_window(many)
    w.resize(1200, 800)
    w.show()
    QApplication.processEvents()
    assert w.panel_imgs[0] == 35 and w.thumb_bar.horizontalScrollBar().value() > 0


# ── across a restart ──────────────────────────────────────────────────────────

def test_a_reopen_after_a_restart_lands_on_the_last_photo(win, folders, open_window):
    a, b = folders
    win._jump_panel(0, 3)
    assert close(win).isAccepted()
    again = open_window(a)
    assert again._current_path(0) == a / "a_3.jpg"
    again.load_path(b)
    assert again.panel_imgs[0] == 0


def test_a_close_saves_the_photo_in_view_without_a_folder_change(win, folders):
    a, _ = folders
    win._jump_panel(0, 4)
    assert Jumps.load().photo(a) is None
    assert close(win).isAccepted()
    assert Jumps.load().photo(a) == a / "a_4.jpg"


def test_a_session_save_takes_the_photo_in_view(win, folders):
    a, _ = folders
    win._jump_panel(0, 3)
    win.state.toggle_delete(a / "a_3.jpg")
    win._save_session()   # what the session timer runs after a mark
    assert Jumps.load().photo(a) == a / "a_3.jpg"


def test_a_folder_a_panel_closes_is_saved_at_once(win, folders):
    a, b = folders
    split(win, b)
    win._jump_panel(1, 1)
    open_in(win, 1, a)   # B closes
    assert Jumps.load().photo(b) == b / "b_1.jpg"


def test_a_quit_that_trashes_the_photo_in_view_remembers_the_next_one(win, folders,
                                                                         monkeypatch):
    a, _ = folders
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())
    monkeypatch.setattr(window_module, "QMessageBox", _Box)
    win.state.toggle_delete(a / "a_1.jpg")
    win.state.toggle_delete(a / "a_3.jpg")
    win._jump_panel(0, 3)
    assert close(win).isAccepted() and not (a / "a_3.jpg").exists()
    assert Jumps.load().photo(a) == a / "a_4.jpg"


def test_a_launch_lands_on_the_last_photo_unless_it_names_one(folders, monkeypatch):
    a, _ = folders
    monkeypatch.setattr(settings, "last_dir", str(a))
    for argv, idx in (([], None), ([str(a)], None), ([str(a / "a_2.jpg")], 2)):
        assert run_main(monkeypatch, argv)[0] == ("window", a, idx)   # None: the memory decides


# ── '' and '{c} ───────────────────────────────────────────────────────────────

def test_each_panel_keeps_its_last_folder_through_a_layout_change():
    a, b = (Path("/photos/a"), False), (Path("/photos/b"), True)
    memory = Jumps()
    memory.left(0, a, False)
    memory.left(1, b, False)
    memory.rebind([0, 1, 1])   # a third panel copying the second
    assert [memory.previous(s) for s in range(4)] == [a, b, b, None]
    memory.rebind([2])
    assert [memory.previous(s) for s in range(3)] == [b, None, None]
    memory.rebind([])
    assert memory.previous(0) is None


@pytest.fixture
def marked(monkeypatch):
    """Sets the browser marks the test names, and only those."""
    def set_(**by_key: Path) -> None:
        monkeypatch.setattr(browser_module, "_MARKS", dict(by_key))
    set_()
    return set_


def test_quote_quote_goes_back_to_the_last_folder_at_its_photo(win, folders):
    a, b = folders
    win._jump_panel(0, 3)
    win.load_path(b)
    jump(win, "'")
    assert win.state.directory == a and win._current_path(0) == a / "a_3.jpg"
    assert flashed(win) == "A/" and win._chord_prefix is None


def test_quote_quote_again_toggles_back(win, folders):
    a, b = folders
    win.load_path(b)
    win._jump_panel(0, 1)
    jump(win, "'")
    jump(win, "'")
    assert win.state.directory == b and win._current_path(0) == b / "b_1.jpg"
    jump(win, "'")
    assert win.state.directory == a


def test_quote_quote_with_nowhere_to_go_flashes_and_stays(win, folders, tmp_path):
    a, _ = folders
    jump(win, "'")
    assert flashed(win) == "No last folder" and win.state.directory == a
    c = tmp_path / "C"
    shots(c, "c", 2)
    win.load_path(c)
    win.load_path(a)
    shutil.rmtree(c)
    jump(win, "'")
    assert flashed(win) == "C/ is gone" and win.state.directory == a


def test_quote_and_a_letter_opens_the_marked_folder(win, folders, marked):
    a, b = folders
    marked(b=b)
    win._jump_panel(0, 2)
    jump(win, "b")
    assert win.state.directory == b and flashed(win) == "B/"
    jump(win, "'")   # a mark is a folder change like any other
    assert win.state.directory == a and win._current_path(0) == a / "a_2.jpg"


def test_quote_z_opens_mark_z_and_not_the_settings(win, folders, marked):
    _, b = folders
    marked(z=b)
    jump(win, "z")
    assert win.state.directory == b
    assert win._chord_prefix is None and win._chord_menu.isHidden()


def test_shift_before_a_capital_mark_keeps_the_quote_armed(win, folders, marked):
    _, b = folders
    marked(B=b)
    press(win, Qt.Key.Key_Apostrophe, text="'")
    press(win, Qt.Key.Key_Shift, SHIFT)
    assert win._chord_prefix == "'" and not win._chord_menu.isHidden()
    press(win, Qt.Key.Key_B, SHIFT, "B")
    assert win.state.directory == b


def test_the_quote_popup_lists_the_last_folder_and_the_marks(win, folders, marked):
    a, b = folders
    marked(b=b, a=a, **{"1": b.parent})
    win.load_path(b)
    win.load_path(a)
    win.show()
    QApplication.processEvents()
    press(win, Qt.Key.Key_Apostrophe, text="'")
    menu = win._chord_menu
    assert menu.isVisible() and menu._title.startswith("JUMP TO FOLDER")
    assert [(c.key, c.text, c.current) for c in menu._cells] == [
        ("'", tilde(b), False), ("1", tilde(b.parent), False),
        ("a", tilde(a), True), ("b", tilde(b), False)]
    holder = win._comp_wrapper
    assert menu.geometry().bottomLeft() == holder.mapTo(win, holder.rect().bottomLeft())
    press(win, Qt.Key.Key_Escape)
    assert not menu.isVisible() and win._chord_prefix is None


def test_the_quote_popup_with_no_marks_says_where_they_are_set(win, marked):
    press(win, Qt.Key.Key_Apostrophe, text="'")
    menu = win._chord_menu
    assert not menu.isHidden() and not menu._cells
    assert menu._note == "(no marks set; set them in the browser with m)"


def test_an_unset_gone_or_open_mark_flashes_and_stays(win, folders, marked, tmp_path):
    a, _ = folders
    marked(g=tmp_path / "gone", a=a)
    jump(win, "q")
    assert flashed(win) == "No mark q" and win.state.directory == a
    jump(win, "g")
    assert flashed(win) == "Mark g: gone/ is gone" and win.state.directory == a
    win._jump_panel(0, 3)
    jump(win, "a")
    assert flashed(win) == "Already in A/" and win.panel_imgs[0] == 3


def test_esc_and_the_timeout_cancel_the_quote(win, folders):
    _, b = folders
    win.load_path(b)
    win._flash_until = None
    win._status.clearMessage()
    press(win, Qt.Key.Key_Apostrophe, text="'")
    press(win, Qt.Key.Key_Escape)
    assert win._chord_prefix is None and win._chord_menu.isHidden()
    assert flashed(win) == ""
    press(win, Qt.Key.Key_Apostrophe, text="'")
    assert win._chord_timer.isActive()
    win._chord_timeout()
    assert win._chord_prefix is None and win._chord_menu.isHidden()
    press(win, Qt.Key.Key_Apostrophe, text="'")   # a fresh ', not the second of ''
    assert win._chord_prefix == "'" and win.state.directory == b


def test_a_key_no_mark_takes_cancels_and_runs(win, folders):
    a, _ = folders
    press(win, Qt.Key.Key_Apostrophe, text="'")
    press(win, Qt.Key.Key_Space, text=" ")
    assert win._chord_prefix is None and flashed(win) == "chord canceled"
    assert win.state.selections == {a / "a_0.jpg": Mark.SELECT_A}


def test_ctrl_quote_cancels_the_quote_and_stays(win, folders):
    _, b = folders
    win.load_path(b)
    press(win, Qt.Key.Key_Apostrophe, text="'")
    press(win, Qt.Key.Key_Apostrophe, CTRL, "'")
    assert win._chord_prefix is None and flashed(win) == "chord canceled"
    assert win.state.directory == b


def test_the_panel_a_preview_adds_goes_back_where_the_first_does(win, folders):
    a, b = folders
    win.load_path(b)
    press(win, Qt.Key.Key_P, text="p")
    press(win, Qt.Key.Key_P, text="p")
    assert win.mode == 2 and not win._preview_mode
    press(win, Qt.Key.Key_Tab)
    jump(win, "'")
    assert win.state.directory == a


def test_reopening_the_folder_from_a_focus_keeps_quote_quote(win, folders):
    a, b = folders
    win.load_path(b)
    win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    assert win.state.focused and win.active_panel == 1
    win.load_path(b)
    assert not win.state.focused
    jump(win, "'")
    assert win.state.directory == a


def test_g_then_a_canceled_quote_then_j_is_no_gj(win, folders, monkeypatch):
    a, _ = folders
    monkeypatch.setattr(settings, "browser_sort", "name")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    win._jump_panel(0, 2)
    press(win, Qt.Key.Key_G, text="g")
    press(win, Qt.Key.Key_Apostrophe, text="'")
    press(win, Qt.Key.Key_Escape)
    press(win, Qt.Key.Key_J, text="j")
    assert win.state.directory == a and win.panel_imgs[0] == 1


@pytest.mark.parametrize("view", ["image", "grid"])
def test_quote_quote_lands_in_the_image_view_at_the_photo_left(win, folders, view):
    a, b = folders
    win.load_path(b)
    if view == "grid":
        win._enter_grid(0)
        win._grid_panels[0].set_selection(1)
    else:
        win._jump_panel(0, 1)
    jump(win, "'")
    assert win.state.directory == a and win._slot_mode[0] == "image"
    jump(win, "'")
    assert win._slot_mode[0] == "image" and win._current_path(0) == b / "b_1.jpg"


def test_a_mark_opens_a_folder_the_way_it_was_last_opened(win, folders, marked, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c / "sub", "c", 2)
    shots(c, "t", 1)
    marked(b=b, c=c)
    win.load_path(c, recursive=True)
    win.load_path(a)
    jump(win, "c")
    assert win.state.directory == c and win.state.recursive
    jump(win, "b")   # never opened: plain, since it has photos of its own
    assert win.state.directory == b and not win.state.recursive
    win.load_path(c)
    win.load_path(a)
    jump(win, "c")
    assert win.state.directory == c and not win.state.recursive


def test_a_mark_on_a_folder_with_no_photos_opens_the_browser_there(win, folders, marked,
                                                                    tmp_path):
    a, _ = folders
    c = tmp_path / "C"
    shots(c / "sub", "c", 2)
    marked(c=c)
    jump(win, "c")
    assert win._browser_active and win._embedded_browser._current == c
    assert win.state.directory == a and win._browser_target is None


def test_a_focus_refuses_a_jump(win, folders, marked):
    a, b = folders
    marked(b=b)
    win.load_path(b)
    win.load_path(a)
    win.state.toggle_select(a / "a_1.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    assert win.state.focused
    for ch in "'b":
        win._flash_until = None
        jump(win, ch)
        assert flashed(win) == "Leave the focus first: v"
    g(win, "j")
    assert flashed(win) == "Leave the focus first: v"
    win._flash_until = None
    back(win)
    assert flashed(win) == "Leave the focus first: v"
    assert win.state.focused and win.state.directory == a


def send(widget, key, text=""):
    """Delivers a key the way Qt does, to the widget with the focus."""
    QApplication.sendEvent(widget, QKeyEvent(QKeyEvent.Type.KeyPress, key, NONE, text))


@pytest.mark.parametrize("where", ["sidebar", "overlay"])
def test_in_the_browser_and_sidebar_quote_keeps_its_meaning(win, folders, where):
    win.show()
    if where == "sidebar":
        win._open_sidebar()
        browser = win._sidebar
    else:
        win._open_overlay("open")
        browser = win._embedded_browser
    QApplication.processEvents()
    send(browser, Qt.Key.Key_Apostrophe, "'")
    assert browser._pending_key == "'" and win._chord_prefix is None
    send(browser, Qt.Key.Key_Escape)
    if where == "overlay":
        press(win, Qt.Key.Key_Apostrophe, text="'")   # forwarded to the browser it covers
        assert browser._pending_key == "'" and win._chord_prefix is None


# ── the jump list ─────────────────────────────────────────────────────────────

@pytest.fixture
def spots(tmp_path) -> list:
    """Five folders on disk, as the jump list holds them."""
    made = []
    for name in "abcde":
        (tmp_path / name).mkdir()
        made.append((tmp_path / name, False))
    return made


def visit(memory: Jumps, *trail) -> None:
    """One panel goes from each folder to the next."""
    for spot in trail[:-1]:
        memory.left(0, spot, True)


def test_a_visit_after_going_back_drops_the_way_forward(spots):
    a, b, c, d, e = spots
    memory = Jumps()
    visit(memory, a, b, c, d)
    assert memory.step(d, -1) == c and memory.step(c, -1) == b
    memory.left(0, b, True)   # on to E
    assert memory.spots == [a, b] and memory.pos == 2
    assert memory.step(e, 1) is None and memory.step(e, -1) == b


def test_a_folder_left_twice_is_listed_once(spots):
    a, b, c, _, _ = spots
    memory = Jumps()
    visit(memory, a, b, a, c)
    assert memory.spots == [b, a]


def test_the_jump_list_keeps_the_last_hundred(tmp_path):
    memory = Jumps()
    trail = [(tmp_path / str(i), False) for i in range(Jumps.CAP + 1)]
    for spot in trail:
        memory.left(0, spot, True)
    assert memory.spots == trail[1:] and memory.pos == Jumps.CAP


def test_a_step_skips_the_folder_in_view_and_folders_gone(spots):
    a, b, c, d, _ = spots
    memory = Jumps()
    visit(memory, a, b, c, d)
    c[0].rmdir()
    assert memory.step(d, -1) == b and memory.step(b, -1) == a
    assert memory.step(a, -1) is None and memory.pos == 0
    assert memory.step(a, 1) == b and memory.step(b, 1) == d
    assert memory.step(d, 1) is None
    memory = Jumps()
    visit(memory, a, b, d)
    assert memory.step(d, -1) == b
    memory.refused(d)
    assert memory.step(d, 1) is None   # D itself is next


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_step_skips_a_folder_it_cannot_read(spots):
    a, b, c, _, _ = spots
    memory = Jumps()
    visit(memory, a, b, c)
    b[0].chmod(0)
    try:
        assert memory.step(c, -1) == a
    finally:
        b[0].chmod(0o755)


def test_nothing_is_newer_than_the_end_of_the_list(spots):
    a, b, _, _, _ = spots
    memory = Jumps()
    visit(memory, a, b, a)   # '' back to A
    assert memory.spots == [a, b] and memory.step(a, 1) is None
    assert memory.step(a, -1) == b


def test_clearing_forgets_the_ways_back_and_keeps_the_photos(spots):
    a, b, c, _, _ = spots
    memory = Jumps()
    memory.remember(a, a[0] / "a_2.jpg")
    visit(memory, a, b, c)
    memory.clear()
    assert memory.spots == [] and memory.pos == 0 and memory.previous(0) is None
    assert memory.photo(a[0]) == a[0] / "a_2.jpg"


def test_a_step_starts_from_where_here_is_on_the_list(spots):
    a, b, c, d, e = spots
    memory = Jumps()
    visit(memory, a, b, c, d)
    assert memory.step(d, -1) == c and memory.step(c, -1) == b
    assert memory.step(d, -1) == c   # another panel, still on D
    assert memory.step(e, -1) == b   # one on no folder listed goes from the position


def test_a_step_that_did_not_open_goes_on_past_it_next_time(spots):
    a, b, c, _, _ = spots
    memory = Jumps()
    visit(memory, a, b, c)
    assert memory.step(c, -1) == b
    memory.refused(c)
    assert memory.step(c, -1) == a
    assert memory.step(a, 1) == b
    memory.refused(a)
    assert memory.step(a, 1) == c


def test_ctrl_o_with_nothing_older_lists_only_here(spots):
    a, b, c, _, _ = spots
    memory = Jumps()
    assert memory.step(a, -1) is None
    assert memory.spots == [a] and memory.pos == 1
    visit(memory, a, b, c)
    assert memory.spots == [a, b]
    assert memory.step(c, -1) == b and memory.step(b, -1) == a
    memory.left(0, a, True)   # on to D: B and C go
    assert memory.spots == [a] and memory.pos == 1


def test_ctrl_o_and_ctrl_i_walk_the_folders_each_at_its_photo(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 3)
    win._jump_panel(0, 3)
    win.load_path(b)
    win._jump_panel(0, 1)
    win.load_path(c)
    win._jump_panel(0, 2)
    back(win)
    assert win._current_path(0) == b / "b_1.jpg" and flashed(win) == "B/"
    assert win._jumps.spots == [(a, False), (b, False), (c, False)]   # nothing new listed
    assert win._jumps.previous(0) == (c, False)
    win._jump_panel(0, 0)
    back(win)
    assert win._current_path(0) == a / "a_3.jpg"
    back(win)
    assert flashed(win) == "No older folder in the jump list" and win.state.directory == a
    forward(win)
    assert win._current_path(0) == b / "b_0.jpg"
    forward(win)
    assert win._current_path(0) == c / "c_2.jpg"
    forward(win)
    assert flashed(win) == "No newer folder in the jump list" and win.state.directory == c


@pytest.mark.parametrize("view", ["image", "grid"])
def test_ctrl_o_opens_no_browser_and_ctrl_i_no_info(win, folders, view):
    a, b = folders
    win.load_path(b)
    if view == "grid":
        win._enter_grid(0)
        win._grid_panels[0].set_selection(1)
    else:
        win._jump_panel(0, 1)
    back(win)
    assert win.state.directory == a and win._slot_mode[0] == "image"
    assert not win._browser_active
    if view == "grid":
        win._enter_grid(0)
    forward(win)
    assert win._current_path(0) == b / "b_1.jpg" and win._slot_mode[0] == "image"
    assert win._info_overlays[0].isHidden()


def test_a_new_open_after_ctrl_o_ends_the_way_forward(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 2)
    win.load_path(b)
    back(win)
    win.load_path(c)
    forward(win)
    assert flashed(win) == "No newer folder in the jump list" and win.state.directory == c
    back(win)
    assert win.state.directory == a
    back(win)
    assert flashed(win) == "No older folder in the jump list"
    forward(win)
    assert win.state.directory == c
    win.load_path(a)   # onto a folder the list holds from before
    forward(win)
    assert flashed(win) == "No newer folder in the jump list" and win.state.directory == a


def test_ctrl_i_after_quote_quote_finds_nothing_newer(win, folders):
    a, b = folders
    win.load_path(b)
    jump(win, "'")
    assert win.state.directory == a
    forward(win)
    assert flashed(win) == "No newer folder in the jump list" and win.state.directory == a
    back(win)
    assert win.state.directory == b


def test_a_tree_comes_back_as_a_tree_at_its_photo(win, folders):
    a, b = folders
    shots(a / "sub", "s", 2)
    win.load_path(a, recursive=True)
    win._jump_panel(0, win.state.images.index(a / "sub" / "s_1.jpg"))
    win.load_path(b)
    back(win)
    assert win.state.directory == a and win.state.recursive
    assert win._current_path(0) == a / "sub" / "s_1.jpg"
    back(win)   # the plain open before it is its own entry
    assert win.state.directory == a and not win.state.recursive


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_ctrl_o_steps_past_an_unreadable_folder(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 2)
    win.load_path(b)
    win.load_path(c)
    b.chmod(0)
    try:
        back(win)
        assert win.state.directory == a and flashed(win) == "A/"
    finally:
        b.chmod(0o755)


def test_ctrl_o_with_the_quote_armed_cancels_it_and_runs(win, folders):
    a, b = folders
    win.load_path(b)
    press(win, Qt.Key.Key_Apostrophe, text="'")
    back(win)
    assert win._chord_prefix is None and win._chord_menu.isHidden()
    assert win.state.directory == a


def test_g_then_ctrl_o_then_j_is_no_gj(win, folders, monkeypatch):
    a, _ = folders
    monkeypatch.setattr(settings, "browser_sort", "name")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    win._jump_panel(0, 2)
    press(win, Qt.Key.Key_G, text="g")
    back(win)   # nothing older, so nothing reopens to clear the g
    press(win, Qt.Key.Key_J, text="j")
    assert win.state.directory == a and win.panel_imgs[0] == 1


def test_ctrl_i_in_a_focused_sidebar_still_shows_the_info(win, folders):
    _, b = folders
    win.load_path(b)
    win.show()
    win.activateWindow()
    win._open_sidebar()
    win._sidebar.setFocus()
    QApplication.processEvents()
    assert win._sidebar_has_focus()
    QApplication.sendEvent(win._sidebar, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_I, CTRL))
    assert win.state.directory == b and win._info_overlays[0].isVisible()
