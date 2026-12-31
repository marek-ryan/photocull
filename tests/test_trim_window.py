"""Trimming and turning videos in the window: the range, the save and its
undo, and what may happen while a cut or a turn runs. Most cuts are a
stand-in that waits for its cue, the ones that need ffmpeg say so."""

import os
import shutil
import threading
import time
from pathlib import Path

import pytest

from photocull import (
    media, player as player_module, session, settings, trim, video, window as window_module,
)
from photocull.rotate import RotateError
from photocull.state import AppState, Mark
from photocull.trim import TrimError

from conftest import save_clip, save_photo, scene
from test_clip_window import (  # noqa: F401  (fixtures)
    CTRL, K, SHIFT, files, flashed, holds_open, idle, land, playing, press, shown, start, wait_for, win,
)

pytestmark = pytest.mark.skipif(not player_module.available(), reason="needs QtMultimedia")
needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="ffmpeg is not installed")


def names(st) -> list[str]:
    return [p.name for p in st.images]


def parts(folder: Path) -> list[str]:
    return [n for n in os.listdir(folder) if n.endswith(".part")]


def seek(win, ms: int) -> None:
    win._on_clip(lambda player: player.seek(ms))


def set_range(win, first: int | None, last: int | None) -> None:
    for ms, key in ((first, K.Key_BracketLeft), (last, K.Key_BracketRight)):
        if ms is not None:
            seek(win, ms)
            press(win, key)


def bounds(win, name: str = "b.mp4", st=None) -> tuple:
    return win._range_of((st or win.state).directory / name)


def save(win, key=K.Key_Return) -> None:
    press(win, K.Key_S, CTRL)
    assert win._trim_prompt.is_up()
    press(win, key)


def finished(win) -> bool:
    return wait_for(lambda: not win._ops_busy, 20)


@pytest.fixture
def cut(monkeypatch):
    """trim.cut's stand-in. It holds each cut until `cut.go()`."""
    class Cut:
        calls, error, made, cue = [], None, None, threading.Event()

        def go(self, win) -> None:
            self.cue.set()
            assert finished(win)

        def __call__(self, src, start_ms, end_ms, *, cancel=None):
            self.calls.append((src.name, start_ms, end_ms))
            while not self.cue.wait(0.005):
                if cancel.is_set():
                    raise TrimError("canceled")
            if self.error:
                raise self.error
            return self.made or shutil.copy2(src, trim_name(src))

    def trim_name(src: Path) -> Path:
        n = 1
        while True:
            dst = src.with_name(f"{src.stem}_trim{'' if n == 1 else f'_{n}'}{src.suffix}")
            if not dst.exists():
                return dst
            n += 1

    stand_in = Cut()
    stand_in.calls = []
    stand_in.cue = threading.Event()
    monkeypatch.setattr(trim, "cut", stand_in)
    yield stand_in
    stand_in.cue.set()


@pytest.fixture
def ranged(win):
    """b.mp4 in view with a range, 0.5 s to 1.2 s."""
    land(win, "b.mp4")
    set_range(win, 500, 1200)
    return win


@pytest.fixture
def trash(monkeypatch, tmp_path):
    """A trash the test can look in, and never the desktop's."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()

    def put(path):
        shutil.move(path, bin_ / f"{len(os.listdir(bin_))}-{Path(path).name}")

    monkeypatch.setattr("photocull.history.send2trash", put)
    monkeypatch.setattr("photocull.state.send2trash", put)
    return bin_


@pytest.fixture
def quit_box(monkeypatch):
    """The question about marks at a quit: `answer` clicks, `act` runs while it is up."""
    class Quit:
        answer, act, asked = "Cancel", staticmethod(lambda: None), []

    box = Quit()
    box.asked = []
    buttons = window_module.QMessageBox.StandardButton
    monkeypatch.setattr(window_module.QMessageBox, "exec",
                        lambda b: (box.asked.append(b.text()), box.act()))
    monkeypatch.setattr(window_module.QMessageBox, "clickedButton",
                        lambda b: b.button(buttons[box.answer]))
    return box


@pytest.fixture
def fake_turn(monkeypatch):
    """rotate_file's stand-in: 8 bytes longer each time, and a new mtime."""
    turned = []

    def turn(path, degrees, cancel=None):
        st = path.stat()
        path.write_bytes(path.read_bytes() + b"\0\0\0\x08free")
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 6))
        turned.append((path.name, degrees))

    monkeypatch.setattr(window_module, "rotate_file", turn)
    return turned


# ── the range ─────────────────────────────────────────────────────────────────

def test_the_brackets_set_a_range_and_backslash_clears_it(win):
    land(win, "b.mp4")
    set_range(win, 500, None)
    assert bounds(win) == (500, None)
    assert flashed(win) == "Trim 0:00 to 0:02  ·  Ctrl+S saves  ·  \\ clears"
    set_range(win, None, 1200)
    assert bounds(win) == (500, 1200) and win._img_panels[0]._clip_range == (500, 1200)
    assert win._player._range == (500, 1200)
    press(win, K.Key_Backslash)
    assert bounds(win) == (None, None) and win._img_panels[0]._clip_range is None
    assert win._player._range is None and flashed(win) == "Trim cleared"


def test_an_end_alone_is_a_range_from_the_start(win):
    land(win, "b.mp4")
    set_range(win, None, 1200)
    assert bounds(win) == (None, 1200) and flashed(win).startswith("Trim 0:00 to 0:01")


def test_an_end_at_the_very_start_is_refused(win):
    land(win, "b.mp4")
    press(win, K.Key_BracketRight)
    assert win._ranges == {} and flashed(win) == "A trim can't end at the very start of the video"


@pytest.mark.parametrize("second, left", [((1500, None), (1500, None)), ((None, 300), (None, 300))])
def test_a_bound_past_the_other_begins_a_new_range(ranged, second, left):
    set_range(ranged, *second)
    assert bounds(ranged) == left


