"""The photo each folder was left on: kept per folder, across restarts, and
landed on whenever the folder opens again without a photo asked for."""

import json
import shutil
from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from photocull import jumps, settings, state, window as window_module
from photocull.jumps import Jumps

import test_split_panels
from test_sibling_folders import g
from test_split_panels import _Box, open_in, press, shots, split
from test_split_panels_3 import close, run_main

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
