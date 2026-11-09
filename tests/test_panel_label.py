"""The file name on an image panel: a dark pill that reads over a white
screenshot, with the folder of a tree open a step dimmer than the name."""

from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap

from photocull import image_panel, theme
from photocull.image_panel import ImagePanel, _fit_name
from photocull.state import AppState

FOLDER = "2026-11-05-trophies-round-2/"
NAME = "2-trophies-B-rarity-cards-achievements.png"


def luminance(c: QColor) -> float:
    def lin(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(c.redF()) + 0.7152 * lin(c.greenF()) + 0.0722 * lin(c.blueF())


def contrast(a: QColor, b: QColor) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.fixture
def fm(qapp) -> QFontMetrics:
    font = QFont()
    font.setPointSize(10)
    return QFontMetrics(font)


def panel_on(tmp_path: Path, rel: str, size=(900, 600), fill=Qt.GlobalColor.white) -> ImagePanel:
    path = tmp_path / rel
    state = AppState(directory=tmp_path, images=[path], recursive="/" in rel)
    panel = ImagePanel(state)
    panel.resize(*size)
    pixmap = QPixmap(*size)
    pixmap.fill(fill)
    panel.set_image(path, pixmap)
    return panel


def painted(panel, monkeypatch) -> list[tuple[str, QColor]]:
    """Every string the panel paints, with the pen it was painted in."""
    seen, real = [], QPainter.drawText

    def record(painter, *args):
        if isinstance(args[-1], str):
            seen.append((args[-1], painter.pen().color()))
        return real(painter, *args)

    with monkeypatch.context() as mp:
        mp.setattr(QPainter, "drawText", record)
        panel.grab()
    return seen


def test_label_colors_read_on_the_pill_and_it_stays_quiet_over_a_dark_shot():
    pill = image_panel._NAME_BG
    assert pill.alpha() == 255
    assert contrast(image_panel._NAME_FG, pill) >= 4.5
    assert contrast(image_panel._FOLDER_FG, pill) >= 3
    assert luminance(image_panel._FOLDER_FG) < luminance(image_panel._NAME_FG)
    assert image_panel._NAME_FG != QColor(255, 255, 255)
    assert contrast(pill, QColor(0, 0, 0)) < 1.5
    assert contrast(pill, theme.bg) < 1.5


def test_the_name_sits_on_a_dark_pill_over_a_white_shot(tmp_path, fm):
    panel = panel_on(tmp_path, "IMG_4734.JPG")
    img = panel.grab().toImage()
    h = img.height()
    margin, pad = image_panel._NAME_MARGIN, image_panel._NAME_PAD_X
    y = h - margin - (fm.height() + 2 * image_panel._NAME_PAD_Y) // 2
    pill = img.pixelColor(margin + pad // 2, y)
    assert img.pixelColor(panel.width() // 2, 40).lightness() == 255
    assert pill.lightness() < 128
    row = [img.pixelColor(x, y).lightness() for x in range(margin + pad, margin + pad + 120)]
    assert max(row) > pill.lightness() + 60   # the name itself, light on the pill
    assert img.pixelColor(panel.width() - margin - 4, y).lightness() == 255   # the pill ends with the name


def test_the_pill_keeps_one_tone_across_a_letterbox_edge(tmp_path, fm):
    panel = panel_on(tmp_path, NAME)
    shot = QPixmap(600, 600)   # square in a 900 wide panel: bars to either side
    shot.fill(Qt.GlobalColor.white)
    panel.set_image(panel._path, shot)
    img = panel.grab().toImage()
    edge = (panel.width() - shot.width()) // 2
    assert image_panel._NAME_MARGIN + fm.horizontalAdvance(NAME) > edge + 20
    top = img.height() - image_panel.name_band() + 1   # the pill's top pad, above the glyphs
    assert img.pixelColor(edge - 10, 40) != img.pixelColor(edge + 10, 40)
    assert img.pixelColor(edge - 10, top) == img.pixelColor(edge + 10, top)


def test_a_tree_label_draws_the_folder_dimmer_than_the_name(tmp_path, monkeypatch):
    panel = panel_on(tmp_path, FOLDER + NAME, size=(1400, 800))
    texts = painted(panel, monkeypatch)
    assert [t for t, _ in texts] == [FOLDER, NAME]
    (_, folder_pen), (_, name_pen) = texts
    assert luminance(folder_pen) < luminance(name_pen)


def test_a_flat_label_is_the_bare_name(tmp_path, monkeypatch):
    panel = panel_on(tmp_path, "IMG_4734.JPG")
    assert [t for t, _ in painted(panel, monkeypatch)] == ["IMG_4734.JPG"]


def test_a_long_path_cuts_the_folder_before_the_name(fm):
    rel = FOLDER + NAME
    width = fm.horizontalAdvance
    assert _fit_name(fm, rel, width(rel) + 2) == (FOLDER, NAME)

    room = width(NAME) + width("…/") + width("trophies-round-2/")
    folder, name = _fit_name(fm, rel, room)
    assert name == NAME
    assert folder.startswith("…") and folder.endswith("/") and folder != FOLDER
    assert width(folder) + width(name) <= room

    room = width(NAME) - 4 * fm.averageCharWidth()
    folder, name = _fit_name(fm, rel, room)
    assert folder == "…/"
    assert "…" in name and name.startswith("2-") and name.endswith(".png")
    assert width(folder) + width(name) <= room


def test_a_long_flat_name_is_cut_in_the_middle(fm):
    room = fm.horizontalAdvance(NAME) // 2
    folder, name = _fit_name(fm, NAME, room)
    assert folder == ""
    assert "…" in name and name.startswith("2-") and name.endswith(".png")
    assert fm.horizontalAdvance(name) <= room
