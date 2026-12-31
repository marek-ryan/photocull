import io
import os
import shutil
import time
from pathlib import Path

import pytest
from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication

from photocull import exif, session, settings, state, window as window_module
from photocull.history import OpRecord
from photocull.loader import ImageLoader
from photocull.state import AppState, Mark
from photocull.window import _FocusReturn

from conftest import save_clip, save_photo, scene
from test_split_panels import split

TICK_MS = 30


def wait_for(cond, secs: float = 3.0) -> bool:
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    return bool(cond())


def idle(secs: float) -> None:
    wait_for(lambda: False, secs)


def shot(folder: Path, name: str, minute: int, size=(640, 480)) -> Path:
    return save_photo(scene(minute + 40, size), folder / name,
                      taken=f"2025:06:14 09:{minute:02d}:00")


@pytest.fixture
def photos(folder):
    for i in range(6):
        shot(folder, f"IMG_{i}.jpg", i * 2)   # newest first: 5 4 3 2 1 0
    session.forget(folder)
    return folder


@pytest.fixture
def live(monkeypatch):
    """Live refresh on; shots carry capture times and sort by them."""
    monkeypatch.setattr(settings, "live_refresh", True)
    monkeypatch.setattr(settings, "date_source", "capture")
    monkeypatch.setattr(settings, "persist_marks", True)
    monkeypatch.setattr(window_module, "RELIST_MS", TICK_MS)
    monkeypatch.setattr(window_module, "FOLDER_CHECK_MS", TICK_MS)


@pytest.fixture
def win(live, open_window, photos):
    return open_window(photos)


def reopened(folder: Path, recursive: bool = False) -> list[Path]:
    return AppState.from_directory(folder, recursive).images


def strip(win) -> list[Path]:
    return win.thumb_bar.shown()


def test_a_new_photo_shows_up_in_sort_order(win, photos):
    new = shot(photos, "IMG_new.jpg", 5)
    assert wait_for(lambda: new in win.state.images)
    assert win.state.images == reopened(photos)
    assert win.state.images.index(new) == 3
    assert strip(win) == win.state.images


def test_a_batch_shows_up_together_and_strays_stay_out(win, photos):
    new = [shot(photos, f"IMG_b{i}.jpg", m) for i, m in enumerate((1, 7, 30))]
    (photos / "notes.txt").write_text("not a photo")
    shot(photos, ".hidden.jpg", 31)
    assert wait_for(lambda: all(p in win.state.images for p in new))
    assert win.state.images == reopened(photos) and len(win.state.images) == 9
    assert strip(win) == win.state.images


def test_live_refresh_off_leaves_the_list_alone(monkeypatch, open_window, photos):
    monkeypatch.setattr(window_module, "RELIST_MS", TICK_MS)
    win = open_window(photos)
    new = shot(photos, "IMG_new.jpg", 30)
    assert not wait_for(lambda: new in win.state.images, 0.4)


@pytest.mark.parametrize("mode", [1, 2, 4])
def test_panels_stay_on_their_photo(win, photos, mode):
    win._set_mode(mode)
    for slot in range(mode):
        win._jump_panel(slot, slot + 1)
    shown = win._save_panel_paths()[:mode]
    viewed = shown[win.active_panel]
    assert wait_for(lambda: win.loader.get_full(viewed) is not None)   # its own reload is done
    QApplication.processEvents()
    win._img_panels[win.active_panel].zoom_in()
    shot(photos, "IMG_top.jpg", 30)
    shot(photos, "IMG_mid.jpg", 5)
    assert wait_for(lambda: len(win.state.images) == 8)
    assert win._save_panel_paths()[:mode] == shown
    assert strip(win)[0].name == "IMG_top.jpg"
    assert win.thumb_bar.selected_paths() == set(shown)
    assert win._img_panels[win.active_panel]._zoom > 1   # not reloaded under the user


@pytest.mark.parametrize("preview", [False, True])
def test_the_grid_cursor_stays_on_its_photo(win, photos, preview):
    if preview:
        win._enter_preview_mode()
    else:
        win._enter_grid(0)
    win._grid_panels[0].set_selection(2)
    on = win.state.images[2]
    shot(photos, "IMG_top.jpg", 30)
    assert wait_for(lambda: len(win.state.images) == 7)
    assert win._slot_mode[0] == "grid"
    assert win.state.images[win._grid_panels[0].selection] == on
    if preview:
        assert win._current_path(1) == on


