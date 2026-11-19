"""Stage 2 of a folder per panel: move, copy and undo across the open
folders, and a focus or preview that gives the split back."""

import os
from pathlib import Path

import pytest
from PyQt6.QtCore import QPoint, QSettings, Qt
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import QApplication

from photocull import history, settings, state, window as window_module
from photocull.state import Mark

import test_split_panels
from conftest import save_photo, scene
from test_split_panels import (
    BASE, CTRL, SHIFT, _Box, flashed, open_in, press, shots, split, wait_for,
)

folders, win, live = test_split_panels.folders, test_split_panels.win, test_split_panels.live


def pick_dest(win, dest: Path, key=Qt.Key.Key_M, text="m") -> None:
    """m or c, then a pick in the browser, run to the end."""
    press(win, key, text=text)
    assert win._browser_active and win._pending_op
    win._embedded_browser.destination_picked.emit(dest)
    assert wait_for(lambda: not win._ops_busy)


def undo(win, forward: bool = False) -> None:
    press(win, Qt.Key.Key_R if forward else Qt.Key.Key_U, CTRL)
    assert wait_for(lambda: not win._ops_busy)


def moved_b1(win, folders) -> tuple:
    """A on a_3, B on b_1 marked and in selection A, moved into A."""
    a, b = folders
    win._jump_panel(0, 3)
    split(win, b)
    win._jump_panel(1, 1)
    photo = b / "b_1.jpg"
    win.state.toggle_delete(photo)
    win.state.toggle_select(photo, Mark.SELECT_A)
    pick_dest(win, a)
    return photo, a / "b_1.jpg"


# ── move and copy ─────────────────────────────────────────────────────────────

def test_a_move_lands_in_the_folder_open_in_the_other_panel(win, folders):
    a, b = folders
    photo, landed = moved_b1(win, folders)
    left, right = win.state_for(0), win.state_for(1)
    assert not photo.exists() and landed.exists()
    assert right.images == [b / "b_0.jpg"] and win._current_path(1) == b / "b_0.jpg"
    assert left.images.index(landed) == 2 and len(left.images) == 6   # its sort place
    assert win._current_path(0) == a / "a_3.jpg"
    assert not left.marks and not left.selections and not right.marks and not right.selections
    assert flashed(win) == "Moved 1 image. In panel 1.  Ctrl+U undoes it."
    win._save_session()
    assert "b_1.jpg" not in test_split_panels.session.saved(b)


def test_a_move_drops_its_record_even_after_another_window_saved(win, folders, tmp_path):
    a, b = folders
    session = test_split_panels.session
    split(win, b)
    photo = b / "b_1.jpg"
    win.state.toggle_delete(photo)
    win.state.toggle_select(photo, Mark.SELECT_A)
    win._save_session()
    assert "b_1.jpg" in session.saved(b)
    shots(tmp_path / "C", "c", 1)
    other = state.AppState.from_directory(tmp_path / "C")   # another window's save
    other.toggle_delete(other.images[0])
    session.save(other)
    pick_dest(win, a)
    win._save_session()
    assert "b_1.jpg" not in session.saved(b) and "b_1.jpg" not in session.saved(a)


def test_a_click_on_another_folders_panel_drops_the_selection_picker(win, folders):
    a, b = folders
    win.show()
    split(win, b)
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_B)
    press(win, Qt.Key.Key_V, text="v")
    assert win._sel_picker.isVisible() and win._pending_op == "focus"
    win._img_panels[0].panel_clicked.emit()
    assert not win._sel_picker.isVisible() and win._pending_op is None
    assert win.state.directory == a and not win.state.focused and win._split()


def test_a_copy_to_the_other_panel_keeps_the_source(win, folders):
    a, b = folders
    win._jump_panel(0, 3)
    split(win, b)
    photo = b / "b_1.jpg"
    win.state.toggle_delete(photo)
    win.state.toggle_select(photo, Mark.SELECT_A)
    pick_dest(win, a, Qt.Key.Key_C, "c")
    left, right = win.state_for(0), win.state_for(1)
    assert photo.exists() and photo in right.images and right.is_delete(photo)
    assert not right.selections   # its letter is cleared, as a copy does
    assert (a / "b_1.jpg") in left.images and not left.marks
    assert win._current_path(0) == a / "a_3.jpg" and win._current_path(1) == b / "b_0.jpg"
    assert flashed(win) == "Copied 1 image. In panel 1.  Ctrl+U undoes it."


def test_a_move_over_the_photo_the_other_panel_shows_reloads_it(win, folders, monkeypatch):
    a, b = folders
    namesake = save_photo(scene(55, (64, 48)), b / "a_2.jpg")
    os.utime(namesake, (BASE - 30, BASE - 30))
    target = a / "a_2.jpg"
    win._jump_panel(0, 2)
    win.state.toggle_delete(target)
    win.state.toggle_select(target, Mark.SELECT_B)
    split(win, b)
    assert win.state.images == [b / "b_0.jpg", namesake, b / "b_1.jpg"]
    asked = []
    monkeypatch.setattr(win, "_ask", lambda *args: asked.append(args) or True)
    requested = []
    real = win.loader.request_full
    monkeypatch.setattr(win.loader, "request_full", lambda p: (requested.append(p), real(p)))
    win.state.toggle_select(namesake, Mark.SELECT_A)
    pick_dest(win, a)
    assert "1 file already at that name will be overwritten." in asked[0][2]
    left = win.state_for(0)
    assert left.images.index(target) == 2 and win._current_path(0) == target
    assert not left.marks and not left.selections and len(left.images) == 5
    assert target in requested
    assert win._history.peek_undo().items[0].created is False
    assert win._sigs[target] == window_module._file_sig(target)   # no rewrite left for a relist