def test_a_held_bracket_sets_one_bound(ranged):
    seek(ranged, 800)
    press(ranged, K.Key_BracketLeft, repeat=True)
    press(ranged, K.Key_BracketRight, repeat=True)
    assert bounds(ranged) == (500, 1200)


def test_brackets_do_nothing_on_a_photo_or_in_the_grid(win):
    for key in (K.Key_BracketLeft, K.Key_BracketRight, K.Key_Backslash):
        press(win, key)
    win._enter_grid(0)
    win._grid_panels[0].set_selection(1)
    press(win, K.Key_BracketLeft)
    assert win._ranges == {} and win._player is None


def test_play_loops_inside_the_range(ranged):
    seek(ranged, 0)
    seen = []
    ranged._player.clock.connect(lambda ms, _: seen.append(ms))
    press(ranged, K.Key_Semicolon)
    idle(2.0)
    assert playing(ranged) and seen and max(seen) < 1300   # a frame's time is its middle
    assert sum(b < a for a, b in zip(seen, seen[1:])) >= 1


def test_a_range_is_there_again_after_other_photos(ranged):
    press(ranged, K.Key_K)
    press(ranged, K.Key_J)
    assert shown(ranged) == "b.mp4" and ranged._img_panels[0]._clip_range == (500, 1200)
    press(ranged, K.Key_Semicolon)
    assert ranged._player._range == (500, 1200)


def test_a_range_goes_along_with_a_rename_and_its_undo(ranged, files):
    ranged._rename_photo(files / "b.mp4", "new.mp4")
    assert bounds(ranged, "new.mp4") == (500, 1200) and bounds(ranged) == (None, None)
    assert ranged._img_panels[0]._clip_range == (500, 1200)
    ranged._undo()
    assert finished(ranged) and bounds(ranged) == (500, 1200)


def test_a_range_set_on_a_file_written_over_is_gone(ranged, files):
    save_clip(files / "b.mp4", "silent")
    ranged._refresh_panel(0)
    assert bounds(ranged) == (None, None) and ranged._img_panels[0]._clip_range is None