def test_the_first_photo_in_an_empty_folder_fills_the_panel(live, open_window, folder, monkeypatch):
    # An empty folder opens the browser by itself 150 ms in, which holds the list.
    monkeypatch.setattr(window_module.MainWindow, "_open_overlay", lambda *_: None)
    win = open_window(folder)
    new = shot(folder, "IMG_0.jpg", 0)
    assert wait_for(lambda: win.state.images == [new])
    assert win.panel_imgs[0] == 0 and win._img_panels[0].current_path == new


def test_a_photo_deleted_outside_the_app_drops_out(win, photos):
    st = win.state
    a, b, c = st.images[:3]
    st.toggle_delete(b)
    st.toggle_select(b, Mark.SELECT_A)
    st.toggle_select(c, Mark.SELECT_B)
    win._save_session()
    win._jump_panel(0, 1)
    b.unlink()
    assert wait_for(lambda: b not in st.images)
    assert win._current_path(0) == c
    assert not st.marks and st.selections == {c: Mark.SELECT_B}
    assert strip(win) == st.images and len(st.images) == 5
    again = AppState.from_directory(photos)
    _, _, carried, _ = session.restore(again)
    assert again.selections == {c: Mark.SELECT_B} and b.name not in carried


def test_a_folder_that_went_away_keeps_its_photos_and_marks(win, photos, tmp_path):
    st = win.state
    st.toggle_delete(st.images[0])
    win._save_session()
    photos.rename(tmp_path / "away")
    win._folder_watch.directoryChanged.emit(str(photos))
    idle(0.3)
    (tmp_path / "away").rename(photos)
    assert len(st.images) == 6 and len(st.marks) == 1
    assert session.restore(AppState.from_directory(photos))[0] == 1


def test_an_unmount_keeps_the_photos_and_their_saved_marks(win, photos, tmp_path):
    st = win.state
    marked, picked = st.images[:2]
    st.toggle_delete(marked)
    st.toggle_select(picked, Mark.SELECT_A)
    win._save_session()
    ticks = []
    win._relist_timer.timeout.connect(lambda: ticks.append(1))
    card = tmp_path / "card"
    photos.rename(card)
    photos.mkdir()                       # the bare mount point left behind
    assert wait_for(lambda: ticks)
    idle(0.2)
    assert len(st.images) == 6
    assert st.marks == {marked: Mark.DELETE} and st.selections == {picked: Mark.SELECT_A}
    photos.rmdir()
    card.rename(photos)                  # mounted again
    idle(0.3)
    assert len(st.images) == 6 and len(st.marks) == 1 and len(st.selections) == 1
    assert session.restore(AppState.from_directory(photos))[:2] == (1, 1)


def test_a_folder_filled_again_one_by_one_gets_its_marks_back(win, photos, tmp_path):
    st = win.state
    marked, picked = st.images[:2]
    st.toggle_delete(marked)
    st.toggle_select(picked, Mark.SELECT_A)
    win._save_session()
    ticks = []
    win._relist_timer.timeout.connect(lambda: ticks.append(1))
    card = tmp_path / "card"
    photos.rename(card)
    photos.mkdir()
    for path in sorted(card.iterdir()):
        seen = len(ticks)
        shutil.copy2(path, photos / path.name)   # a restore keeps the times
        assert wait_for(lambda: len(ticks) > seen)
    assert wait_for(lambda: len(st.images) == 6)
    assert st.marks == {marked: Mark.DELETE} and st.selections == {picked: Mark.SELECT_A}
    assert session.restore(AppState.from_directory(photos))[:2] == (1, 1)


def test_every_photo_deleted_outside_the_app_drops_out(win, photos):
    st = win.state
    st.toggle_delete(st.images[0])
    win._save_session()
    for path in list(st.images):
        path.unlink()
    assert wait_for(lambda: not st.images)
    assert not st.marks
    assert session.restore(AppState.from_directory(photos))[2] == {}


def test_a_folder_back_after_a_while_is_watched_again(win, photos, tmp_path):
    card = tmp_path / "card"
    shutil.copytree(photos, card)
    shutil.rmtree(photos)                # card pulled
    idle(0.3)
    shutil.copytree(card, photos)        # and put back
    new = shot(photos, "IMG_new.jpg", 30)
    assert wait_for(lambda: new in win.state.images)
    assert win.state.images == reopened(photos)


def test_a_folder_made_again_at_the_same_path_is_watched(win, photos, tmp_path):
    away = tmp_path / "away"
    photos.rename(away)                  # the watch follows the folder it had
    idle(0.3)
    shutil.copytree(away, photos)
    new = shot(photos, "IMG_new.jpg", 30)
    assert wait_for(lambda: new in win.state.images)
    assert win.state.images == reopened(photos)