def test_a_move_into_a_subfolder_of_the_tree_in_another_panel_joins_it(win, folders, tmp_path):
    a, _ = folders
    root = tmp_path / "R"
    shots(root, "r", 1)
    shots(root / "round2", "s", 2)
    win._set_mode(2)
    open_in(win, 1, root, recursive=True)
    win._jump_panel(1, 2)
    shown = win._current_path(1)
    win._set_active(0)
    win.state.toggle_select(a / "a_1.jpg", Mark.SELECT_A)
    pick_dest(win, root / "round2")
    tree = win.state_for(1)
    assert (root / "round2" / "a_1.jpg") in tree.images and len(tree.images) == 4
    assert win._current_path(1) == shown and len(win.state_for(0).images) == 4
    assert flashed(win) == "Moved 1 image. In panel 2.  Ctrl+U undoes it."


def test_a_move_lands_on_its_folders_after_a_switch_of_panel(win, folders):
    a, b = folders
    win._jump_panel(0, 3)
    split(win, b)
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_M, text="m")
    win._embedded_browser.destination_picked.emit(a)
    assert win._ops_busy
    press(win, Qt.Key.Key_Tab)   # to A while the move runs
    assert wait_for(lambda: not win._ops_busy)
    assert win.active_panel == 0 and win.state.directory == a
    assert (a / "b_0.jpg") in win.state_for(0).images and win._current_path(0) == a / "a_3.jpg"
    assert win.state_for(1).images == [b / "b_1.jpg"] and win._current_path(1) == b / "b_1.jpg"
    assert win.thumb_bar.shown() == win.state_for(0).images


def test_a_move_to_a_folder_not_open_while_split_leaves_the_other_panel_alone(win, folders,
                                                                              tmp_path):
    a, b = folders
    c = tmp_path / "C"
    c.mkdir()
    win._jump_panel(0, 3)
    split(win, b)
    win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_A)
    pick_dest(win, c)
    assert (c / "b_1.jpg").exists() and win.state_for(1).images == [b / "b_0.jpg"]
    assert len(win.state_for(0).images) == 5 and win._current_path(0) == a / "a_3.jpg"
    assert flashed(win) == "Moved 1 image.  Ctrl+U undoes it."


def test_a_move_into_a_folder_in_two_panels_keeps_both_on_their_photo(win, folders):
    a, b = folders
    split(win, b)
    win._set_mode(3)
    win._jump_panel(2, 1)
    win._set_active(0)
    photo = a / "a_0.jpg"
    os.utime(photo, (BASE + 60, BASE + 60))   # newest: lists first in B
    win.state.toggle_select(photo, Mark.SELECT_A)
    pick_dest(win, b)
    assert win.state_for(1).images[0] == b / "a_0.jpg"
    assert win._current_path(1) == b / "b_0.jpg" and win._current_path(2) == b / "b_1.jpg"
    assert flashed(win) == "Moved 1 image. In panels 2, 3.  Ctrl+U undoes it."


def test_an_empty_panel_shows_the_first_photo_landing_in_its_folder(win, folders, tmp_path):
    a, _ = folders
    empty = tmp_path / "E"
    empty.mkdir()
    win._set_mode(2)
    open_in(win, 1, empty)
    assert win.state_for(1).images == [] and win.panel_imgs[1] is None
    win._set_active(0)
    win.state.toggle_select(a / "a_0.jpg", Mark.SELECT_A)
    pick_dest(win, empty)
    assert win._current_path(1) == empty / "a_0.jpg"
    assert win._current_path(0) == a / "a_1.jpg"


def test_a_panel_click_during_a_sidebar_pick_still_moves_from_the_source(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    c.mkdir()
    win.show()
    split(win, b)
    win.state_for(0).toggle_select(a / "a_0.jpg", Mark.SELECT_A)
    win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_B, text="b")
    press(win, Qt.Key.Key_M, text="m")
    assert win._sidebar_pick_mode
    win._img_panels[0].panel_clicked.emit()   # A is the active panel now
    assert win.state.directory == a
    win._sidebar.destination_picked.emit(c)
    assert wait_for(lambda: not win._ops_busy)
    assert (c / "b_1.jpg").exists() and (a / "a_0.jpg").exists()
    assert win.state_for(1).images == [b / "b_0.jpg"] and len(win.state_for(0).images) == 5


def test_a_move_during_a_split_preview_names_the_hidden_folder(win, folders):
    a, b = folders
    split(win, b)
    press(win, Qt.Key.Key_P, text="p")
    assert win._preview_mode and win._parked
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    pick_dest(win, a)
    assert flashed(win) == "Moved 1 image. In A/.  Ctrl+U undoes it."
    assert (a / "b_0.jpg") in win._parked[0].state.images
    press(win, Qt.Key.Key_P, text="p")
    assert win._split() and (a / "b_0.jpg") in win.state_for(0).images


# ── undo and redo ─────────────────────────────────────────────────────────────

