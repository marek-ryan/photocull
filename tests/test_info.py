"""The image info panel: the folder and the file name on top, sized to fit
inside its panel and refitted as the panel or the photo changes."""

import os

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QKeyEvent
from PyQt6.QtWidgets import QApplication, QLabel

from photocull import session, settings, theme
from photocull.window import InfoOverlay

from conftest import save_photo, scene
from test_panel_label import contrast

LONG = "4-inventory-C-tall-scroll-loadout-and-crafting-queue-final-pass.png"


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    monkeypatch.setattr(settings, "show_hidden", False)
    monkeypatch.setattr(settings, "date_source", "mtime")


@pytest.fixture
def tree(folder):
    """Newest first: top.png, the long name in round-2, then round-1's photo."""
    for i, rel in enumerate(("round-1/A-1-morning.png", f"round-2/{LONG}", "top.png")):
        path = folder / rel
        path.parent.mkdir(exist_ok=True)
        save_photo(scene(i), path)
        os.utime(path, (1_750_000_000 + i,) * 2)
    session.forget(folder)
    session.forget(folder, recursive=True)
    return folder


def press(win, key, text=""):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text))
    for _ in range(3):
        QApplication.processEvents()


def shown(open_window, folder, recursive=True, size=(1366, 768)):
    win = open_window(folder, recursive)
    win.resize(*size)
    win.show()
    QApplication.processEvents()
    return win


def info_on(win, name) -> InfoOverlay:
    win.panel_imgs[win.active_panel] = next(
        i for i, p in enumerate(win.state.images) if p.name == name)
    win._refresh_all()
    press(win, Qt.Key.Key_I, "i")
    overlay = win._info_overlays[win.active_panel]
    assert overlay.isVisible()
    return overlay


def plain(label: QLabel) -> str:
    return label.text().replace("​", "")


def keys(overlay) -> list[str]:
    grid = overlay._grid
    return [grid.itemAtPosition(r, 0).widget().text() for r in range(grid.rowCount())
            if grid.itemAtPosition(r, 0)]


def lines(label: QLabel) -> float:
    return label.height() / label.fontMetrics().lineSpacing()


def cap(overlay) -> int:
    return min(InfoOverlay._MAX_W, int(overlay.parentWidget().width() * InfoOverlay._MAX_SHARE))


def fits_its_panel(overlay) -> bool:
    return overlay.parentWidget().rect().contains(overlay.geometry())


def test_a_tree_open_names_the_round_folder_above_the_file(open_window, tree):
    overlay = info_on(shown(open_window, tree), "A-1-morning.png")
    assert plain(overlay._folder_lbl) == "round-1/"
    assert plain(overlay._name_lbl) == "A-1-morning.png"
    assert overlay._folder_lbl.y() < overlay._name_lbl.y()
    assert "File" not in keys(overlay)
    assert {"Size", "Dimensions"} <= set(keys(overlay))


def test_a_top_photo_or_a_flat_open_names_the_open_folder(open_window, tree):
    overlay = info_on(shown(open_window, tree), "top.png")
    assert plain(overlay._folder_lbl) == f"{tree.name}/"

    overlay = info_on(shown(open_window, tree / "round-1", recursive=False), "A-1-morning.png")
    assert plain(overlay._folder_lbl) == "round-1/"


def test_a_short_name_keeps_one_line_at_its_natural_width(open_window, tree):
    overlay = info_on(shown(open_window, tree), "top.png")
    assert overlay.width() < cap(overlay)
    assert lines(overlay._name_lbl) < 1.5
    assert overlay._name_lbl.width() >= overlay._name_lbl.fontMetrics().horizontalAdvance("top.png")


def test_a_long_name_wraps_inside_its_panel_in_4_up(open_window, tree):
    win = shown(open_window, tree)
    press(win, Qt.Key.Key_4, "4")
    overlay = info_on(win, LONG)
    assert overlay.width() <= cap(overlay)
    assert fits_its_panel(overlay)
    assert lines(overlay._name_lbl) > 1.5
    assert plain(overlay._name_lbl) == LONG


def test_the_panel_refits_on_layout_change_navigation_and_resize(open_window, tree):
    win = shown(open_window, tree, size=(1920, 1080))
    overlay = info_on(win, LONG)
    slot = win._info_overlays.index(overlay)
    wide = overlay.width()
    assert wide <= cap(overlay)

    press(win, Qt.Key.Key_4, "4")
    assert overlay.isVisible()
    wrapped = overlay.width()
    assert wrapped < wide
    assert wrapped <= cap(overlay) and fits_its_panel(overlay)

    win._move_panel(slot, -1)   # to top.png, the newest
    assert plain(overlay._name_lbl) == "top.png"
    assert overlay.width() < wrapped
    assert lines(overlay._name_lbl) < 1.5

    win._move_panel(slot, 1)
    win.resize(1100, 700)
    for _ in range(3):
        QApplication.processEvents()
    assert overlay.width() <= cap(overlay) and fits_its_panel(overlay)


def test_keys_and_hint_read_on_the_panel_and_a_theme_switch_restyles(open_window, tree, monkeypatch):
    bg = QColor("#0e0e0e")
    assert contrast(QColor(InfoOverlay._KEY), bg) >= 4
    assert contrast(QColor(InfoOverlay._FOLDER), bg) >= 4.5
    assert 3 <= contrast(QColor(InfoOverlay._HINT), QColor("#090909")) < 4.5   # still a hint

    win = shown(open_window, tree)
    overlay = info_on(win, "top.png")
    monkeypatch.setattr(theme, "_active", theme.PRESETS["orange"])
    win._apply_theme()
    assert theme.PRESETS["orange"].accent_hex in overlay._title_lbl.styleSheet()
    assert overlay.isVisible() and fits_its_panel(overlay)
