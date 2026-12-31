"""Trimming with the mouse: the track with its sound, its two handles and
buttons, what may end a drag, and the save question's rows. Real clips in a
real window; the sound is a stand-in unless a test says so."""

import os
import threading

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QThreadPool
from PyQt6.QtGui import QColor, QImage, QMouseEvent, QPainter
from PyQt6.QtWidgets import QApplication

from photocull import clip_track, player as player_module, theme, trim, waveform, window as window_module
from photocull.clip_track import CLEAR, END, SAVE, SEEK, START, View
from photocull.image_panel import ImagePanel, name_band
from photocull.state import AppState
from photocull.trim import TrimError

from conftest import save_clip
from test_clip_window import (  # noqa: F401  (fixtures)
    CTRL, K, SHIFT, files, flashed, idle, land, playing, press, shown, wait_for, win,
)
from test_trim_window import (  # noqa: F401  (fixtures)
    bounds, cut, finished, needs_ffmpeg, save, seek, set_range, snap, trash,
)

pytestmark = pytest.mark.skipif(not player_module.available(), reason="needs QtMultimedia")

LEFT, NO_BUTTON = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
LOUD = bytes([255] * 100)


@pytest.fixture(autouse=True)
def heard(monkeypatch):
    """waveform.peaks' stand-in. It answers at once unless `cue` is cleared."""
    class Heard:
        def __init__(self):
            self.calls, self.stops, self.answer, self.cue = [], [], LOUD, threading.Event()
            self.cue.set()

        def __call__(self, path, cancel=None):
            self.calls.append(path.name)
            self.stops.append(cancel)
            while not self.cue.wait(0.005):
                if cancel.is_set():
                    raise TrimError("canceled")
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    stand_in = Heard()
    monkeypatch.setattr(waveform, "peaks", stand_in)
    yield stand_in
    stand_in.cue.set()


@pytest.fixture
def panel(win):
    """b.mp4, 2 s at 10 fps, opened and paused at 1 s."""
    win.resize(1366, 768)
    win.show()
    land(win, "b.mp4")
    return opened(win)


def opened(win, slot: int = 0):
    win._on_clip(lambda player: player.seek(1000))
    panel = win._img_panels[slot]
    assert wait_for(lambda: panel._frame is not None and win._player.settled)
    return panel


def mouse(widget, kind: str, pos, held: bool = True) -> None:
    pos = QPointF(pos)
    act, button, buttons = {
        "press": (QEvent.Type.MouseButtonPress, LEFT, LEFT),
        "double": (QEvent.Type.MouseButtonDblClick, LEFT, LEFT),
        "move": (QEvent.Type.MouseMove, NO_BUTTON, LEFT if held else NO_BUTTON),
        "release": (QEvent.Type.MouseButtonRelease, LEFT, NO_BUTTON),
    }[kind]
    QApplication.sendEvent(widget, QMouseEvent(act, pos, QPointF(widget.mapToGlobal(pos)), button, buttons,
                                               Qt.KeyboardModifier.NoModifier))


def click(widget, pos) -> None:
    mouse(widget, "press", pos)
    mouse(widget, "release", pos)


def hover(widget, pos) -> None:
    mouse(widget, "move", pos, held=False)


def grip(panel, part: str) -> QPointF:
    return clip_track._grips(panel._bar_geometry(), panel._view())[part == END].center()


def on_track(panel, ms: int) -> QPointF:
    bar = panel._bar_geometry()
    return QPointF(bar.x_at(ms / panel.clip_duration), bar.line.center().y())


def pull(panel, part: str, ms: int) -> QPointF:
    """Press a handle and drag it to `ms`. The button stays down."""
    begin = grip(panel, part)
    mouse(panel, "press", begin)
    by = on_track(panel, ms).x() - clip_track.grab_x(panel._bar_geometry(), panel._view(), part)
    end = QPointF(begin.x() + by, begin.y())
    mouse(panel, "move", QPointF(begin.x() + by / 2, begin.y()))
    mouse(panel, "move", end)
    return end


def drag(panel, part: str, ms: int) -> None:
    mouse(panel, "release", pull(panel, part, ms))


def near(ms):
    return pytest.approx(ms, abs=3)


def shot(panel) -> QImage:
    img = QImage(panel.size(), QImage.Format.Format_RGB32)
    panel.render(img)
    return img


# ── the track ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("how", ["click", "semicolon", "step", "bar"])
def test_the_track_takes_the_bars_place_once_the_video_is_opened(win, how):
    win.resize(1366, 768)
    win.show()
    land(win, "b.mp4")
    panel = win._img_panels[0]
    thin = panel.bottom_band()
    assert not panel._bar_geometry().tall
    {"click": lambda: click(panel, QPoint(400, 100)),
     "semicolon": lambda: press(win, K.Key_Semicolon),
     "step": lambda: press(win, K.Key_Period),
     "bar": lambda: click(panel, panel._bar_geometry().line.center())}[how]()
    assert panel._bar_geometry().pill.height() == 58
    assert panel.bottom_band() == name_band() + 58 + 4 > thin
    land(win, "a.jpg")
    assert panel.bottom_band() == name_band()
    land(win, "b.mp4")
    assert panel.bottom_band() == thin


def test_the_picture_stays_where_it_is_under_the_track(panel):
    tall = panel._clamped_geometry()
    panel._opened = False
    assert panel._clamped_geometry() == tall


def test_the_info_overlay_makes_room_for_the_track(win):
    win.resize(1366, 520)
    win.show()
    land(win, "b.mp4")
    press(win, K.Key_I)
    overlay, panel = win._info_overlays[0], win._img_panels[0]
    fits = []
    fit = overlay._fit
    overlay._fit = lambda: (fits.append(panel.bottom_band()), fit())
    opened(win)
    assert panel._bar_geometry().tall and panel.bottom_band() in fits
    assert overlay.geometry().bottom() < panel.height() - panel.bottom_band()


def test_a_video_written_over_keeps_the_track_and_gets_its_new_sound(win, panel, files, heard):
    assert wait_for(lambda: panel._sound.peaks == LOUD)
    heard.answer = b"\x20" * 50
    save_clip(files / "b.mp4", "silent")
    win._files_rewritten([files / "b.mp4"])
    assert panel.has_track and wait_for(lambda: panel._sound.peaks == heard.answer)


