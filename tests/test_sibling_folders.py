import os

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent

from photocull import browser, settings
from photocull.state import Mark

from conftest import save_photo, scene


def press(win, key, text):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text))


def g(win, ch):
    press(win, Qt.Key.Key_G, "g")
    press(win, Qt.Key(ord(ch.upper())), ch)


def flashed(win) -> str:
    return win._status.currentMessage()


@pytest.fixture
def rounds(tmp_path, monkeypatch):
    """rounds/{.draft, a, b (images only further down), c, D, e (hidden image only)},
    listed by name."""
    monkeypatch.setattr(settings, "show_hidden", False)
    monkeypatch.setattr(settings, "browser_sort", "name")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    monkeypatch.setattr(settings, "persist_marks", True)
    monkeypatch.setattr(settings, "dynamic_select", False)
    root = tmp_path / "rounds"
    for seed, name in enumerate((".draft", "a", "c", "D")):
        (root / name).mkdir(parents=True)
        save_photo(scene(seed, (64, 48)), root / name / "IMG_0.jpg")
    (root / "b" / "inner").mkdir(parents=True)
    (root / "b" / "notes.txt").touch()
    save_photo(scene(9, (64, 48)), root / "b" / "inner" / "IMG_0.jpg")
    (root / "e").mkdir()
    save_photo(scene(8, (64, 48)), root / "e" / ".IMG_0.jpg")
    save_photo(scene(7, (64, 48)), root / "loose.jpg")
    return root


def test_gj_and_gk_open_the_next_and_previous_folder_by_name(open_window, rounds):
    win = open_window(rounds / "a")
    g(win, "j")
    assert win.state.directory == rounds / "c"   # b has no images of its own
    g(win, "j")
    assert win.state.directory == rounds / "D" and len(win.state.images) == 1
    g(win, "k")
    g(win, "k")
    assert win.state.directory == rounds / "a"


def test_at_the_last_folder_gj_flashes_and_stays(open_window, rounds):
    win = open_window(rounds / "D")
    g(win, "j")   # e holds a hidden image only
    assert win.state.directory == rounds / "D" and "No next folder" in flashed(win)
    assert win.panel_imgs[0] == 0
    g(win, "k")
    assert win.state.directory == rounds / "c" and flashed(win) == "c/"


def test_hidden_folders_count_only_when_shown(open_window, rounds, monkeypatch):
    win = open_window(rounds / "a")
    g(win, "k")
    assert win.state.directory == rounds / "a" and "No previous folder" in flashed(win)
    monkeypatch.setattr(settings, "show_hidden", True)
    g(win, "k")
    assert win.state.directory == rounds / ".draft"
    win.load_path(rounds / "D")
    g(win, "j")
    assert win.state.directory == rounds / "e"


def test_gj_works_from_the_grid(open_window, rounds):
    win = open_window(rounds / "c")
    win._enter_grid(0)
    g(win, "j")
    assert win.state.directory == rounds / "D"
    win._enter_grid(0)
    g(win, "k")
    assert win.state.directory == rounds / "c"


def test_marks_are_saved_and_back_after_a_round_trip(open_window, rounds):
    win = open_window(rounds / "a")
    press(win, Qt.Key.Key_X, "x")
    g(win, "j")
    assert not win.state.marks
    g(win, "k")
    assert win.state.marks == {rounds / "a" / "IMG_0.jpg": Mark.DELETE}


def test_gg_and_a_lone_j_still_move_through_the_images(open_window, rounds):
    for i in range(1, 3):
        save_photo(scene(20 + i, (64, 48)), rounds / "c" / f"IMG_{i}.jpg")
    win = open_window(rounds / "c")
    press(win, Qt.Key.Key_L, "l")
    press(win, Qt.Key.Key_L, "l")
    g(win, "g")
    assert win.panel_imgs[0] == 0 and win.state.directory == rounds / "c"
    press(win, Qt.Key.Key_L, "l")
    press(win, Qt.Key.Key_J, "j")
    assert win.panel_imgs[0] == 0 and win.state.directory == rounds / "c"