def test_undo_of_a_move_between_panels_puts_it_back_with_its_mark(win, folders):
    a, b = folders
    photo, landed = moved_b1(win, folders)
    undo(win)
    left, right = win.state_for(0), win.state_for(1)
    assert photo.exists() and not landed.exists()
    assert right.images == [b / "b_0.jpg", photo] and win._current_path(1) == b / "b_0.jpg"
    assert right.is_delete(photo) and right.selections == {photo: Mark.SELECT_A}
    assert landed not in left.images and win._current_path(0) == a / "a_3.jpg"
    undo(win, forward=True)
    assert not photo.exists() and landed in win.state_for(0).images
    assert win.state_for(1).images == [b / "b_0.jpg"] and win._current_path(0) == a / "a_3.jpg"


def test_undo_of_a_copy_trashes_it_from_the_other_panels_list(win, folders, monkeypatch):
    a, b = folders
    monkeypatch.setattr(history, "send2trash", lambda p: Path(p).unlink())
    split(win, b)
    win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_A)
    pick_dest(win, a, Qt.Key.Key_C, "c")
    assert (a / "b_1.jpg") in win.state_for(0).images
    undo(win)
    assert not (a / "b_1.jpg").exists() and (a / "b_1.jpg") not in win.state_for(0).images
    assert (b / "b_1.jpg") in win.state_for(1).images and len(win.state_for(0).images) == 5


def test_undo_of_a_copy_leaves_a_delete_mark_cleared_since_alone(win, folders, monkeypatch):
    """A copy keeps the source's delete mark, so its undo has none to give
    back: re-marking a photo unmarked since would trash it on Ctrl+D."""
    a, b = folders
    monkeypatch.setattr(history, "send2trash", lambda p: Path(p).unlink())
    split(win, b)
    photo = b / "b_1.jpg"
    win.state.toggle_delete(photo)
    win.state.toggle_select(photo, Mark.SELECT_A)
    pick_dest(win, a, Qt.Key.Key_C, "c")
    right = win.state_for(1)
    assert right.is_delete(photo) and not right.selections
    right.toggle_delete(photo)
    undo(win)
    assert not (a / "b_1.jpg").exists()
    assert right.selections == {photo: Mark.SELECT_A} and not right.is_delete(photo)


def test_undo_of_a_rename_in_the_other_panel_swaps_it_back_there(win, folders):
    a, b = folders
    split(win, b)
    old = b / "b_1.jpg"
    win._jump_panel(1, 1)
    win._rename_photo(old, "b_kept.jpg")
    press(win, Qt.Key.Key_Tab)
    assert win.state.directory == a
    undo(win)
    assert old.exists() and old in win.state_for(1).images
    assert win._current_path(1) == old and len(win.state_for(0).images) == 5


def test_undo_of_a_rotate_refreshes_the_panel_showing_it(win, folders, monkeypatch):
    a, b = folders
    split(win, b)
    press(win, Qt.Key.Key_R, SHIFT, "R")
    rotated = (b / "b_0.jpg").read_bytes()
    press(win, Qt.Key.Key_Tab)
    refreshed = []
    real = win._refresh_panel
    monkeypatch.setattr(win, "_refresh_panel", lambda slot: (refreshed.append(slot), real(slot)))
    undo(win)
    assert 1 in refreshed and (b / "b_0.jpg").read_bytes() != rotated
    assert win._open_of(win.state_for(1)).sig is None and win.state.directory == a


def test_an_undo_lands_by_path_after_a_switch_of_panel(win, folders):
    a, b = folders
    photo, landed = moved_b1(win, folders)
    press(win, Qt.Key.Key_U, CTRL)
    assert win._ops_busy
    press(win, Qt.Key.Key_Tab)   # to A while the undo runs
    assert wait_for(lambda: not win._ops_busy)
    assert win.state.directory == a and landed not in win.state.images
    assert photo in win.state_for(1).images and win.state_for(1).is_delete(photo)
    assert win._current_path(0) == a / "a_3.jpg"


def test_an_undo_after_its_folders_closed_moves_the_files_only(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 2)
    photo, landed = moved_b1(win, folders)
    press(win, Qt.Key.Key_U, CTRL)
    win.load_path_str(str(c))   # as the IPC hands it over while the undo runs
    assert wait_for(lambda: not win._ops_busy)
    assert photo.exists() and not landed.exists()
    assert win.state.directory == c and len(win.state.images) == 2
    assert flashed(win) == "Finished move of 1 image(s) in the previous folder."


def test_undo_of_a_move_keeps_the_other_panels_grid_cursor_on_its_photo(win, folders):
    a, b = folders
    win._jump_panel(0, 3)
    press(win, Qt.Key.Key_Return)
    split(win, b)
    assert win._slot_mode[0] == "grid" and win._current_path(0) == a / "a_3.jpg"
    win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_A)
    pick_dest(win, a)
    assert win._current_path(0) == a / "a_3.jpg"   # the photo landed before it
    undo(win)
    assert win._slot_mode[0] == "grid" and win._current_path(0) == a / "a_3.jpg"


# ── focus and preview while split ─────────────────────────────────────────────