def test_photos_back_in_the_folder_get_their_saved_marks(live, open_window, photos, tmp_path):
    st = AppState.from_directory(photos)
    marked, picked = st.images[1:3]
    st.toggle_delete(marked)
    st.toggle_select(picked, Mark.SELECT_B)
    session.save(st)
    for path in (marked, picked):
        path.rename(tmp_path / path.name)   # moved out while the app was closed
    win = open_window(photos)
    assert {marked.name, picked.name} <= set(win._session_carried)
    for path in (marked, picked):
        (tmp_path / path.name).rename(path)
    assert wait_for(lambda: len(win.state.images) == 6)
    assert win.state.marks == {marked: Mark.DELETE}
    assert win.state.selections == {picked: Mark.SELECT_B}
    assert win.thumb_bar.mark_of(picked) is Mark.SELECT_B
    win.state.toggle_select(marked, Mark.SELECT_A)
    win._save_session()
    again = AppState.from_directory(photos)
    session.restore(again)
    assert again.marks == {marked: Mark.DELETE}
    assert again.selections == {marked: Mark.SELECT_A, picked: Mark.SELECT_B}


@pytest.fixture
def no_trash_dir(monkeypatch):
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())


def ops_done(win) -> None:
    assert wait_for(lambda: not win._ops_busy, 10)


@pytest.mark.parametrize("op", ["trash", "move"])
def test_the_apps_own_ops_are_not_done_twice(win, photos, tmp_path, monkeypatch,
                                             no_trash_dir, op):
    st = win.state
    gone = st.images[1:3]
    monkeypatch.setattr(win, "_ask", lambda *_: True)
    rebuilds, ticks = [], []
    real = win._rebuild_after_removal
    monkeypatch.setattr(win, "_rebuild_after_removal",
                        lambda *a: (rebuilds.append(1), real(*a)))
    win._relist_timer.timeout.connect(lambda: ticks.append(1))
    if op == "trash":
        for path in gone:
            st.toggle_delete(path)
        win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_D,
                                    Qt.KeyboardModifier.ControlModifier))
    else:
        for path in gone:
            st.toggle_select(path, Mark.SELECT_A)
        dest = tmp_path / "keep"
        dest.mkdir()
        win._execute_file_op(dest, "move", Mark.SELECT_A)
    ops_done(win)
    seen = len(ticks)
    idle(0.3)
    assert len(ticks) > seen      # the watcher did run after the op
    assert rebuilds == [1]
    assert all(p not in st.images for p in gone) and len(st.images) == 4


def test_the_apps_own_rename_is_not_done_twice(win, photos, monkeypatch):
    st = win.state
    old = st.images[2]
    st.toggle_delete(old)
    st.toggle_select(old, Mark.SELECT_B)
    handled, ticks = [], []
    for name in ("_files_left", "_files_arrived", "_files_rewritten"):
        real = getattr(win, name)
        monkeypatch.setattr(win, name, lambda paths, _n=name, _r=real: (handled.append(_n),
                                                                         _r(paths)))
    win._relist_timer.timeout.connect(lambda: ticks.append(1))
    win._start_rename(old)
    win._rename_prompt._edit.setText("IMG_renamed.jpg")
    win._rename_prompt.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return,
                                               Qt.KeyboardModifier.NoModifier))
    new = photos / "IMG_renamed.jpg"
    assert new.exists() and st.images[2] == new
    seen = len(ticks)
    idle(0.3)
    assert len(ticks) > seen      # the watcher did run after the rename
    assert handled == []
    assert st.images[2] == new and old not in st.images and len(st.images) == 6
    assert st.marks == {new: Mark.DELETE} and st.selections == {new: Mark.SELECT_B}
    assert strip(win) == st.images


def test_a_photo_that_moves_the_clips_leaves_list_and_strip_in_order(win, photos, monkeypatch):
    monkeypatch.setattr(settings, "date_source", "capture")
    zone = {"minutes": 60}
    monkeypatch.setattr(exif, "_offset_near", lambda *_: zone["minutes"])
    clip = save_clip(photos / "VID.mp4", "turned")   # 07:42 UTC on the 15th
    win._files_arrived([clip])
    assert win.state.images[0] == clip and strip(win) == win.state.images
    seen = win._current_path(0)
    zone["minutes"] = -23 * 60   # 08:42 on the 14th
    new = shot(photos, "IMG_9.jpg", 59)
    win._files_arrived([new])
    assert win.state.images[0] == new and win.state.images[-1] == clip
    assert strip(win) == win.state.images and win._current_path(0) == seen