def test_the_press_that_opens_a_video_seeks_once_while_the_pointer_keeps_its_column(win):
    win.resize(1366, 768)
    win.show()
    land(win, "b.mp4")
    panel, asked = win._img_panels[0], []
    panel.clip_seek.connect(asked.append)
    begin = panel._bar_geometry().line.center()
    mouse(panel, "press", begin)
    mouse(panel, "move", begin - QPointF(0, 1))
    assert panel.has_track and len(asked) == 1
    mouse(panel, "move", begin - QPointF(20, 1))
    assert len(asked) == 2


# ── its sound ─────────────────────────────────────────────────────────────────

def test_the_track_is_there_before_its_sound(win, panel, files, heard):
    land(win, "d.mp4")
    heard.cue.clear()
    opened(win)
    flat = shot(panel)
    assert panel._bar_geometry().tall and panel._sound.peaks == b""
    heard.cue.set()
    assert wait_for(lambda: panel._sound.peaks == LOUD)
    assert shot(panel) != flat


def test_a_sound_is_read_once_while_the_file_stays_the_same(win, panel, heard):
    assert wait_for(lambda: panel._sound.peaks)
    land(win, "a.jpg")
    idle()
    land(win, "b.mp4")
    opened(win)
    assert panel._sound.peaks == LOUD and heard.calls == ["b.mp4"]


def test_only_so_many_sounds_are_kept(win, panel, monkeypatch):
    monkeypatch.setattr(window_module, "_SOUNDS_KEPT", 1)
    assert wait_for(lambda: panel._sound.peaks)
    land(win, "d.mp4")
    opened(win)
    assert wait_for(lambda: panel._sound.peaks)
    assert [path.name for path, _ in win._sounds] == ["d.mp4"]


@pytest.mark.parametrize("how", ["left", "closed"])
def test_the_read_ends_when_nobody_waits_for_it(win, files, heard, how):
    heard.cue.clear()
    land(win, "b.mp4")
    opened(win)
    assert wait_for(lambda: heard.stops)
    if how == "left":
        land(win, "a.jpg")
        assert wait_for(lambda: heard.stops[0].is_set())
    else:
        assert win.close()   # it waits for the workers
    assert heard.stops[0].is_set() and win._sound_reads == {} and win._sounds == {}


@pytest.mark.parametrize("how", ["grid", "browser", "browser in the panel"])
def test_a_track_out_of_view_waits_for_its_sound(win, heard, how):
    heard.cue.clear()
    win.resize(1366, 768)
    win.show()
    land(win, "b.mp4")
    panel = opened(win)
    assert wait_for(lambda: heard.stops)
    if how == "grid":
        win._enter_grid(0)
    else:
        win._open_overlay("open", None if how == "browser" else 0)
    assert wait_for(lambda: heard.stops[0].is_set()) and win._sound_reads == {}
    if how == "grid":
        win._exit_grid(0)
    else:
        win._close_browser()
    heard.cue.set()
    assert wait_for(lambda: panel._sound.peaks == LOUD) and len(heard.calls) == 2


def test_the_sound_is_read_apart_from_the_trims(win, heard):
    heard.cue.clear()
    land(win, "b.mp4")
    opened(win)
    assert wait_for(lambda: heard.calls)
    assert win._sound_pool.activeThreadCount() == 1 and QThreadPool.globalInstance().activeThreadCount() == 0
    assert win.close() and win._sound_pool.activeThreadCount() == 0


def test_two_panels_on_one_video_share_its_sound(win, panel, heard):
    press(win, K.Key_2)
    land(win, "b.mp4", 1)
    win._set_active(1)
    second = opened(win, 1)
    assert wait_for(lambda: second._sound.peaks and panel._sound.peaks)
    assert heard.calls == ["b.mp4"]


@pytest.mark.parametrize("answer", [None, TrimError("the sound can't be read")])
def test_without_a_sound_the_track_is_plain_and_says_nothing(win, heard, answer):
    heard.answer = answer
    land(win, "b.mp4")
    panel = opened(win)
    said = flashed(win)
    assert wait_for(lambda: win._sounds)
    idle()
    assert panel._sound.peaks == b"" and flashed(win) == said and heard.calls == ["b.mp4"]
    drag(panel, END, 1500)
    assert bounds(win) == (None, near(1500))


def test_the_sound_is_drawn_again_only_for_a_new_size_sound_or_theme(panel, monkeypatch):
    drawn, real = [], clip_track.Sound._drawn
    monkeypatch.setattr(clip_track.Sound, "_drawn",
                        lambda self, *args: (drawn.append(args[1]), real(self, *args))[1])

    def count() -> int:
        drawn.clear()
        shot(panel)
        return len(drawn)

    assert wait_for(lambda: panel._sound.peaks)
    panel._sound._key = None
    assert count() == 2   # one for each color
    panel.set_clip_clock(700, panel.clip_duration)
    assert count() == 0
    end = pull(panel, END, 1500)
    assert count() == 0
    mouse(panel, "release", end)
    assert count() == 0
    monkeypatch.setattr(theme, "_active", theme.PRESETS["orange"])
    assert count() == 2
    panel.resize(panel.width() - 40, panel.height())
    assert count() == 2
    panel.set_clip_sound(bytes([90] * 100))
    assert count() == 2


@pytest.mark.parametrize("ratio", [1.0, 1.5, 2.0])
def test_the_sound_is_as_sharp_as_the_screen(qapp, ratio):
    view = View(0, 2000, None, True, False)
    out = QImage(round(900 * ratio), round(600 * ratio), QImage.Format.Format_ARGB32_Premultiplied)
    out.setDevicePixelRatio(ratio)
    p = QPainter(out)
    bar, sound = clip_track.lay_out(QSize(900, 600), view), clip_track.Sound(LOUD)
    clip_track.paint(p, bar, view, sound)
    p.end()
    assert {pixmap.width() for pixmap in sound._bars} == {round(bar.line.width() * ratio)}


