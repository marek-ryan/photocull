"""A folder opened with all its subfolders: rounds of screenshots that reuse
the same file names."""

import os
from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent

from photocull import exif, grid_panel, session, settings, similar
from photocull.state import Mark, SortKey

from conftest import cache_thumb, save_photo, scene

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


@pytest.mark.parametrize("which", ["_sidebar", "_embedded_browser"])
def test_a_browser_image_inside_the_open_tree_opens_in_the_tree(win, tree, which):
    target = tree / "round-1" / "B-2-noon.png"
    browser = getattr(win, which)
    browser.set_directory(target.parent)
    browser._hover(target)
    browser.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return,
                                    Qt.KeyboardModifier.NoModifier))
    assert win.state.recursive and len(win.state.images) == 7
    assert win.state.images[win.panel_imgs[0]] == target


def headers(win, slot: int = 0) -> list[str]:
    gp = win._grid_panels[slot]
    gp._build_layout()
    return [grid_panel.section_title(win.state, payload)
            for kind, payload in gp._rows if kind == "h"]


def zg(win):
    press(win, Qt.Key.Key_Z, text="z")
    press(win, Qt.Key.Key_G, text="g")


@pytest.fixture
def grid(win, monkeypatch):
    monkeypatch.setattr(settings, "group_mode", "folder")
    monkeypatch.setattr(settings, "set_group_mode",
                        lambda value: setattr(settings, "group_mode", value))
    win.resize(1400, 900)
    win._enter_grid(0)
    return win


def test_the_grid_bands_a_tree_by_folder(grid):
    assert headers(grid) == ["photos/", "round-2/", "round-1/"]
    assert "ungrouped" not in grid._status.currentMessage()


def test_folder_bands_keep_each_folder_whole_under_a_date_sort(open_window, folder, monkeypatch):
    monkeypatch.setattr(settings, "group_mode", "folder")
    monkeypatch.setattr(settings, "set_group_mode",
                        lambda value: setattr(settings, "group_mode", value))
    for i in range(6):   # two phones of one trip, shots interleaved in time
        sub = folder / ("phone-a" if i % 2 == 0 else "phone-b")
        sub.mkdir(exist_ok=True)
        os.utime(save_photo(scene(i), sub / f"IMG_{i}.png"), (1_750_000_000 + i * 60,) * 2)
    w = open_window(folder, recursive=True)
    w.resize(1400, 900)
    w._enter_grid(0)
    assert headers(w) == ["phone-b/", "phone-a/"]
    assert [p.name for p in w.state.images] == [f"IMG_{i}.png" for i in (5, 3, 1, 4, 2, 0)]
    gp = w._grid_panels[0]
    gp.set_selection(0)
    press(w, Qt.Key.Key_N, text="n")
    assert gp.selection == 3
    zg(w)   # date bands: the phones interleave again
    assert [p.name for p in w.state.images] == [f"IMG_{i}.png" for i in range(5, -1, -1)]
    assert w.state.images[gp.selection].name == "IMG_4.png"
    zg(w)
    zg(w)
    assert settings.group_mode == "folder" and headers(w) == ["phone-b/", "phone-a/"]


def test_name_sort_bands_the_root_once(grid, tree):
    save_photo(scene(90), tree / "aaa.png")   # sorts before round-*, top.png after
    grid.load_path(tree, recursive=True)
    grid.state.sort(SortKey.NAME)
    grid._enter_grid(0)
    assert headers(grid) == ["photos/", "round-1/", "round-2/"]


def test_zg_cycles_folder_date_and_off_in_a_tree(grid):
    zg(grid)
    assert settings.group_mode == "date"
    assert headers(grid) and all(not h.endswith("/") for h in headers(grid))
    zg(grid)
    assert settings.group_mode == "off" and headers(grid) == []
    assert grid._status.currentMessage() == "Grid grouping: off"
    grid._flash_until = None
    grid._update_status()
    assert "ungrouped" in grid._status.currentMessage()
    zg(grid)
    assert settings.group_mode == "folder" and headers(grid)[0] == "photos/"


def test_zg_toggles_date_and_off_in_a_flat_folder(open_window, tree, monkeypatch):
    monkeypatch.setattr(settings, "group_mode", "folder")
    monkeypatch.setattr(settings, "set_group_mode",
                        lambda value: setattr(settings, "group_mode", value))
    w = open_window(tree)
    w._enter_grid(0)
    assert settings.grouping(False) == "date" and len(headers(w)) == 1
    zg(w)
    assert settings.grouping(False) == "off" and headers(w) == []
    zg(w)
    assert settings.grouping(False) == "date"
    assert settings.grouping(True) == "folder"   # and a tree opens banded by folder again