def test_a_tree_beside_the_folder_sorts_the_moved_clips_again_too(open_window, rounds, monkeypatch):
    zone = {"minutes": 60}
    monkeypatch.setattr(exif, "_offset_near", lambda *_: zone["minutes"])
    inner = rounds / "round-1"
    clip = save_clip(inner / "VID.mp4", "turned")   # 07:42 UTC on the 15th
    win = open_window(rounds, recursive=True)
    split(win, inner)
    tree, sub = win.state_for(0), win.state_for(1)
    assert tree is not sub and tree.images.index(clip) < tree.images.index(inner / "A-1.jpg")
    win._jump_panel(0, tree.images.index(clip))
    zone["minutes"] = -23 * 60   # 08:42 on the 14th
    win._files_arrived([shot(inner, "A-9.jpg", 59)], sub)
    assert sub.images[-1] == clip
    assert tree.images.index(clip) > tree.images.index(inner / "A-0.jpg")
    assert win._current_path(0) == clip


def test_a_rewrite_held_back_by_the_rename_prompt_still_reloads(win, photos, monkeypatch):
    old = photos / "IMG_2.jpg"
    redone = []
    real = win._files_rewritten
    monkeypatch.setattr(win, "_files_rewritten", lambda paths: (redone.extend(paths), real(paths)))
    win._start_rename(old)
    shot(photos, old.name, 59)   # another program writes it again while the name is typed
    stat = old.stat()
    os.utime(old, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    idle(0.3)
    assert redone == []
    win._rename_prompt._edit.setText("IMG_edited.jpg")
    win._rename_prompt.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return,
                                               Qt.KeyboardModifier.NoModifier))
    new = photos / "IMG_edited.jpg"
    assert wait_for(lambda: new in redone)
    idle(0.2)
    assert redone == [new] and exif.stamp(new) == 20250614095900


def test_a_drop_stays_a_drop_when_the_relist_gets_there_first(win, photos, tmp_path):
    st = win.state
    moved = st.images[0]
    record = OpRecord(kind="rotate", degrees=90)
    win._history.push(record)
    win._gone.add(moved)           # reported while the overlay browser was up
    win._browser_active = True
    moved.rename(tmp_path / moved.name)
    idle(0.1)
    assert moved in st.images
    win._browser_active = False
    assert wait_for(lambda: moved not in st.images, 0.4)   # well before the drop's own timer
    assert win._history.peek_undo() is None
    assert "Moved 1 image" in win._status.currentMessage()


@pytest.mark.parametrize("busy", ["ops", "drag", "browser", "picker", "rename", "confirm"])
def test_changes_wait_until_nothing_holds_the_list(win, photos, busy, monkeypatch):
    st = win.state
    gone = st.images[-1]
    with monkeypatch.context() as hold:
        if busy == "ops":
            hold.setattr(win, "_ops_busy", True)
        elif busy == "drag":
            hold.setattr(win, "_dragging", True)
        elif busy == "browser":
            hold.setattr(win, "_browser_active", True)
        elif busy == "picker":
            hold.setattr(win._sel_picker, "isVisible", lambda: True)
        elif busy == "rename":
            hold.setattr(win._rename_prompt, "is_up", lambda: True)
        else:
            hold.setattr(QApplication, "activeModalWidget", staticmethod(lambda: win))
        new = shot(photos, "IMG_new.jpg", 30)
        gone.unlink()
        assert not wait_for(lambda: new in st.images or gone not in st.images, 0.4)
    assert wait_for(lambda: new in st.images and gone not in st.images)


def test_a_burst_of_changes_lists_once(win, photos):
    ticks = []
    win._relist_timer.timeout.connect(lambda: ticks.append(1))
    for _ in range(10):
        win._folder_watch.directoryChanged.emit(str(photos))
        idle(0.01)
    idle(0.3)
    assert len(ticks) == 1


def test_a_steady_stream_of_changes_still_lists(win, photos, monkeypatch):
    monkeypatch.setattr(window_module, "RELIST_MAX_WAIT", 0.1)
    ticks = []
    win._relist_timer.timeout.connect(lambda: ticks.append(1))
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        win._folder_watch.directoryChanged.emit(str(photos))
        idle(0.01)
    assert len(ticks) >= 2


def png_bytes(seed: int) -> bytes:
    buf = io.BytesIO()
    scene(seed).save(buf, "PNG")
    return buf.getvalue()


