"""Videos among the photos in the window: when one plays, pauses and is let
go of, and the keys that drive it. Real clips, muted, and no sound device."""

import os
import time
from pathlib import Path

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt, QTimer
from PyQt6.QtGui import QKeyEvent, QMouseEvent, QPixmap
from PyQt6.QtWidgets import QApplication

from photocull import player as player_module
from photocull import session, settings, video, window as window_module
from photocull.state import Mark

from conftest import cache_thumb, save_clip, save_photo, scene

pytestmark = pytest.mark.skipif(not player_module.available(), reason="needs QtMultimedia")

K = Qt.Key
SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier
NONE = Qt.KeyboardModifier.NoModifier
REST = window_module._CLIP_REST_MS / 1000


def press(win, key, mods=NONE, text="", repeat=False):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, mods, text, repeat))


def wait_for(ready, secs: float = 5.0) -> bool:
    end = time.monotonic() + secs
    while not ready():
        if time.monotonic() > end:
            return False
        QApplication.processEvents()
        time.sleep(0.002)
    return True


def idle(secs: float = 0.05) -> None:
    wait_for(lambda: False, secs)


def click(panel, where: QPoint | None = None) -> None:
    pos = QPointF(where or QPoint(panel.width() // 2, panel.height() // 3))
    left = Qt.MouseButton.LeftButton
    panel.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, pos, pos, left, left, NONE))
    panel.mouseReleaseEvent(QMouseEvent(QMouseEvent.Type.MouseButtonRelease, pos, pos, left,
                                        Qt.MouseButton.NoButton, NONE))


def holds_open(path: Path) -> bool:
    held = []
    for fd in os.listdir("/proc/self/fd"):
        try:
            held.append(os.readlink(f"/proc/self/fd/{fd}"))
        except OSError:
            pass
    return str(path) in held


def playing(win) -> bool:
    return win._player is not None and win._player.playing


def shown(win, slot: int = 0) -> str:
    return win._img_panels[slot].current_path.name


def flashed(win) -> str:
    return win._status.currentMessage()


@pytest.fixture
def files(folder):
    """Newest first: a.jpg, b.mp4, c.jpg, d.mp4, e.jpg."""
    for i, name in enumerate(("a.jpg", "b.mp4", "c.jpg", "d.mp4", "e.jpg")):
        path = folder / name
        if name.endswith("mp4"):
            save_clip(path, "turned")   # 2 s
        else:
            save_photo(scene(i), path)
        os.utime(path, (1_750_000_000 - i * 60,) * 2)
    session.forget(folder)
    return folder


@pytest.fixture
def win(open_window, files, monkeypatch):
    monkeypatch.setattr(settings, "muted", True)
    w = open_window(files)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    return w


def land(win, name: str, slot: int = 0) -> None:
    win._jump_panel(slot, [p.name for p in win.state_for(slot).images].index(name))


def start(win, name: str = "b.mp4") -> None:
    """The video in the active panel plays, some frames in."""
    land(win, name, win.active_panel)
    press(win, K.Key_Semicolon, text=";")
    assert wait_for(lambda: win._img_panels[win.active_panel].clip_position > 100)
    assert playing(win)


# ── still first ───────────────────────────────────────────────────────────────

def test_landing_on_a_video_shows_its_still_and_opens_nothing(win, files):
    land(win, "b.mp4")
    panel = win._img_panels[0]
    assert wait_for(lambda: win.loader.get_full(files / "b.mp4") is not None or not video.available())
    idle(REST + 0.1)
    assert panel.is_clip and panel._frame is None and panel.clip_position == 0
    assert win._player is None and not holds_open(files / "b.mp4")


def test_running_past_videos_opens_none(win):
    for _ in range(4):
        press(win, K.Key_K, text="k", repeat=True)
        idle(0.02)
    idle(REST + 0.1)
    assert shown(win) == "e.jpg" and win._player is None


