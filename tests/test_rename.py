import json
import os
import threading
import time
from pathlib import Path

import pytest
from PIL import Image
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent, QPixmap
from PyQt6.QtWidgets import QApplication

from photocull import exif, loader, session, settings, similar, window as window_module
from photocull.state import AppState, Mark, SortKey, name_taken
from photocull.window import _FocusReturn

from conftest import cache_thumb, save_clip, save_photo, scene

NONE = Qt.KeyboardModifier.NoModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier


def press(win, key, mods=NONE, text=""):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, mods, text))


def send(widget, key, mods=NONE, text=""):
    """Delivers a key the way Qt does, so one the widget ignores goes on to its parents."""
    QApplication.sendEvent(widget, QKeyEvent(QKeyEvent.Type.KeyPress, key, mods, text))


def field(win):
    return win._rename_prompt._edit


def type_name(win, text: str):
    for ch in text:
        send(field(win), Qt.Key(ord(ch.upper())), text=ch)


def rename_to(win, name: str):
    field(win).setText(name)
    press(win, Qt.Key.Key_Return)


def on_disk(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def wait_for(cond, secs: float = 5.0) -> bool:
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    return bool(cond())


@pytest.fixture
def photos(folder):
    for i in range(4):
        save_photo(scene(i), folder / f"IMG_{i}.jpg", taken=f"2025:06:14 09:0{i}:00")
    session.forget(folder)
    return folder


@pytest.fixture
def win(open_window, photos, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    w = open_window(photos)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    w._resort(SortKey.NAME)
    w._jump_panel(0, 0)
    return w


def open_browser(win, which: str):
    if which == "sidebar":
        win._open_sidebar()
        return win._sidebar
    win._open_overlay("open")
    return win._embedded_browser


def hovered(browser) -> Path:
    return browser._entries[browser._filtered[browser._cursor]].path


def shown(win):
    win.show()
    win.activateWindow()
    QApplication.processEvents()


def other_folder(tmp_path: Path) -> Path:
    other = tmp_path / "other"
    other.mkdir()
    save_photo(scene(9), other / "DSC_9.jpg")
    return other


# ── the field ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key, mods", [(Qt.Key.Key_A, SHIFT), (Qt.Key.Key_F2, NONE)])
@pytest.mark.parametrize("view", ["image", "grid"])
def test_shift_a_and_f2_open_the_prompt_on_the_photo_in_view(win, key, mods, view):
    if view == "grid":
        win._enter_grid(0)
        win._grid_panels[0].set_selection(2)
    path = win._current_path(0)
    press(win, key, mods, "A" if key == Qt.Key.Key_A else "")
    assert win._rename_prompt.is_up() and win._rename_prompt._path == path
    assert field(win).text() == path.name
    assert field(win).selectedText() == path.stem
    assert field(win).cursorPosition() == len(path.stem)


def test_shift_a_no_longer_selects_all(win):
    press(win, Qt.Key.Key_A, SHIFT, "A")
    assert not win.state.selections and win._rename_prompt.is_up()
    press(win, Qt.Key.Key_Escape)
    press(win, Qt.Key.Key_A, text="a")
    assert win.state.all_selected(Mark.SELECT_A)


@pytest.mark.parametrize("key, at", [(Qt.Key.Key_Right, "stem"), (Qt.Key.Key_Left, "start"),
                                     (Qt.Key.Key_End, "end")])
def test_the_cursor_keys_leave_the_selected_stem_where_expected(win, key, at):
    name = win._current_path(0).name
    press(win, Qt.Key.Key_F2)
    send(field(win), key)
    expected = {"stem": len(name) - len(".jpg"), "start": 0, "end": len(name)}[at]
    assert field(win).cursorPosition() == expected and not field(win).hasSelectedText()


def test_typing_replaces_the_stem_and_enter_renames_on_disk(win, photos):
    old = win._current_path(0)
    press(win, Qt.Key.Key_F2)
    type_name(win, "Trip day 1")
    assert field(win).text() == "Trip day 1.jpg"
    send(field(win), Qt.Key.Key_Return)   # the field hands Enter to the prompt
    new = photos / "Trip day 1.jpg"
    assert new.exists() and not old.exists()
    assert not win._rename_prompt.is_up()
    assert win._current_path(0) == new and old not in win.state.images
    assert win.thumb_bar.shown() == win.state.images
    assert win._history.peek_undo().kind == "rename"


def test_space_is_typed_into_the_name(win):
    press(win, Qt.Key.Key_F2)
    send(field(win), Qt.Key.Key_Space, text=" ")
    assert win._rename_prompt.is_up() and field(win).text() == " .jpg"


@pytest.mark.parametrize("end", ["esc", "unchanged"])
def test_esc_and_an_unchanged_name_leave_the_disk_alone(win, photos, end):
    before = on_disk(photos)
    press(win, Qt.Key.Key_F2)
    if end == "esc":
        type_name(win, "other")
        press(win, Qt.Key.Key_Escape)
    else:
        press(win, Qt.Key.Key_Return)
    assert not win._rename_prompt.is_up()
    assert on_disk(photos) == before and win._history.peek_undo() is None


@pytest.mark.parametrize("name, why", [
    ("", "empty"),
    ("  ", "empty"),
    ("day/IMG_0.jpg", "/"),
    (".", "not a file name"),
    ("..", "not a file name"),
    ("IMG_1.jpg", "taken"),
    (".IMG_0.jpg", "hidden"),
    ("IMG_0.txt", "photo extension"),
    ("IMG_0.jpg ", "photo extension"),
    ("IMG_0.mp4", "photo extension"),
])
def test_a_refused_name_leaves_the_disk_alone_and_the_prompt_up(win, photos, name, why):
    before = on_disk(photos)
    press(win, Qt.Key.Key_F2)
    rename_to(win, name)
    assert on_disk(photos) == before
    assert win._rename_prompt.is_up() and why in win._rename_prompt._note.text()
    assert win._history.peek_undo() is None
    press(win, Qt.Key.Key_Escape)
    assert not win._rename_prompt.is_up()


def test_a_video_is_renamed_to_a_video_only(win, photos):
    path = save_clip(photos / "clip.mp4")
    for name in ("clip.jpg", "clip.txt", "clip"):
        assert win._rename_refusal(path, name) == "not a video extension"
    win._rename_photo(path, "beach.MOV")
    assert (photos / "beach.MOV").exists() and not path.exists()


def test_a_photo_gone_since_the_prompt_opened_is_refused(win, photos):
    path = win._current_path(0)
    press(win, Qt.Key.Key_F2)
    path.unlink()
    rename_to(win, "new.jpg")
    assert not (photos / "new.jpg").exists()
    assert win._rename_prompt.is_up() and "gone" in win._rename_prompt._note.text()


def test_a_name_that_differs_only_in_case_is_the_file_itself(folder):
    photo = save_photo(scene(0), folder / "IMG_0.jpg")
    other = save_photo(scene(1), folder / "IMG_1.jpg")
    os.link(photo, folder / "img_0.JPG")   # what a case-blind card shows for the same file
    os.link(photo, folder / "copy.jpg")
    assert not name_taken(photo, folder / "img_0.JPG")
    assert name_taken(photo, folder / "copy.jpg")   # the same file, but another name in use
    assert name_taken(photo, other)
    assert not name_taken(photo, folder / "free.jpg")


def test_a_case_only_rename_goes_through(win, photos):
    old = win._current_path(0)
    press(win, Qt.Key.Key_F2)
    rename_to(win, old.name.lower())
    assert (photos / old.name.lower()).exists() and win._current_path(0).name == "img_0.jpg"


def test_the_window_refuses_to_open_it_while_a_file_op_runs(win):
    win._ops_busy = True
    try:
        press(win, Qt.Key.Key_F2)
        assert not win._rename_prompt.is_up()
        assert "still running" in win._status.currentMessage()
    finally:
        win._ops_busy = False


def test_ctrl_keys_typed_in_the_field_stay_in_it(win, photos, monkeypatch):
    ran = []
    for name in ("_undo", "_redo", "_confirm_delete"):
        monkeypatch.setattr(win, name, lambda _n=name: ran.append(_n))
    win.state.toggle_delete(win.state.images[1])
    before = on_disk(photos)
    press(win, Qt.Key.Key_F2)
    for key in (Qt.Key.Key_R, Qt.Key.Key_U, Qt.Key.Key_D):
        send(field(win), key, CTRL)
        press(win, key, CTRL)   # a key that reaches the window goes to the prompt too
    assert ran == []
    assert win._rename_prompt.is_up() and on_disk(photos) == before


@pytest.mark.parametrize("key, mods", [(Qt.Key.Key_Tab, NONE), (Qt.Key.Key_Backtab, SHIFT)])
def test_tab_keeps_the_focus_in_the_field(win, key, mods):
    shown(win)
    win._open_sidebar()
    QApplication.processEvents()
    send(win._sidebar, Qt.Key.Key_F2)
    send(field(win), key, mods)
    QApplication.processEvents()
    assert QApplication.focusWidget() is field(win)


def test_numpad_enter_renames(win, photos):
    press(win, Qt.Key.Key_F2)
    field(win).setText("pad.jpg")
    send(field(win), Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
    assert (photos / "pad.jpg").exists() and not win._rename_prompt.is_up()


@pytest.mark.parametrize("width", [300, 480, 640])
def test_the_prompt_and_its_longest_reason_fit_a_narrow_window(win, width):
    shown(win)
    win.resize(width, 500)
    QApplication.processEvents()
    press(win, Qt.Key.Key_F2)
    rename_to(win, ".IMG_0.jpg")
    QApplication.processEvents()
    prompt, note = win._rename_prompt, win._rename_prompt._note
    assert "hidden files are off" in note.text()
    assert prompt.x() >= 0 and prompt.geometry().right() < win.width()
    assert prompt.geometry().bottom() < win.height()
    assert note.height() >= note.heightForWidth(note.width())   # wrapped, not cut
    assert prompt.height() >= prompt.layout().totalHeightForWidth(prompt.width())


def test_opening_another_folder_takes_the_prompt_down(win, photos, tmp_path):
    other = other_folder(tmp_path)
    before = on_disk(photos)
    press(win, Qt.Key.Key_F2)
    win.load_path(other)
    assert win.state.directory == other and not win._rename_prompt.is_up()
    field(win).setText("late.jpg")
    press(win, Qt.Key.Key_Return)
    assert on_disk(photos) == before and not (other / "late.jpg").exists()


# ── state after a rename ──────────────────────────────────────────────────────

@pytest.mark.parametrize("view", ["image", "grid"])
def test_under_name_sort_the_renamed_photo_stays_current_in_its_new_place(win, photos, view):
    if view == "grid":
        win._enter_grid(0)
    press(win, Qt.Key.Key_F2)
    rename_to(win, "ZZ_last.jpg")
    new = photos / "ZZ_last.jpg"
    st = win.state
    assert st.images[-1] == new and [p.name for p in st.images[:3]] == ["IMG_1.jpg", "IMG_2.jpg",
                                                                        "IMG_3.jpg"]
    assert win._current_path(0) == new
    if view == "grid":
        assert win._grid_panels[0].selection == len(st.images) - 1
    assert win.thumb_bar.shown() == st.images


def test_marks_selections_and_focus_survive(win, photos):
    st = win.state
    a, b = st.images[:2]
    st.toggle_select(a, Mark.SELECT_A)
    st.toggle_select(b, Mark.SELECT_A)
    st.toggle_delete(b)
    press(win, Qt.Key.Key_V, text="v")
    assert st.focus_mark is Mark.SELECT_A and win._current_path(win.active_panel) == b
    press(win, Qt.Key.Key_F2)
    rename_to(win, "keeper.jpg")
    new = photos / "keeper.jpg"
    assert st.focus_mark is Mark.SELECT_A and st.images == [a, new]
    assert new in st.full_images and b not in st.full_images
    assert st.selections == {a: Mark.SELECT_A, new: Mark.SELECT_A} and st.marks == {new: Mark.DELETE}
    assert win._current_path(win.active_panel) == new
    press(win, Qt.Key.Key_V, text="v")
    assert not st.focused and win._current_path(win.active_panel) == new
    assert len(st.images) == 4


def test_the_saved_record_takes_the_new_name(win, photos, open_window):
    path = win._current_path(0)
    win.state.toggle_delete(path)
    win.state.toggle_select(path, Mark.SELECT_C)
    win._save_session()
    press(win, Qt.Key.Key_F2)
    rename_to(win, "kept.jpg")
    saved = session.saved(photos)
    assert path.name not in saved and saved["kept.jpg"][0] == "xC"
    again = open_window(photos)
    assert again.state.marks == {photos / "kept.jpg": Mark.DELETE}
    assert again.state.selections == {photos / "kept.jpg": Mark.SELECT_C}


def test_a_tree_open_renames_a_subfolder_photo_under_its_rel_path(open_window, photos,
                                                                  monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    deep = photos / "sub" / "DSC_9.jpg"
    deep.parent.mkdir()
    save_photo(scene(5), deep, taken="2025:06:14 09:09:00")
    session.forget(photos, True)
    win = open_window(photos, recursive=True)
    monkeypatch.setattr(win, "_ask", lambda *_: True)
    win._resort(SortKey.NAME)
    st = win.state
    st.toggle_select(deep, Mark.SELECT_C)
    win._jump_panel(0, st.images.index(deep))
    press(win, Qt.Key.Key_F2)
    rename_to(win, "AAA.jpg")
    new = deep.with_name("AAA.jpg")
    assert win._current_path(0) == new and st.selections.get(new) is Mark.SELECT_C
    assert set(session.saved(photos, True)) == {"sub/AAA.jpg"}
    press(win, Qt.Key.Key_U, CTRL)
    assert wait_for(lambda: not win._ops_busy and deep.exists())
    assert set(session.saved(photos, True)) == {"sub/DSC_9.jpg"}
    assert win._current_path(0) == deep and st.selections.get(deep) is Mark.SELECT_C


def test_a_run_focus_keeps_its_start_when_its_photo_sorts_first(win):
    st = win.state
    run = st.images[2:4]
    win._focus_return = _FocusReturn(win.mode, 0, win._save_panel_paths(), run_start=2)
    st.enter_run(run)
    win.panel_imgs[0] = 0
    press(win, Qt.Key.Key_F2)
    rename_to(win, "AAA.jpg")
    new = run[0].with_name("AAA.jpg")
    assert st.full_images[0] == new and win._focus_return.run_start == 0
    assert win._current_path(0) == new
    win._exit_focus()
    assert win._current_path(win.active_panel) == new


def test_the_caches_move_to_the_new_name(win, photos):
    path = win._current_path(0)
    cache_thumb(path)
    exif.load_dir([path])
    similar.load_dir([path])
    shot, print_ = exif.stamp(path), similar.hash_of(path)
    assert shot is not None and print_ is not None
    pixmap = QPixmap(8, 8)
    win.loader._thumb_cache[path] = (pixmap, loader._stamp(path))
    press(win, Qt.Key.Key_F2)
    rename_to(win, "moved.jpg")
    new = photos / "moved.jpg"
    stamp = loader._stamp(new)
    assert loader._disk_key(new).exists() and not loader._disk_key(path, stamp).exists()
    assert win.loader.get_thumbnail(new) is pixmap and path not in win.loader._thumb_cache
    assert exif.stamp(new) == shot and exif.stamp(path) is None
    assert similar.hash_of(new) == print_ and similar.hash_of(path) is None
    for module in (exif, similar):
        stored = json.loads(module._cache_file(photos).read_text())["files"]
        assert "moved.jpg" in stored and path.name not in stored


def test_a_name_left_by_a_photo_gone_carries_none_of_its_data(win, photos):
    st = win.state
    src, gone = photos / "IMG_0.jpg", photos / "IMG_1.jpg"
    assert wait_for(lambda: win.loader.thumbs_in_flight() == 0)
    for path in st.images:
        cache_thumb(path)
    exif.load_dir(st.images)
    similar.load_dir(st.images)
    departed = similar.hash_of(gone)
    own = similar.hash_of(src)
    assert departed is not None and own not in (None, departed)
    assert exif.stamp(gone) == 20250614090100
    exif.invalidate(src)      # neither read for it yet
    similar.invalidate(src)
    gone.unlink()
    win._files_left([gone])   # as a relist or a trash leaves it
    win._jump_panel(0, st.images.index(src))
    press(win, Qt.Key.Key_F2)
    rename_to(win, gone.name)
    assert gone in st.images
    exif.load_dir(st.images)
    similar.load_dir(st.images)
    assert exif.stamp(gone) == 20250614090000 and similar.hash_of(gone) == own


def test_a_thumbnail_decoding_through_a_rename_leaves_none_under_the_old_name(win, photos,
                                                                             monkeypatch):
    assert wait_for(lambda: win.loader.thumbs_in_flight() == 0)
    old = photos / "IMG_2.jpg"
    stamp = loader._stamp(old)
    win.loader.invalidate(old)
    real_open, opened, go = Image.open, threading.Event(), threading.Event()

    def held_open(fp, *args, **kwargs):
        img = real_open(fp, *args, **kwargs)
        if Path(str(fp)) == old and threading.current_thread() is not threading.main_thread():
            opened.set()
            go.wait(5)
        return img

    monkeypatch.setattr(Image, "open", held_open)
    win.loader.request_thumbnail(old)
    assert opened.wait(5)
    win._start_rename(old)
    rename_to(win, "IMG_renamed.jpg")
    new = photos / "IMG_renamed.jpg"
    go.set()
    assert wait_for(lambda: win.loader.thumbs_in_flight() == 0)
    assert wait_for(lambda: win.loader.get_thumbnail(new) is not None)
    assert not loader._disk_key(old, stamp).exists()


# ── undo / redo ───────────────────────────────────────────────────────────────

def test_undo_then_redo_keeps_marks_and_the_place_in_view(win, photos):
    st = win.state
    old = win._current_path(0)
    st.toggle_delete(old)
    st.toggle_select(old, Mark.SELECT_B)
    press(win, Qt.Key.Key_F2)
    rename_to(win, "ZZ.jpg")
    new = photos / "ZZ.jpg"
    press(win, Qt.Key.Key_U, CTRL)
    assert wait_for(lambda: not win._ops_busy and old.exists())
    assert not new.exists() and st.images[0] == old and win._current_path(0) == old
    assert st.marks == {old: Mark.DELETE} and st.selections == {old: Mark.SELECT_B}
    press(win, Qt.Key.Key_R, CTRL)
    assert wait_for(lambda: not win._ops_busy and new.exists())
    assert not old.exists() and st.images[-1] == new and win._current_path(0) == new
    assert st.marks == {new: Mark.DELETE} and st.selections == {new: Mark.SELECT_B}
    assert win._history.peek_undo().kind == "rename"


def test_an_undo_onto_a_name_taken_again_is_refused_and_kept(win, photos):
    old = win._current_path(0)
    press(win, Qt.Key.Key_F2)
    rename_to(win, "new.jpg")
    record = win._history.peek_undo()
    save_photo(scene(9), old)   # another file took the old name since
    press(win, Qt.Key.Key_U, CTRL)
    assert wait_for(lambda: not win._ops_busy)
    assert (photos / "new.jpg").exists() and win._history.peek_undo() is record
    assert "taken" in win._status.currentMessage()


class _HeldPool:
    """Keeps a started worker until the test runs it."""

    def __init__(self):
        self.jobs = []

    def start(self, job):
        self.jobs.append(job)


def test_an_undo_reporting_back_after_a_folder_switch_keeps_the_saved_marks(win, photos,
                                                                           tmp_path,
                                                                           monkeypatch):
    other = other_folder(tmp_path)
    old = win._current_path(0)
    win.state.toggle_delete(old)
    press(win, Qt.Key.Key_F2)
    rename_to(win, "kept.jpg")
    assert list(session.saved(photos)) == ["kept.jpg"]
    held = _HeldPool()
    monkeypatch.setattr(window_module, "history_pool", lambda: held)
    press(win, Qt.Key.Key_U, CTRL)
    win.load_path(other)   # the user moves on before the worker reports back
    held.jobs.pop().run()
    QApplication.processEvents()
    assert old.exists() and not win._ops_busy
    assert list(session.saved(photos)) == [old.name]
    assert win._history.peek_redo().kind == "rename"
    again = AppState.from_directory(photos)
    session.restore(again)
    assert again.marks == {old: Mark.DELETE}


# ── browsers ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key, mods", [(Qt.Key.Key_A, SHIFT), (Qt.Key.Key_F2, NONE)])
@pytest.mark.parametrize("which", ["sidebar", "overlay"])
def test_a_browser_renames_its_hovered_photo_and_hovers_the_new_name(win, photos, which, key,
                                                                    mods):
    browser = open_browser(win, which)
    target = photos / "IMG_2.jpg"
    browser._hover(target)
    browser.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, mods,
                                    "A" if key == Qt.Key.Key_A else ""))
    prompt = win._rename_prompt
    assert prompt.is_up() and prompt._path == target and prompt._back is browser
    rename_to(win, "beach.jpg")
    new = photos / "beach.jpg"
    assert new.exists() and not target.exists()
    assert hovered(browser) == new and target not in [e.path for e in browser._entries]
    assert new in win.state.images


def test_a_hovered_folder_is_not_renamed(win, photos):
    (photos / "day2").mkdir()
    browser = open_browser(win, "sidebar")
    browser._hover(photos / "day2")
    browser.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_F2, NONE))
    assert not win._rename_prompt.is_up() and (photos / "day2").is_dir()
    assert "Only files" in win._status.currentMessage()