def test_a_half_written_photo_waits_until_it_is_whole(win, photos):
    data = png_bytes(9)
    target = photos / "Screenshot.png"
    target.write_bytes(data[:len(data) // 2])
    assert not wait_for(lambda: target in win.state.images, 0.5)
    target.write_bytes(data)
    assert wait_for(lambda: target in win.state.images)


def test_a_photo_still_growing_waits_until_it_stops(win, photos):
    buf = io.BytesIO()
    scene(9).save(buf, "JPEG", quality=90)
    data = buf.getvalue()
    target = photos / "IMG_slow.jpg"
    chunks = [data[i:i + len(data) // 8] for i in range(0, len(data), len(data) // 8)]
    target.write_bytes(chunks.pop(0))

    def grow():   # the writer adds a chunk between every two looks
        if chunks:
            with target.open("ab") as fh:
                fh.write(chunks.pop(0))

    win._relist_timer.timeout.connect(grow)
    win._folder_watch.directoryChanged.emit(str(photos))
    seen_early = wait_for(lambda: target in win.state.images and chunks, 1.0)
    assert not seen_early
    assert wait_for(lambda: target in win.state.images)
    assert target.stat().st_size == len(data)


def test_a_photo_that_never_decodes_shows_up_in_the_end(win, photos, monkeypatch):
    monkeypatch.setattr(window_module, "SETTLE_GIVE_UP", 0.3)
    target = photos / "broken.png"
    target.write_bytes(b"\x89PNG\r\n\x1a\n not really")
    assert not wait_for(lambda: target in win.state.images, 0.15)
    assert wait_for(lambda: target in win.state.images)   # as a reopen would list it


@pytest.mark.parametrize("kind", ["silent", "turned"])   # header last, header first
def test_a_video_being_copied_in_waits_until_it_is_whole(win, photos, tmp_path, kind):
    data = save_clip(tmp_path / "source.mp4", kind).read_bytes()
    target = photos / "clip.mp4"
    target.write_bytes(data[:len(data) * 2 // 3])
    assert not wait_for(lambda: target in win.state.images, 0.5)
    target.write_bytes(data)
    assert wait_for(lambda: target in win.state.images, 1.5)   # well ahead of the give-up time


def test_a_video_without_an_mp4_header_shows_up_once_its_time_is_up(win, photos, monkeypatch):
    monkeypatch.setattr(window_module, "SETTLE_GIVE_UP", 0.4)
    target = photos / "clip.mkv"
    target.write_bytes(b"\x1a\x45\xdf\xa3 not an mp4")
    assert not wait_for(lambda: target in win.state.images, 0.2)
    assert wait_for(lambda: target in win.state.images)


def test_a_photo_arriving_during_a_focus_waits_in_the_full_list(win, photos):
    st = win.state
    picked = st.images[2:4]
    for path in picked:
        st.toggle_select(path, Mark.SELECT_A)
    win._enter_focus(Mark.SELECT_A)
    new = shot(photos, "IMG_new.jpg", 30)
    assert wait_for(lambda: new in st.full_images)
    assert st.images == picked and strip(win) == picked
    win._exit_focus()
    assert st.images[0] == new and strip(win) == st.images


def test_a_run_focus_keeps_its_place_in_the_full_list(win, photos):
    st = win.state
    run = st.images[3:5]
    win._focus_return = _FocusReturn(1, 0, win._save_panel_paths(), run_start=3)
    st.enter_run(run)
    win.thumb_bar.rebuild()
    shot(photos, "IMG_new.jpg", 30)
    assert wait_for(lambda: len(st.full_images) == 7)
    assert st.full_images[win._focus_return.run_start] == run[0]


def test_the_strip_does_not_slide_when_photos_land_before_its_view(live, open_window, folder):
    for i in range(24):
        shot(folder, f"IMG_{i:02d}.jpg", i, size=(160, 120))
    session.forget(folder)
    win = open_window(folder)
    win.resize(1366, 768)
    win.show()
    QApplication.processEvents()
    bar = win.thumb_bar.horizontalScrollBar()
    pitch = win.thumb_bar.cell_rect(1).x() - win.thumb_bar.cell_rect(0).x()
    bar.setValue(3 * pitch + 20)   # IMG_20 cut off at the left, IMG_19 the first whole cell
    QApplication.processEvents()
    before = bar.value()
    shot(folder, "IMG_new.jpg", 50, size=(160, 120))      # first in the strip
    shot(folder, "IMG_20b.jpg", 20, size=(160, 120))      # between the sliver and IMG_19
    shot(folder, "IMG_new3.jpg", 5, size=(160, 120))      # past the view
    assert wait_for(lambda: len(win.state.images) == 27)
    QApplication.processEvents()
    assert bar.value() == before + 2 * pitch
    bar.setValue(0)
    shot(folder, "IMG_top.jpg", 55, size=(160, 120))
    assert wait_for(lambda: len(win.state.images) == 28)
    QApplication.processEvents()
    assert bar.value() == 0 and strip(win)[0].name == "IMG_top.jpg"
    win.hide()


@pytest.fixture
def rounds(folder, monkeypatch):
    """Two rounds of shots for a subfolder open, round-2 the newer, a folder
    with no photos yet and a hidden one."""
    monkeypatch.setattr(settings, "group_mode", "folder")
    monkeypatch.setattr(settings, "date_source", "capture")
    monkeypatch.setattr(settings, "show_hidden", False)
    for r, rnd in enumerate(("round-1", "round-2")):
        (folder / rnd).mkdir()
        for i in range(2):
            shot(folder / rnd, f"A-{i}.jpg", r * 10 + i * 2)
    (folder / "empty").mkdir()
    (folder / ".drafts").mkdir()
    session.forget(folder, recursive=True)
    return folder


def bands(images: list[Path]) -> list[Path]:
    """Each folder once, in list order, when its photos sit together."""
    return [p.parent for i, p in enumerate(images)
            if i == 0 or images[i - 1].parent != p.parent]


def test_a_new_photo_in_a_subfolder_of_a_tree_open_shows_up(live, open_window, rounds):
    win = open_window(rounds, recursive=True)
    new = shot(rounds / "round-1", "B.jpg", 5)
    assert wait_for(lambda: new in win.state.images)
    assert win.state.images == reopened(rounds, recursive=True)
    assert strip(win) == win.state.images


def test_a_tree_open_watches_its_empty_subfolders_too(live, open_window, rounds):
    win = open_window(rounds, recursive=True)
    watched = set(win._folder_watch.directories())
    assert str(rounds / "empty") in watched and str(rounds / ".drafts") not in watched
    new = shot(rounds / "empty", "A.jpg", 30)
    assert wait_for(lambda: new in win.state.images)
    assert win.state.images == reopened(rounds, recursive=True)


@pytest.mark.parametrize("settle", [True, False])
def test_a_photo_in_a_brand_new_subfolder_shows_up(live, open_window, rounds, settle):
    win = open_window(rounds, recursive=True)
    deeper = rounds / "round-3" / "deeper"
    deeper.mkdir(parents=True)
    if settle:   # made empty, filled once the watch is on it
        assert wait_for(lambda: str(deeper) in win._folder_watch.directories())
    new = shot(deeper, "A.jpg", 30)
    assert wait_for(lambda: new in win.state.images)
    assert win.state.images == reopened(rounds, recursive=True)
    assert bands(win.state.images)[0] == deeper and strip(win) == win.state.images


def test_same_named_photos_back_in_a_tree_get_their_own_marks(live, open_window, rounds,
                                                              tmp_path):
    st = AppState.from_directory(rounds, recursive=True)
    one, two = rounds / "round-1" / "A-0.jpg", rounds / "round-2" / "A-0.jpg"
    st.toggle_delete(one)
    st.toggle_select(two, Mark.SELECT_B)
    session.save(st)
    for path in (one, two):
        path.rename(tmp_path / path.parent.name)   # moved out while the app was closed
    win = open_window(rounds, recursive=True)
    assert {"round-1/A-0.jpg", "round-2/A-0.jpg"} <= set(win._session_carried)
    for path in (one, two):
        (tmp_path / path.parent.name).rename(path)
    assert wait_for(lambda: len(win.state.images) == 4)
    assert win.state.marks == {one: Mark.DELETE}
    assert win.state.selections == {two: Mark.SELECT_B}


def test_a_tree_put_back_folder_by_folder_gets_its_marks_back(live, open_window, rounds,
                                                              tmp_path):
    win = open_window(rounds, recursive=True)
    st = win.state
    one, two = rounds / "round-1" / "A-0.jpg", rounds / "round-2" / "A-0.jpg"
    st.toggle_delete(one)
    st.toggle_select(two, Mark.SELECT_A)
    win._save_session()
    card = tmp_path / "card"
    rounds.rename(card)
    rounds.mkdir()                       # the bare mount point left behind
    idle(0.2)
    shutil.copytree(card / "round-1", rounds / "round-1")
    assert wait_for(lambda: len(st.images) == 2)   # round-2 not back yet
    shutil.copytree(card / "round-2", rounds / "round-2")
    assert wait_for(lambda: len(st.images) == 4)
    assert st.marks == {one: Mark.DELETE} and st.selections == {two: Mark.SELECT_A}
    again = AppState.from_directory(rounds, recursive=True)
    assert session.restore(again)[:2] == (1, 1)


def rewrite(path: Path, color, inplace: bool = True) -> None:
    """Write a plain color over `path`: in place, or the way an atomic save does."""
    buf = io.BytesIO()
    Image.new("RGB", (640, 480), color).save(buf, "JPEG", quality=95)
    if inplace:
        with open(path, "r+b") as fh:
            fh.truncate(0)
            fh.write(buf.getvalue())
    else:
        tmp = path.with_name(".tmp-" + path.name)
        tmp.write_bytes(buf.getvalue())
        os.replace(tmp, path)


def red(pixmap) -> bool:
    if pixmap is None or pixmap.isNull():
        return False
    c = pixmap.toImage().pixelColor(pixmap.width() // 2, pixmap.height() // 2)
    return c.red() > 200 and c.green() < 60 and c.blue() < 60


def strip_thumb(win, path: Path):
    return win.thumb_bar.thumb(path)


def loaded(win, path: Path) -> bool:
    return (win.loader.get_full(path) is not None
            and strip_thumb(win, path) is not None)


@pytest.mark.parametrize("inplace", [True, False])
def test_a_photo_rewritten_under_its_name_reloads_in_every_view(win, photos, inplace):
    win._set_mode(2)
    path = win.state.images[0]
    win.state.toggle_delete(path)
    assert wait_for(lambda: loaded(win, path))
    QApplication.processEvents()
    assert not red(win._img_panels[0]._pixmap)
    rewrite(path, (250, 0, 0), inplace)
    assert wait_for(lambda: red(win._img_panels[0]._pixmap) and red(strip_thumb(win, path)))
    assert red(win.loader.get_thumbnail(path))   # what the grid paints from
    assert win.state.images[0] == path and win.state.is_delete(path)
    win._save_session()
    again = AppState.from_directory(photos)
    session.restore(again)
    assert again.is_delete(path)   # the saved mark follows the new file


def _getters(loader: ImageLoader, kind: str):
    if kind == "thumb":
        return loader.request_thumbnail, loader.get_thumbnail
    return loader.request_full, loader.get_full


@pytest.mark.parametrize("kind", ["thumb", "full"])
def test_a_decode_that_read_the_replaced_bytes_is_done_again(qapp, tmp_path, monkeypatch, kind):
    path = tmp_path / "shot.jpg"
    Image.new("RGB", (640, 480), (0, 0, 250)).save(path, "JPEG")
    real_open = Image.open
    swapped = []

    def open_then_reshoot(fp, *args, **kwargs):
        img = real_open(fp, *args, **kwargs)
        if Path(fp) == path and not swapped:
            img.load()                    # the old bytes are read...
            rewrite(path, (250, 0, 0))    # ...and the shot is taken again
            swapped.append(True)
        return img

    monkeypatch.setattr(Image, "open", open_then_reshoot)
    request, get = _getters(ImageLoader(), kind)
    request(path)
    assert wait_for(lambda: red(get(path)))


def test_a_rewrite_in_the_same_clock_tick_skips_the_old_disk_thumbnail(qapp, tmp_path, monkeypatch):
    path = tmp_path / "shot.jpg"
    Image.new("RGB", (640, 480), (0, 0, 250)).save(path, "JPEG")
    before = path.stat()
    real_open = Image.open
    swapped = []

    def open_then_reshoot(fp, *args, **kwargs):
        img = real_open(fp, *args, **kwargs)
        if Path(fp) == path and not swapped:
            img.load()
            rewrite(path, (250, 0, 0))
            # A coarse clock: the new bytes land in the old millisecond
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1))
            swapped.append(True)
        return img

    monkeypatch.setattr(Image, "open", open_then_reshoot)
    loader = ImageLoader()
    loader.request_thumbnail(path)
    assert wait_for(lambda: red(loader.get_thumbnail(path)))


@pytest.mark.parametrize("kind", ["thumb", "full"])
def test_a_half_written_file_that_settles_mid_read_is_read_again(qapp, tmp_path, monkeypatch, kind):
    path = tmp_path / "shot.jpg"
    path.write_bytes(b"\xff\xd8\xff")   # the first bytes of a JPEG still being written
    real_open = Image.open
    finished = []

    def finish_while_failing(fp, *args, **kwargs):
        if Path(fp) == path and not finished:
            rewrite(path, (250, 0, 0))
            finished.append(True)
            raise OSError("truncated")
        return real_open(fp, *args, **kwargs)

    monkeypatch.setattr(Image, "open", finish_while_failing)
    request, get = _getters(ImageLoader(), kind)
    request(path)
    assert wait_for(lambda: red(get(path)))


@pytest.mark.parametrize("kind", ["thumb", "full"])
def test_a_file_still_being_copied_is_read_again_at_a_pace(qapp, tmp_path, monkeypatch, kind):
    path = tmp_path / "shot.jpg"
    path.write_bytes(b"\xff\xd8\xff")
    reads = []

    def still_copying(fp, *args, **kwargs):
        reads.append(fp)
        with open(path, "ab") as fh:   # every read finds it longer
            fh.write(b"\0" * 64)
        raise OSError("truncated")

    monkeypatch.setattr(Image, "open", still_copying)
    request, _ = _getters(ImageLoader(), kind)
    request(path)
    idle(1.0)
    assert 2 <= len(reads) <= 6


def test_the_apps_own_rotate_is_not_reloaded_twice(win, photos, monkeypatch):
    path = win.state.images[0]
    assert wait_for(lambda: loaded(win, path))
    redone = []
    real = win._files_rewritten
    monkeypatch.setattr(win, "_files_rewritten", lambda p: (redone.append(p), real(p)))
    win._rotate_current(0)
    idle(0.4)
    assert redone == []


def test_a_copy_over_a_listed_namesake_reloads_it(open_window, rounds, monkeypatch):
    win = open_window(rounds, recursive=True)
    monkeypatch.setattr(win, "_ask", lambda *_: True)
    src, dst = rounds / "round-1" / "A-0.jpg", rounds / "round-2" / "A-0.jpg"
    rewrite(src, (250, 0, 0))
    win.loader.invalidate(src)
    win._set_mode(2)
    win._jump_panel(0, win.state.images.index(dst))
    win._jump_panel(1, win.state.images.index(src))
    assert wait_for(lambda: loaded(win, dst) and loaded(win, src))
    QApplication.processEvents()
    assert not red(win._img_panels[0]._pixmap)
    win.state.toggle_select(src, Mark.SELECT_A)
    win._execute_file_op(rounds / "round-2", "copy", Mark.SELECT_A)
    ops_done(win)
    assert wait_for(lambda: red(win._img_panels[0]._pixmap) and red(strip_thumb(win, dst)))
    assert win._save_panel_paths()[:2] == [dst, src]


def test_photos_the_watch_refuses_are_asked_for_again_only_on_a_relist(win, photos, monkeypatch):
    watch = win._folder_watch
    watch.removePaths(watch.files())
    real, asked = watch.addPaths, []

    def refuse_files(paths):
        files = [p for p in paths if not os.path.isdir(p)]
        asked.extend(files)
        return files + real([p for p in paths if os.path.isdir(p)])

    monkeypatch.setattr(watch, "addPaths", refuse_files)
    win._watch_folder()
    assert len(asked) == 6
    win._check_folders()
    win._check_folders()
    assert len(asked) == 6   # a watch limit costs nothing on each tick
    win._watch_folder()
    assert len(asked) == 12


def test_the_sidebar_follows_the_landing_after_a_photo_is_deleted_outside(win, photos):
    win.show()
    win.activateWindow()
    QApplication.processEvents()
    win._toggle_sidebar()
    win.setFocus()
    bar = win._sidebar
    hovered = lambda: bar._entries[bar._filtered[bar._cursor]].path
    shown = win.state.images[win.panel_imgs[0]]
    shown.unlink()
    assert wait_for(lambda: shown not in win.state.images)
    now = win.state.images[win.panel_imgs[0]]
    assert wait_for(lambda: hovered() == now and shown not in [e.path for e in bar._entries])
    assert hovered() == now


def test_a_relist_under_the_focused_sidebar_shows_the_photo_its_cursor_lands_on(
        win, photos, monkeypatch):
    monkeypatch.setattr(settings, "browser_sort", "name")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    win.show()
    win.activateWindow()
    QApplication.processEvents()
    win._toggle_sidebar()
    bar = win._sidebar
    assert win._sidebar_has_focus()
    hovered = lambda: bar._entries[bar._filtered[bar._cursor]].path
    shown = lambda: win.state.images[win.panel_imgs[0]]
    for _ in range(3):   # from the photo in view, IMG_5, up by name
        bar.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_K,
                                    Qt.KeyboardModifier.NoModifier, "k"))
    assert hovered() == photos / "IMG_2.jpg"
    assert shown() == photos / "IMG_2.jpg"
    (photos / "IMG_2.jpg").unlink()
    # The panel lands on the next by date; the sidebar's row beside it is by name
    assert wait_for(lambda: hovered() == photos / "IMG_3.jpg" == shown())
    assert win._sidebar_has_focus()