def test_n_and_shift_n_jump_from_folder_to_folder(grid):
    gp = grid._grid_panels[0]
    gp.set_selection(0)
    seen = []
    for _ in range(3):
        press(grid, Qt.Key.Key_N, text="n")
        seen.append(gp.selection)
    assert seen == [1, 4, 4]
    press(grid, Qt.Key.Key_N, SHIFT, "N")
    assert gp.selection == 1
    grid._exit_grid(0)
    grid.panel_imgs[0] = 6
    press(grid, Qt.Key.Key_N, SHIFT, "N")
    assert grid.panel_imgs[0] == 1


def test_the_grid_layout_follows_paths_not_names(grid):
    assert len(headers(grid)) == 3
    images = grid.state.images
    i = images.index(grid.state.directory / "round-1" / "A-1-morning.png")
    j = images.index(grid.state.directory / "round-2" / "A-1-morning.png")
    images[i], images[j] = images[j], images[i]   # same names, other folders
    assert len(headers(grid)) == 4


def test_the_old_date_switch_carries_over(monkeypatch):
    from PyQt6.QtCore import QSettings
    for name in ("show_hidden", "dynamic_select", "date_source", "persist_marks",
                 "group_mode", "group_similar", "last_dir", "last_recursive",
                 "browser_sort", "browser_sort_reverse"):
        monkeypatch.setattr(settings, name, getattr(settings, name))
    qs = QSettings("photocull", "photocull")
    keep = {k: qs.value(k) for k in ("group_mode", "group_by_date") if qs.contains(k)}
    try:
        qs.remove("group_mode")
        qs.setValue("group_by_date", False)
        settings.load_persisted()
        assert settings.group_mode == "off"
        qs.setValue("group_by_date", True)
        settings.load_persisted()
        assert settings.group_mode == "folder"
    finally:
        qs.remove("group_mode")
        qs.remove("group_by_date")
        for k, v in keep.items():
            qs.setValue(k, v)


def drawn(widget, monkeypatch, rect=None) -> list[str]:
    """Every string a widget paints, or paints in rect."""
    from PyQt6.QtGui import QPainter
    seen, real = [], QPainter.drawText

    def record(painter, *args):
        if isinstance(args[-1], str):
            seen.append(args[-1])
        return real(painter, *args)

    with monkeypatch.context() as mp:
        mp.setattr(QPainter, "drawText", record)
        widget.grab(rect) if rect is not None else widget.grab()
    return seen


def strip_tip(win, idx: int) -> str:
    """The tooltip the strip shows over cell idx."""
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QHelpEvent
    from PyQt6.QtWidgets import QApplication, QToolTip
    strip = win.thumb_bar.widget()
    at = win.thumb_bar.cell_rect(idx).center()
    QApplication.sendEvent(strip, QHelpEvent(QEvent.Type.ToolTip, at, strip.mapToGlobal(at)))
    return QToolTip.text()


def test_the_status_bar_names_the_root_and_the_photos_subfolder(win):
    win.panel_imgs[0] = 4   # round-1/C-3-night.png
    win._flash_until = None
    win._update_status()
    msg = win._status.currentMessage()
    assert msg.startswith(f"{win.state.directory}  (+ subfolders)   |   round-1/   |   5/7")
    win.panel_imgs[0] = 0   # top.png sits in the root itself
    win._update_status()
    assert "round-" not in win._status.currentMessage()


def test_a_flat_open_shows_just_the_folder(open_window, tree):
    w = open_window(tree)
    w._flash_until = None
    w._update_status()
    assert w._status.currentMessage().startswith(f"{tree}   |   1/1")


def test_panels_grid_and_strip_label_photos_below_the_root(win, monkeypatch):
    win.resize(1400, 900)
    press(win, Qt.Key.Key_2, text="2")
    win.panel_imgs[:2] = [1, 4]
    win._refresh_all()
    # the folder and the name are painted as two runs, side by side
    assert "round-2/C-3-night.png" in "".join(drawn(win._img_panels[0], monkeypatch))
    assert "round-1/C-3-night.png" in "".join(drawn(win._img_panels[1], monkeypatch))

    bar = win.thumb_bar
    assert [strip_tip(win, i) for i in range(2)] == ["top.png", "round-2/C-3-night.png"]
    label = drawn(bar.widget(), monkeypatch, bar.cell_rect(1))[-1]
    assert label.endswith("C-3-night.png") and "/" in label

    monkeypatch.setattr(settings, "group_mode", "date")
    win._enter_grid(0)
    shown = drawn(win._grid_panels[0], monkeypatch)
    assert {"top.png", "round-2/C-3-night.png", "round-1/A-1-morning.png"} <= set(shown)