def test_picking_a_destination_renames_nothing(win, photos):
    (photos / "day2").mkdir()
    browser = open_browser(win, "sidebar")
    browser.set_mode("pick")
    browser._hover(photos / "day2")
    browser.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_A, SHIFT, "A"))
    assert not win._rename_prompt.is_up()


@pytest.mark.parametrize("chord", ["z", "y"])
def test_a_chord_armed_in_the_sidebar_gives_way_to_renaming_its_photo(win, tmp_path, chord):
    other = other_folder(tmp_path)
    shown(win)
    sidebar = open_browser(win, "sidebar")
    sidebar.set_directory(other)
    sidebar.follow(other / "DSC_9.jpg")
    QApplication.processEvents()
    send(sidebar, Qt.Key(ord(chord.upper())), text=chord)
    assert win._chord_prefix == chord
    send(sidebar, Qt.Key.Key_A, SHIFT, "A")
    prompt = win._rename_prompt
    assert prompt.is_up() and prompt._path == other / "DSC_9.jpg" and prompt._back is sidebar


def test_a_key_the_sidebar_hands_on_after_a_chord_runs_once(win):
    shown(win)
    sidebar = open_browser(win, "sidebar")
    QApplication.processEvents()
    photo = win._current_path(win.active_panel)
    send(sidebar, Qt.Key.Key_Z, text="z")
    send(sidebar, Qt.Key.Key_X, text="x")   # chord canceled, x still marks
    assert win._chord_prefix is None and win.state.marks == {photo: Mark.DELETE}