def test_semicolon_plays_and_pauses_but_not_while_held(win):
    start(win)
    press(win, K.Key_Semicolon, text=";", repeat=True)
    assert playing(win)
    press(win, K.Key_Semicolon, text=";")
    assert not playing(win) and win._img_panels[0]._frame is not None


def test_a_photo_has_no_video_keys(win):
    press(win, K.Key_Semicolon, text=";")
    press(win, K.Key_Period, text=".")
    press(win, K.Key_M, SHIFT, "M")
    assert win._player is None and settings.muted


def test_the_first_click_on_another_panel_plays_and_makes_it_active(win):
    land(win, "b.mp4")
    press(win, K.Key_2, text="2")
    land(win, "d.mp4", 1)
    win._set_active(0)
    click(win._img_panels[1])
    assert win.active_panel == 1 and playing(win) and win._player.path.name == "d.mp4"
    click(win._img_panels[1])
    assert not playing(win)
    click(win._img_panels[0])
    assert win.active_panel == 0 and playing(win) and win._player.path.name == "b.mp4"


# ── moving in a video ─────────────────────────────────────────────────────────

def test_arrows_jump_and_shift_jumps_further(win, monkeypatch):
    jumps = []
    monkeypatch.setattr(window_module.ClipPlayer, "nudge", lambda _, ms: jumps.append(ms))
    land(win, "b.mp4")
    for key, mods in ((K.Key_Right, NONE), (K.Key_Left, NONE),
                      (K.Key_Right, SHIFT), (K.Key_Left, SHIFT)):
        press(win, key, mods, repeat=True)
    assert jumps == [5000, -5000, 30000, -30000]


def test_arrows_pan_a_zoomed_video(win, monkeypatch):
    land(win, "b.mp4")
    panel, pans = win._img_panels[0], []
    monkeypatch.setattr(panel, "pan", lambda *d: pans.append(d))
    press(win, K.Key_Plus, text="+")
    press(win, K.Key_Right)
    assert pans == [(-80, 0)] and win._player is None


def test_a_frame_step_pauses(win):
    start(win)
    press(win, K.Key_Period, text=".")
    assert not playing(win)
    idle(0.2)
    at = win._player.position
    press(win, K.Key_Comma, text=",")
    assert 50 <= at - win._player.position <= 150   # 10 fps


def test_the_seek_bar_moves_the_video(win):
    land(win, "b.mp4")
    panel = win._img_panels[0]
    line = panel._bar_geometry()[1]
    click(panel, QPoint(round(line.center().x()), round(line.center().y())))
    assert wait_for(lambda: panel._frame is not None)
    assert abs(panel.clip_position - 1000) < 60 and not playing(win)


def test_shift_m_is_remembered_and_starts_no_move(win, monkeypatch):
    monkeypatch.setattr(settings, "muted", False)
    land(win, "b.mp4")
    press(win, K.Key_Space, text=" ")
    press(win, K.Key_M, SHIFT, "M")
    assert settings.muted and win._pending_op is None and flashed(win) == "Sound: off"


def test_the_end_keeps_the_last_frame_and_play_starts_over(win):
    start(win)
    assert wait_for(lambda: not playing(win))
    panel = win._img_panels[0]
    assert panel.clip_position == 2000 and panel._frame is not None
    press(win, K.Key_Semicolon, text=";")
    assert playing(win) and wait_for(lambda: panel.clip_position < 1000)


# ── goes on ───────────────────────────────────────────────────────────────────

@pytest.fixture
def loads(monkeypatch):
    """Every video opened, by name."""
    seen, load = [], window_module.ClipPlayer.load

    def noted(self, path, at_ms=0):
        seen.append(path.name)
        load(self, path, at_ms)

    monkeypatch.setattr(window_module.ClipPlayer, "load", noted)
    return seen


