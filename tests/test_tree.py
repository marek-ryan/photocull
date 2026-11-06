"""A folder opened with all its subfolders: the rounds of design screenshots
that reuse the same file names."""

import os
from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent

from photocull import session, settings
from photocull.state import AppState, Mark

from conftest import save_photo, scene

SHIFT = Qt.KeyboardModifier.ShiftModifier
NAMES = ("A-1-morning.png", "B-2-noon.png", "C-3-night.png")


def press(win, key, mods=Qt.KeyboardModifier.NoModifier, text=""):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, mods, text))


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    """Settings a test elsewhere may have persisted and reloaded."""
    monkeypatch.setattr(settings, "persist_marks", True)
    monkeypatch.setattr(settings, "show_hidden", False)
    monkeypatch.setattr(settings, "date_source", "mtime")


@pytest.fixture
def tree(folder: Path) -> Path:
    """round-1 and round-2 hold the same three names; round-2 is newer, and
    one loose photo at the top is the newest of all."""
    for r, rnd in enumerate(("round-1", "round-2")):
        (folder / rnd).mkdir()
        for i, name in enumerate(NAMES):
            path = save_photo(scene(r * 10 + i), folder / rnd / name)
            os.utime(path, (1_750_000_000 + r * 100 + i,) * 2)
    save_photo(scene(50), folder / "top.png")
    (folder / ".drafts").mkdir()
    save_photo(scene(60), folder / ".drafts" / "wip.png")
    session.forget(folder)
    session.forget(folder, recursive=True)
    return folder


@pytest.fixture
def win(open_window, tree, monkeypatch):
    w = open_window(tree, recursive=True)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    return w


def rels(win) -> list[str]:
    return [win.state.rel(p) for p in win.state.images]


def test_load_path_opens_a_folder_with_its_subfolders(open_window, tree, monkeypatch):
    monkeypatch.setattr(settings, "last_recursive", False)
    w = open_window(tree)
    assert rels(w) == ["top.png"]
    w.load_path(tree, recursive=True)
    assert w.state.recursive and len(w.state.images) == 7
    assert settings.last_recursive and settings.last_dir == str(tree)
    assert rels(w)[:4] == ["top.png", "round-2/C-3-night.png", "round-2/B-2-noon.png",
                           "round-2/A-1-morning.png"]


def test_a_file_inside_the_open_tree_is_shown_in_the_tree(win, tree):
    st = win.state
    target = tree / "round-1" / "B-2-noon.png"
    win.load_path(target)
    assert win.state is st and win.state.recursive
    assert win.state.images[win.panel_imgs[0]] == target


def test_a_flat_open_of_the_tree_root_lists_only_its_top(win, tree):
    win.load_path(tree)
    assert not win.state.recursive and rels(win) == ["top.png"]


def test_the_hidden_toggle_keeps_the_subfolders(win, monkeypatch):
    monkeypatch.setattr(settings, "set_show_hidden",
                        lambda value: setattr(settings, "show_hidden", value))
    win._toggle_hidden()
    assert win.state.recursive and ".drafts/wip.png" in rels(win)


def test_an_op_from_the_flat_open_leaves_the_tree_alone(open_window, tree):
    w = open_window(tree)
    flat = w.state
    top = tree / "top.png"
    w.load_path(tree, recursive=True)
    w.state.toggle_select(top, Mark.SELECT_A)
    w._op_dest = tree / "round-1"
    w._on_file_op_done(1, [], "copy", Mark.SELECT_A, [top], set(), flat)
    assert w.state.selections == {top: Mark.SELECT_A}
    assert w._history.peek_undo() is None


def test_marks_on_same_named_files_come_back_per_round(open_window, tree):
    w = open_window(tree, recursive=True)
    one, two = tree / "round-1" / "A-1-morning.png", tree / "round-2" / "A-1-morning.png"
    w.state.toggle_delete(one)
    w.state.toggle_select(two, Mark.SELECT_B)
    w._save_session()
    again = open_window(tree, recursive=True)
    assert again.state.marks == {one: Mark.DELETE}
    assert again.state.selections == {two: Mark.SELECT_B}


@pytest.mark.parametrize("which", ["_sidebar", "_embedded_browser"])
def test_both_browsers_open_a_folder_with_its_subfolders(open_window, tree, which):
    w = open_window(tree)
    getattr(w, which).tree_selected.emit(tree)
    assert w.state.recursive and len(w.state.images) == 7
    getattr(w, which).directory_selected.emit(tree)
    assert not w.state.recursive and rels(w) == ["top.png"]