def test_moving_a_file_ends_its_range_also_when_the_move_is_undone(ranged, files, tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    ranged._toggle_selection(Mark.SELECT_A)
    ranged._execute_file_op(dest, "move", Mark.SELECT_A)
    assert finished(ranged) and not (files / "b.mp4").exists()
    ranged._undo()
    assert finished(ranged) and (files / "b.mp4").exists() and ranged._ranges == {}


def test_trashing_a_file_ends_its_range(ranged, files, trash):
    ranged._toggle_delete()
    ranged._confirm_delete()
    assert finished(ranged) and not (files / "b.mp4").exists() and ranged._ranges == {}


def test_the_range_works_in_preview_mode(win):
    win._enter_grid(0)
    win._enter_preview_mode()
    win._grid_panels[0].set_selection(1)
    assert shown(win, 1) == "b.mp4"
    set_range(win, 500, 1200)
    assert bounds(win) == (500, 1200) and win._img_panels[1]._clip_range == (500, 1200)
    press(win, K.Key_S, CTRL)
    assert win._trim_prompt.is_up()


# ── a start on a keyframe ─────────────────────────────────────────────────────

@pytest.fixture
def snap(win, files, monkeypatch):
    """b.mp4 as an mkv by name, and a keyframe look-up that waits for its cue."""
    os.rename(files / "b.mp4", files / "b.mkv")
    win._files_left([files / "b.mp4"])
    win._files_arrived([files / "b.mkv"])
    land(win, "b.mkv")
    cue = threading.Event()

    def snap_start(path, ms, cancel=None):
        end = time.monotonic() + 5
        while not cue.wait(0.005) and time.monotonic() < end:
            if cancel is not None and cancel.is_set():
                raise TrimError("canceled")
        return 400

    monkeypatch.setattr(trim, "snap_start", snap_start)
    yield cue
    cue.set()


def test_a_start_in_an_mkv_moves_to_the_keyframe_and_says_so(win, snap):
    snap.set()
    set_range(win, 900, None)
    assert wait_for(lambda: bounds(win, "b.mkv") == (400, None))
    assert "(starts on a keyframe)" in flashed(win)


@pytest.mark.parametrize("meanwhile", ["left", "cleared"])
def test_a_late_keyframe_is_dropped(win, snap, meanwhile):
    set_range(win, 900, None)
    press(win, K.Key_K if meanwhile == "left" else K.Key_Backslash)
    snap.set()
    idle(0.2)
    assert win._ranges == {}


def test_a_keyframe_of_a_file_written_over_since_is_not_taken(win, files, snap):
    set_range(win, 900, None)
    save_clip(files / "b.mkv", "silent")
    snap.set()
    assert wait_for(lambda: flashed(win) == "Trim failed: the video changed")
    assert win._ranges == {}


def test_a_new_start_ends_the_look_up_before_it(win, snap, monkeypatch):
    stops = []

    def look(path, ms, cancel=None):
        stops.append(cancel)
        return snap_start(path, ms, cancel)

    snap_start = trim.snap_start
    monkeypatch.setattr(trim, "snap_start", look)
    set_range(win, 900, None)
    assert wait_for(lambda: len(stops) == 1)
    set_range(win, 1000, None)
    assert wait_for(lambda: len(stops) == 2)
    assert stops[0].is_set() and not stops[1].is_set()
    press(win, K.Key_Backslash)
    assert stops[1].is_set()


def test_a_save_waits_for_the_keyframe(win, snap):
    set_range(win, None, 1200)
    set_range(win, 900, None)
    press(win, K.Key_S, CTRL)
    assert not win._trim_prompt.is_up() and "keyframe" in flashed(win)


def test_a_look_up_that_fails_says_why(win, snap, monkeypatch):
    def fail(*_, **__):
        raise TrimError("ffprobe is not installed")
    monkeypatch.setattr(trim, "snap_start", fail)
    set_range(win, 900, None)
    assert wait_for(lambda: flashed(win) == "Trim failed: ffprobe is not installed")
    assert win._ranges == {}


# ── Ctrl+S ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("where", ["photo", "grid", "browser"])
def test_ctrl_s_does_nothing_without_a_video_in_view(ranged, where):
    if where == "photo":
        land(ranged, "a.jpg")
    elif where == "grid":
        ranged._enter_grid(0)
    else:
        ranged._open_overlay("open")
    key, message = ranged.state.sort_key, flashed(ranged)
    press(ranged, K.Key_S, CTRL)
    assert ranged.state.sort_key is key and flashed(ranged) == message
    assert not ranged._trim_prompt.is_up()


def test_ctrl_s_without_a_range_says_how_to_set_one(win):
    land(win, "b.mp4")
    press(win, K.Key_S, CTRL)
    assert "[ and ]" in flashed(win) and not win._trim_prompt.is_up()


def test_the_prompt_pauses_and_escape_saves_nothing(ranged, cut):
    press(ranged, K.Key_Semicolon)
    press(ranged, K.Key_S, CTRL)
    assert not playing(ranged)
    press(ranged, K.Key_Escape)
    assert cut.calls == [] and bounds(ranged) == (500, 1200) and not ranged._ops_busy


def test_a_file_written_over_under_the_prompt_is_not_cut(ranged, files, cut):
    press(ranged, K.Key_S, CTRL)
    save_clip(files / "b.mp4", "silent")
    press(ranged, K.Key_Return)
    assert cut.calls == [] and flashed(ranged) == "Trim failed: the video changed"


def test_another_folder_takes_the_prompt_down(ranged, tmp_path):
    press(ranged, K.Key_S, CTRL)
    ranged.load_path(tmp_path)
    assert not ranged._trim_prompt.is_up()


def test_a_saved_clip_joins_the_list_beside_its_original(ranged, files, cut):
    save(ranged)
    assert ranged._ops_busy and "Trimming b.mp4" in flashed(ranged)
    press(ranged, K.Key_Semicolon)
    assert playing(ranged)   # the player goes on
    cut.go(ranged)
    assert cut.calls == [("b.mp4", 500, 1202)]
    listed = names(ranged.state)
    assert listed.count("b_trim.mp4") == 1
    assert abs(listed.index("b_trim.mp4") - listed.index("b.mp4")) == 1
    assert shown(ranged) == "b.mp4" and playing(ranged)
    assert flashed(ranged) == "Saved b_trim.mp4  ·  Ctrl+U undoes it"
    assert bounds(ranged) == (None, None) and ranged.state.marked() == []


def test_a_range_changed_during_the_cut_stays(ranged, cut):
    save(ranged)
    set_range(ranged, None, 1500)
    cut.go(ranged)
    assert bounds(ranged) == (500, 1500)


def test_nothing_else_touches_the_files_during_a_cut(ranged, files, cut):
    save(ranged)
    before = (files / "b.mp4").read_bytes()
    for key, mods in ((K.Key_S, CTRL), (K.Key_R, SHIFT), (K.Key_U, CTRL), (K.Key_D, CTRL), (K.Key_F2, None)):
        ranged._flash("")
        press(ranged, key, *([mods] if mods else []))
        assert flashed(ranged) == "A file operation is still running."
    cut.go(ranged)
    assert len(cut.calls) == 1 and (files / "b.mp4").read_bytes() == before


def test_a_failed_cut_says_why_and_keeps_the_range(ranged, cut):
    cut.error = TrimError("the disk is full")
    save(ranged, K.Key_D)
    cut.go(ranged)
    assert flashed(ranged) == "Trim failed: the disk is full"
    assert bounds(ranged) == (500, 1200) and ranged.state.marked() == []
    assert ranged._history.peek_undo() is None


# ── the mark on the original ──────────────────────────────────────────────────

def test_the_mark_comes_with_the_clip_and_goes_with_its_undo(ranged, files, cut, trash, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    save(ranged, K.Key_D)
    assert ranged.state.marked() == []
    cut.go(ranged)
    assert ranged.state.marked() == [files / "b.mp4"]
    assert "the original is marked for deletion" in flashed(ranged)
    ranged._save_session()
    assert session.saved(files)["b.mp4"][0] == "x"
    ranged._undo()
    assert finished(ranged) and ranged.state.marked() == []
    ranged._save_session()
    assert "b.mp4" not in session.saved(files)
    cut.cue.set()
    ranged._redo()
    assert finished(ranged) and ranged.state.marked() == [files / "b.mp4"]


def test_a_mark_from_before_stays_after_the_undo(ranged, files, cut, trash):
    ranged._toggle_delete()
    save(ranged, K.Key_D)
    cut.go(ranged)
    ranged._undo()
    assert finished(ranged) and ranged.state.marked() == [files / "b.mp4"]


def test_keeping_a_marked_original_takes_the_mark_off(ranged, files, cut, trash, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    b = files / "b.mp4"
    ranged._toggle_delete()
    ranged._save_session()
    save(ranged)
    assert ranged.state.marked() == [b]   # until there is a clip
    cut.go(ranged)
    assert ranged.state.marked() == [] and session.saved(files) == {}
    assert "the original is no longer marked for deletion" in flashed(ranged)
    ranged._undo()
    assert finished(ranged) and ranged.state.marked() == [b]
    assert "the original is marked for deletion again" in flashed(ranged)
    ranged._redo()
    assert finished(ranged) and ranged.state.marked() == []


def test_a_kept_originals_mark_comes_back_in_a_folder_left_since(ranged, files, tmp_path, cut, trash, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    other = tmp_path / "other"
    other.mkdir()
    ranged._toggle_delete()
    ranged._toggle_selection(Mark.SELECT_B)
    save(ranged)
    cut.go(ranged)
    ranged.load_path(other)
    assert session.saved(files)["b.mp4"][0] == "B"
    ranged._undo()
    assert finished(ranged) and session.saved(files)["b.mp4"][0] == "xB"
    ranged.load_path(files)
    assert ranged.state.marked() == [files / "b.mp4"]


def test_keeping_works_on_a_video_hidden_since(ranged, files, cut, trash, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    ranged._toggle_delete()
    save(ranged)
    cut.go(ranged)
    ranged._undo()
    assert finished(ranged)
    ranged._toggle_videos()
    ranged._redo()
    assert finished(ranged) and "no longer marked" in flashed(ranged)
    ranged._toggle_videos()
    assert ranged.state.marked() == []


@pytest.mark.parametrize("change", ["written over", "gone"])
def test_an_original_changed_during_the_cut_gets_no_mark(ranged, files, cut, change):
    save(ranged, K.Key_D)
    assert wait_for(lambda: cut.calls)
    held = files / "b.mp4"
    if change == "gone":   # the cut had it open, and goes on
        cut.made = Path(shutil.copyfile(held, files / "b_trim.mp4"))
        held.unlink()
    else:
        save_clip(held, "silent")
    cut.go(ranged)
    said = "is gone" if change == "gone" else "changed"
    assert f"Saved b_trim.mp4, the original {said} and is not marked" in flashed(ranged)
    assert ranged.state.marked() == [] and ranged._history.peek_undo().before is None


def test_a_clip_gone_at_once_marks_nothing(ranged, files, monkeypatch):
    monkeypatch.setattr(trim, "cut", lambda *_, **__: files / "b_trim.mp4")
    save(ranged, K.Key_D)
    assert finished(ranged) and flashed(ranged) == "Trim failed: the clip is gone, the original is not marked"
    assert ranged.state.marked() == [] and ranged._history.peek_undo() is None
    assert bounds(ranged) == (500, 1200) and "b_trim.mp4" not in names(ranged.state)


def test_a_clip_takes_no_flags_from_a_file_that_had_its_name(ranged, files, cut):
    old = save_clip(files / "b_trim.mp4", "silent")
    ranged._files_arrived([old])
    ranged.state.toggle_delete(old)
    ranged.state.toggle_select(old, Mark.SELECT_A)
    save(ranged)
    old.unlink()
    cut.go(ranged)
    assert old.exists() and names(ranged.state).count("b_trim.mp4") == 1
    assert ranged.state.marked() == [] and old not in ranged.state.selections


def test_an_undo_leaves_the_mark_of_a_closed_folder(ranged, files, cut, trash, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    tree = AppState.from_directory(files.parent, True)
    tree.toggle_delete(files / "b.mp4")
    session.save(tree)
    save(ranged, K.Key_D)
    cut.go(ranged)
    ranged._save_session()
    ranged._undo()
    assert finished(ranged)
    ranged._save_session()
    assert session.saved(files) == {}
    assert session.saved(files.parent, True)[f"{files.name}/b.mp4"][0] == "x"
    session.forget(files.parent, True)


def test_an_undo_leaves_a_mark_the_save_did_not_set(ranged, files, tmp_path, cut, trash, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    other = tmp_path / "other"
    other.mkdir()
    save(ranged, K.Key_D)
    ranged.load_path(other)
    cut.go(ranged)
    ranged.load_path(files)
    ranged.state.toggle_delete(files / "b.mp4")
    ranged._undo()
    assert finished(ranged) and ranged.state.marked() == [files / "b.mp4"]


@pytest.mark.parametrize("beside", ["the same folder", "a tree"])
def test_every_open_folder_drops_the_mark_of_a_kept_original(open_window, files, cut, trash, monkeypatch, beside):
    monkeypatch.setattr(settings, "muted", True)
    w = open_window(files)
    w._set_mode(2)
    if beside == "a tree":
        w._load_into(1, files.parent, recursive=True)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    w._set_active(0)
    land(w, "b.mp4")
    w._toggle_delete()
    set_range(w, 500, 1200)
    save(w)
    cut.go(w)
    assert [w.state_for(slot).marked() for slot in (0, 1)] == [[], []]
    w._undo()
    assert finished(w) and [w.state_for(slot).marked() for slot in (0, 1)] == [[files / "b.mp4"]] * 2


@pytest.mark.parametrize("beside", ["the same folder", "a tree"])
def test_every_open_folder_gets_the_clip_and_the_mark(open_window, files, cut, trash, monkeypatch, beside):
    monkeypatch.setattr(settings, "muted", True)
    w = open_window(files)
    w._set_mode(2)
    if beside == "a tree":
        w._load_into(1, files.parent, recursive=True)
        assert w.state_for(1) is not w.state_for(0)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    w._set_active(0)
    land(w, "b.mp4")
    set_range(w, 500, 1200)
    on = w._current_path(1)
    save(w, K.Key_D)
    cut.go(w)
    for slot in (0, 1):
        st = w.state_for(slot)
        assert names(st).count("b_trim.mp4") == 1 and st.marked() == [files / "b.mp4"]
    assert w._current_path(1) == on and shown(w, 0) == "b.mp4"
    w._undo()
    assert finished(w)
    for slot in (0, 1):
        assert "b_trim.mp4" not in names(w.state_for(slot)) and w.state_for(slot).marked() == []


# ── meanwhile ─────────────────────────────────────────────────────────────────

def test_a_cut_that_ends_in_another_folder_says_so(ranged, files, tmp_path, cut, trash):
    other = tmp_path / "other"
    other.mkdir()
    save_photo(scene(1), other / "z.jpg")
    save(ranged, K.Key_D)
    ranged.load_path(other)
    cut.go(ranged)
    assert names(ranged.state) == ["z.jpg"] and shown(ranged) == "z.jpg"
    assert "in the previous folder, the original is not marked" in flashed(ranged)
    ranged._undo()
    assert finished(ranged) and not (files / "b_trim.mp4").exists() and names(ranged.state) == ["z.jpg"]


def test_an_undo_from_another_folder_takes_the_saved_mark_back(ranged, files, tmp_path, cut, trash, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    other = tmp_path / "other"
    other.mkdir()
    save(ranged, K.Key_D)
    cut.go(ranged)
    ranged.load_path(other)
    assert session.saved(files)["b.mp4"][0] == "x"
    ranged._undo()
    assert finished(ranged) and "b.mp4" not in session.saved(files)
    ranged.load_path(files)
    assert ranged.state.marked() == [] and "b_trim.mp4" not in names(ranged.state)


def test_a_folder_opened_again_during_the_cut_lists_the_clip_once(ranged, files, tmp_path, cut):
    save(ranged)
    ranged.load_path(tmp_path)
    cut.cue.set()
    time.sleep(0.2)   # written, not yet heard of
    ranged.load_path(files)
    assert finished(ranged) and names(ranged.state).count("b_trim.mp4") == 1


@pytest.mark.parametrize("view", ["next photo", "grid", "preview", "focus"])
def test_a_clip_landing_leaves_the_view_where_it_is(ranged, cut, view):
    save(ranged)
    if view == "next photo":
        land(ranged, "e.jpg")
    elif view == "focus":
        land(ranged, "c.jpg")
        ranged._toggle_selection(Mark.SELECT_A)
        ranged._toggle_focus()
    else:
        ranged._enter_grid(0)
        ranged._grid_panels[0].set_selection(3)
        if view == "preview":
            ranged._enter_preview_mode()
    on = ranged._current_path(ranged.active_panel)
    cut.go(ranged)
    assert ranged._current_path(ranged.active_panel) == on
    if view == "focus":
        assert "b_trim.mp4" not in names(ranged.state)
        ranged._exit_focus()
    assert names(ranged.state).count("b_trim.mp4") == 1
    if view == "preview":
        assert shown(ranged, 1) == on.name


@pytest.mark.parametrize("gone", ["trashed", "renamed", "replaced"])
def test_a_trim_whose_clip_is_gone_leaves_the_history(ranged, files, cut, trash, monkeypatch, gone):
    monkeypatch.setattr(settings, "persist_marks", True)
    ranged._rename_photo(files / "a.jpg", "first.jpg")
    save(ranged, K.Key_D)
    cut.go(ranged)
    ranged._save_session()
    clip = files / "b_trim.mp4"
    if gone == "renamed":
        os.rename(clip, files / "mine.mp4")
    else:
        clip.unlink()
    if gone == "replaced":
        save_clip(clip, "silent")
    ranged._undo()
    why = "another file has that name now" if gone == "replaced" else "the clip is gone"
    assert finished(ranged) and not os.listdir(trash) and flashed(ranged) == (
        f"Trim not undone — {why}, the original is no longer marked for deletion.")
    assert ranged.state.marked() == [] and session.saved(files) == {}
    assert clip.exists() is (gone == "replaced")
    assert ranged._history.peek_redo() is None and ranged._history.peek_undo().kind == "rename"


def test_a_clip_with_the_same_size_and_time_is_still_another_file(ranged, files, cut, trash):
    save(ranged)
    cut.go(ranged)
    clip = files / "b_trim.mp4"
    st, data = clip.stat(), bytearray(clip.read_bytes())
    data[-1] ^= 1
    clip.write_bytes(data)
    os.utime(clip, ns=(st.st_atime_ns, st.st_mtime_ns))
    ranged._undo()
    assert finished(ranged) and clip.exists() and ranged._history.peek_undo() is None


def test_what_came_after_a_trim_goes_with_its_record(ranged, files, cut, trash, fake_turn):
    save(ranged)
    cut.go(ranged)
    clip = files / "b_trim.mp4"
    land(ranged, clip.name)
    press(ranged, K.Key_R, SHIFT)
    assert finished(ranged)
    ranged._undo()
    assert finished(ranged)
    save_clip(clip, "silent")
    ranged._undo()
    assert finished(ranged)
    fake_turn.clear()
    ranged._redo()
    assert finished(ranged) and fake_turn == [] and flashed(ranged) == "Nothing to redo."


def test_a_clip_that_can_not_be_trashed_keeps_its_undo(ranged, files, cut, monkeypatch):
    def refuse(_):
        raise OSError("read-only")
    monkeypatch.setattr("photocull.history.send2trash", refuse)
    save(ranged, K.Key_D)
    cut.go(ranged)
    ranged._undo()
    assert finished(ranged) and flashed(ranged) == "Trim not undone — read-only."
    assert ranged._history.peek_undo().kind == "trim" and ranged.state.marked() == [files / "b.mp4"]


def test_a_clip_on_a_card_pulled_out_keeps_its_undo(ranged, files, cut, trash):
    save(ranged)
    cut.go(ranged)
    away = files.rename(files.with_name("away"))
    ranged._undo()
    assert finished(ranged) and ranged._history.peek_undo().kind == "trim"
    away.rename(files)
    ranged._undo()
    assert finished(ranged) and not (files / "b_trim.mp4").exists()


@pytest.mark.parametrize("edit", ["turn", "rename", "move"])
def test_a_trim_is_undone_after_the_apps_own_edits_of_its_clip(ranged, files, tmp_path, cut, trash, fake_turn,
                                                               monkeypatch, edit):
    save(ranged)
    cut.go(ranged)
    clip, dest = files / "b_trim.mp4", tmp_path / "dest"
    dest.mkdir()
    land(ranged, clip.name)
    if edit != "turn":
        if edit == "rename":
            ranged._rename_photo(clip, "x.mp4")
        else:
            put = shutil.move

            def rounding(src, dst):   # as another drive's clock does
                put(src, dst)
                os.utime(dst, (os.stat(dst).st_mtime + 2,) * 2)

            monkeypatch.setattr("photocull.browser.shutil.move", rounding)
            ranged._toggle_selection(Mark.SELECT_A)
            ranged._execute_file_op(dest, "move", Mark.SELECT_A)
            assert finished(ranged) and (dest / clip.name).exists()
            ranged.load_path(dest)
            land(ranged, clip.name)
    press(ranged, K.Key_R, SHIFT)
    assert finished(ranged) and len(fake_turn) == 1
    ranged._undo()   # the turn
    assert finished(ranged)
    ranged._redo()
    assert finished(ranged)
    ranged._undo()
    assert finished(ranged) and len(fake_turn) == 4
    if edit != "turn":
        ranged._undo()
        assert finished(ranged) and clip.exists()
    assert ranged._history.peek_undo().kind == "trim"
    ranged._undo()
    assert finished(ranged) and not clip.exists() and flashed(ranged) == "Undid trim: b_trim.mp4 trashed."


def test_redo_takes_the_name_it_gets(ranged, files, cut, trash):
    save(ranged)
    cut.go(ranged)
    ranged._undo()
    assert finished(ranged)
    save_clip(files / "b_trim.mp4", "silent")
    ranged._redo()
    assert finished(ranged) and "b_trim_2.mp4" in names(ranged.state)
    ranged._undo()
    assert finished(ranged) and (files / "b_trim.mp4").exists() and not (files / "b_trim_2.mp4").exists()


def test_what_is_redone_after_a_trim_follows_its_new_name(ranged, files, cut, trash, fake_turn):
    save(ranged)
    cut.go(ranged)
    set_range(ranged, 300, 900)
    save(ranged)
    cut.go(ranged)
    land(ranged, "b_trim_2.mp4")
    press(ranged, K.Key_R, SHIFT)
    assert finished(ranged)
    land(ranged, "b_trim.mp4")
    press(ranged, K.Key_R, SHIFT)
    assert finished(ranged)
    ranged._rename_photo(files / "b_trim.mp4", "x.mp4")
    for _ in range(5):
        ranged._undo()
        assert finished(ranged)
    assert not list(files.glob("*_trim*"))
    other = save_clip(files / "b_trim.mp4", "silent")
    before = other.read_bytes()
    fake_turn.clear()
    for _ in range(5):
        ranged._redo()
        assert finished(ranged)
    # The first is b_trim_2 now and the second b_trim_3
    assert fake_turn == [("b_trim_3.mp4", 90), ("b_trim_2.mp4", 90)]
    assert (files / "x.mp4").exists() and not (files / "b_trim_2.mp4").exists()
    assert other.read_bytes() == before


def test_a_failed_redo_can_be_tried_again(ranged, cut, trash):
    save(ranged)
    cut.go(ranged)
    ranged._undo()
    assert finished(ranged)
    cut.error = TrimError("the video is gone")
    ranged._redo()
    assert finished(ranged) and flashed(ranged) == "Trim failed: the video is gone"
    assert ranged._history.peek_redo().kind == "trim" and ranged._history.peek_undo() is None


def test_videos_hidden_since_keep_out_of_a_replay(ranged, files, cut, trash, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    save(ranged, K.Key_D)
    cut.go(ranged)
    ranged._toggle_videos()
    ranged._undo()
    assert finished(ranged) and not (files / "b_trim.mp4").exists()
    ranged._redo()
    assert finished(ranged) and names(ranged.state) == ["a.jpg", "c.jpg", "e.jpg"]
    ranged._toggle_videos()
    assert "b_trim.mp4" in names(ranged.state) and ranged.state.marked() == [files / "b.mp4"]
    ranged._toggle_videos()
    ranged._undo()
    assert finished(ranged)
    ranged._toggle_videos()
    assert "b_trim.mp4" not in names(ranged.state) and ranged.state.marked() == []


def test_a_quit_ends_the_cut(ranged, files, cut):
    save(ranged)
    before = sorted(os.listdir(files))
    began = time.monotonic()
    assert ranged.close() and time.monotonic() - began < 2
    assert sorted(os.listdir(files)) == before and not ranged._ops_busy


# ── a quit while something runs ───────────────────────────────────────────────

def test_a_quit_right_after_an_undo_keeps_the_original(ranged, files, cut, trash, quit_box):
    quit_box.answer = "Yes"
    save(ranged, K.Key_D)
    cut.go(ranged)
    ranged._undo()
    assert ranged.close() and quit_box.asked == []   # its mark came off before the marks were read
    assert (files / "b.mp4").exists() and os.listdir(trash) == ["0-b_trim.mp4"]


def test_a_quit_right_after_the_undo_of_a_move_asks_about_its_mark(win, files, tmp_path, trash, quit_box):
    quit_box.answer = "Yes"
    dest = tmp_path / "dest"
    dest.mkdir()
    win._toggle_delete()
    win._toggle_selection(Mark.SELECT_A)
    win._execute_file_op(dest, "move", Mark.SELECT_A)
    assert finished(win) and win.state.marked() == []
    win._undo()
    assert win.close() and len(quit_box.asked) == 1
    assert os.listdir(trash) == ["0-a.jpg"] and not (files / "a.jpg").exists()


@pytest.mark.parametrize("op", ["move", "trash"])
def test_a_quit_during_a_move_or_trash_asks_about_none_of_it(win, files, tmp_path, trash, quit_box, monkeypatch, op):
    monkeypatch.setattr(settings, "persist_marks", True)
    dest = tmp_path / "dest"
    dest.mkdir()
    win._toggle_delete()
    win._save_session()
    if op == "move":
        win._toggle_selection(Mark.SELECT_A)
        win._execute_file_op(dest, "move", Mark.SELECT_A)
    else:
        win._confirm_delete()
    assert win.close() and quit_box.asked == [] and not (files / "a.jpg").exists()
    assert (dest / "a.jpg").exists() is (op == "move") and session.saved(files) == {}


def test_a_quit_during_a_copy_spares_what_it_wrote_over_a_marked_file(win, files, tmp_path, trash, quit_box):
    quit_box.answer = "Yes"
    other = tmp_path / "other"
    other.mkdir()
    save_photo(scene(9), other / "a.jpg")
    win._set_mode(2)
    win._load_into(1, other)
    win.state_for(1).toggle_delete(other / "a.jpg")
    win._set_active(0)
    land(win, "a.jpg")
    win._toggle_selection(Mark.SELECT_A)
    win._execute_file_op(other, "copy", Mark.SELECT_A)
    assert win.close() and quit_box.asked == [] and not os.listdir(trash)
    assert (other / "a.jpg").read_bytes() == (files / "a.jpg").read_bytes()


@pytest.mark.parametrize("answer", ["Yes", "No"])
def test_a_mark_gone_under_the_quit_question_counts_and_a_new_one_is_kept(win, files, trash, quit_box, monkeypatch, answer):
    monkeypatch.setattr(settings, "persist_marks", True)
    quit_box.answer = answer
    win._toggle_delete()

    def change():
        win.state.toggle_delete(files / "a.jpg")
        win.state.toggle_delete(files / "c.jpg")

    quit_box.act = change
    assert win.close() and (files / "a.jpg").exists()
    assert (files / "c.jpg").exists()   # the question did not count it
    assert list(session.saved(files)) == ["c.jpg"]


def test_a_quit_ends_a_turn_and_a_canceled_one_goes_on(ranged, files, cut, quit_box, monkeypatch):
    def turn(path, degrees, cancel=None):
        assert cancel.wait(10)
        raise RotateError("canceled")

    b = files / "b.mp4"
    monkeypatch.setattr(window_module, "rotate_file", turn)
    ranged._toggle_delete()
    before = b.read_bytes()
    press(ranged, K.Key_R, SHIFT)
    began = time.monotonic()
    assert not ranged.close() and time.monotonic() - began < 2 and len(quit_box.asked) == 1
    assert b.read_bytes() == before and ranged._history.peek_undo() is None
    assert not ranged._ops_busy and bounds(ranged) == (500, 1200) and ranged.state.marked() == [b]
    cut.cue.set()
    save(ranged)
    assert finished(ranged) and flashed(ranged).startswith("Saved b_trim.mp4")


def test_a_quit_that_ends_the_undo_of_a_turn_keeps_its_record(ranged, fake_turn, quit_box, monkeypatch):
    ranged._toggle_delete()
    press(ranged, K.Key_R, SHIFT)
    assert finished(ranged)

    def turn(path, degrees, cancel=None):
        assert cancel.wait(10)
        raise RotateError("canceled")

    monkeypatch.setattr(window_module, "rotate_file", turn)
    ranged._undo()
    began = time.monotonic()
    assert not ranged.close() and time.monotonic() - began < 2
    assert ranged._history.peek_undo().kind == "rotate" and ranged._history.peek_redo() is None


def test_a_quit_ends_the_look_for_a_keyframe(win, snap, quit_box):
    win._toggle_delete()
    set_range(win, 900, None)
    assert not win.close() and win._snap is not None   # canceled, so it goes on
    quit_box.answer = "No"
    began = time.monotonic()
    assert win.close() and time.monotonic() - began < 2


# ── with ffmpeg ───────────────────────────────────────────────────────────────

@needs_ffmpeg
def test_a_real_trim_undo_and_redo(ranged, files, trash):
    save(ranged)
    assert finished(ranged) and flashed(ranged).startswith("Saved b_trim.mp4")
    clip = files / "b_trim.mp4"
    assert media.duration(clip) == pytest.approx(0.8, abs=0.01)   # 500 to 1200, that frame too
    assert "b_trim.mp4" in names(ranged.state) and parts(files) == []
    ranged._undo()
    assert finished(ranged) and not clip.exists() and "b_trim.mp4" not in names(ranged.state)
    ranged._redo()
    assert finished(ranged) and clip.exists() and names(ranged.state).count("b_trim.mp4") == 1


@needs_ffmpeg
def test_a_real_quit_leaves_nothing_behind(ranged, files):
    save(ranged)
    assert ranged.close()
    assert parts(files) == []


@needs_ffmpeg
def test_live_refresh_lists_the_clip_once(open_window, files, monkeypatch, trash):
    monkeypatch.setattr(settings, "live_refresh", True)
    monkeypatch.setattr(settings, "muted", True)
    monkeypatch.setattr(window_module, "RELIST_MS", 20)
    w = open_window(files)
    monkeypatch.setattr(w, "_ask", lambda *_: True)
    land(w, "b.mp4")
    set_range(w, 500, 1200)
    rewritten = []
    monkeypatch.setattr(w, "_files_rewritten", rewritten.append)
    save(w)
    assert finished(w)
    listed = names(w.state)
    idle(0.4)
    assert names(w.state) == listed and listed.count("b_trim.mp4") == 1 and shown(w) == "b.mp4"
    press(w, K.Key_R, SHIFT)
    assert finished(w)
    idle(0.4)
    assert names(w.state) == listed and rewritten == [] and bounds(w) == (None, None)


def test_without_ffmpeg_a_save_says_so(ranged, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    save(ranged)
    assert finished(ranged) and flashed(ranged) == "Trim failed: ffmpeg is not installed"
    assert bounds(ranged) == (500, 1200)


def test_without_qtmultimedia_a_bracket_says_what_is_missing(win, monkeypatch):
    monkeypatch.setattr(player_module, "_multimedia", lambda: None)
    land(win, "b.mp4")
    press(win, K.Key_BracketLeft)
    assert flashed(win) == "Playing videos needs qt6-multimedia" and win._ranges == {}
    press(win, K.Key_R, SHIFT)
    assert finished(win) and flashed(win).startswith("Rotated b.mp4")


@needs_ffmpeg
@pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere")
def test_a_read_only_folder_changes_nothing(ranged, files):
    files.chmod(0o555)
    try:
        save(ranged, K.Key_D)
        assert finished(ranged) and "no permission to write" in flashed(ranged)
        press(ranged, K.Key_R, SHIFT)
        assert finished(ranged) and flashed(ranged) == "Rotate failed: Permission denied"
    finally:
        files.chmod(0o755)
    assert bounds(ranged) == (500, 1200) and ranged.state.marked() == []


# ── turning ───────────────────────────────────────────────────────────────────

@pytest.fixture
def turn(monkeypatch):
    """The real turn, held until its cue."""
    real, cue = window_module.rotate_file, threading.Event()

    def held(path, degrees, cancel=None):
        assert cue.wait(10)
        real(path, degrees)   # past the point where a cancel still counts

    monkeypatch.setattr(window_module, "rotate_file", held)
    yield cue
    cue.set()


def test_a_turned_video_keeps_its_place_mark_and_range(ranged, files, monkeypatch):
    b = files / "b.mp4"
    ranged._toggle_delete()
    ranged._toggle_selection(Mark.SELECT_B)
    seek(ranged, 900)
    panel = ranged._img_panels[0]
    assert wait_for(lambda: panel._frame is not None and ranged._player._sent is None)
    press(ranged, K.Key_Semicolon)
    before, wide = names(ranged.state), panel._frame.width() > panel._frame.height()
    held, turn = [], window_module.rotate_file

    def look(path, *args, **kwargs):
        held.append(holds_open(path))   # here, as the turn itself opens it next
        turn(path, *args, **kwargs)

    monkeypatch.setattr(window_module, "rotate_file", look)
    press(ranged, K.Key_R, SHIFT)
    at = panel.clip_position
    assert not playing(ranged)
    assert finished(ranged) and held == [False] and flashed(ranged) == "Rotated b.mp4 90 CW  ·  Ctrl+U undoes it"
    assert (media.head(b).width > media.head(b).height) is not wide
    assert panel.clip_position == at and (panel._frame.width() > panel._frame.height()) is not wide
    assert names(ranged.state) == before and ranged.state.marked() == [b]
    assert ranged.state.selections[b] is Mark.SELECT_B and bounds(ranged) == (500, 1200)
    assert panel._clip_range == (500, 1200)
    press(ranged, K.Key_Period)
    assert ranged._player.path == b and at <= ranged._player.position <= at + 200
    ranged._undo()
    assert finished(ranged) and (media.head(b).width > media.head(b).height) is wide
    ranged._redo()
    assert finished(ranged) and (media.head(b).width > media.head(b).height) is not wide
    assert bounds(ranged) == (500, 1200)


@pytest.mark.skipif(not video.available(), reason="needs ffmpeg")
def test_the_still_and_thumbnail_of_a_turned_video_turn_too(win, files):
    b = files / "b.mp4"
    land(win, "b.mp4")
    assert wait_for(lambda: win.loader.get_full(b) is not None)
    wide = win.loader.get_full(b).width() > win.loader.get_full(b).height()
    press(win, K.Key_R, SHIFT)
    assert finished(win)
    assert wait_for(lambda: win.loader.get_full(b) is not None and win.loader.get_thumbnail(b) is not None)
    for picture in (win.loader.get_full(b), win.loader.get_thumbnail(b), win._img_panels[0]._pixmap):
        assert (picture.width() > picture.height()) is not wide


def test_a_held_r_turns_a_video_once(win, files):
    land(win, "b.mp4")
    press(win, K.Key_R, SHIFT)
    for _ in range(5):
        press(win, K.Key_R, SHIFT, repeat=True)
        assert finished(win)
    assert len(win._history._undo) == 1


def test_a_failed_turn_changes_nothing(ranged, files, monkeypatch):
    def fail(*_, **__):
        raise RotateError("not enough disk space")
    monkeypatch.setattr(window_module, "rotate_file", fail)
    seek(ranged, 900)
    press(ranged, K.Key_R, SHIFT)
    assert finished(ranged) and flashed(ranged) == "Rotate failed: not enough disk space"
    assert ranged._img_panels[0].clip_position == 900 and bounds(ranged) == (500, 1200)
    assert ranged._history.peek_undo() is None


@pytest.mark.parametrize("left", ["the folder", "the window"])
def test_a_mark_outlives_a_turn_that_ends_after(ranged, files, tmp_path, turn, monkeypatch, left):
    monkeypatch.setattr(settings, "persist_marks", True)
    ranged._toggle_delete()
    ranged._save_session()
    press(ranged, K.Key_R, SHIFT)
    if left == "the folder":
        ranged.load_path(tmp_path)
        turn.set()
        assert finished(ranged)
    else:
        monkeypatch.setattr(window_module.QMessageBox, "exec", lambda box: None)
        monkeypatch.setattr(window_module.QMessageBox, "clickedButton", lambda box: box.buttons()[1])
        threading.Timer(0.2, turn.set).start()
        ranged.close()
    assert parts(files) == []
    assert session.saved(files)["b.mp4"][:3] == ["x", *session._stat(files / "b.mp4")]


def test_a_video_turned_from_the_grid(win, files):
    win._enter_grid(0)
    win._grid_panels[0].set_selection(1)
    press(win, K.Key_R, SHIFT)
    assert finished(win) and win._history.peek_undo().items[0].src == files / "b.mp4"
    assert win._slot_mode[0] == "grid" and win._grid_panels[0].selection == 1


def test_a_panel_that_moved_on_during_a_turn_is_left_alone(ranged, turn):
    press(ranged, K.Key_R, SHIFT)
    land(ranged, "c.jpg")
    turn.set()
    assert finished(ranged) and shown(ranged) == "c.jpg" and not ranged._img_panels[0].is_clip


@needs_ffmpeg
def test_the_info_rows_of_a_turned_video_follow(ranged):
    ranged.show()
    ranged._show_image_info()
    rows = lambda: dict(ranged._clip_rows.get(ranged._current_path(0), (None, ()))[1]).get("Dimensions")
    assert wait_for(rows)
    was = rows()
    press(ranged, K.Key_R, SHIFT)
    assert finished(ranged) and wait_for(lambda: rows() not in (None, was))


@needs_ffmpeg
def test_a_real_mkv_is_cut_from_its_keyframe_and_turned(win, files):
    trim.run(["ffmpeg", "-v", "error", "-i", str(files / "d.mp4"), "-c", "copy", str(files / "f.mkv")], 30)
    win._files_arrived([files / "f.mkv"])
    land(win, "f.mkv")
    set_range(win, 900, None)
    assert wait_for(lambda: bounds(win, "f.mkv")[0] is not None)
    first = bounds(win, "f.mkv")[0]
    assert first <= 900
    set_range(win, None, 1500)
    save(win)
    assert finished(win) and "f_trim.mkv" in names(win.state), flashed(win)
    set_range(win, None, 1500)
    press(win, K.Key_R, SHIFT)
    assert finished(win) and flashed(win).startswith("Rotated f.mkv")
    assert bounds(win, "f.mkv") == (None, 1500) and win._img_panels[0].clip_position == 1500
    assert win._img_panels[0].clip_duration > 1500
