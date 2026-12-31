"""A video in the image panel: still, frames, seek bar, clicks and drags."""

import time

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QColor, QImage, QMouseEvent, QPixmap
from PyQt6.QtWidgets import QApplication

from photocull import theme
from photocull.image_panel import ImagePanel, name_band
from photocull.state import AppState

LEFT = Qt.MouseButton.LeftButton
NONE = Qt.MouseButton.NoButton
NO_MODS = Qt.KeyboardModifier.NoModifier
W, H = 640, 480
MIDDLE = QPoint(W // 2, H // 2)
BLUE, GREEN = QColor(20, 40, 200), QColor(20, 180, 40)


def filled(color: QColor, size=(320, 180)) -> QImage:
    img = QImage(*size, QImage.Format.Format_RGB32)
    img.fill(color)
    return img


@pytest.fixture
def path(folder):
    return folder / "clip.mp4"


@pytest.fixture
def panel(qapp, path):
    state = AppState(directory=path.parent, images=[path, path.with_name("photo.jpg")], marks={})
    made = ImagePanel(state)
    made.resize(W, H)
    made.set_active(True)
    made.set_clip(path, QPixmap.fromImage(filled(BLUE)), 10_000)
    yield made
    made.deleteLater()


@pytest.fixture
def said(panel):
    """What the panel asked for: "click", a seek in ms, or a dragged path."""
    out = []
    panel.clip_clicked.connect(lambda: out.append("click"))
    panel.clip_seek.connect(out.append)
    panel.drag_wanted.connect(lambda path, _mods: out.append(path))
    return out


def mouse(panel, kind: str, pos: QPoint) -> None:
    act, button, buttons, send = {
        "press": (QMouseEvent.Type.MouseButtonPress, LEFT, LEFT, panel.mousePressEvent),
        "move": (QMouseEvent.Type.MouseMove, NONE, LEFT, panel.mouseMoveEvent),
        "release": (QMouseEvent.Type.MouseButtonRelease, LEFT, NONE, panel.mouseReleaseEvent),
    }[kind]
    send(QMouseEvent(act, QPointF(pos), QPointF(pos), button, buttons, NO_MODS))


def click(panel, pos: QPoint = MIDDLE) -> None:
    mouse(panel, "press", pos)
    mouse(panel, "release", pos)


def on_bar(panel, share: float) -> QPoint:
    line = panel._bar_geometry()[1]
    return QPoint(round(line.left() + share * line.width()), round(line.center().y()))


def shot(panel) -> QImage:
    img = QImage(panel.size(), QImage.Format.Format_RGB32)
    panel.render(img)
    return img


def beside_glyph(panel) -> QColor:
    return shot(panel).pixelColor(W // 2 + 60, H // 2)


def test_the_still_shows_until_a_frame_comes(panel):
    assert beside_glyph(panel) == BLUE
    panel.set_clip_frame(filled(GREEN))
    assert beside_glyph(panel) == GREEN


def test_the_play_glyph_leaves_with_the_first_play(panel):
    assert shot(panel).pixelColor(MIDDLE) != BLUE
    panel.set_clip_playing(True)
    assert shot(panel).pixelColor(MIDDLE) == BLUE   # playing, its first frame still to come
    panel.set_clip_frame(filled(GREEN))
    panel.set_clip_playing(False)
    assert shot(panel).pixelColor(MIDDLE) == GREEN


def test_a_clip_without_a_still_shows_the_glyph_and_the_delete_tint(panel, path):
    panel.set_image(None, None)
    panel.set_clip(path, None, None)
    assert beside_glyph(panel) == theme.bg_photo
    assert shot(panel).pixelColor(MIDDLE) != theme.bg_photo
    panel.state.toggle_delete(path)
    assert beside_glyph(panel).red() > theme.bg_photo.red() + 30


def test_the_same_clip_again_keeps_the_frame_the_zoom_and_the_time(panel, path):
    panel.set_clip_frame(filled(GREEN))
    panel.set_clip_clock(4000, 10_000)
    panel.zoom_in()
    panel.pan(30, 0)
    panel.set_clip(path, QPixmap.fromImage(filled(BLUE)), 10_000)
    assert beside_glyph(panel) == GREEN
    assert panel.is_zoomed and panel._pan_x == 30 and panel.clip_position == 4000


def test_a_clip_written_over_keeps_its_picture_until_the_new_still(panel, path):
    panel.set_clip_frame(filled(GREEN))
    panel.set_clip_clock(4000, 10_000)
    panel.set_clip_playing(True)
    panel.restart_clip()
    assert panel.is_clip and panel.current_path == path and panel.clip_position == 0
    panel.set_clip(path, None, 5000)
    assert beside_glyph(panel) == GREEN
    panel.set_clip(path, QPixmap.fromImage(filled(BLUE)), None)
    assert beside_glyph(panel) == BLUE


def test_a_frame_keeps_the_zoom_and_the_pan(panel):
    panel.zoom_in()
    panel.pan(30, 0)
    panel.set_clip_frame(filled(GREEN, (1920, 1080)))
    assert panel.is_zoomed and panel._pan_x == 30


def test_another_clip_starts_from_its_own_still(panel, path):
    panel.set_clip_frame(filled(GREEN))
    panel.set_clip_clock(4000, 10_000)
    panel.zoom_in()
    panel.set_clip(path.with_name("other.mp4"), QPixmap.fromImage(filled(BLUE)), 5000)
    assert beside_glyph(panel) == BLUE
    assert panel.clip_position == 0 and not panel.is_zoomed


def test_a_photo_after_a_clip_has_no_seek_bar_and_takes_no_frame(panel, path):
    assert panel.is_clip and panel.bottom_band() > name_band()
    panel.set_image(path.with_name("photo.jpg"), QPixmap.fromImage(filled(BLUE)))
    panel.set_clip_frame(filled(GREEN))
    panel.set_clip_clock(500, 1000)
    assert not panel.is_clip and panel.bottom_band() == name_band()
    assert panel.clip_position == 0
    assert shot(panel).pixelColor(MIDDLE) == BLUE


def test_the_seek_bar_fills_up_to_the_position(panel):
    panel.set_clip_clock(5000, 10_000)
    img = shot(panel)
    assert img.pixelColor(on_bar(panel, 0.25)) == theme.accent
    assert img.pixelColor(on_bar(panel, 0.75)) == theme.bg_seek


def test_a_length_the_header_lacked_comes_with_the_clock(panel, path, said):
    panel.set_clip(path.with_name("b.mkv"), None, None)
    click(panel, on_bar(panel, 0.5))
    assert said == []
    panel.set_clip_clock(0, 8000)
    panel.set_clip_clock(100, 0)   # a player that does not know it yet takes nothing away
    click(panel, on_bar(panel, 0.5))
    assert said == [pytest.approx(4000, abs=20)]


@pytest.mark.parametrize("size", [(160, 120), (420, 300)])
def test_a_small_panel_keeps_a_line_to_seek_on(panel, size, said):
    panel.resize(*size)
    panel.set_clip_clock(0, 3_723_000)
    shot(panel)
    assert panel._bar_geometry()[1].width() >= 40
    click(panel, on_bar(panel, 1.0))
    assert said == [pytest.approx(3_723_000, rel=0.02)]


# ── a range on the seek bar ───────────────────────────────────────────────────

def bounds(panel) -> list[int]:
    """Where in ms the marks stand, told by their color above the line."""
    img, line = shot(panel), panel._bar_geometry()[1]
    y = round(line.center().y()) - 4
    lit = [x for x in range(round(line.left()) - 3, round(line.right()) + 3)
           if img.pixelColor(x, y).lightness() > 130]
    groups = [x for x in lit if x - 1 not in lit]
    return [round((x + 1 - line.left()) / line.width() * 10_000) for x in groups]


@pytest.mark.parametrize("start, end, marks", [
    (3000, 8000, [3000, 8000]), (3000, None, [3000, 10_000]), (None, 8000, [0, 8000]),
    (0, 10_000, [0, 10_000]), (3000, 99_999, [3000, 10_000]), (None, None, []),
])
def test_a_range_marks_its_bounds(panel, start, end, marks):
    panel.set_clip_clock(5000, 10_000)
    panel.set_clip_range(start, end)
    line = panel._bar_geometry()[1]
    found = [ms for ms in bounds(panel) if abs(ms - 5000) > 200]   # less the knob
    assert found == pytest.approx(marks, abs=2 / line.width() * 10_000)


def test_the_line_dims_outside_the_range_only(panel):
    panel.set_clip_clock(5000, 10_000)
    panel.set_clip_range(3000, 8000)
    img = shot(panel)
    before, played, ahead, after = (img.pixelColor(on_bar(panel, share)) for share in (0.15, 0.4, 0.65, 0.9))
    assert played == theme.accent and ahead == theme.bg_seek
    assert theme.bg_panel_name.lightness() < after.lightness() < theme.bg_seek.lightness()
    assert theme.bg_panel_name.blue() < before.blue() < theme.accent.blue()


def test_a_bound_shows_over_the_knob(panel):
    panel.set_clip_clock(3000, 10_000)
    panel.set_clip_range(3000, None)
    assert shot(panel).pixelColor(on_bar(panel, 0.3)).lightness() > theme.accent.lightness() + 30


def test_a_range_stays_with_its_clip_only(panel, path):
    plain = shot(panel)
    panel.set_clip_range(3000, 8000)
    ranged = shot(panel)
    assert ranged != plain
    panel.set_clip(path, QPixmap.fromImage(filled(BLUE)), 10_000)
    assert shot(panel) == ranged
    panel.set_clip(path.with_name("other.mp4"), None, 10_000)
    panel.set_clip(path, QPixmap.fromImage(filled(BLUE)), 10_000)
    assert shot(panel) == plain


def test_a_range_waits_for_the_length(panel, path):
    panel.set_clip(path.with_name("b.mkv"), None, None)
    panel.set_clip_range(3000, None)
    shot(panel)
    panel.set_clip_clock(0, 10_000)
    assert bounds(panel)[-2:] == pytest.approx([3000, 10_000], abs=50)


# ── mouse ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("zoomed", [False, True])
def test_a_click_on_the_picture_counts_on_release(panel, said, zoomed):
    if zoomed:
        panel.zoom_in()
    mouse(panel, "press", MIDDLE)
    assert said == []
    mouse(panel, "release", MIDDLE)
    assert said == ["click"]


def test_the_click_that_activates_the_panel_counts_too(panel, said):
    panel.set_active(False)
    panel.panel_clicked.connect(lambda: said.append("active"))
    click(panel)
    assert said == ["active", "click"]


def test_a_drag_from_the_picture_takes_the_file_out(panel, said, path):
    mouse(panel, "press", MIDDLE)
    mouse(panel, "move", MIDDLE + QPoint(60, 0))
    mouse(panel, "release", MIDDLE)
    assert said == [path]


def test_a_zoomed_drag_pans_and_is_no_click_even_back_at_its_start(panel, said):
    panel.zoom_in()
    mouse(panel, "press", MIDDLE)
    mouse(panel, "move", MIDDLE + QPoint(60, 0))
    assert panel._pan_x == 60
    mouse(panel, "move", MIDDLE)
    mouse(panel, "release", MIDDLE)
    assert said == []


def test_a_hold_that_became_a_file_drag_is_no_click(panel, said):
    panel.zoom_in()
    mouse(panel, "press", MIDDLE)
    end = time.monotonic() + 2
    while panel._hold.isActive() and time.monotonic() < end:
        QApplication.processEvents()
    assert panel._file_drag
    mouse(panel, "release", MIDDLE)
    assert said == []


def test_a_press_that_outlives_its_clip_is_no_click(panel, said, path):
    mouse(panel, "press", MIDDLE)
    panel.set_clip(path.with_name("other.mp4"), None, 5000)
    mouse(panel, "release", MIDDLE)
    assert said == []


@pytest.mark.parametrize("zoomed", [False, True])
def test_the_seek_bar_follows_the_mouse_and_neither_pans_nor_drags(panel, said, zoomed):
    if zoomed:
        panel.zoom_in()
    mouse(panel, "press", on_bar(panel, 0.2))
    mouse(panel, "move", on_bar(panel, 0.6))
    mouse(panel, "move", QPoint(W + 200, 10))    # off the bar the drag goes on
    mouse(panel, "move", QPoint(-50, 10))
    mouse(panel, "release", QPoint(-50, 10))
    mouse(panel, "move", on_bar(panel, 0.6))
    assert said == [pytest.approx(2000, abs=20), pytest.approx(6000, abs=20), 10_000, 0]
    assert panel._pan_x == 0


def test_a_press_on_the_time_does_nothing(panel, said):
    pos = QPoint(W - 20, on_bar(panel, 0).y())
    mouse(panel, "press", pos)
    mouse(panel, "move", pos - QPoint(200, 0))
    mouse(panel, "release", pos)
    assert said == []


def test_a_click_on_a_photo_asks_for_nothing(panel, said, path):
    panel.set_image(path.with_name("photo.jpg"), QPixmap.fromImage(filled(BLUE)))
    click(panel)
    click(panel, QPoint(W // 2, H - 15))
    assert said == []


def test_a_photo_drags_out_from_where_a_clip_has_its_seek_bar(panel, said, path):
    photo = path.with_name("photo.jpg")
    panel.set_image(photo, QPixmap.fromImage(filled(BLUE)))
    mouse(panel, "press", QPoint(W // 2, H - 15))
    mouse(panel, "move", QPoint(W // 2 + 60, H - 15))
    assert said == [photo]


def test_zooming_in_and_back_out_ends_at_fit(panel):
    for _ in range(5):
        panel.zoom_in()
    assert panel.is_zoomed
    for _ in range(5):
        panel.zoom_out()
    assert not panel.is_zoomed


@pytest.mark.parametrize("lost", ["pressed again", "hidden"])
def test_a_seek_bar_press_whose_release_was_lost_moves_nothing_later(panel, said, lost):
    panel.show()
    mouse(panel, "press", on_bar(panel, 0.5))
    if lost == "hidden":
        panel.hide()
        panel.show()
    else:
        mouse(panel, "press", MIDDLE)
    said.clear()
    mouse(panel, "move", MIDDLE + QPoint(2, 0))
    assert said == []


@pytest.mark.parametrize("ms, now, total", [(0, "0:00", "0:01"), (400, "0:00", "0:01"), (1000, "0:01", "0:01")])
def test_the_first_second_reads_zero_and_the_length_never_does(panel, ms, now, total):
    panel.set_clip_clock(ms, max(ms, 600))
    assert panel._bar_geometry()[2:4] == (now, f" / {total}")