def test_v_while_split_focuses_the_active_folder_and_v_restores_the_split(win, folders):
    a, b = folders
    win._jump_panel(0, 3)
    split(win, b)
    for photo in win.state.images:
        win.state.toggle_select(photo, Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    assert win.state.focused and win.mode == 2 and not win._split()
    assert [op.state.directory for op in win._held()] == [b, a]
    assert win.panel_imgs[:2] == [0, 1] and win.active_panel == 1
    press(win, Qt.Key.Key_H, text="h")   # the right panel back to b_0
    press(win, Qt.Key.Key_V, text="v")
    assert not win.state.focused and win._split() and not win._parked
    assert win.mode == 2 and win.active_panel == 1
    assert win.state_for(0).directory == a and win._current_path(0) == a / "a_3.jpg"
    assert win.state_for(1).directory == b and win._current_path(1) == b / "b_0.jpg"
    assert all(win.state_for(s) is win.state_for(0) for s in (2, 3))
    assert win._open_of(win.state_for(1)).focus_return is None
    assert win.thumb_bar.shown() == win.state_for(1).images


def test_preview_while_split_restores_three_panels_and_a_grid(win, folders):
    a, b = folders
    win._jump_panel(0, 2)
    press(win, Qt.Key.Key_Return)   # A in the grid, on a_2
    split(win, b)
    win._set_mode(3)
    assert [win.state_for(s).directory for s in range(3)] == [a, b, b]
    win._set_active(2)
    press(win, Qt.Key.Key_L, text="l")   # panel 3 on b_1
    win._set_active(1)
    press(win, Qt.Key.Key_P, text="p")
    assert win._preview_mode and win.mode == 2 and not win._split()
    press(win, Qt.Key.Key_L, text="l")   # the preview grid to b_1
    press(win, Qt.Key.Key_P, text="p")
    assert not win._preview_mode and win._split() and win.mode == 3 and win.active_panel == 1
    assert win._slot_mode[0] == "grid" and win._stacks[0].currentIndex() == 1
    assert win.state_for(0).directory == a and win._current_path(0) == a / "a_2.jpg"
    assert win._current_path(1) == b / "b_1.jpg" and win._current_path(2) == b / "b_1.jpg"
    assert win._slot_mode[1] == win._slot_mode[2] == "image"


def test_esc_in_a_split_preview_grid_restores_the_split(win, folders):
    a, b = folders
    split(win, b)
    press(win, Qt.Key.Key_P, text="p")
    press(win, Qt.Key.Key_Escape)
    assert not win._preview_mode and win._split() and win.mode == 2
    assert win.state_for(0).directory == a and win.active_panel == 1


def test_1_in_a_split_preview_leaves_it_and_asks_what_to_keep(win, folders):
    a, b = folders
    split(win, b)
    press(win, Qt.Key.Key_P, text="p")
    press(win, Qt.Key.Key_1, text="1")
    assert not win._preview_mode and win._split() and win._layout_prompt.is_up()
    press(win, Qt.Key.Key_Return)
    assert win.mode == 1 and win.state.directory == b and len(win._opens) == 1


def test_a_photo_landing_in_a_parked_folder_shows_after_the_focus(live, win, folders):
    a, b = folders
    win._jump_panel(0, 2)
    split(win, b)
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    assert win.state.focused and win._parked
    new = save_photo(scene(98, (64, 48)), a / "a_new.jpg")
    assert wait_for(lambda: new in win._parked[0].state.images)
    press(win, Qt.Key.Key_V, text="v")
    assert new in win.state_for(0).images and win._current_path(0) == a / "a_2.jpg"


def test_o_during_a_split_focus_closes_the_parked_folders(win, folders, tmp_path):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 2)
    win.state.toggle_delete(a / "a_0.jpg")
    split(win, b)
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    press(win, Qt.Key.Key_O, text="o")
    assert win._browser_target is None
    win._embedded_browser.directory_selected.emit(c)
    assert win.mode == 1 and win.state.directory == c and len(win._opens) == 1
    assert not win._parked and win._split_return is None
    assert flashed(win) == "Closed A/ (1 marked, kept), B/"
    assert test_split_panels.session.saved(a)["a_0.jpg"][0] == "x"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a folder with no permissions")
@pytest.mark.parametrize("key, text", [(Qt.Key.Key_V, "v"), (Qt.Key.Key_P, "p")],
                         ids=["focus", "preview"])
def test_an_open_that_cannot_read_its_folder_keeps_the_parked_folders(win, folders, tmp_path,
                                                                      key, text):
    a, b = folders
    c = tmp_path / "C"
    shots(c, "c", 1)
    c.chmod(0)
    try:
        win._jump_panel(0, 3)
        win.state.toggle_delete(a / "a_0.jpg")
        split(win, b)
        win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_A)
        press(win, key, text=text)
        press(win, Qt.Key.Key_O, text="o")
        win._embedded_browser.directory_selected.emit(c)   # as IPC or a browser pick does
        assert flashed(win) == f"Cannot read {c}"
        # Nothing opened, so A is still open behind the focus: saved, counted at quit.
        assert [op.state.directory for op in win._held()] == [b, a]
        press(win, key, text=text)
        assert win._split() and win.mode == 2 and win.active_panel == 1
        assert win.state_for(0).directory == a and win._current_path(0) == a / "a_3.jpg"
    finally:
        c.chmod(0o755)