def test_gj_and_gk_from_a_tree_open_step_to_the_next_tree(open_window, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "show_hidden", False)
    monkeypatch.setattr(settings, "browser_sort", "name")
    root = tmp_path / "Design rounds"
    for seed, project in enumerate(("Atlas", "Beta", "Gamma")):
        for rnd in ("round-1", "round-2"):
            (root / project / rnd).mkdir(parents=True)
            save_photo(scene(seed, (64, 48)), root / project / rnd / "A-0.jpg")
    save_photo(scene(5, (64, 48)), root / "Gamma" / "top.jpg")
    (root / "Empty" / "round-1").mkdir(parents=True)
    win = open_window(root / "Atlas", recursive=True)
    g(win, "j")
    assert win.state.directory == root / "Beta" and win.state.recursive
    assert len(win.state.images) == 2   # its photos sit in round folders only
    g(win, "j")
    assert win.state.directory == root / "Gamma" and win.state.recursive
    assert len(win.state.images) == 3
    g(win, "j")   # Empty holds no photo anywhere below it
    assert win.state.directory == root / "Gamma" and "No next folder" in flashed(win)
    g(win, "k")
    assert win.state.directory == root / "Beta" and win.state.recursive


@pytest.fixture
def aged(tmp_path, monkeypatch):
    """aged/{e, a, c (no photos), .draft, d, b}, newest first by their photos;
    c, empty, by its own mtime."""
    monkeypatch.setattr(settings, "show_hidden", False)
    monkeypatch.setattr(settings, "browser_sort", "mtime")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    root = tmp_path / "aged"
    for seed, (name, stamp) in enumerate((("a", 3000), ("b", 1000), ("d", 2000),
                                          ("e", 4000), (".draft", 2200))):
        (root / name).mkdir(parents=True)
        photo = save_photo(scene(seed, (64, 48)), root / name / "IMG_0.jpg")
        os.utime(photo, (stamp, stamp))
    (root / "c").mkdir()
    os.utime(root / "c", (2500, 2500))
    return root


def test_gj_and_gk_follow_the_browser_order(open_window, aged):
    assert browser._beside(aged / "a") == [aged / n for n in ("e", "a", "c", "d", "b")]
    win = open_window(aged / "a")
    g(win, "j")   # c has no photos
    assert win.state.directory == aged / "d"
    g(win, "j")
    assert win.state.directory == aged / "b"
    g(win, "j")
    assert win.state.directory == aged / "b" and "No next folder" in flashed(win)
    g(win, "k")
    g(win, "k")
    assert win.state.directory == aged / "a"
    g(win, "k")
    assert win.state.directory == aged / "e"


def test_gj_and_gk_step_from_a_folder_the_listing_leaves_out(aged):
    hidden = aged / ".draft"   # placed by its newest photo, between c and d
    assert browser.sibling(hidden, 1) == aged / "d"
    assert browser.sibling(hidden, -1) == aged / "a"
    gone = aged / "bb"   # no time to sort by, so the walk goes by name
    assert browser.sibling(gone, 1) == aged / "d"
    assert browser.sibling(gone, -1) == aged / "b"
    assert browser.sibling(gone, 1, anchor=3500) == aged / "a"   # its time when opened
    assert browser.sibling(gone, -1, anchor=3500) == aged / "e"


def test_trashing_the_newest_photo_keeps_the_open_folder_s_place(open_window, aged):
    older = save_photo(scene(9, (64, 48)), aged / "a" / "IMG_1.jpg")
    os.utime(older, (1500, 1500))
    win = open_window(aged / "a")
    (aged / "a" / "IMG_0.jpg").unlink()   # a now dates from 1500, between d and b
    assert browser._beside(aged / "a") == [aged / n for n in ("e", "c", "d", "a", "b")]
    g(win, "j")
    assert win.state.directory == aged / "d"


def test_gj_from_a_tree_open_steps_by_each_folder_s_own_time(aged):
    for name, stamp in (("x", 5000), ("y", 500)):
        (aged / name / "round-1").mkdir(parents=True)
        save_photo(scene(9, (64, 48)), aged / name / "round-1" / "IMG_0.jpg")
        os.utime(aged / name, (stamp, stamp))   # no photos of its own
    assert browser.sibling(aged / "x", 1, recursive=True) == aged / "e"
    assert browser.sibling(aged / "b", 1, recursive=True) == aged / "y"
    assert browser.sibling(aged / "e", -1, recursive=True) == aged / "x"