def test_folder_banded_grid_cells_leave_the_folder_to_the_band(grid, monkeypatch):
    shown = drawn(grid._grid_panels[0], monkeypatch)
    assert {"round-2/", "round-1/", "top.png", "C-3-night.png", "A-1-morning.png"} <= set(shown)
    assert not any("/" in s and s.endswith(".png") for s in shown)
    bar = grid.thumb_bar
    assert "/" in drawn(bar.widget(), monkeypatch, bar.cell_rect(1))[-1]   # the strip has no bands to say it


def settle(win) -> None:
    """Lets a file op or a history replay finish and its done signal land."""
    import time
    from PyQt6.QtWidgets import QApplication
    deadline = time.monotonic() + 10
    while win._ops_busy and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    assert not win._ops_busy


def test_the_worker_refuses_a_second_file_of_the_same_name(tree, tmp_path):
    from photocull.browser import FileOpWorker
    one, two = tree / "round-1" / "A-1-morning.png", tree / "round-2" / "A-1-morning.png"
    first = one.read_bytes()
    dest = tmp_path / "picked"
    dest.mkdir()
    got = []
    worker = FileOpWorker([one, two], dest, "copy")
    worker.signals.done.connect(lambda n, failed: got.append((n, failed)))
    worker.run()
    assert got == [(1, [two])]
    assert (dest / "A-1-morning.png").read_bytes() == first


@pytest.mark.parametrize("op", ["move", "copy"])
def test_the_worker_refuses_a_name_a_folder_has(folder, tmp_path, op):
    from photocull.browser import FileOpWorker
    photo = save_photo(scene(1), folder / "a.jpg")
    inside = tmp_path / "picked" / "a.jpg"
    inside.mkdir(parents=True)
    got = []
    worker = FileOpWorker([photo], inside.parent, op)
    worker.signals.done.connect(lambda n, failed: got.append((n, failed)))
    worker.run()
    assert got == [(0, [photo])] and photo.exists() and not any(inside.iterdir())


@pytest.mark.parametrize("op", ["move", "copy", "trash"])
def test_a_replay_leaves_a_folder_that_took_the_name_alone(folder, tmp_path, monkeypatch, op):
    from photocull import history
    trashed = []
    monkeypatch.setattr(history, "send2trash", trashed.append)
    photo, away = folder / "a.jpg", tmp_path / "away" / "a.jpg"
    keep = save_photo(scene(1), folder / "b.jpg")
    away.mkdir(parents=True)
    to_folder = history.Item(src=keep, dst=away)
    from_folder = history.Item(src=photo, dst=away)
    pairs = [(from_folder, away, photo)] + [(to_folder, keep, away)] * (op != "trash")
    got = []
    worker = history.HistoryWorker(pairs, op)
    worker.signals.done.connect(lambda ok, failed: got.append((ok, [r for _, r in failed])))
    worker.run()
    assert got == [([], ["source is gone", "name already taken"][:len(pairs)])]
    assert away.is_dir() and not any(away.iterdir()) and keep.exists()
    assert not photo.exists() and not trashed