def test_zh_during_a_split_focus_still_restores_the_split(win, folders):
    a, b = folders
    win._jump_panel(0, 3)
    split(win, b)
    win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    before = win._parked[0].state
    press(win, Qt.Key.Key_Z, text="z")
    press(win, Qt.Key.Key_H, text="h")
    assert win._parked[0].state is not before and win.state.focused
    press(win, Qt.Key.Key_V, text="v")
    assert win.state_for(0) is win._opens.get(a, False).state
    assert win._current_path(0) == a / "a_3.jpg" and win._current_path(1) == b / "b_1.jpg"
    assert win._split() and win.mode == 2


def test_zh_that_empties_a_split_focus_gives_the_split_back(win, folders, monkeypatch):
    a, b = folders
    hidden = b / ".h.jpg"
    hidden.write_bytes((b / "b_0.jpg").read_bytes())
    monkeypatch.setattr(settings, "show_hidden", True)
    win._jump_panel(0, 3)
    split(win, b)
    win.state.toggle_select(hidden, Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    assert win.state.focused and win._parked
    press(win, Qt.Key.Key_Z, text="z")
    press(win, Qt.Key.Key_H, text="h")   # the only focused photo goes out of view
    assert not win.state.focused and win._split() and not win._parked
    assert win._split_return is None and win.mode == 2
    assert win.state_for(0).directory == a and win._current_path(0) == a / "a_3.jpg"
    assert win.state_for(1).directory == b and hidden not in win.state_for(1).images

def test_gj_during_a_split_focus_is_refused_and_keeps_the_parked_folder(win, folders,
                                                                        monkeypatch):
    a, b = folders
    monkeypatch.setattr(settings, "browser_sort", "name")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    c = b.parent / "C"
    shots(c, "c", 2)
    split(win, b)
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    press(win, Qt.Key.Key_G, text="g")
    press(win, Qt.Key.Key_J, text="j")
    assert flashed(win) == "Leave the focus first: v"
    win._flash_until = None
    win._sidebar.directory_selected.emit(c)
    assert flashed(win) == "Leave the focus first: v"
    win._flash_until = None
    press(win, Qt.Key.Key_O, SHIFT, "O")
    assert flashed(win) == "Leave the focus first: v" and not win._browser_active
    assert win.state.focused and [op.state.directory for op in win._held()] == [b, a]
    press(win, Qt.Key.Key_V, text="v")
    assert win._split() and win.state_for(0).directory == a


def test_gj_in_a_split_preview_leaves_it_and_moves_the_active_panel(win, folders, monkeypatch):
    a, b = folders
    monkeypatch.setattr(settings, "browser_sort", "name")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    c = b.parent / "C"
    shots(c, "c", 2)
    split(win, b)
    press(win, Qt.Key.Key_P, text="p")
    press(win, Qt.Key.Key_G, text="g")
    press(win, Qt.Key.Key_J, text="j")
    assert not win._preview_mode and win.mode == 2
    assert win.state_for(0).directory == a and win.state_for(1).directory == c
    assert [op.state.directory for op in win._held()] == [a, c]


def test_quit_during_a_split_focus_names_both_folders_and_keeps_the_left_one(win, folders,
                                                                             monkeypatch):
    a, b = folders
    win.state.toggle_delete(a / "a_1.jpg")
    split(win, b)
    win.state.toggle_delete(b / "b_0.jpg")
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    win._flash_until = None
    win._update_status()
    assert "also marked 1 in A/" in flashed(win)
    asked = []
    monkeypatch.setattr(win, "_ask", lambda *args: asked.append(args) or False)
    press(win, Qt.Key.Key_D, CTRL)
    press(win, Qt.Key.Key_Q, text="q")
    assert asked == [("Confirm deletion", "Move 1 image(s) in B/ to trash?",
                      "The other folders keep their marks: 1 in A/."),
                     ("Quit", "Quit photocull?",
                      "2 image(s) still marked for deletion: 1 in B/, 1 in A/.")]
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())
    monkeypatch.setattr(window_module, "QMessageBox", _Box)
    _Box.shown = []
    event = QCloseEvent()
    win.closeEvent(event)
    assert event.isAccepted() and _Box.shown[1].startswith("1 in B/, 1 in A/")
    assert not (a / "a_1.jpg").exists() and not (b / "b_0.jpg").exists()
    assert settings.last_dir == str(a)


def test_undo_during_a_split_focus_restores_the_split_and_lands_by_path(win, folders):
    a, b = folders
    photo, landed = moved_b1(win, folders)
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    assert win.state.focused and win._parked
    undo(win)
    assert not win.state.focused and win._split() and not win._parked
    assert win.mode == 2 and win.active_panel == 1
    assert win.state_for(1).images == [b / "b_0.jpg", photo] and win.state_for(1).is_delete(photo)
    assert landed not in win.state_for(0).images and win._current_path(0) == a / "a_3.jpg"
    assert win._current_path(1) == b / "b_0.jpg"