def test_a_photo_renamed_in_a_folder_not_open_keeps_its_saved_marks(win, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    photo = save_photo(scene(7), other / "DSC_1.jpg")
    elsewhere = AppState.from_directory(other)
    elsewhere.toggle_delete(photo)
    session.save(elsewhere)
    win._session_seen = session._fingerprint()   # as if it had been there at open
    browser = open_browser(win, "sidebar")
    browser.set_directory(other)
    browser._hover(photo)
    browser.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_F2, NONE))
    rename_to(win, "DSC_keep.jpg")
    assert (other / "DSC_keep.jpg").exists() and hovered(browser) == other / "DSC_keep.jpg"
    assert list(session.saved(other)) == ["DSC_keep.jpg"]
    win.state.toggle_delete(win.state.images[0])
    win._save_session()
    assert "Another window" not in win._status.currentMessage()
    press(win, Qt.Key.Key_U, CTRL)
    assert wait_for(lambda: not win._ops_busy and photo.exists())
    assert list(session.saved(other)) == ["DSC_1.jpg"]


@pytest.mark.parametrize("which", ["window", "sidebar", "overlay"])
def test_the_focus_goes_back_where_it_was(win, photos, which):
    win.show()
    win.activateWindow()
    QApplication.processEvents()
    if which == "window":
        win.setFocus()
        press(win, Qt.Key.Key_F2)
    else:
        browser = open_browser(win, which)
        browser.setFocus()
        QApplication.processEvents()
        browser.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_F2, NONE))
    QApplication.processEvents()
    assert QApplication.focusWidget() is field(win)
    send(field(win), Qt.Key.Key_End)
    type_name(win, "x")   # past the extension: refused, the prompt stays
    send(field(win), Qt.Key.Key_Return)
    assert win._rename_prompt.is_up()
    field(win).setText("focus.jpg")
    send(field(win), Qt.Key.Key_Return)
    QApplication.processEvents()
    assert (photos / "focus.jpg").exists()
    expected = {"window": win, "sidebar": win._sidebar, "overlay": win._embedded_browser}[which]
    assert QApplication.focusWidget() is expected
