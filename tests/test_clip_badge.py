"""The play triangle and length on a video, wherever its still shows."""

import pytest
from PyQt6.QtCore import QRect
from PyQt6.QtGui import QColor, QImage, QPainter

from photocull import clip_badge, drag, grid_panel, settings
from photocull.clip_badge import paint_badge
from photocull.grid_panel import GridPanel, tally
from photocull.loader import ImageLoader
from photocull.state import AppState

from conftest import cache_thumb, save_clip, save_photo, scene

BACK = QColor(200, 60, 60)


def painted(rect: QRect, seconds) -> QRect:
    """What the badge covers of a 400 x 400 canvas."""
    img = QImage(400, 400, QImage.Format.Format_RGB32)
    img.fill(BACK)
    p = QPainter(img)
    paint_badge(p, rect, seconds)
    p.end()
    hit = [(x, y) for y in range(400) for x in range(400) if img.pixelColor(x, y) != BACK]
    xs, ys = zip(*hit)
    return QRect(min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1)


@pytest.mark.parametrize("size", [(130, 95), (180, 140), (360, 360)])
def test_the_badge_sits_inside_the_bottom_right_corner(qapp, size):
    cell = QRect(20, 20, *size)
    badge = painted(cell, 3723)
    assert cell.contains(badge)
    assert 0 < cell.right() - badge.right() <= 8 and 0 < cell.bottom() - badge.bottom() <= 8


def test_a_clip_of_unknown_length_shows_the_triangle_alone(qapp):
    cell = QRect(0, 0, 180, 140)
    assert painted(cell, None).width() < painted(cell, 0).width() < painted(cell, 3723).width()


@pytest.fixture
def badges(monkeypatch):
    """The lengths asked for, by the module that drew them."""
    drawn = []
    for module in (grid_panel, drag):
        monkeypatch.setattr(module, "paint_badge", lambda _p, _rect, seconds: drawn.append(seconds))
    return drawn


@pytest.fixture
def grid(qapp, folder):
    made = []

    def build() -> GridPanel:
        loader = ImageLoader()
        made.append(loader)
        panel = GridPanel(AppState.from_directory(folder), loader)
        panel.resize(800, 600)
        return panel

    yield build
    for loader in made:
        loader._thumb_pool.waitForDone(10000)


def test_the_grid_badges_videos_only_with_or_without_a_picture(folder, grid, badges):
    cache_thumb(save_photo(scene(1), folder / "a.jpg"))
    cache_thumb(save_clip(folder / "b.mp4", "turned"))
    (folder / "c.mkv").write_bytes(b"no header to read")
    grid().grab()
    assert sorted(badges, key=str) == [2.0, None]


def test_a_band_counts_photos_and_videos_apart(folder, grid, monkeypatch):
    monkeypatch.setattr(settings, "grouping", lambda _recursive: "date")
    for name in ("a.jpg", "b.jpg", "c.mp4"):
        (folder / name).touch()
    panel = grid()
    panel.grab()
    assert list(panel._tallies.values()) == ["2 photos, 1 video"]


def test_a_tally_names_only_the_kinds_there_are(folder):
    photos = [folder / f"{i}.jpg" for i in range(3)]
    clips = [folder / f"{i}.mov" for i in range(2)]
    assert tally(photos) == "3 photos" and tally(photos[:1]) == "1 photo"
    assert tally(clips) == "2 videos"
    assert tally(clips + photos) == "3 photos, 2 videos"


def test_the_drag_card_badges_the_video_in_front(qapp, folder, badges):
    clip = save_clip(folder / "a.mp4", "turned")
    drag.drag_pixmap([None, None], 2, None, 1.0, front=clip)
    assert badges == [2.0]
    drag.drag_pixmap([None], 1, None, 1.0, front=folder / "a.jpg")
    drag.drag_pixmap([None], 1, None, 1.0)
    assert len(badges) == 1


def test_the_badge_leaves_the_painter_as_it_was(qapp):
    img = QImage(200, 200, QImage.Format.Format_RGB32)
    p = QPainter(img)
    p.setPen(BACK)
    font = p.font()
    clip_badge.paint_badge(p, QRect(0, 0, 180, 140), 5)
    assert p.pen().color() == BACK and p.font() == font
    p.end()