@pytest.mark.parametrize("change", ["sort", "hidden files", "still", "a file left"])
def test_the_same_video_goes_on_through_a_refresh(win, files, loads, change):
    start(win)
    panel = win._img_panels[0]
    panel.zoom_in()
    at = panel.clip_position
    if change == "sort":
        press(win, K.Key_S, text="s")
    elif change == "hidden files":
        save_photo(scene(9), files / ".hidden.jpg")
        press(win, K.Key_Z, text="z")
        press(win, K.Key_H, text="h")
        assert len(win.state.images) == 6
    elif change == "still":
        win._on_full_ready(files / "b.mp4", panel.grab())
    else:
        (files / "a.jpg").unlink()
        win._files_left([files / "a.jpg"])
    idle()
    assert shown(win) == "b.mp4" and playing(win) and loads == ["b.mp4"]
    assert panel.clip_position >= at and panel.is_zoomed


def test_a_rename_keeps_the_place_and_the_frame(win, files, loads):
    start(win)
    press(win, K.Key_F2)
    assert not playing(win)   # the prompt takes every key, ; too
    idle(0.2)   # a frame on its way at the pause still shows
    panel = win._img_panels[0]
    at, frame = panel.clip_position, panel._frame
    win._rename_photo(files / "b.mp4", "z.mp4")
    idle()
    assert shown(win) == "z.mp4" and loads == ["b.mp4"]
    assert panel.clip_position == at and panel._frame is frame
    press(win, K.Key_Semicolon, text=";")
    assert playing(win) and wait_for(lambda: panel.clip_position > at)


def test_undoing_a_rename_does_not_open_the_video_again(win, files, loads):
    start(win)
    win._rename_photo(files / "b.mp4", "z.mp4")
    press(win, K.Key_U, CTRL)
    assert wait_for(lambda: shown(win) == "b.mp4")
    idle(REST + 0.1)
    assert loads == ["b.mp4"] and win._img_panels[0].clip_position > 0


# ── lets go ───────────────────────────────────────────────────────────────────

def test_the_next_photo_lets_go_of_the_file(win, files):
    start(win)
    assert holds_open(files / "b.mp4")
    press(win, K.Key_K, text="k")
    idle()
    assert not playing(win) and not holds_open(files / "b.mp4")


def test_a_video_comes_back_as_a_still_after_a_photo(win):
    start(win)
    press(win, K.Key_K, text="k")
    press(win, K.Key_J, text="j")
    idle(REST + 0.2)
    panel = win._img_panels[0]
    assert not playing(win) and panel._frame is None and panel.clip_position == 0