def test_a_move_that_empties_a_split_focus_lands_in_the_panel_it_gives_back(win, folders):
    a, b = folders
    win._jump_panel(0, 3)
    split(win, b)
    win.state.toggle_select(b / "b_1.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    assert win.state.images == [b / "b_1.jpg"] and win._parked
    pick_dest(win, a)
    assert not win.state.focused and win._split() and win.mode == 2 and win.active_panel == 1
    assert (a / "b_1.jpg") in win.state_for(0).images and win._current_path(0) == a / "a_3.jpg"
    assert win.state_for(1).images == [b / "b_0.jpg"] and win._current_path(1) == b / "b_0.jpg"
    assert flashed(win) == "Moved 1 image. In panel 1.  Ctrl+U undoes it."


def test_a_rename_in_a_parked_folder_keeps_its_panel_on_the_photo(win, folders):
    a, b = folders
    win._resort(state.SortKey.NAME)
    win._jump_panel(0, 1)
    split(win, b)
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    (a / "a_1.jpg").rename(a / "z_1.jpg")
    win._renamed(a / "a_1.jpg", a / "z_1.jpg")   # as a browser rename does: it sorts last
    press(win, Qt.Key.Key_V, text="v")
    assert win._current_path(0) == a / "z_1.jpg" and win.panel_imgs[0] == 4


@pytest.mark.parametrize("key, mods, text", [(Qt.Key.Key_V, SHIFT, "V"), (Qt.Key.Key_P, None, "p")])
def test_the_split_comes_back_from_either_way_in(win, folders, monkeypatch, key, mods, text):
    a, b = folders
    win._jump_panel(0, 4)
    split(win, b)
    if key == Qt.Key.Key_V:
        run = win.state.images
        monkeypatch.setattr(window_module.similar, "load_dir", lambda _images: None)
        monkeypatch.setattr(window_module.similar, "hash_of", lambda _p: 1)
        monkeypatch.setattr(window_module.similar, "runs", lambda images, days: [(0, len(run) - 1)])
    press(win, key, mods or test_split_panels.NONE, text)
    assert not win._split() and win._parked
    press(win, key, mods or test_split_panels.NONE, text)
    assert win._split() and not win._parked and win.mode == 2 and win.active_panel == 1
    assert win._current_path(0) == a / "a_4.jpg" and win.state_for(1).directory == b


# ── the browser inside a panel ────────────────────────────────────────────────

@pytest.fixture
def shown(win):
    win.resize(1366, 768)
    win.show()
    QApplication.processEvents()
    return win


def shown_split(win, b: Path, mode: int = 2) -> None:
    split(win, b)
    if mode != 2:
        win._set_mode(mode)
    QApplication.processEvents()   # a new layout's panels show on the next pass


def test_shift_o_shows_the_browser_inside_a_wide_panel(shown, folders):
    a, b = folders
    win, browser = shown, shown._embedded_browser
    shown_split(win, b)
    press(win, Qt.Key.Key_O, SHIFT, "O")
    assert win._browser_active and win._browser_slot == 1
    assert browser.parentWidget() is win._stacks[1] and browser.isVisible()
    assert win._img_panels[0].isVisible() and "PANEL 2" in browser._mode_lbl.text()
    QApplication.processEvents()
    assert abs(win._stacks[0].width() - win._stacks[1].width()) <= 1   # the panels keep their shares
    press(win, Qt.Key.Key_Escape)
    assert not win._browser_active and win._browser_slot is None
    assert browser.parentWidget() is None and win._stacks[1].currentIndex() == 0
    assert win._img_panels[1].isVisible() and win._current_path(1) == b / "b_0.jpg"
    press(win, Qt.Key.Key_O, SHIFT, "O")
    browser.directory_selected.emit(a)
    assert not win._browser_active and browser.parentWidget() is None
    assert win.state_for(1) is win.state_for(0) and win.mode == 2


def test_the_panel_browser_gives_back_the_grid_and_the_info_under_it(shown, folders):
    _, b = folders
    win = shown
    shown_split(win, b)
    press(win, Qt.Key.Key_Return)
    press(win, Qt.Key.Key_I, text="i")
    info = win._info_overlays[1]
    assert win._slot_mode[1] == "grid" and info.isVisible()
    press(win, Qt.Key.Key_O, SHIFT, "O")
    assert win._browser_slot == 1 and not info.isVisible()
    press(win, Qt.Key.Key_Escape)
    assert win._stacks[1].currentIndex() == 1 and info.isVisible()


def test_the_panel_browsers_key_popups_stay_inside_its_panel(shown, folders):
    _, b = folders
    win, browser = shown, shown._embedded_browser
    shown_split(win, b)
    win._set_active(0)
    press(win, Qt.Key.Key_O, SHIFT, "O")
    assert win._browser_slot == 0
    assert browser.popup_area(win).right() < win._stacks[1].mapTo(win, QPoint(0, 0)).x()
    press(win, Qt.Key.Key_Z, text="z")
    assert win._chord_menu.geometry().right() < win._stacks[1].mapTo(win, QPoint(0, 0)).x()
    press(win, Qt.Key.Key_Escape)
    press(win, Qt.Key.Key_Escape)
    press(win, Qt.Key.Key_O, text="o")
    assert browser.popup_area(win).right() == win.width() - 9   # over the window, as before


def test_a_panel_the_browser_sits_in_changing_folder_takes_it_down(shown, folders):
    _, b = folders
    win, browser = shown, shown._embedded_browser
    shown_split(win, b)
    press(win, Qt.Key.Key_O, SHIFT, "O")
    win._rebind(1, win.state_for(0), 0)
    assert not win._browser_active and browser.parentWidget() is None
    assert win._stacks[1].currentIndex() == 0


def test_shift_o_in_a_narrow_panel_covers_the_window(shown, folders):
    _, b = folders
    win, browser = shown, shown._embedded_browser
    shown_split(win, b, mode=3)
    assert win._stacks[1].width() < window_module._PANEL_BROWSER_MIN.width()
    press(win, Qt.Key.Key_O, SHIFT, "O")
    assert win._browser_active and win._browser_target == 1 and win._browser_slot is None
    assert browser.parentWidget() is win._comp_wrapper
    press(win, Qt.Key.Key_Escape)
    win.hide()   # a hidden window has no size to go by
    win._set_mode(2)
    press(win, Qt.Key.Key_O, SHIFT, "O")
    assert win._browser_target == 1 and win._browser_slot is None
    press(win, Qt.Key.Key_Escape)


def test_o_and_a_destination_pick_cover_the_window_beside_a_wide_panel(shown, folders):
    _, b = folders
    win, browser = shown, shown._embedded_browser
    shown_split(win, b)
    press(win, Qt.Key.Key_O, text="o")
    assert win._browser_active and win._browser_slot is None
    assert browser.parentWidget() is win._comp_wrapper
    press(win, Qt.Key.Key_Escape)
    win.state.toggle_select(b / "b_0.jpg", Mark.SELECT_A)
    press(win, Qt.Key.Key_M, text="m")
    assert win._pending_op == "move" and win._browser_slot is None
    assert browser.parentWidget() is win._comp_wrapper
    press(win, Qt.Key.Key_Escape)
    assert not win._browser_active and win._pending_op is None


def test_a_click_on_another_panel_closes_the_panel_browser(shown, folders):
    _, b = folders
    win, browser = shown, shown._embedded_browser
    shown_split(win, b)
    press(win, Qt.Key.Key_O, SHIFT, "O")
    win._img_panels[0].panel_clicked.emit()
    assert not win._browser_active and browser.parentWidget() is None
    assert win.active_panel == 0 and win._stacks[1].currentIndex() == 0
    win._set_active(1)
    press(win, Qt.Key.Key_O, SHIFT, "O")
    win.thumb_bar.image_selected.emit(1)   # the strip, too
    assert not win._browser_active and browser.parentWidget() is None
    assert win.active_panel == 1 and win._current_path(1) == b / "b_1.jpg"


def test_an_open_for_the_whole_window_takes_the_panel_browser_down(shown, folders):
    a, b = folders
    win, browser = shown, shown._embedded_browser
    shown_split(win, b)
    press(win, Qt.Key.Key_O, SHIFT, "O")
    win.load_path(a / "a_2.jpg")   # as an IPC open does
    assert not win._browser_active and win._browser_slot is None
    assert browser.parentWidget() is None and not browser.isVisible()
    assert win.mode == 1 and win._current_path(0) == a / "a_2.jpg"


# ── linked panels ─────────────────────────────────────────────────────────────

ROUND = ["0-compare-single-1366.png", "1-single-info-closed-1366-A-plain.png",
         "2-single-info-open-1366-B-pill.png", "3-grid-1366-C-bar.png"]


def named(folder: Path, names: list[str]) -> list[Path]:
    """Photos listed in the order given, newest first."""
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for i, name in enumerate(names):
        path = save_photo(scene(sum(map(ord, name)), (64, 48)), folder / name)
        os.utime(path, (BASE - i * 60, BASE - i * 60))
        made.append(path)
    test_split_panels.session.forget(folder)
    return made


@pytest.fixture
def rounds(open_window, folders, tmp_path, monkeypatch):
    """Last round's screenshots in panel 1, this round's in panel 2, linked;
    the names recur in another order, one as a .jpg and one gone."""
    monkeypatch.setattr(settings, "link_names", True)
    monkeypatch.setattr(settings, "last_dir", "")
    one, two = tmp_path / "round1", tmp_path / "round2"
    named(one, ROUND)
    named(two, ["9-new-shot.png", ROUND[3], ROUND[1].replace(".png", ".jpg"), ROUND[0]])
    win = open_window(one)
    monkeypatch.setattr(win, "_ask", lambda *_: True)
    split(win, two)
    win._set_active(0)
    return win, one, two


def test_zl_toggles_linked_panels_saves_it_and_shows_it(win, folders, monkeypatch):
    a, b = folders
    monkeypatch.setattr(settings, "link_names", False)
    namesake = save_photo(scene(55, (64, 48)), b / "a_2.jpg")
    os.utime(namesake, (BASE - 30, BASE - 30))
    qs = QSettings("photocull", "photocull")

    def status() -> list[str]:
        win._flash_until = None
        win._update_status()
        return flashed(win).split("   |   ")

    def menu() -> dict:
        press(win, Qt.Key.Key_Z, text="z")
        return {cell.text: cell.value for cell in win._chord_menu._cells}

    try:
        assert menu()["linked panels"] == "off"
        press(win, Qt.Key.Key_L, text="l")
        assert settings.link_names and qs.value("link_names") in (True, "true")
        assert flashed(win) == "Linked panels: on, by file name"
        assert "linked" not in status()   # one folder: nothing to link
        win._jump_panel(0, 2)
        split(win, b)
        assert "linked" in status() and win._current_path(0) == a / "a_2.jpg"
        win._set_active(0)
        press(win, Qt.Key.Key_L, text="l")
        assert win._current_path(1) == b / "b_0.jpg"   # a_3 has no namesake there
        press(win, Qt.Key.Key_H, text="h")
        assert win._current_path(1) == namesake
        assert menu()["linked panels"] == "on"
        press(win, Qt.Key.Key_L, text="l")
        assert not settings.link_names and qs.value("link_names") in (False, "false")
        assert flashed(win) == "Linked panels: off" and "linked" not in status()
        press(win, Qt.Key.Key_L, text="l")
        assert win._current_path(1) == namesake   # off: the other panel stays
    finally:
        qs.remove("link_names")


def test_turning_links_on_snaps_the_other_panels_to_the_name(win, folders, monkeypatch):
    a, b = folders
    monkeypatch.setattr(settings, "link_names", False)
    namesake = save_photo(scene(55, (64, 48)), b / "a_2.jpg")
    os.utime(namesake, (BASE - 30, BASE - 30))
    win._jump_panel(0, 2)
    split(win, b)
    win._set_active(0)
    assert win._current_path(1) == b / "b_0.jpg"
    try:
        press(win, Qt.Key.Key_Z, text="z")
        press(win, Qt.Key.Key_L, text="l")
        assert win._current_path(1) == namesake
    finally:
        QSettings("photocull", "photocull").remove("link_names")


def test_linked_stepping_finds_the_name_then_the_stem_else_stays(rounds):
    win, one, two = rounds
    win._jump_panel(0, 0)
    assert win._current_path(1) == two / ROUND[0]
    press(win, Qt.Key.Key_L, text="l")
    assert win._current_path(1) == two / ROUND[1].replace(".png", ".jpg")   # the stem
    press(win, Qt.Key.Key_L, text="l")
    assert win._current_path(1) == two / ROUND[1].replace(".png", ".jpg")   # no namesake: stays
    press(win, Qt.Key.Key_G, SHIFT, "G")
    assert win._current_path(1) == two / ROUND[3]
    win.thumb_bar.image_selected.emit(0)
    assert win._current_path(1) == two / ROUND[0]
    win._set_active(1)   # the other way round: panel 1 follows panel 2
    press(win, Qt.Key.Key_J, text="j")
    assert win._current_path(0) == one / ROUND[1]
    press(win, Qt.Key.Key_J, text="j")
    press(win, Qt.Key.Key_J, text="j")
    assert win._current_path(1) == two / "9-new-shot.png" and win._current_path(0) == one / ROUND[3]


def test_linked_stepping_matches_the_path_below_the_root_first(open_window, folders, tmp_path):
    lead, other = tmp_path / "R", tmp_path / "S"
    named(lead / "r1", ["x.png"])
    named(other, ["x.png"])
    named(other / "r1", ["x.png"])
    st = state.AppState.from_directory(other, recursive=True)
    win = open_window(lead, recursive=True)
    path = lead / "r1" / "x.png"
    assert st.images.index(other / "x.png") < st.images.index(other / "r1" / "x.png")
    assert win._namesake(st, "r1/x.png", path) == st.images.index(other / "r1" / "x.png")
    flat = state.AppState.from_directory(other)
    assert win._namesake(flat, "r1/x.png", path) == flat.images.index(other / "x.png")


def test_linked_stepping_moves_every_panel_on_another_folder_only(rounds):
    win, one, two = rounds
    win._set_mode(4)
    open_in(win, 2, two)
    win._set_active(0)
    win._jump_panel(3, 2)   # panel 4 shows round1 too, on a photo of its own
    win._jump_panel(0, 0)
    assert [win._current_path(s) for s in range(4)] == [
        one / ROUND[0], two / ROUND[0], two / ROUND[0], one / ROUND[2]]


def test_linked_stepping_follows_the_grid_cursor_and_moves_a_grid_follower(rounds):
    win, one, two = rounds
    press(win, Qt.Key.Key_Return)   # panel 1's grid; panel 2 is an image follower
    press(win, Qt.Key.Key_L, text="l")
    assert win._grid_panels[0].selection == 1 and win.panel_imgs[1] == 2
    win._enter_grid(1)
    press(win, Qt.Key.Key_H, text="h")
    assert win._grid_panels[1].selection == 3 and win._slot_mode[1] == "grid"
    assert win._grid_panels[0].selection == 0 and win.active_panel == 0   # no bounce back
    press(win, Qt.Key.Key_Return)
    assert win._slot_mode[0] == "image" and win._grid_panels[1].selection == 3
    win._confirm_grid(1)
    press(win, Qt.Key.Key_Return)
    win._jump_panel(1, 0)   # moved on its own, as a non-active panel can be
    press(win, Qt.Key.Key_Return)   # back from the grid: the other panel joins it
    assert win._current_path(1) == two / ROUND[0]


def test_linked_panels_snap_to_the_photo_a_focus_ends_on(rounds):
    win, one, two = rounds
    win._jump_panel(0, 0)
    assert win._current_path(1) == two / ROUND[0]
    win.state.toggle_select(one / ROUND[1], Mark.SELECT_A)
    win.state.toggle_select(one / ROUND[3], Mark.SELECT_A)
    press(win, Qt.Key.Key_V, text="v")
    assert win.state.focused and not win._split() and win.active_panel == 1
    press(win, Qt.Key.Key_J, text="j")
    press(win, Qt.Key.Key_V, text="v")
    assert win._split() and win._current_path(0) == one / ROUND[1]
    assert win._current_path(1) == two / ROUND[1].replace(".png", ".jpg")