def test_a_move_of_two_same_named_files_moves_the_first_and_keeps_the_second(
        win, tree, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(win, "_ask", lambda *args: asked.append(args) or True)
    one, two = tree / "round-1" / "A-1-morning.png", tree / "round-2" / "A-1-morning.png"
    for path in (two, one):
        win.state.toggle_select(path, Mark.SELECT_A)
    dest = tmp_path / "keep"
    dest.mkdir()
    win._execute_file_op(dest, "move", Mark.SELECT_A)
    settle(win)
    assert "1 image" in asked[0][1] and "same name" in asked[0][2]
    assert (dest / "A-1-morning.png").exists() and not one.exists() and two.exists()
    assert one not in win.state.images and two in win.state.images
    assert win.state.selections == {two: Mark.SELECT_A}
    assert [it.src for it in win._history.peek_undo().items] == [one]
    assert "1 skipped" in win._status.currentMessage()


def test_a_move_into_the_folder_a_file_already_sits_in_leaves_it_be(win, tree):
    stays, top = tree / "round-1" / "A-1-morning.png", tree / "top.png"
    for path in (stays, top):
        win.state.toggle_select(path, Mark.SELECT_A)
    win._execute_file_op(tree / "round-1", "move", Mark.SELECT_A)
    settle(win)
    assert stays.exists() and stays in win.state.images
    assert (tree / "round-1" / "top.png") in win.state.images and top not in win.state.images
    assert "failed" not in win._status.currentMessage()
    assert [it.src for it in win._history.peek_undo().items] == [top]


def test_a_selection_that_is_all_there_already_does_nothing(win, tree):
    for name in NAMES:
        win.state.toggle_select(tree / "round-2" / name, Mark.SELECT_B)
    win._execute_file_op(tree / "round-2", "copy", Mark.SELECT_B)
    assert not win._ops_busy and win._history.peek_undo() is None
    assert "already in" in win._status.currentMessage()


def test_undo_puts_a_moved_photo_back_into_the_tree(win, tree, tmp_path):
    photo = tree / "round-1" / "B-2-noon.png"
    win.state.toggle_select(photo, Mark.SELECT_A)
    win._execute_file_op(tmp_path, "move", Mark.SELECT_A)
    settle(win)
    assert photo not in win.state.images
    win._undo()
    settle(win)
    assert photo.exists() and photo in win.state.images
    assert len(win.state.images) == 7


def test_undo_of_a_move_from_several_folders_says_so(win, tree, tmp_path):
    from photocull.history import Item, OpRecord
    items = [Item(src=tree / rnd / "A-1-morning.png", dst=tmp_path / "A-1-morning.png")
             for rnd in ("round-1", "round-2")]
    _, text, _ = win._history_prompt(OpRecord(kind="move", items=items), forward=False)
    assert text == "Move 2 images back to\ntheir 2 folders?"
    _, text, _ = win._history_prompt(OpRecord(kind="move", items=items[:1]), forward=False)
    assert text == f"Move 1 image back to\n{tree / 'round-1'}?"


@pytest.mark.parametrize("op", ["move", "copy"])
def test_a_namesake_never_overwrites_a_selected_file_that_stays_put(win, tree, op, monkeypatch):
    asked = []
    monkeypatch.setattr(win, "_ask", lambda *args: asked.append(args) or True)
    one, two = tree / "round-1" / "A-1-morning.png", tree / "round-2" / "A-1-morning.png"
    top = tree / "top.png"
    kept = two.read_bytes()
    for path in (one, two, top):
        win.state.toggle_select(path, Mark.SELECT_A)
    win._execute_file_op(tree / "round-2", op, Mark.SELECT_A)
    settle(win)
    assert "1 image" in asked[0][1] and "overwritten" not in asked[0][2]
    assert two.read_bytes() == kept and one.exists()
    assert (tree / "round-2" / "top.png").exists()
    assert [it.src for it in win._history.peek_undo().items] == [top]


def test_a_selection_whose_names_are_all_taken_in_dest_does_nothing(win, tree):
    one, two = tree / "round-1" / "A-1-morning.png", tree / "round-2" / "A-1-morning.png"
    for path in (one, two):
        win.state.toggle_select(path, Mark.SELECT_A)
    win._execute_file_op(tree / "round-2", "move", Mark.SELECT_A)
    assert not win._ops_busy and win._history.peek_undo() is None
    assert one.exists() and two.exists()


@pytest.mark.parametrize("op", ["move", "copy"])
def test_a_file_named_like_a_folder_there_is_left_out_and_said_so(win, tree, tmp_path, monkeypatch, op):
    asked = []
    monkeypatch.setattr(win, "_ask", lambda *args: asked.append(args) or True)
    top, other = tree / "top.png", tree / "round-1" / "B-2-noon.png"
    (tmp_path / "keep" / "top.png").mkdir(parents=True)
    win.state.toggle_select(top, Mark.SELECT_A)
    win._execute_file_op(tmp_path / "keep", op, Mark.SELECT_A)
    assert asked == [] and not win._ops_busy
    assert win._status.currentMessage() == "That folder already holds folders of those names."
    win.state.toggle_select(other, Mark.SELECT_A)
    win._execute_file_op(tmp_path / "keep", op, Mark.SELECT_A)
    settle(win)
    assert "1 image" in asked[0][1]
    assert asked[0][2] == "1 with the name of a folder there is skipped."
    assert top.exists() and win.state.selections == {top: Mark.SELECT_A}
    assert (tmp_path / "keep" / other.name).exists()
    assert "failed" not in win._status.currentMessage()


def shown(win) -> Path:
    return win.state.images[win.panel_imgs[0]]


def test_a_file_the_tree_walk_skips_opens_its_own_folder(win, tree, tmp_path):
    wip = tree / ".drafts" / "wip.png"
    win.load_path(wip)
    assert not win.state.recursive and win.state.directory == wip.parent
    assert shown(win) == wip

    card = tmp_path / "card"
    card.mkdir()
    save_photo(scene(70), card / "p.png")
    (tree / "card").symlink_to(card)
    win.load_path(tree, recursive=True)
    linked = tree / "card" / "p.png"
    win.load_path(linked)
    assert not win.state.recursive and shown(win) == linked


def test_a_new_file_in_a_subfolder_reloads_the_tree_on_it(win, tree):
    (tree / "round-3").mkdir()
    new = save_photo(scene(80), tree / "round-3" / "A-1-morning.png")
    win.load_path(new)
    assert win.state.recursive and len(win.state.images) == 8
    assert shown(win) == new


def test_a_move_or_copy_inside_the_tree_lists_the_photo_where_it_lands(win, tree):
    top = tree / "top.png"
    win.state.toggle_select(top, Mark.SELECT_A)
    win._execute_file_op(tree / "round-1", "move", Mark.SELECT_A)
    settle(win)
    assert tree / "round-1" / "top.png" in win.state.images and len(win.state.images) == 7
    one = tree / "round-1" / "A-1-morning.png"
    win.state.toggle_select(one, Mark.SELECT_B)
    win._execute_file_op(tree, "copy", Mark.SELECT_B)
    settle(win)
    assert tree / "A-1-morning.png" in win.state.images and one in win.state.images
    assert len(win.state.images) == 8
    assert shown(win) == tree / "round-2" / "C-3-night.png"   # the panel keeps its photo


def test_a_photo_landing_in_the_tree_while_focused_joins_the_full_list(win, tree):
    top, two = tree / "top.png", tree / "round-2" / "B-2-noon.png"
    win.state.toggle_select(top, Mark.SELECT_A)
    win.state.toggle_select(two, Mark.SELECT_B)
    win._enter_focus(Mark.SELECT_B)
    win._execute_file_op(tree / "round-1", "move", Mark.SELECT_A)
    settle(win)
    landed = tree / "round-1" / "top.png"
    assert win.state.images == [two] and landed in win.state.full_images
    win._exit_focus()
    assert landed in win.state.images and len(win.state.images) == 7


@pytest.mark.parametrize("op", ["move", "copy"])
def test_a_photo_landing_on_a_listed_namesake_drops_its_marks(win, tree, op):
    one, two = tree / "round-1" / "A-1-morning.png", tree / "round-2" / "A-1-morning.png"
    win.state.toggle_select(one, Mark.SELECT_A)
    win.state.toggle_delete(two)
    win.state.toggle_select(two, Mark.SELECT_B)
    win._execute_file_op(tree / "round-2", op, Mark.SELECT_A)
    settle(win)
    assert two in win.state.images
    assert not win.state.is_delete(two) and two not in win.state.selections
    assert win.state.delete_count() == 0


def test_a_photo_landing_on_a_listed_namesake_reads_its_own_capture_time(
        open_window, folder, monkeypatch):
    one, two = folder / "round-1" / "A.jpg", folder / "round-2" / "A.jpg"
    for path, seed, taken in ((one, 1, "2026:01:01 08:00:00"), (two, 2, "2026:02:02 09:00:00")):
        path.parent.mkdir()
        save_photo(scene(seed), path, taken=taken)
        cache_thumb(path)
    os.utime(one, (1_750_000_000,) * 2)
    w = open_window(folder, recursive=True)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    exif.load_dir(w.state.images)
    similar.load_dir(w.state.images)
    old = similar.hash_of(two)
    assert exif.stamp(two) == 20260202090000 and old is not None
    w.state.toggle_select(one, Mark.SELECT_A)
    w._execute_file_op(two.parent, "move", Mark.SELECT_A)
    settle(w)
    exif.load_dir(w.state.images)
    similar.load_dir(w.state.images)
    assert exif.stamp(two) == 20260101080000
    assert similar.hash_of(two) != old