def test_another_folder_lets_go_of_the_file(win, files, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    save_photo(scene(7), other / "x.jpg")
    start(win)
    win.load_path(other)
    idle()
    assert not holds_open(files / "b.mp4") and win._clip_at is None


def test_a_file_written_over_starts_fresh(win, files):
    start(win)
    save_clip(files / "b.mp4", "silent")
    win._files_rewritten([files / "b.mp4"])
    panel = win._img_panels[0]
    assert not playing(win) and panel._frame is None and panel.clip_position == 0
    press(win, K.Key_Semicolon, text=";")
    assert wait_for(lambda: win._player.duration == 1000)


@pytest.mark.parametrize("op", ["trash", "move", "copy over"])
def test_the_file_is_let_go_of_before_an_operation(win, files, tmp_path, monkeypatch, op):
    path, dest = files / "b.mp4", tmp_path / "dest"
    dest.mkdir()
    held = []
    pool = window_module.QThreadPool.globalInstance()

    class Pool:
        @staticmethod
        def globalInstance():
            return Pool

        @staticmethod
        def start(worker):
            held.append(holds_open(path))
            pool.start(worker)

        waitForDone = pool.waitForDone

    monkeypatch.setattr(window_module, "QThreadPool", Pool)
    monkeypatch.setattr("photocull.state.send2trash", os.unlink)
    start(win)
    if op == "trash":
        press(win, K.Key_X, text="x")
        press(win, K.Key_D, CTRL)
    elif op == "move":
        press(win, K.Key_Space, text=" ")
        win._execute_file_op(dest, "move", Mark.SELECT_A)
    else:
        save_clip(dest / "b.mp4", "silent")
        win.load_path(dest)
        start(win)
        path = dest / "b.mp4"
        assert holds_open(path)
        win.state.selections[files / "b.mp4"] = Mark.SELECT_A
        win._execute_file_op(dest, "copy", Mark.SELECT_A)
    assert held == [False] and not playing(win)
    assert wait_for(lambda: not win._ops_busy)
    idle()
    if op == "copy over":
        assert shown(win) == "b.mp4"
    else:
        assert not path.exists() and shown(win) == "c.jpg"


@pytest.mark.parametrize("move, taken", [(True, False), (True, True), (False, False)])
def test_a_drag_that_may_move_the_file_lets_go_of_it_first(
        win, files, loads, tmp_path, monkeypatch, move, taken):
    path, during = files / "b.mp4", []

    class Drag:
        def __init__(self, _source): pass
        setMimeData = setPixmap = setHotSpot = lambda *_: None

        def exec(self, *_):
            win._clip_look.start()
            idle(REST + 0.2)
            during.append((holds_open(path), playing(win)))
            if taken:
                path.rename(tmp_path / path.name)

    monkeypatch.setattr(window_module, "QDrag", Drag)
    start(win)
    panel = win._img_panels[0]
    at = panel.clip_position
    win._drag_out(panel, path, SHIFT if move else NONE)
    assert during == [(not move, not move)]
    idle(REST + 0.2)
    if taken:
        assert wait_for(lambda: shown(win) == "c.jpg") and loads == ["b.mp4"]
    elif move:
        assert not holds_open(path) and loads == ["b.mp4"]
        assert at <= panel.clip_position < at + 200
        press(win, K.Key_Semicolon, text=";")   # it goes on from there
        assert playing(win) and wait_for(lambda: panel.clip_position > at + 200)
    else:
        assert loads == ["b.mp4"] and panel.clip_position > at


def test_a_file_written_over_keeps_its_picture_until_the_new_still(win, files):
    start(win)
    old = win._img_panels[0]._frame.size()
    save_clip(files / "b.mp4", "silent")
    win._files_rewritten([files / "b.mp4"])
    panel = win._img_panels[0]
    assert panel._picture().size() == old
    still = QPixmap(64, 48)
    win._on_full_ready(files / "b.mp4", still)
    win._refresh_panel(0)
    assert panel._picture().size() == still.size()


@pytest.mark.parametrize("act", ["play", "seek", "step", "click", "seek bar"])
def test_no_video_opens_while_a_file_operation_runs(win, loads, act):
    start(win)
    win._free_clip([win._img_panels[0].current_path])
    loads.clear()
    win._ops_busy = True
    panel = win._img_panels[0]
    line = panel._bar_geometry()[1]
    {"play": lambda: press(win, K.Key_Semicolon, text=";"),
     "seek": lambda: press(win, K.Key_Right),
     "step": lambda: press(win, K.Key_Period, text="."),
     "click": lambda: click(panel),
     "seek bar": lambda: click(panel, line.center().toPoint())}[act]()
    assert loads == [] and flashed(win) == "A file operation is still running."
    win._ops_busy = False
    press(win, K.Key_Semicolon, text=";")
    assert playing(win) and loads == ["b.mp4"]


def test_a_video_already_open_still_pauses_while_a_file_operation_runs(win, loads):
    start(win)
    win._ops_busy = True
    press(win, K.Key_Semicolon, text=";")
    win._ops_busy = False
    assert not playing(win) and loads == ["b.mp4"]


def test_quitting_lets_go_of_the_file_then_stops_the_loader(win, files, monkeypatch):
    held, shutdown = [], win.loader.shutdown
    monkeypatch.setattr(win.loader, "shutdown",
                        lambda: (held.append(holds_open(files / "b.mp4")), shutdown()))
    start(win)
    assert win.close()
    assert held == [False]


def test_a_canceled_quit_keeps_the_loader(win, files, monkeypatch):
    stopped = []
    monkeypatch.setattr(win.loader, "shutdown", lambda: stopped.append(True))
    win.state.toggle_delete(files / "a.jpg")
    QTimer.singleShot(50, lambda: QApplication.activeModalWidget().escapeButton().click())
    assert not win.close() and stopped == []


# ── pauses ────────────────────────────────────────────────────────────────────

def test_the_grid_pauses_and_gives_the_place_back(win, loads):
    start(win)
    press(win, K.Key_Return)
    idle()
    panel = win._img_panels[0]
    at = panel.clip_position
    assert not playing(win) and at > 0
    press(win, K.Key_Semicolon, text=";")   # nothing in view to play
    assert not playing(win)
    press(win, K.Key_Escape)
    idle(REST + 0.1)
    assert panel.clip_position == at and not playing(win)
    press(win, K.Key_Semicolon, text=";")
    assert playing(win) and loads == ["b.mp4"]


def test_play_right_after_a_layout_change_is_not_lost(win):
    """A shown window builds its new layout only on the next event loop turn."""
    win.show()
    idle()
    land(win, "b.mp4")
    press(win, K.Key_P, text="p")
    press(win, K.Key_Semicolon, text=";")
    assert playing(win)


def test_the_browser_pauses(win):
    start(win)
    press(win, K.Key_O, text="o")
    idle()
    assert win._browser_active and not playing(win)
    win._close_browser()
    idle()
    assert not playing(win) and win._img_panels[0].clip_position > 0


def test_a_confirm_pauses(win, monkeypatch):
    monkeypatch.setattr(win, "_ask", window_module.MainWindow._ask.__get__(win))
    start(win)
    seen = []

    def answer():
        seen.append(playing(win))
        QApplication.activeModalWidget().reject()

    QTimer.singleShot(50, answer)
    press(win, K.Key_Q, text="q")
    assert seen == [False]


def test_only_the_active_panel_plays(win):
    land(win, "b.mp4")
    press(win, K.Key_2, text="2")
    win._set_active(0)
    land(win, "d.mp4", 1)
    start(win)
    press(win, K.Key_Tab)
    idle()
    left, right = win._img_panels[:2]
    at = left.clip_position
    assert not playing(win) and at > 0 and left._frame is not None
    press(win, K.Key_Semicolon, text=";")
    assert win._player.path.name == "d.mp4"
    assert wait_for(lambda: right.clip_position > 100)
    assert left.clip_position == at
    press(win, K.Key_Tab)
    press(win, K.Key_Semicolon, text=";")   # carries on where it was
    assert win._player.path.name == "b.mp4" and win._player.position >= at
    assert wait_for(lambda: left.clip_position > at)


def test_a_layout_change_that_keeps_the_panel_keeps_it_playing(win):
    land(win, "b.mp4")
    press(win, K.Key_P, text="p")
    press(win, K.Key_Semicolon, text=";")
    assert wait_for(lambda: win._img_panels[1].clip_position > 100)
    press(win, K.Key_F, text="f")   # hides and shows every panel
    idle()
    assert playing(win)


def test_a_panel_dropped_by_the_layout_forgets_its_place(win, files):
    press(win, K.Key_2, text="2")
    slot = win.active_panel
    assert slot == 1
    start(win)
    press(win, K.Key_1, text="1")
    idle()
    assert shown(win) == "b.mp4" and not playing(win)
    assert win._img_panels[1].current_path is None


# ── preview mode ──────────────────────────────────────────────────────────────

def test_preview_mode_plays_the_picture_side(win):
    press(win, K.Key_P, text="p")
    press(win, K.Key_L, text="l")
    assert win.active_panel == 0 and shown(win, 1) == "b.mp4"
    press(win, K.Key_Semicolon, text=";")
    assert playing(win) and wait_for(lambda: win._img_panels[1].clip_position > 100)
    press(win, K.Key_M, SHIFT, "M")
    assert not settings.muted and win._pending_op is None
    press(win, K.Key_M, SHIFT, "M")
    press(win, K.Key_L, text="l")
    idle()
    assert shown(win, 1) == "c.jpg" and not playing(win)


@pytest.mark.parametrize("fullscreen", [False, True])
def test_a_click_on_the_preview_plays_at_once(win, fullscreen):
    press(win, K.Key_P, text="p")
    press(win, K.Key_L, text="l")
    if fullscreen:
        press(win, K.Key_F, text="f")
    click(win._img_panels[1])
    assert playing(win) and win._player.path.name == "b.mp4"


@pytest.mark.parametrize("fullscreen", [False, True])
def test_enter_leaves_the_preview_on_the_file_in_view(win, files, fullscreen):
    press(win, K.Key_P, text="p")
    press(win, K.Key_L, text="l")
    if fullscreen:
        press(win, K.Key_F, text="f")
    press(win, K.Key_Return)
    assert not win._preview_mode and shown(win) == "b.mp4"
    assert not win._stacks[0].isHidden() and win._stacks[0].currentWidget() is win._img_panels[0]
    press(win, K.Key_L, text="l")
    press(win, K.Key_X, text="x")
    assert shown(win) == "c.jpg" and win.state.marked() == [files / "c.jpg"]


# ── zv ────────────────────────────────────────────────────────────────────────

def test_zv_hides_the_videos_and_brings_them_back(win, files):
    land(win, "c.jpg")
    for listed, state in ((["a.jpg", "c.jpg", "e.jpg"], "hidden"),
                          (["a.jpg", "b.mp4", "c.jpg", "d.mp4", "e.jpg"], "shown")):
        press(win, K.Key_Z, text="z")
        press(win, K.Key_V, text="v")
        assert [p.name for p in win.state.images] == listed
        assert shown(win) == "c.jpg" and flashed(win) == f"Videos: {state}"
        assert not win.state.focused
    assert settings.show_videos


def test_zv_on_a_playing_video_lets_go_and_lands_on_the_next_photo(win, files):
    start(win)
    press(win, K.Key_X, text="x")
    press(win, K.Key_Z, text="z")
    press(win, K.Key_V, text="v")
    idle()
    assert shown(win) == "c.jpg" and not holds_open(files / "b.mp4")
    press(win, K.Key_Z, text="z")
    press(win, K.Key_V, text="v")
    assert win.state.is_delete(files / "b.mp4")   # the mark was kept meanwhile


@pytest.mark.parametrize("key, name", [("v", "b.mp4"), ("h", ".x.jpg")])
def test_an_undo_does_not_list_what_is_hidden_and_keeps_its_marks(win, files, tmp_path, monkeypatch, key, name):
    monkeypatch.setattr(settings, "show_hidden", False)
    if name == ".x.jpg":
        save_photo(scene(9), files / name)
        press(win, K.Key_Z, text="z")
        press(win, K.Key_H, text="h")
    path = files / name
    win.state.toggle_delete(path)
    win.state.toggle_select(path, Mark.SELECT_A)
    win._execute_file_op(tmp_path, "move", Mark.SELECT_A)
    assert wait_for(lambda: not win._ops_busy) and not path.exists()

    def toggle():
        press(win, K.Key_Z, text="z")
        press(win, getattr(K, f"Key_{key.upper()}"), text=key)

    toggle()
    press(win, K.Key_U, CTRL)
    assert wait_for(lambda: not win._ops_busy)
    assert path.exists() and path not in win.state.images
    toggle()
    assert path in win.state.images
    assert win.state.is_delete(path) and win.state.get_selection(Mark.SELECT_A) == [path]


def test_a_video_landing_while_hidden_is_not_listed(win, files):
    settings.set_show_videos(False)
    win._rescan(win._open_of(win.state))
    new = save_clip(files / "new.mp4"), save_photo(scene(9), files / "new.jpg")
    assert win._land_in_open([new[0]], set(), skip=None) == []
    assert win._land_in_open(list(new), set(), skip=None) == [win._open_of(win.state)]
    assert new[1] in win.state.images and new[0] not in win.state.images


def test_zv_works_from_the_browser(win):
    press(win, K.Key_O, text="o")
    press(win, K.Key_Z, text="z")
    press(win, K.Key_V, text="v")
    assert not settings.show_videos and len(win.state.images) == 3


def test_a_folder_of_videos_fills_the_panel_again(open_window, folder):
    save_clip(folder / "only.mp4")
    win = open_window(folder)
    win._close_browser()
    for _ in range(2):
        press(win, K.Key_Z, text="z")
        press(win, K.Key_V, text="v")
        win._close_browser()
    assert shown(win) == "only.mp4"


def test_a_video_asked_for_by_name_shows_videos_again(win, files):
    press(win, K.Key_Z, text="z")
    press(win, K.Key_V, text="v")
    win.load_path_str(str(files / "d.mp4"))
    assert settings.show_videos and shown(win) == "d.mp4" and len(win.state.images) == 5


# ── the photo keys ────────────────────────────────────────────────────────────

ACTIONS = (
    "_toggle_delete", "_toggle_selection", "_toggle_select_all", "_start_op", "_start_rename",
    "_toggle_run_focus", "_toggle_focus", "_confirm_clear_selection", "_cycle_sort", "_set_mode",
    "_move_panel", "_jump_panel", "_focus_toward", "_enter_grid", "_toggle_preview_mode",
    "_open_overlay", "_open_in_panel", "_toggle_sidebar", "_show_image_info", "_jump_group",
    "_jump_section", "_start_yank_chord", "_confirm_quit", "_confirm_delete", "_undo", "_redo",
    "_step_jumps", "_cycle_theme", "_show_jump_menu", "_open_sibling", "_yank", "_yank_text",
)
PLAIN = "xdusmceravpobiywnqthjkl1234+-0"
SHIFTED = "UAVOHJKLNWG"


@pytest.mark.parametrize("keys", [
    *[(k,) for k in PLAIN], *[(k,) for k in SHIFTED], ("g", "g"), ("g", "j"), ("y", "y"),
    ("y", "n"), ("'",), ("space",), ("enter",), ("tab",), ("f2",), ("up",), ("down",),
    ("ctrl", "s"), ("ctrl", "d"), ("ctrl", "u"), ("ctrl", "r"), ("ctrl", "o"), ("ctrl", "h"),
], ids=" ".join)
def test_every_photo_key_does_the_same_on_a_video(win, monkeypatch, keys):
    named = {"space": K.Key_Space, "enter": K.Key_Return, "tab": K.Key_Tab, "f2": K.Key_F2,
             "up": K.Key_Up, "down": K.Key_Down, "+": K.Key_Plus, "-": K.Key_Minus,
             "'": K.Key_Apostrophe}
    mods = CTRL if keys[0] == "ctrl" else NONE
    calls = []

    def note(name):
        return lambda *args, **_: calls.append(
            (name, *[a for a in args if not isinstance(a, Path)]))

    for name in ACTIONS:
        if name != "_start_yank_chord" or keys == ("y",):
            monkeypatch.setattr(win, name, note(name))
    for name in ("zoom_in", "zoom_out", "reset_zoom", "pan"):
        monkeypatch.setattr(win._img_panels[0], name, note(name))
    done = []
    for idx in (0, 1):
        win.panel_imgs[0] = idx
        win._refresh_panel(0)
        calls.clear()
        for key in keys[mods is CTRL:]:
            code = named.get(key) or getattr(K, f"Key_{key.upper()}")
            press(win, code, SHIFT if key.isupper() else mods, key if len(key) == 1 else "")
        win._chord_timeout()
        done.append((list(calls), win.active_panel))
    assert done[0] == done[1] and (done[0][0] or keys == ("tab",))


def test_shift_r_says_videos_are_not_rotated_yet(win, files):
    before = (files / "b.mp4").read_bytes()
    land(win, "b.mp4")
    press(win, K.Key_R, SHIFT, "R")
    assert flashed(win) == "Videos can't be rotated yet"
    assert (files / "b.mp4").read_bytes() == before and win._history.peek_undo() is None


# ── what is missing ───────────────────────────────────────────────────────────

def test_a_broken_video_says_so_only_when_played(win, files):
    (files / "b.mp4").write_bytes(b"not a video" * 50)
    said = []
    win._flash = lambda message, *_: said.append(message)
    land(win, "b.mp4")
    idle(REST + 0.3)
    assert said == [] and win._img_panels[0].is_clip
    press(win, K.Key_Semicolon, text=";")
    assert wait_for(lambda: said) and len(said) == 1 and not playing(win)


def test_without_qtmultimedia_play_says_what_is_missing(win, monkeypatch):
    monkeypatch.setattr(player_module, "_multimedia", lambda: None)
    land(win, "b.mp4")
    idle(REST + 0.1)
    assert "qt6-multimedia" not in flashed(win)
    press(win, K.Key_Semicolon, text=";")
    assert flashed(win) == "Playing videos needs qt6-multimedia"
    press(win, K.Key_K, text="k")
    assert shown(win) == "c.jpg"


# ── wording ───────────────────────────────────────────────────────────────────

@pytest.fixture
def asked(win, monkeypatch):
    """What the confirms say, each answered no."""
    texts = []
    monkeypatch.setattr(win, "_ask", lambda title, text, detail="": texts.append(f"{text} {detail}".strip()))
    return texts


@pytest.mark.parametrize("names, images, image_s", [
    (["a.jpg"], "1 image", "1 image(s)"),
    (["a.jpg", "c.jpg"], "2 images", "2 image(s)"),
    (["b.mp4"], "1 video", "1 video"),
    (["b.mp4", "d.mp4"], "2 videos", "2 videos"),
    (["a.jpg", "b.mp4"], "2 files", "2 files"),
])
def test_confirms_call_videos_videos_and_a_mix_files(win, files, asked, tmp_path, names, images, image_s):
    for name in names:
        win.state.toggle_select(files / name, Mark.SELECT_A)
        win.state.toggle_delete(files / name)
    win._execute_file_op(tmp_path, "move", Mark.SELECT_A)
    win._confirm_delete_selected(Mark.SELECT_A)
    win._confirm_clear_selection()
    win._confirm_delete()
    win._confirm_quit()
    assert asked == [
        f"Move {images} to\n{tmp_path}?",
        f"Move the {images} in selection A to trash?",
        f"Clear all selections? {images} will be unselected.",
        f"Move {image_s} to trash?",
        f"Quit photocull? {image_s} still marked for deletion.",
    ]


def test_select_all_counts_files_where_videos_are_listed(win, asked):
    win._toggle_select_all()
    settings.set_show_videos(False)
    win._rescan(win._open_of(win.state))
    win._toggle_select_all()
    assert asked == ["Select all 5 files into A?", "Select all 3 images into A?"]


def test_a_moved_video_and_its_undo_are_named(win, files, tmp_path):
    win.state.toggle_select(files / "b.mp4", Mark.SELECT_A)
    win._execute_file_op(tmp_path, "move", Mark.SELECT_A)
    assert wait_for(lambda: not win._ops_busy)
    assert flashed(win) == "Moved 1 video.  Ctrl+U undoes it."
    win._undo()
    assert wait_for(lambda: not win._ops_busy)
    assert flashed(win) == "Undid move: 1 video."


def test_the_copy_menu_names_what_is_in_view(win):
    for name, row in (("a.jpg", "image"), ("b.mp4", "video")):
        land(win, name)
        press(win, K.Key_Y, text="y")
        assert win._chord_menu._cells[0].text == row
        press(win, K.Key_Escape)


def test_videos_are_not_counted_as_photos_without_a_fingerprint(win, files):
    for path in files.glob("*.jpg"):
        cache_thumb(path)
    save_clip(files / "d.mp4")   # no copy of b.mp4 any more
    win._find_duplicates()
    assert flashed(win) == "No duplicates found."


def test_shift_v_on_a_video_says_runs_are_for_photos(win):
    land(win, "b.mp4")
    press(win, K.Key_V, SHIFT, "V")
    assert flashed(win) == "Lookalike runs are for photos only." and not win.state.focused