def test_the_last_bar_holds_the_end_of_the_sound():
    heights = clip_track.Sound(bytes(100) + b"\xff")._heights(10, 40, 2010)
    assert heights[:-1] == [2] * 9 and heights[-1] == 40


@pytest.mark.parametrize("loudest, share", [(255, 1), (200, 1), (90, 0.125)])
def test_a_clip_is_drawn_against_its_loudest_moment_unless_it_is_quiet(loudest, share):
    heights = clip_track.Sound(bytes([loudest, loudest // 2] * 50))._heights(100, 40, 2000)
    assert heights[0] == pytest.approx(40 * share) and heights[1] == pytest.approx(max(2, 5 * share), rel=0.05)


# ── handles ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("part, ms, want", [(START, 600, (600, None)), (END, 1500, (None, 1500))])
def test_a_handle_sets_its_bound_on_release_and_the_picture_follows(win, panel, part, ms, want):
    end = pull(panel, part, ms)
    assert win._player.position == near(ms) and bounds(win) == (None, None)
    assert wait_for(lambda: win._player.settled and panel.clip_position == near(ms))
    first, last = win._player._times
    assert first <= ms * 1000 < last   # the frame [ or ] would set it on
    assert panel._shown_range() == tuple(near(v) if v else v for v in (want[0] or 0, want[1]))
    mouse(panel, "release", end)
    assert bounds(win) == tuple(v if v is None else near(v) for v in want)
    assert panel._shown_range() == panel._clip_range


def test_only_the_release_says_what_is_trimmed(win, panel):
    before = flashed(win)
    end = pull(panel, END, 1500)
    assert flashed(win) == before
    mouse(panel, "release", end)
    assert flashed(win).startswith("Trim 0:00 to 0:01")


def test_what_was_said_of_the_trim_goes_when_a_drag_starts(win, panel):
    set_range(win, 500, 1500)
    assert flashed(win).startswith("Trim ")
    pull(panel, END, 1200)
    assert not flashed(win).startswith("Trim ")


@pytest.mark.parametrize("size", [(1366, 768), (1366, 400)])
def test_the_position_is_not_drawn_while_a_handle_shows_it(win, panel, size):
    win.resize(*size)
    set_range(win, 500, 1500)
    assert wait_for(lambda: win._player.settled)

    def bright() -> int:
        img, pill = shot(panel), panel._bar_geometry().pill.toRect()
        return sum(img.pixelColor(x, y) == QColor(theme.text_bright_hex)
                   for x in range(int(on_track(panel, 550).x()), int(on_track(panel, 1450).x()))
                   for y in range(pill.top(), pill.bottom()))

    click(panel, on_track(panel, 1000))
    assert wait_for(lambda: win._player.settled and panel.clip_position == near(1000)) and bright()
    pull(panel, END, 1450)
    panel.set_clip_clock(1000, panel.clip_duration)
    assert not bright()


def at_edges(win) -> tuple[int, int]:
    """The first and last ms of the frame on screen that are inside it for a cut."""
    first, last = win._player._times
    return -(-first // 1000), last // 1000 - 2


@pytest.mark.parametrize("ms", [799, 800, 1198, 1199])
@pytest.mark.parametrize("key", [K.Key_BracketLeft, K.Key_BracketRight])
@pytest.mark.parametrize("wait", [True, False])
def test_a_bracket_at_the_edge_of_a_frame_keeps_the_one_shown(win, panel, ms, key, wait):
    seek(win, ms)
    if wait:
        assert wait_for(lambda: win._player.settled)
    press(win, key)
    assert wait_for(lambda: win._player.settled)
    first, last = at_edges(win)
    assert first <= bounds(win)[key == K.Key_BracketRight] <= last


@pytest.mark.parametrize("part", [START, END])
@pytest.mark.parametrize("wait", [True, False])
def test_a_handle_at_the_edge_of_a_frame_keeps_the_one_shown(win, panel, part, wait):
    bar, dur = panel._bar_geometry(), panel.clip_duration
    edge = next(ms for ms in range(299, dur - 200, 100)   # one that a pixel stands for
                if round(bar.share_at(round(on_track(panel, ms).x())) * dur) == ms)
    mouse(panel, "press", QPointF(clip_track.grab_x(bar, panel._view(), part), bar.line.center().y()))
    panel._grab.off = 0
    end = QPointF(round(on_track(panel, edge).x()), bar.line.center().y())
    mouse(panel, "move", end)
    assert panel._grab.ms == edge
    if wait:
        assert wait_for(lambda: win._player.settled)
    mouse(panel, "release", end)
    assert wait_for(lambda: win._player.settled)
    first, last = at_edges(win)
    assert first <= bounds(win)[part == END] <= last


def test_a_frame_from_before_the_seek_moves_no_bound(win, panel):
    end = pull(panel, START, 1500)
    at, player = panel._grab.ms, win._player
    assert wait_for(lambda: player.settled)
    player._unseen, player._position = at, 600   # an old one came, the right one is due
    mouse(panel, "release", end)
    assert bounds(win) == (at, None)


def test_the_release_counts_where_it_is_also_without_a_move(win, panel):
    mouse(panel, "press", grip(panel, END))
    mouse(panel, "release", grip(panel, END) - QPointF(300, 0))
    assert bounds(win)[1] == pytest.approx(2000 - 300 / panel._bar_geometry().line.width() * 2000, abs=5)


@pytest.mark.parametrize("end", [None, 1200])
def test_a_start_at_the_very_start_is_none(win, panel, end):
    set_range(win, 0, None)
    assert win._ranges == {} and flashed(win) == "That is the start of the video"
    set_range(win, 500, end)
    set_range(win, 0, None)
    assert bounds(win) == (None, end)


@pytest.mark.parametrize("past", [True, False])
def test_a_start_at_the_very_end_is_held_to_the_last_frame(win, panel, past):
    if past:
        seek(win, 60_000)
    else:
        seek(win, 1800)
        press(win, K.Key_Semicolon)
        assert wait_for(lambda: panel.clip_position == panel.clip_duration)
    press(win, K.Key_BracketLeft)
    assert 1900 <= bounds(win)[0] < 2000


def test_a_start_past_the_end_is_held_before_the_video_is_open(win):
    land(win, "b.mp4")
    panel = win._img_panels[0]
    assert panel.clip_duration == 2000
    seek(win, 60_000)
    assert win._player.duration == 0   # Qt has not told yet
    press(win, K.Key_BracketLeft)
    assert 1900 <= bounds(win)[0] < 2000


@pytest.mark.parametrize("was_playing", [True, False])
def test_play_waits_for_the_handle_and_goes_on_after_it(win, panel, was_playing):
    if was_playing:
        press(win, K.Key_Semicolon)
    begin = grip(panel, END)
    mouse(panel, "press", begin)
    assert playing(win) is was_playing
    mouse(panel, "move", begin - QPointF(400, 0))
    assert not playing(win)
    mouse(panel, "release", begin - QPointF(400, 0))
    assert playing(win) is was_playing


@pytest.mark.parametrize("part", [START, END])
def test_a_click_on_a_handle_changes_nothing(win, panel, part):
    set_range(win, 500, 1500)
    press(win, K.Key_Semicolon)
    was = flashed(win)
    begin = grip(panel, part)
    mouse(panel, "press", begin)
    mouse(panel, "move", begin + QPointF(2, 1))   # a hand is never quite still
    mouse(panel, "release", begin + QPointF(2, 1))
    assert bounds(win) == (500, 1500) and playing(win) and flashed(win) == was


def test_a_handle_keeps_its_distance_to_the_pointer(win, panel):
    begin = grip(panel, END) + QPointF(9, 5)
    stood = clip_track.grab_x(panel._bar_geometry(), panel._view(), END)
    mouse(panel, "press", begin)
    mouse(panel, "move", begin - QPointF(300, 0))
    stands = clip_track.grab_x(panel._bar_geometry(), panel._view(), END)
    assert stood - stands == pytest.approx(300, abs=1)


@pytest.mark.parametrize("size", [(1366, 768), (1366, 400)])
def test_the_line_keeps_its_length_when_a_trim_comes_or_goes(win, panel, size):
    win.resize(*size)
    idle()
    assert panel._bar_geometry().tall is (size[1] == 768)
    line = panel._bar_geometry().line
    end = pull(panel, END, 1500)
    assert panel._bar_geometry().line == line
    mouse(panel, "release", end)
    assert panel._bar_geometry().line == line and panel._bar_geometry().save
    press(win, K.Key_Backslash)
    assert panel._bar_geometry().line == line and not panel._bar_geometry().save


@pytest.mark.parametrize("part, to, want", [(START, 1900, (1100, 1200)), (END, 100, (500, 600))])
def test_the_handles_do_not_cross(win, panel, part, to, want):
    set_range(win, 500, 1200)
    drag(panel, part, to)
    assert bounds(win) == want


def test_in_a_very_short_clip_the_handles_come_closer(qapp, files):
    panel = ImagePanel(AppState(directory=files, images=[files / "b.mp4"], marks={}))
    panel.resize(900, 600)
    panel.set_clip(files / "b.mp4", None, 200)
    panel.open_track()
    got = []
    panel.bound_moved.connect(lambda first, ms: got.append(ms))
    pull(panel, END, 0)
    assert got[-1] == 50


def test_a_handle_back_at_its_end_clears_its_bound(win, panel):
    set_range(win, 500, 1200)
    drag(panel, END, 2600)
    assert bounds(win) == (500, None)
    drag(panel, START, -300)
    assert bounds(win) == (None, None) and panel._clip_range is None and win._ranges == {}
    assert flashed(win) == "Trim cleared" and not panel._bar_geometry().save


def test_the_nearer_handle_is_taken_and_each_from_its_outer_side():
    panel, view = QSize(900, 600), View(0, 100_000, (50_000, 51_000), True, False)
    bar = clip_track.lay_out(panel, view)
    y = bar.line.center().y()
    first, last = clip_track._grips(bar, view)
    assert last.left() - first.right() < clip_track._CATCH
    middle = (first.right() + last.left()) / 2

    def part(x):
        return clip_track.part_at(bar, view, x, y)

    assert [part(x) for x in (first.left() - 9, first.left() - 7, first.center().x(), middle - 1)] == [
        SEEK, START, START, START]
    assert [part(x) for x in (middle + 1, last.center().x(), last.right() + 7, last.right() + 9)] == [
        END, END, END, SEEK]


def test_the_keys_and_the_handles_move_the_same_bounds(win, panel):
    drag(panel, END, 1500)
    set_range(win, 400, None)
    assert bounds(win) == (400, near(1500)) and grip(panel, START).x() < on_track(panel, 400).x()
    drag(panel, START, 700)
    assert bounds(win) == (near(700), near(1500))
    press(win, K.Key_Backslash)
    assert bounds(win) == (None, None) and grip(panel, START).x() < on_track(panel, 0).x()


def test_a_handle_works_in_the_previews_panel(win):
    win.resize(1366, 768)
    win.show()
    land(win, "b.mp4")
    press(win, K.Key_P)
    assert wait_for(lambda: win._clip_slot() == 1)
    panel = opened(win, 1)
    drag(panel, END, 1500)
    assert bounds(win) == (None, near(1500))


def test_a_press_beside_the_handles_seeks_outside_the_trim_too(win, panel):
    set_range(win, 500, 1200)
    click(panel, on_track(panel, 1700))
    assert win._player.position == near(1700) and bounds(win) == (500, 1200)
    mouse(panel, "press", on_track(panel, 800))
    mouse(panel, "move", on_track(panel, 1850))   # over a handle on its way
    mouse(panel, "release", on_track(panel, 1850))
    assert win._player.position == near(1850) and bounds(win) == (500, 1200)


def test_a_start_where_only_the_sound_goes_on_lands_on_the_last_picture(win, files):
    save_clip(files / "b.mp4", "tail")   # 1 s of picture under 3 s of sound
    win.resize(1366, 768)
    win.show()
    win._files_rewritten([files / "b.mp4"])
    land(win, "b.mp4")
    win._on_clip(lambda player: player.seek(500))
    panel = win._img_panels[0]
    assert wait_for(lambda: panel._frame is not None and win._player.settled)
    end = pull(panel, START, 2500)
    assert wait_for(lambda: win._player.settled and win._player.position < 1100)
    mouse(panel, "release", end)
    assert 850 <= bounds(win)[0] < 1000


# ── a start on a keyframe ─────────────────────────────────────────────────────

@pytest.fixture
def mkv(win, snap):
    """An mkv by name, opened. Its keyframe, at 400 ms, waits for `snap`."""
    win.resize(1366, 768)
    win.show()
    return opened(win)


def test_the_start_waits_where_it_was_dropped_then_settles_on_its_keyframe(win, mkv, snap):
    drag(mkv, START, 900)
    assert bounds(win, "b.mkv") == (None, None) and mkv._shown_range() == (near(900), None)
    snap.set()
    assert wait_for(lambda: bounds(win, "b.mkv") == (400, None))
    assert mkv._shown_range() == (400, None) and "(starts on a keyframe)" in flashed(win)


@pytest.mark.parametrize("end", [None, 1500])
def test_a_keyframe_at_the_very_start_is_no_start(win, mkv, snap, monkeypatch, end):
    monkeypatch.setattr(trim, "snap_start", lambda *_, **__: 0)
    if end:
        drag(mkv, END, end)
    drag(mkv, START, 900)
    assert wait_for(lambda: flashed(win) == "The first keyframe is the start of the video")
    assert bounds(win, "b.mkv") == (None, end and near(end)) and bool(mkv._bar_geometry().save) is bool(end)


def test_a_rename_ends_the_look_for_a_keyframe(win, mkv, snap, files):
    drag(mkv, START, 900)
    win._rename_photo(files / "b.mkv", "new.mkv")
    assert win._snap is None and mkv._shown_range() is None
    snap.set()
    idle(0.1)
    assert bounds(win, "new.mkv") == (None, None)


@pytest.mark.parametrize("how", ["fails", "cleared"])
def test_a_start_without_an_answer_goes_back(win, mkv, snap, monkeypatch, how):
    if how == "fails":
        def fail(*_, **__):
            raise TrimError("ffprobe is not installed")
        monkeypatch.setattr(trim, "snap_start", fail)
    drag(mkv, END, 1500)
    drag(mkv, START, 900)
    if how == "cleared":
        press(win, K.Key_Backslash)
        assert mkv._shown_range() is None
    else:
        assert wait_for(lambda: flashed(win) == "Trim failed: ffprobe is not installed")
        assert mkv._shown_range() == (0, near(1500))


def test_a_start_taken_again_forgets_the_keyframe_it_waited_for(win, mkv, snap):
    drag(mkv, START, 900)
    end = pull(mkv, START, 1200)
    snap.set()
    idle(0.1)
    assert bounds(win, "b.mkv") == (None, None) and mkv._shown_range() == (near(1200), None)
    mouse(mkv, "release", end)
    assert wait_for(lambda: bounds(win, "b.mkv") == (400, None))


def test_a_start_taken_again_past_the_end_shows_no_end(win, mkv, snap):
    set_range(win, None, 300)
    set_range(win, 900, None)
    end = pull(mkv, START, 1200)
    assert mkv._shown_range() == (near(1200), None)
    snap.set()
    mouse(mkv, "release", end)
    assert wait_for(lambda: bounds(win, "b.mkv") == (400, None))


def test_a_start_in_an_mkv_dragged_back_needs_no_keyframe(win, mkv, snap):
    snap.set()
    drag(mkv, START, 900)
    assert wait_for(lambda: bounds(win, "b.mkv") == (400, None))
    snap.clear()
    drag(mkv, START, -300)
    assert bounds(win, "b.mkv") == (None, None) and win._snap is None


# ── buttons ───────────────────────────────────────────────────────────────────

def test_the_buttons_come_with_a_trim_and_save_and_clear_it(win, panel, cut):
    assert not panel._bar_geometry().save
    set_range(win, 500, 1500)
    click(panel, panel._bar_geometry().save.center())
    assert win._trim_prompt.is_up() and not playing(win)
    press(win, K.Key_Return)
    cut.go(win)
    assert cut.calls == [("b.mp4", 500, 1500 + window_module._END_FRAME_MS)]
    set_range(win, 500, 1500)
    click(panel, panel._bar_geometry().clear.center())
    assert bounds(win) == (None, None) and flashed(win) == "Trim cleared"


def test_the_save_button_reads_as_long_as_the_question(win, panel, monkeypatch):
    set_range(win, 400, 1900)
    texts, real = [], clip_track._paint_button
    monkeypatch.setattr(clip_track, "_paint_button", lambda p, rect, text, *a: (texts.append(text), real(p, rect, text, *a)))
    shot(panel)
    press(win, K.Key_S, CTRL)
    assert texts == ["Save 0:01", "×"] and win._trim_prompt._wraps[0].text().endswith("0:01")


@pytest.mark.parametrize("part", [SAVE, CLEAR])
def test_a_button_acts_only_when_the_release_is_on_it_too(win, panel, part):
    set_range(win, 500, 1500)
    bar = panel._bar_geometry()
    here, there = (bar.save, bar.clear) if part == SAVE else (bar.clear, bar.save)
    at = win._player.position
    mouse(panel, "press", here.center())
    mouse(panel, "move", there.center())
    mouse(panel, "release", there.center())
    mouse(panel, "press", on_track(panel, 1000))
    mouse(panel, "release", here.center())
    assert bounds(win) == (500, 1500) and not win._trim_prompt.is_up()
    assert win._player.position != at   # the press on the track did seek


def test_nothing_moves_under_the_save_question(win, panel):
    set_range(win, 500, 1500)
    press(win, K.Key_S, CTRL)
    drag(panel, END, 1000)
    click(panel, panel._bar_geometry().clear.center())
    assert win._trim_prompt.is_up() and bounds(win) == (500, 1500) and panel._shown_range() == (500, 1500)


# ── the pointer ───────────────────────────────────────────────────────────────

def test_the_pointer_tells_what_a_press_would_take(win, panel):
    set_range(win, 500, 1500)
    bar, shape = panel._bar_geometry(), Qt.CursorShape
    for pos, want in ((grip(panel, START), shape.SizeHorCursor), (on_track(panel, 1000), shape.ArrowCursor),
                      (grip(panel, END), shape.SizeHorCursor), (bar.save.center(), shape.PointingHandCursor),
                      (bar.clear.center(), shape.PointingHandCursor), (QPointF(300, 200), shape.ArrowCursor)):
        hover(panel, pos)
        assert panel.cursor().shape() == want
    panel.zoom_in()
    assert panel.cursor().shape() == shape.OpenHandCursor
    hover(panel, bar.clear.center())
    click(panel, bar.clear.center())
    assert panel.cursor().shape() == shape.OpenHandCursor   # the button is gone


def test_a_move_without_a_button_does_nothing(win, panel):
    set_range(win, 500, 1500)
    panel.zoom_in()
    was = win._player.position, panel._pan_x, panel._pan_y, panel._shown_range()
    asked = []
    for signal in (panel.clip_seek, panel.bound_moved, panel.bound_set, panel.drag_wanted, panel.clip_clicked,
                   panel.panel_clicked, panel.trim_clear, panel.trim_save):
        signal.connect(lambda *args: asked.append(args))
    for x in range(0, panel.width(), 40):
        for y in (50, panel.height() // 2, panel.height() - 30):
            hover(panel, QPoint(x, y))
    assert asked == [] and was == (win._player.position, panel._pan_x, panel._pan_y, panel._shown_range())


# ── small panels ──────────────────────────────────────────────────────────────

SIZES = [(160, 120), (200, 400), (260, 130), (340, 200), (419, 800), (420, 320), (430, 319), (500, 330),
         (683, 298), (1366, 598)]


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("dur", [14_000, 3_723_000])
@pytest.mark.parametrize("trimmed", [None, (0.0, 0.01), (0.3, 0.6), (0.99, 1.0)])
def test_nothing_overlaps_or_leaves_the_pill_at_any_size(qapp, size, dur, trimmed):
    span = trimmed and tuple(round(share * dur) for share in trimmed)
    view = View(dur, dur, span, True, bool(span))
    bar = clip_track.lay_out(QSize(*size), view)
    first, last = clip_track._grips(bar, view)
    row = [QRectF(first), QRectF(last)] + [part for part in (bar.time, bar.save, bar.clear) if part.width()]
    assert all(bar.pill.contains(part) for part in row)
    assert all(a.right() <= b.left() for a, b in zip(row, row[1:]))
    assert bar.line.width() >= 40
    assert not bar.save or bar.now   # the buttons give way first

    out = QImage(*size, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(0)
    p = QPainter(out)
    clip_track.paint(p, bar, view, clip_track.Sound(LOUD))
    p.end()
    pill = bar.pill.toRect()
    assert all(out.pixelColor(x, y).alpha() == 0 for y in range(size[1]) for x in range(0, size[0], 3)
               if not pill.contains(x, y))


def test_a_split_window_keeps_the_thin_bar_with_handles_that_drag(win):
    win.resize(1000, 700)
    win.show()
    press(win, K.Key_4)
    win._set_active(0)
    land(win, "b.mp4")
    panel = win._img_panels[0]
    opened(win)
    pill = panel._bar_geometry().pill
    assert not panel._bar_geometry().tall and (pill.height(), pill.bottom()) == (28, panel.height() - 8)
    drag(panel, START, 600)
    drag(panel, END, 1500)
    assert bounds(win) == (pytest.approx(600, abs=8), pytest.approx(1500, abs=8))
    hover(panel, grip(panel, END))
    assert panel.cursor().shape() == Qt.CursorShape.SizeHorCursor


# ── what may end a drag ───────────────────────────────────────────────────────

@pytest.fixture
def pulled(win, panel):
    """b.mp4 trimmed from 500 to 1500, playing, its end on the way to 1000."""
    set_range(win, 500, 1500)
    press(win, K.Key_Semicolon)
    pull(panel, END, 1000)
    assert not playing(win) and win._bound_drag is not None
    return panel


def over(win, panel) -> bool:
    """No drag is left, and what the mouse still does has no effect."""
    was = dict(win._ranges)
    mouse(panel, "move", QPointF(300, panel.height() - 30))
    mouse(panel, "release", QPointF(300, panel.height() - 30))
    return win._bound_drag is None and panel._grab is None and win._ranges == was


@pytest.mark.parametrize("how", ["deleted", "left", "written over"])
def test_a_file_that_goes_under_a_drag_ends_it(win, pulled, files, how):
    if how == "deleted":
        os.unlink(files / "b.mp4")
        win._files_left([files / "b.mp4"])
    elif how == "left":
        win._move_panel(0, 1)
    else:
        save_clip(files / "b.mp4", "silent")
        win._files_rewritten([files / "b.mp4"])
    assert over(win, pulled) and not playing(win)
    assert how == "written over" or shown(win) != "b.mp4"
    assert bounds(win) == ((500, 1500) if how == "left" else (None, None))


def test_a_file_written_over_unnoticed_gets_no_trim(win, pulled, files):
    save_clip(files / "b.mp4", "silent")
    mouse(pulled, "release", QPointF(600, pulled.height() - 30))
    assert flashed(win) == "Trim failed: the video changed" and bounds(win) == (None, None)
    assert over(win, pulled)


@pytest.mark.parametrize("how", ["handle", "key"])
def test_a_file_written_over_unnoticed_before_a_bound_gets_none(win, panel, files, how):
    save_clip(files / "b.mp4", "silent")
    if how == "handle":
        drag(panel, END, 1000)
    else:
        press(win, K.Key_BracketLeft)
    assert flashed(win) == "Trim failed: the video changed" and win._ranges == {}


def test_a_trim_of_a_file_written_over_leaves_every_panel(win, panel, files):
    set_range(win, 500, 1500)
    press(win, K.Key_2)
    land(win, "b.mp4", 1)
    assert [p._shown_range() for p in win._img_panels[:2]] == [(500, 1500)] * 2
    save_clip(files / "b.mp4", "silent")
    press(win, K.Key_Backslash)
    assert [p._shown_range() for p in win._img_panels[:2]] == [None, None]


def test_a_video_that_stops_playing_with_an_error_ends_the_drag(win, pulled):
    win._player._fail("it broke")
    assert over(win, pulled) and bounds(win) == (500, 1500) and flashed(win) == "it broke"


def test_a_save_that_ends_in_the_middle_leaves_the_other_bound(win, panel, cut):
    set_range(win, 500, 1500)
    save(win)
    end = pull(panel, END, 1200)
    cut.go(win)
    mouse(panel, "release", end)
    assert bounds(win) == (500, near(1200))


def test_a_drag_goes_on_under_a_new_name(win, pulled, files):
    os.rename(files / "b.mp4", files / "new.mp4")
    win._renamed(files / "b.mp4", files / "new.mp4")
    idle()
    mouse(pulled, "release", QPointF(on_track(pulled, 1000).x() + 5, pulled.height() - 30))
    assert bounds(win, "new.mp4") == (500, pytest.approx(1000, abs=12)) and playing(win)


def test_a_turn_in_the_middle_takes_the_new_bound_along(win, pulled):
    press(win, K.Key_R, SHIFT)
    assert over(win, pulled) and finished(win)
    assert bounds(win) == (500, near(1000)) and pulled._clip_range == (500, near(1000))


@pytest.mark.parametrize("how", ["grid", "layout"])
def test_a_panel_that_hides_ends_the_drag(win, pulled, how):
    if how == "grid":
        win._enter_grid(0)
    else:
        win._apply_mode()
    idle()
    assert over(win, pulled) and bounds(win) == (500, 1500) and pulled._shown_range() == (500, 1500)


@pytest.mark.parametrize("sign", ["a move without the button", "another press", "the window loses the focus"])
def test_a_release_that_never_comes_sets_the_handle_where_it_was(win, pulled, sign, monkeypatch):
    if sign == "a move without the button":
        hover(pulled, QPointF(300, 200))
    elif sign == "another press":
        click(pulled, on_track(pulled, 800))
    else:
        monkeypatch.setattr(win, "isActiveWindow", lambda: False)
        QApplication.sendEvent(win, QEvent(QEvent.Type.ActivationChange))
    assert bounds(win) == (500, near(1000)) and playing(win)
    assert over(win, pulled)


def test_ctrl_s_in_the_middle_saves_what_shows(win, pulled, cut):
    press(win, K.Key_S, CTRL)
    assert win._trim_prompt.is_up() and over(win, pulled) and not playing(win)
    press(win, K.Key_Return)
    cut.go(win)
    assert cut.calls == [("b.mp4", 500, near(1000 + window_module._END_FRAME_MS))]


def test_escape_takes_the_drag_back(win, pulled):
    press(win, K.Key_Escape)
    assert pulled.cursor().shape() == Qt.CursorShape.ArrowCursor   # over plain track again
    assert over(win, pulled) and bounds(win) == (500, 1500) and playing(win)


@pytest.mark.parametrize("key, want, goes_on", [
    (K.Key_Semicolon, (500, 1000), False), (K.Key_Backslash, (None, None), True), (K.Key_Shift, None, None)])
def test_another_key_in_the_middle_comes_after_the_drag(win, pulled, key, want, goes_on):
    press(win, key)
    if want is None:   # Shift alone is no key
        assert win._bound_drag is not None and pulled._grab.moved
        return
    assert over(win, pulled) and bounds(win) == tuple(v and near(v) for v in want)
    assert playing(win) is goes_on


def test_a_file_operation_on_the_video_ends_the_drag(win, pulled, files, trash):
    win._start_trash([files / "b.mp4"], lambda *_: None)
    assert over(win, pulled) and not playing(win)
    assert win._ranges[files / "b.mp4"][:2] == (500, 1500)
    assert finished(win)


def test_no_handle_moves_while_a_file_operation_holds_the_video(win, panel):
    win._free_clip([panel.current_path])
    win._ops_busy = True
    drag(panel, END, 1000)
    win._ops_busy = False
    assert flashed(win) == "A file operation is still running."
    assert bounds(win) == (None, None) and over(win, panel)


def test_closing_the_window_in_the_middle_ends_the_drag(win, pulled):
    assert win.close()
    assert over(win, pulled) and bounds(win) == (500, 1500) and not playing(win)


# ── a question answered with the mouse ────────────────────────────────────────

def row_center(prompt, i: int) -> QPointF:
    return QPointF(prompt._rows[i][0].geometry().center())


@pytest.mark.parametrize("i, marked", [(0, False), (1, True)])
def test_a_click_on_a_row_answers_the_save_question(win, panel, cut, files, i, marked):
    set_range(win, 500, 1500)
    press(win, K.Key_S, CTRL)
    prompt = win._trim_prompt
    mouse(prompt, "press", row_center(prompt, i))
    assert prompt.is_up()
    mouse(prompt, "release", row_center(prompt, i))
    assert not prompt.is_up()
    cut.go(win)
    assert (win.state.marked() == [files / "b.mp4"]) is marked


def test_the_second_click_on_a_row_starts_nothing(win, panel, cut):
    set_range(win, 500, 1500)
    press(win, K.Key_S, CTRL)
    prompt = win._trim_prompt
    click(prompt, row_center(prompt, 0))
    under = QPoint(400, 100)
    mouse(panel, "double", under)
    mouse(panel, "release", under)
    assert not playing(win)
    idle(QApplication.doubleClickInterval() / 1000 + 0.05)
    mouse(panel, "double", under)   # one of its own
    mouse(panel, "release", under)
    assert playing(win)
    cut.go(win)
    assert len(cut.calls) == 1


def test_a_double_click_on_save_answers_nothing(win, panel):
    set_range(win, 500, 1500)
    click(panel, panel._bar_geometry().save.center())
    prompt = win._trim_prompt
    mouse(prompt, "double", row_center(prompt, 1))
    mouse(prompt, "release", row_center(prompt, 1))
    assert prompt.is_up() and not win._ops_busy


@pytest.mark.parametrize("other", ["d.mp4", "a.jpg"])
def test_the_question_goes_when_its_video_does(win, panel, cut, other):
    set_range(win, 500, 1500)
    press(win, K.Key_S, CTRL)
    land(win, other)
    assert wait_for(lambda: not win._trim_prompt.is_up())


def test_an_answer_for_a_video_no_longer_in_view_saves_nothing(win, panel, cut):
    set_range(win, 500, 1500)
    press(win, K.Key_S, CTRL)
    win._jump_panel(0, [p.name for p in win.state.images].index("d.mp4"))
    press(win, K.Key_Return)   # before the window has looked at what is in view
    idle()
    assert cut.calls == [] and not win._ops_busy


def test_a_file_replaced_before_the_worker_starts_is_not_cut(win, panel, cut, files, monkeypatch):
    set_range(win, 500, 1500)
    queued = []
    monkeypatch.setattr(win, "_run_edit", lambda edit, done: queued.append(edit))
    save(win)
    save_clip(files / "b.mp4", "silent")
    cut.cue.set()
    with pytest.raises(TrimError, match="the video changed"):
        queued[0](threading.Event())
    assert cut.calls == []


def test_a_row_lights_up_under_the_pointer(win, panel):
    set_range(win, 500, 1500)
    press(win, K.Key_S, CTRL)
    prompt = win._trim_prompt
    side = prompt._rows[1][0].geometry().topLeft() + QPoint(-5, 5)
    dark = prompt.grab().toImage().pixelColor(side)
    keys = [row.layout().itemAt(0).widget() for row, _ in prompt._rows]
    plain = keys[1].styleSheet()
    hover(prompt, row_center(prompt, 1))
    assert f"color:{theme.text_bright_hex}" in keys[1].styleSheet()
    assert f"solid {theme.accent_hex}" in keys[1].styleSheet()
    assert prompt.grab().toImage().pixelColor(side) == QColor(theme.bg_cursor) != dark
    assert prompt.cursor().shape() == Qt.CursorShape.PointingHandCursor
    hover(prompt, QPointF(20, 10))
    assert keys[1].styleSheet() == plain
    assert prompt.grab().toImage().pixelColor(side) == dark
    assert prompt.cursor().shape() == Qt.CursorShape.ArrowCursor


def test_a_press_let_go_of_elsewhere_answers_nothing(win, panel):
    set_range(win, 500, 1500)
    press(win, K.Key_S, CTRL)
    prompt = win._trim_prompt
    for begin, end in ((row_center(prompt, 0), row_center(prompt, 1)), (row_center(prompt, 0), QPointF(5, 5)),
                       (QPointF(5, 5), row_center(prompt, 0))):
        mouse(prompt, "press", begin)
        mouse(prompt, "release", end)
    assert prompt.is_up() and not win._ops_busy
    press(win, K.Key_Escape)
    assert not prompt.is_up()


def test_every_question_with_rows_takes_a_click(win):
    win.show()
    prompt, got = win._layout_prompt, []
    prompt.chosen.disconnect()
    prompt.chosen.connect(got.append)
    prompt.show_for("PICK", [("s", "side", "Side"), ("t", "this", "This"), ("m", "main", "Main")], "Esc")
    click(prompt, row_center(prompt, 2))
    assert got == ["main"] and not prompt.is_up()


# ── colors, and the real sound ────────────────────────────────────────────────

@pytest.mark.parametrize("name", theme.PRESETS)
def test_text_on_the_accent_reads_in_every_preset(name):
    preset = theme.PRESETS[name]
    assert theme.contrast(preset.accent, preset.fg_accent) >= 3


LIGHT = {"bg_panel_name": "#dedfd8", "fg_panel_folder": "#5d6064"}


@pytest.mark.parametrize("name", [*theme.PRESETS, "light"])
def test_the_sound_outside_the_trim_shows_but_less_than_inside(name, monkeypatch):
    monkeypatch.setattr(theme, "_active", theme.PRESETS.get(name) or theme.Theme("light", "#2563b8"))
    for key, color in LIGHT.items() if name == "light" else ():
        monkeypatch.setattr(theme, key, QColor(color))
    pill = theme.bg_panel_name
    outside = theme.contrast(clip_track._outside(), pill)
    assert 1.8 <= outside < theme.contrast(theme.accent, pill) * 0.7


@pytest.mark.parametrize("panel_size", [(900, 600), (680, 298)])
def test_the_handles_have_the_accent_before_there_is_a_trim(qapp, panel_size):
    view = View(1000, 2000, None, True, False)
    out = QImage(*panel_size, QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(out)
    bar = clip_track.lay_out(QSize(*panel_size), view)
    clip_track.paint(p, bar, view, clip_track.Sound())
    p.end()
    for grip_ in clip_track._grips(bar, view):
        assert out.pixelColor(int(grip_.left()) + 2, int(grip_.center().y())) == theme.accent
    if bar.tall:   # its frame waits for a trim
        assert out.pixelColor(int(bar.x_at(0.3)), int(bar.line.top())) != theme.accent


def test_the_thin_bar_shows_the_kept_part_whole(qapp):
    view = View(1000, 2000, (600, 1500), True, False)
    out = QImage(680, 298, QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(out)
    bar = clip_track.lay_out(QSize(680, 298), view)
    clip_track.paint(p, bar, view, clip_track.Sound())
    p.end()
    y = int(bar.line.center().y())
    assert [out.pixelColor(int(bar.x_at(share)), y) for share in (0.1, 0.4, 0.5, 0.7, 0.9)] == [
        theme.bg_seek, theme.accent, QColor(theme.text_bright_hex), theme.accent, theme.bg_seek]
    assert (bar.save.height(), clip_track._grips(bar, view)[0].size()) == (22, clip_track._THIN_GRIP)


@needs_ffmpeg
def test_a_real_sound_fills_the_track(win, monkeypatch, heard):
    monkeypatch.undo()
    assert waveform.peaks is not heard
    land(win, "b.mp4")
    panel = opened(win)
    assert wait_for(lambda: panel._sound.peaks, 20)
    assert len(panel._sound.peaks) == pytest.approx(2000 / waveform.BUCKET_MS, abs=5)
    assert max(panel._sound.peaks) > 0
