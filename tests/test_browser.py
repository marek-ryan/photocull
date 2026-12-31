import json
import os
import string
import time
from datetime import datetime
from pathlib import Path

import pytest
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import (
    QColor, QFocusEvent, QFontMetrics, QFontMetricsF, QKeyEvent, QPixmap, QWheelEvent,
)
from PyQt6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from photocull import browser as browser_module, settings, state, theme
from photocull.browser import Entry, FileBrowserWidget, ThreePaneBrowser
from photocull.state import Mark
from photocull.loader import THUMB_SIZE

from conftest import save_clip, save_photo, scene

NONE = Qt.KeyboardModifier.NoModifier
CTRL = Qt.KeyboardModifier.ControlModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier

KINDS = {"sidebar": (FileBrowserWidget, 260), "overlay": (ThreePaneBrowser, 900)}


class Host(QWidget):
    """Stands in for the main window and records the keys a browser passes up."""

    def __init__(self):
        super().__init__()
        self.keys = []

    def keyPressEvent(self, event):
        self.keys.append((event.key(), event.modifiers()))


def send(widget, key, text="", mods=NONE):
    """Delivers a key the way Qt does, so an ignored one reaches the host."""
    QApplication.sendEvent(widget, QKeyEvent(QKeyEvent.Type.KeyPress, key, mods, text))


def type_keys(widget, keys: str):
    """Types like a keyboard: Shift goes down on its own before a capital."""
    for ch in keys:
        if ch.isupper():
            send(widget, Qt.Key.Key_Shift, mods=SHIFT)
        send(widget, Qt.Key(ord(ch.upper())), ch, SHIFT if ch.isupper() else NONE)


def filter_by(browser, text: str):
    """Narrows the list by name, through whichever key starts the filter."""
    send(browser, Qt.Key.Key_F, "f")
    type_keys(browser, text)


def wheel(folders, notches):
    """Scrolls a list down by hand, as a mouse wheel does."""
    view = folders.viewport()
    pos = QPointF(view.rect().center())
    QApplication.sendEvent(view, QWheelEvent(
        pos, view.mapToGlobal(pos), QPoint(), QPoint(0, -120 * notches),
        Qt.MouseButton.NoButton, NONE, Qt.ScrollPhase.NoScrollPhase, False))


def hovered(browser):
    return browser._entries[browser._filtered[browser._cursor]][0]


def pane(browser):
    """The list the cursor moves in."""
    return browser._list if isinstance(browser, FileBrowserWidget) else browser._center


def listed(browser) -> list[str]:
    """Folder names on screen, without the sidebar's ../ row."""
    return [r.text.removesuffix("/") for r in pane(browser)._rows if r.kind != "up"]


def count(browser, path):
    return next(r.count for r in pane(browser)._rows if r.text == path.name + "/")


def hover(browser, path):
    for _ in range(len(browser._filtered)):
        send(browser, Qt.Key.Key_K, "k")
    for _ in range(len(browser._filtered)):
        if hovered(browser) == path:
            return
        send(browser, Qt.Key.Key_J, "j")
    assert hovered(browser) == path


def settle():
    """Runs the deferred deletes and the layout passes a rebuild queues."""
    for _ in range(3):
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        QApplication.processEvents()


def wait_until(done, timeout=5.0):
    end = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < end, "timed out"
        QApplication.processEvents()
        time.sleep(0.01)


def hex_color(color: str) -> str:
    return QColor(color).name()


def backgrounds(folders) -> dict[int, str]:
    """Background of each row wholly on screen, read left of its glyph."""
    settle()
    img = folders.viewport().grab().toImage()
    scroll = folders.verticalScrollBar().value()
    tops = {i: folders._TOP + i * folders.ROW_H - scroll for i in range(len(folders._rows))}
    return {i: QColor(img.pixel(2, top + folders.ROW_H // 2)).name()
            for i, top in tops.items() if top >= 0 and top + folders.ROW_H <= img.height()}


def painted(folders) -> list[tuple[QRect, int, str, str]]:
    """Every string a repaint of the list draws, as (rect, px, text, color)."""
    calls = []
    real = browser_module._FolderList._text

    def record(p, rect, px, color, text):
        calls.append((rect, px, text, hex_color(color)))
        real(p, rect, px, color, text)

    settle()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(browser_module._FolderList, "_text", staticmethod(record))
        folders.viewport().grab()
    return calls


def drawn(folders) -> dict[int, list[tuple[str, str]]]:
    """Strings painted on screen as (text, color) per row, left to right, glyphs left out."""
    calls = painted(folders)
    view = folders.viewport().rect()
    scroll = folders.verticalScrollBar().value()
    rows = {}
    for rect, _, text, color in sorted(calls, key=lambda c: (c[0].y(), c[0].x())):
        if text not in ("▶", "↑") and rect.intersects(view):
            row = (rect.center().y() + scroll - folders._TOP) // folders.ROW_H
            rows.setdefault(row, []).append((text, color))
    return rows


def dates(folders) -> list[str]:
    """The dates the rows paint, top to bottom; a row without one is skipped."""
    return [date[0] for date in map(folders._date, range(len(folders._rows))) if date]


def cursor_on_screen(browser) -> bool:
    """The cursor background is on the hovered row, and on no other."""
    cursor = theme.bg_cursor if isinstance(browser, FileBrowserWidget) else theme.bg_cursor_3p
    rows = [i for i, bg in backgrounds(pane(browser)).items() if bg == hex_color(cursor)]
    return rows == [browser._cursor]


def here_on_screen(browser) -> bool:
    """The overlay's parent pane highlights the current folder's row, and no other."""
    left = browser._left
    rows = [i for i, bg in backgrounds(left).items() if bg == hex_color(theme.bg_parent_sel)]
    return len(rows) == 1 and drawn(left)[rows[0]] == [(browser._current.name + "/", "#ffffff")]


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """root/{alpha: 2 images, beta: empty, gamma: 1 image + inner/, .secret/}"""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(browser_module, "_MARKS_FILE", tmp_path / "marks.json")
    monkeypatch.setattr(browser_module, "_MARKS", {})
    monkeypatch.setattr(browser_module, "_PREV_DIR", None)
    monkeypatch.setattr(settings, "show_hidden", False)
    root = tmp_path / "root"
    for name, images in (("alpha", 2), ("beta", 0), ("gamma", 1), (".secret", 0)):
        (root / name).mkdir(parents=True)
        for i in range(images):
            (root / name / f"IMG_{i}.jpg").touch()
    (root / "alpha" / ".hidden.jpg").touch()
    (root / "gamma" / "notes.txt").touch()
    (root / "gamma" / "inner").mkdir()
    return root


@pytest.fixture(params=list(KINDS))
def browser(request, qapp, tree):
    cls, width = KINDS[request.param]
    host = Host()
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 0, 0, 0)
    widget = cls()
    if cls is FileBrowserWidget:
        widget.setFixedWidth(width)
    lay.addWidget(widget)
    host.resize(width, 400)
    host.show()
    widget.set_directory(tree)
    QApplication.processEvents()
    yield widget
    host.close()
    host.deleteLater()


sidebar_only = pytest.mark.parametrize("browser", ["sidebar"], indirect=True)
overlay_only = pytest.mark.parametrize("browser", ["overlay"], indirect=True)


def test_folders_sort_by_name_with_their_image_counts(browser, tree):
    assert listed(browser) == ["alpha", "beta", "gamma"]
    assert [count(browser, tree / n) for n in listed(browser)] == [2, 0, 1]
    assert browser._path_lbl.toolTip() == str(tree)


@pytest.fixture
def aged(tree):
    """tree plus two empty folders with extensions, each given its own mtime.
    A folder with photos counts by its newest one, so theirs are aged too."""
    for name in ("x.b", "y.a"):
        (tree / name).mkdir()
    for photo, stamp in (("alpha/IMG_0.jpg", 900), ("alpha/IMG_1.jpg", 1000),
                         ("alpha/.hidden.jpg", 1000), ("gamma/IMG_0.jpg", 2000)):
        os.utime(tree / photo, (stamp, stamp))
    for name, stamp in (("alpha", 1000), ("gamma", 2000), ("beta", 3000), ("x.b", 500), ("y.a", 400)):
        os.utime(tree / name, (stamp, stamp))
    return tree


@pytest.mark.parametrize("chord, order", [
    ("on", "alpha beta gamma x.b y.a"),
    ("oN", "y.a x.b gamma beta alpha"),
    ("om", "beta gamma alpha x.b y.a"),
    ("oM", "y.a x.b alpha gamma beta"),
    ("os", "alpha gamma beta x.b y.a"),     # folders by image count
    ("oS", "beta x.b y.a gamma alpha"),     # ties stay A-Z either way
    ("oe", "alpha beta gamma y.a x.b"),
    ("oE", "x.b y.a alpha beta gamma"),
])
def test_o_chords_sort_the_folders(browser, aged, chord, order):
    browser.set_directory(aged)
    type_keys(browser, chord)
    assert listed(browser) == order.split()
    assert browser._pending_key is None and not browser._popup.isVisible()
    if isinstance(browser, FileBrowserWidget):
        assert pane(browser)._rows[0].kind == "up"
    browser.set_directory(aged / "alpha")
    send(browser, Qt.Key.Key_H, "h")
    assert listed(browser) == order.split() and hovered(browser) == aged / "alpha"


@pytest.mark.parametrize("chord, folders, images", [
    ("oN", "y.a x.b gamma beta alpha", "c.heic b.png a.jpg"),
    ("om", "beta gamma alpha x.b y.a", "a.jpg c.heic b.png"),
    ("os", "alpha gamma beta x.b y.a", "b.png a.jpg c.heic"),   # images by bytes
    ("oe", "alpha beta gamma y.a x.b", "c.heic a.jpg b.png"),
])
def test_o_chords_sort_the_images_under_the_folders(browser, aged, chord, folders, images):
    for name, stamp, size in (("a.jpg", 3000, 20), ("b.png", 1000, 30), ("c.heic", 2000, 10)):
        (aged / name).write_bytes(b"x" * size)
        os.utime(aged / name, (stamp, stamp))
    browser.set_directory(aged)
    type_keys(browser, chord)
    assert listed(browser) == folders.split() + images.split()


@overlay_only
@pytest.mark.parametrize("chord, folders, images", [
    ("om", "beta gamma alpha x.b y.a", "a.jpg c.heic b.png"),
    ("oN", "y.a x.b gamma beta alpha", "c.heic b.png a.jpg"),
    ("os", "alpha gamma beta x.b y.a", "b.png a.jpg c.heic"),
])
def test_overlay_side_panes_follow_the_sort(browser, aged, chord, folders, images):
    for name, stamp, size in (("a.jpg", 3000, 20), ("b.png", 1000, 30), ("c.heic", 2000, 10)):
        (aged / name).write_bytes(b"x" * size)
        os.utime(aged / name, (stamp, stamp))
    browser.set_directory(aged / "alpha")
    type_keys(browser, chord)
    assert [r.text.removesuffix("/") for r in browser._left._rows] == folders.split()
    assert here_on_screen(browser)
    os.utime(aged, (4000, 4000))   # the newest beside it, so om lists it first
    browser.set_directory(aged.parent)
    hover(browser, aged)
    assert [r.text.removesuffix("/") for r in browser._right._rows] == (
        folders.split() + images.split())


@overlay_only
def test_overlay_side_panes_resort_with_the_other_browser(browser, aged):
    browser.set_directory(aged / "alpha")
    settings.set_browser_sort("mtime", False)
    browser.resort()
    assert [r.text for r in browser._left._rows][0] == "beta/"
    assert here_on_screen(browser)


def test_or_reverses_whatever_sort_is_on(browser, aged):
    browser.set_directory(aged)
    type_keys(browser, "or")
    assert listed(browser) == "y.a x.b gamma beta alpha".split()
    type_keys(browser, "omor")
    assert listed(browser) == "y.a x.b alpha gamma beta".split()
    type_keys(browser, "or")
    assert listed(browser) == "beta gamma alpha x.b y.a".split()


def test_o_waits_for_a_sort_key_and_escape_or_a_stray_key_drops_it(browser, tree):
    send(browser, Qt.Key.Key_O, "o")
    assert browser._pending_key == "o" and browser._popup.isVisible()
    assert browser._popup._title.startswith("SORT BY")
    send(browser, Qt.Key.Key_Escape)
    type_keys(browser, "ox")
    assert browser._pending_key is None and not browser._popup.isVisible()
    assert settings.browser_sort == "name" and listed(browser) == ["alpha", "beta", "gamma"]
    assert browser.parent().keys == []


def key_rows(popup) -> list[tuple[str, str, bool]]:
    return [(cell.key, cell.text, cell.current) for cell in popup._cells]


@pytest.mark.parametrize("prefix, title, keys", [
    ("g", "GO TO", "ghjk"), ("o", "SORT BY", "nmser"), ("u", "UNSET", "m")])
def test_g_o_and_u_list_their_keys_in_the_popup(browser, tree, prefix, title, keys):
    roomy(browser)
    send(browser, Qt.Key(ord(prefix.upper())), prefix)
    popup = browser._popup
    win = popup.window()
    assert popup.isVisible() and popup._title.startswith(title)
    assert "".join(key for key, _, _ in key_rows(popup)) == keys
    assert win.rect().contains(popup_rect(browser))
    assert popup_rect(browser).bottom() < browser._foot.mapTo(win, QPoint(0, 0)).y()
    assert popup._title_width() + 2 * popup._PAD <= popup.width()
    fm = browser_module._metrics(popup._PX)
    for cell in popup._cells:
        assert popup.rect().contains(cell.rect)
        assert popup._KEY_W + popup._GAP + fm.horizontalAdvance(cell.text) <= cell.rect.width()
    send(browser, Qt.Key.Key_Escape)
    assert not popup.isVisible() and browser._pending_key is None


def test_keys_go_to_more_columns_when_the_popup_is_short_of_height(qapp):
    host = QWidget()
    popup = browser_module.KeyPopup(host)
    keys = [(ch, f"setting {ch}", "on", False) for ch in "hdsmgbf"]
    popup.show_keys("SETTINGS", keys, QRect(0, 0, 900, 150))
    assert popup.height() <= 150 and len({c.rect.x() for c in popup._cells}) > 1
    assert all(popup.rect().contains(cell.rect) for cell in popup._cells)
    host.deleteLater()


def test_a_key_popup_follows_the_browser_as_it_resizes(browser, tree):
    roomy(browser)
    send(browser, Qt.Key.Key_G, "g")
    host = browser.parent()
    host.resize(host.width(), 300)
    settle()
    win = browser.window()
    assert browser._popup.isVisible()
    assert popup_rect(browser).bottom() == browser._foot.mapTo(win, QPoint(0, 0)).y() - 1


def test_the_sort_popup_marks_the_sort_in_use(browser, tree):
    type_keys(browser, "o")
    assert [(key, on) for key, _, on in key_rows(browser._popup)] == [
        ("n", True), ("m", False), ("s", False), ("e", False), ("r", False)]
    send(browser, Qt.Key.Key_Escape)
    type_keys(browser, "oMo")
    assert [(key, on) for key, _, on in key_rows(browser._popup)] == [
        ("n", False), ("m", True), ("s", False), ("e", False), ("r", True)]


@pytest.mark.parametrize("key, text, line", [
    (Qt.Key.Key_F, "f", "_fbar"), (Qt.Key.Key_N, "n", "_nbar")])
def test_a_prompt_takes_the_bottom_line_and_the_list_stays_put(browser, tree, key, text, line):
    view = pane(browser)
    where = lambda: QRect(view.mapTo(browser, QPoint(0, 0)), view.size())
    before = where()
    send(browser, key, text)
    settle()
    bar = getattr(browser, line)
    assert bar.isVisible() and not browser._hints.isVisible() and where() == before
    assert bar.mapTo(browser, QPoint(0, bar.height())).y() == browser.height()
    send(browser, Qt.Key.Key_Escape)
    settle()
    assert browser._hints.isVisible() and not bar.isVisible() and where() == before


@pytest.mark.parametrize("prefix", ["o", "m", "'"])
def test_a_modifier_pressed_on_its_own_keeps_the_chord_waiting(browser, tree, prefix):
    type_keys(browser, prefix)
    for key, mods in ((Qt.Key.Key_Shift, SHIFT), (Qt.Key.Key_Control, CTRL),
                      (Qt.Key.Key_Alt, Qt.KeyboardModifier.AltModifier),
                      (Qt.Key.Key_Meta, Qt.KeyboardModifier.MetaModifier)):
        send(browser, key, mods=mods)
    assert browser._pending_key == prefix and not browser._naming
    assert browser.parent().keys == []


def shown_text(label) -> str:
    """What a label paints, where its text() keeps the whole string."""
    return QLabel.text(label)


def test_the_header_shortens_home_and_cuts_the_path_from_the_left(browser, tmp_path):
    rounds = tmp_path / "home" / "Documents" / "Data (Sync)" / "Design rounds" / "Atlas"
    deep = rounds / "2026-11-05-grid-bands-round-2"
    deep.mkdir(parents=True)
    browser.set_directory(deep)
    settle()
    label = browser._path_lbl
    assert label.text() == "~/Documents/Data (Sync)/Design rounds/Atlas/2026-11-05-grid-bands-round-2"
    assert shown_text(label).endswith("round-2")
    assert label.fontMetrics().horizontalAdvance(shown_text(label)) <= label.width()
    if isinstance(browser, FileBrowserWidget):
        assert shown_text(label).startswith("…")
    browser.set_directory(tmp_path / "home")
    settle()
    assert shown_text(label) == "~"


def test_a_long_path_never_widens_the_header(browser, tmp_path):
    deep = tmp_path / ("x" * 80) / ("y" * 80) / ("z" * 80)
    deep.mkdir(parents=True)
    browser.set_directory(deep)
    settle()
    assert browser._hdr.minimumSizeHint().width() < 300
    assert shown_text(browser._path_lbl).endswith("z" * 10)


@overlay_only
def test_the_overlay_fits_a_half_tiled_window(browser, tmp_path):
    deep = tmp_path / ("x" * 80) / ("y" * 80)
    deep.mkdir(parents=True)
    browser.set_directory(deep)
    host = browser.parent()
    host.resize(683, 400)
    settle()
    assert browser.minimumSizeHint().width() <= 683 and host.width() == 683
    hints = browser._hints
    assert hints.text() == browser._HINTS and shown_text(hints).endswith("…")
    assert hints.fontMetrics().horizontalAdvance(shown_text(hints)) <= hints.width()


def test_the_header_names_the_sort_unless_it_is_the_default(browser, tree):
    assert browser._sort_lbl.isVisible() and browser._sort_lbl.text() == "name A-Z"
    type_keys(browser, "oS")
    assert browser._sort_lbl.text() == "smallest first"
    type_keys(browser, "oN")
    assert browser._sort_lbl.text() == "name Z-A"
    type_keys(browser, "oM")
    assert browser._sort_lbl.text() == "oldest first"
    type_keys(browser, "om")   # newest first
    assert not browser._sort_lbl.isVisible()


def test_the_cursor_stays_on_its_folder_through_a_sort(browser, tree):
    hover(browser, tree / "alpha")
    type_keys(browser, "oN")
    assert listed(browser) == ["gamma", "beta", "alpha"]
    assert hovered(browser) == tree / "alpha" and cursor_on_screen(browser)


def test_the_sort_is_saved_and_new_browsers_use_it(browser, tree, monkeypatch):
    for name in ("show_hidden", "dynamic_select", "date_source", "persist_marks",
                 "group_mode", "group_similar", "last_dir", "last_recursive"):
        monkeypatch.setattr(settings, name, getattr(settings, name))
    type_keys(browser, "oS")
    settings.browser_sort, settings.browser_sort_reverse = "name", False
    settings.load_persisted()
    assert (settings.browser_sort, settings.browser_sort_reverse) == ("size", True)
    other = (ThreePaneBrowser if isinstance(browser, FileBrowserWidget) else FileBrowserWidget)()
    other.set_directory(tree)
    assert listed(other) == ["beta", "gamma", "alpha"]
    other.deleteLater()


_SORT_SETTINGS = ("browser_sort", "browser_sort_reverse", "date_source")


def test_fresh_settings_sort_newest_first_and_saved_ones_are_kept(monkeypatch):
    from PyQt6.QtCore import QSettings
    for name in ("show_hidden", "dynamic_select", "date_source", "persist_marks", "group_mode",
                 "group_similar", "last_dir", "last_recursive", "live_refresh"):
        monkeypatch.setattr(settings, name, getattr(settings, name))
    loaded = lambda: (settings.browser_sort, settings.browser_sort_reverse, settings.date_source)
    qs = QSettings("photocull", "photocull")
    keep = {k: qs.value(k) for k in _SORT_SETTINGS if qs.contains(k)}
    try:
        for k in _SORT_SETTINGS:
            qs.remove(k)
        settings.load_persisted()
        assert loaded() == ("mtime", False, "mtime")
        qs.setValue("browser_sort", "bogus")
        qs.setValue("date_source", "bogus")
        settings.load_persisted()
        assert loaded() == ("mtime", False, "mtime")
        qs.setValue("browser_sort", "name")
        qs.setValue("date_source", "capture")
        settings.load_persisted()
        assert loaded() == ("name", False, "capture")
        settings.set_browser_sort("bogus", True)
        settings.set_date_source("bogus")
        assert loaded() == ("mtime", True, "mtime")
    finally:
        for k in _SORT_SETTINGS:
            qs.remove(k)
        for k, v in keep.items():
            qs.setValue(k, v)


@pytest.fixture
def culled(tmp_path, monkeypatch):
    """cull/{old: photos at 1000 and 2000, new: one at 3000, empty: its own 2500}"""
    monkeypatch.setattr(settings, "show_hidden", False)
    monkeypatch.setattr(settings, "browser_sort", "mtime")
    root = tmp_path / "cull"
    for name, stamps in (("old", (1000, 2000)), ("new", (3000,)), ("empty", ())):
        (root / name).mkdir(parents=True)
        for i, stamp in enumerate(stamps):
            photo = root / name / f"IMG_{i}.jpg"
            photo.touch()
            os.utime(photo, (stamp, stamp))
    os.utime(root / "empty", (2500, 2500))
    return root


def by_time(root: Path) -> list[str]:
    return [d.name for d in browser_module._beside(root / "old")]


def test_a_folder_sorts_by_its_newest_photo_not_its_own_mtime(culled):
    assert by_time(culled) == ["new", "empty", "old"]
    (culled / "old" / "IMG_0.jpg").unlink()   # the older one; old's own mtime is now
    assert by_time(culled) == ["new", "empty", "old"]
    (culled / "new" / "IMG_0.jpg").unlink()   # no photos left, so its own time counts
    assert by_time(culled) == ["new", "empty", "old"]
    os.utime(culled / "new", (1500, 1500))
    assert by_time(culled) == ["empty", "old", "new"]


def test_a_folder_s_time_is_read_again_when_its_entries_change(culled, monkeypatch):
    assert by_time(culled) == ["new", "empty", "old"]
    photo = culled / "old" / "IMG_9.jpg"
    photo.touch()
    os.utime(photo, (4000, 4000))
    os.utime(culled / "old", (6000, 6000))   # a clock too coarse may not move it on its own
    assert by_time(culled) == ["old", "new", "empty"]
    hidden = culled / "empty" / ".IMG_0.jpg"
    hidden.touch()
    os.utime(hidden, (5000, 5000))
    os.utime(culled / "empty", (2500, 2500))
    assert by_time(culled) == ["old", "new", "empty"]
    monkeypatch.setattr(settings, "show_hidden", True)
    assert by_time(culled) == ["empty", "old", "new"]


def test_a_folder_s_time_leaves_out_hidden_videos(culled, monkeypatch):
    video = culled / "old" / "a.mp4"
    video.touch()
    os.utime(video, (5000, 5000))
    os.utime(culled / "old", (1000, 1000))
    assert by_time(culled) == ["old", "new", "empty"]
    monkeypatch.setattr(settings, "show_videos", False)
    assert by_time(culled) == ["new", "empty", "old"]


def test_the_browser_lists_photos_in_the_order_they_open(browser, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "browser_sort", "mtime")
    monkeypatch.setattr(settings, "date_source", "mtime")
    shots = tmp_path / "shots"
    shots.mkdir()
    for name, stamp in (("b.jpg", 3000), ("A.png", 1000), ("c.jpg", 5000),
                        ("d.heic", 2000), ("e.jpg", 3000), ("a2.jpg", 3000)):
        (shots / name).touch()
        os.utime(shots / name, (stamp, stamp))
    browser.set_directory(shots)
    opened = state.AppState.from_directory(shots).images
    assert listed(browser) == [p.name for p in opened] == [
        "c.jpg", "a2.jpg", "b.jpg", "e.jpg", "d.heic", "A.png"]


def test_sorts_keep_folders_above_files_and_the_parent_row_on_top(tree, monkeypatch):
    small, big = tree / "small.jpg", tree / "big.jpg"
    small.write_bytes(b"x" * 10)
    big.write_bytes(b"x" * 300)
    up = browser_module.Entry(tree.parent, -1)
    dirs = [browser_module.Entry(tree / "alpha", 2), browser_module.Entry(tree / "beta", 0)]
    files = [browser_module.Entry(small, 0, False), browser_module.Entry(big, 0, False)]
    for key in ("name", "mtime", "size", "ext"):
        for reverse in (False, True):
            monkeypatch.setattr(settings, "browser_sort", key)
            monkeypatch.setattr(settings, "browser_sort_reverse", reverse)
            out = browser_module._sort_entries(files + dirs + [up])
            assert out[0] == up and sorted(out[1:3]) == sorted(dirs)
            assert sorted(out[3:]) == sorted(files)
    monkeypatch.setattr(settings, "browser_sort", "size")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    assert [e.path.name for e in browser_module._sort_entries(files + dirs)] == [
        "alpha", "beta", "big.jpg", "small.jpg"]


def test_h_lands_on_the_folder_it_came_from_and_l_goes_back_in(browser, tree):
    browser.set_directory(tree / "gamma")
    send(browser, Qt.Key.Key_H, "h")
    assert browser._current == tree and hovered(browser) == tree / "gamma"
    assert browser._path_lbl.toolTip() == str(tree)
    send(browser, Qt.Key.Key_L, "l")
    assert browser._current == tree / "gamma" and listed(browser) == ["inner", "IMG_0.jpg"]


def test_j_and_k_move_the_cursor_and_stop_at_the_ends(browser, tree):
    rows = len(browser._filtered)
    for _ in range(rows + 2):
        send(browser, Qt.Key.Key_J, "j")
    assert browser._cursor == rows - 1 and hovered(browser) == tree / "gamma"
    send(browser, Qt.Key.Key_Up)
    assert hovered(browser) == tree / "beta"
    send(browser, Qt.Key.Key_Down)
    assert hovered(browser) == tree / "gamma"
    for _ in range(rows + 2):
        send(browser, Qt.Key.Key_K, "k")
    assert browser._cursor == 0


def test_shift_g_and_gg_jump_to_the_last_and_first_entry(browser, tree):
    for i in range(40):
        (tree / "many" / f"d{i:02d}").mkdir(parents=True)
    (tree / "many" / "IMG_9.jpg").touch()
    browser.set_directory(tree / "many")
    settle()
    type_keys(browser, "G")
    assert hovered(browser) == tree / "many" / "IMG_9.jpg" and cursor_on_screen(browser)
    assert not browser.owns_next_key() and not browser._popup.isVisible()
    type_keys(browser, "gg")
    assert browser._cursor == 0 and cursor_on_screen(browser)
    assert not browser.owns_next_key() and browser._current == tree / "many"


def test_shift_g_and_gg_stay_inside_the_filter(browser, tree):
    for name in ("delta", "theta", "zeta"):
        (tree / name).mkdir()
    browser.set_directory(tree)
    filter_by(browser, "ta")
    send(browser, Qt.Key.Key_Return)
    assert listed(browser) == ["beta", "delta", "theta", "zeta"]
    type_keys(browser, "G")
    assert hovered(browser) == tree / "zeta"
    type_keys(browser, "gg")
    first = tree / "beta" if isinstance(browser, ThreePaneBrowser) else tree.parent
    assert hovered(browser) == first and listed(browser) == ["beta", "delta", "theta", "zeta"]


def test_f_filters_by_name_and_escape_clears_it(browser, tree):
    (tree / "Amber").mkdir()
    browser.set_directory(tree)
    send(browser, Qt.Key.Key_F, "f")
    type_keys(browser, "aM")
    assert listed(browser) == ["Amber", "gamma"] and browser._current == tree
    assert not browser._pending_key
    send(browser, Qt.Key.Key_Backspace)
    assert listed(browser) == ["alpha", "Amber", "beta", "gamma"]
    type_keys(browser, "lph")
    assert listed(browser) == ["alpha"] and browser._current == tree
    send(browser, Qt.Key.Key_Escape)
    assert listed(browser) == ["alpha", "Amber", "beta", "gamma"]
    assert not browser._filtering and not browser._filter_text


def test_enter_keeps_the_filter_until_the_folder_changes(browser, tree):
    send(browser, Qt.Key.Key_F, "f")
    type_keys(browser, "am")
    send(browser, Qt.Key.Key_Return)
    assert not browser._filtering and listed(browser) == ["gamma"]
    send(browser, Qt.Key.Key_H, "h")
    assert browser._current == tree.parent and "root" in listed(browser)
    assert not browser._filter_text


def test_a_filter_that_hides_the_hovered_folder_moves_the_cursor_onto_a_match(browser, tree):
    opened = []
    browser.directory_selected.connect(opened.append)
    hover(browser, tree / "gamma")
    send(browser, Qt.Key.Key_F, "f")
    type_keys(browser, "al")
    send(browser, Qt.Key.Key_Return)
    assert hovered(browser) == tree / "alpha" and cursor_on_screen(browser)
    send(browser, Qt.Key.Key_L, "l")
    assert browser._current == tree / "alpha" and not opened


def test_a_relist_closes_the_filter_prompt(browser, tree):
    send(browser, Qt.Key.Key_F, "f")
    type_keys(browser, "in")
    browser.set_directory(tree / "gamma")
    assert not browser._filtering and not browser._fbar.isVisible()
    assert listed(browser) == ["inner", "IMG_0.jpg"]


def test_m_sets_a_mark_and_quote_jumps_back_to_it(browser, tree):
    browser.set_directory(tree / "alpha")
    send(browser, Qt.Key.Key_M, "m")
    assert browser._popup.isVisible()
    send(browser, Qt.Key.Key_A, "a")
    assert not browser._popup.isVisible()
    assert browser_module._MARKS == {"a": tree / "alpha"}
    assert json.loads(browser_module._MARKS_FILE.read_text()) == {"a": str(tree / "alpha")}
    browser.set_directory(tree / "beta")
    send(browser, Qt.Key.Key_Apostrophe, "'")
    assert browser._popup.isVisible()
    send(browser, Qt.Key.Key_A, "a")
    assert browser._current == tree / "alpha" and not browser._popup.isVisible()


def test_marks_take_letters_and_digits_and_overwrite(browser, tree):
    send(browser, Qt.Key.Key_M, "m")
    send(browser, Qt.Key.Key_7, "7")
    browser.set_directory(tree / "gamma")
    send(browser, Qt.Key.Key_M, "m")
    send(browser, Qt.Key.Key_7, "7")
    send(browser, Qt.Key.Key_M, "m")
    send(browser, Qt.Key.Key_Period, ".")
    assert browser_module._MARKS == {"7": tree / "gamma"}


def marks_listed(browser) -> list[str]:
    popup = browser._popup
    if not popup._cells:
        return [popup._note]
    return [text for cell in popup._cells for text in (cell.key, cell.text)]


def popup_rect(browser) -> QRect:
    """The key popup in the coordinates of the window it floats over."""
    popup = browser._popup
    return QRect(popup.mapTo(popup.window(), QPoint(0, 0)), popup.size())


def roomy(browser):
    """Widens the window around the browser, as the panels beside a sidebar do."""
    browser.parent().resize(1000, 400)
    settle()


def assert_nothing_clipped(browser):
    popup = browser._popup
    assert popup.window().rect().contains(popup_rect(browser))
    for i, cell in enumerate(popup._cells):
        assert popup.rect().contains(cell.rect)
        room = cell.rect.width() - popup._KEY_W - popup._GAP
        assert browser_module._metrics(11).horizontalAdvance(cell.text) <= room
        assert not any(cell.rect.intersects(c.rect) for c in popup._cells[i + 1:])


def test_the_marks_popup_lists_marks_by_key(browser, tree):
    roomy(browser)
    browser_module._MARKS.update({"b": tree / "gamma", "a": tree / "alpha"})
    send(browser, Qt.Key.Key_Apostrophe, "'")
    assert marks_listed(browser) == ["a", str(tree / "alpha"), "b", str(tree / "gamma")]
    send(browser, Qt.Key.Key_Escape)
    browser_module._MARKS.clear()
    send(browser, Qt.Key.Key_M, "m")
    assert marks_listed(browser) == ["(no marks set — press a key to create one)"]


def test_a_mark_path_a_fraction_wider_than_its_rounded_width_is_shown_whole(browser, tree):
    roomy(browser)
    font = browser_module._font(browser._popup._PX)
    fm, exact = QFontMetrics(font), QFontMetricsF(font)
    path = next((p for p in (tree / ("n" * k) for k in range(1, 60))
                 if exact.horizontalAdvance(str(p)) > fm.horizontalAdvance(str(p))), None)
    if path is None:
        pytest.skip("every advance of this font is a whole pixel")
    path.mkdir()
    browser_module._MARKS.update({"a": path})
    send(browser, Qt.Key.Key_Apostrophe, "'")
    assert marks_listed(browser) == ["a", str(path)]


def test_the_marks_popup_shortens_home_to_a_tilde(browser, tmp_path):
    home = tmp_path / "home"
    (home / "Pictures").mkdir()
    browser_module._MARKS.update({"h": home, "p": home / "Pictures"})
    send(browser, Qt.Key.Key_Apostrophe, "'")
    assert marks_listed(browser) == ["h", "~", "p", "~/Pictures"]


def test_the_marks_popup_fits_every_mark_in_columns(browser, tree):
    roomy(browser)
    keys = string.ascii_letters[:40]
    for i, ch in enumerate(keys):
        browser_module._MARKS[ch] = tree / ("alpha", "beta", "gamma")[i % 3]
    send(browser, Qt.Key.Key_Apostrophe, "'")
    popup = browser._popup
    assert popup.isVisible() and marks_listed(browser)[::2] == sorted(keys)
    assert len({c.rect.x() for c in popup._cells}) > 1
    assert_nothing_clipped(browser)
    assert popup_rect(browser).bottom() < browser._hints.mapTo(browser.window(), QPoint(0, 0)).y()


def test_the_marks_popup_elides_long_paths_to_fit(browser, tree):
    roomy(browser)
    deep = tree / ("a long folder name " * 12).strip()
    deep.mkdir()
    browser_module._MARKS.update({"a": deep, "b": tree / "beta"})
    send(browser, Qt.Key.Key_Apostrophe, "'")
    texts = marks_listed(browser)
    assert texts[1] != str(deep) and "…" in texts[1] and texts[3] == str(tree / "beta")
    assert_nothing_clipped(browser)


def test_the_marks_popup_says_how_many_marks_have_no_room(browser, tree):
    browser.parent().resize(browser.parent().width(), 150)
    settle()
    keys = string.ascii_letters + string.digits
    browser_module._MARKS.update({ch: tree / "alpha" for ch in keys})
    send(browser, Qt.Key.Key_Apostrophe, "'")
    popup = browser._popup
    shown = len(popup._cells)
    assert 0 < shown < len(keys) and popup._more == f"+{len(keys) - shown} more"
    assert_nothing_clipped(browser)


def test_um_deletes_a_mark_and_saves(browser, tree):
    browser_module._MARKS.update({"a": tree / "alpha", "b": tree / "beta"})
    send(browser, Qt.Key.Key_U, "u")
    assert browser._popup.isVisible() and browser._popup._title == "UNSET"
    send(browser, Qt.Key.Key_M, "m")
    popup = browser._popup
    assert popup.isVisible() and popup._title.startswith("DELETE MARK")
    assert marks_listed(browser)[::2] == ["a", "b"]
    send(browser, Qt.Key.Key_A, "a")
    assert browser_module._MARKS == {"b": tree / "beta"} and not popup.isVisible()
    assert json.loads(browser_module._MARKS_FILE.read_text()) == {"b": str(tree / "beta")}
    assert browser._current == tree and not browser.parent().keys


@pytest.mark.parametrize("keys", ["umz", "umB", "um\x1b", "ux"])
def test_um_with_an_unknown_key_only_closes_the_popup(browser, tree, keys):
    browser_module._MARKS.update({"a": tree / "alpha", "b": tree / "beta"})
    for ch in keys:
        key = Qt.Key.Key_Escape if ch == "\x1b" else Qt.Key(ord(ch.upper()))
        send(browser, key, "" if ch == "\x1b" else ch)
    assert browser_module._MARKS == {"a": tree / "alpha", "b": tree / "beta"}
    assert not browser_module._MARKS_FILE.exists()
    assert browser._pending_key is None and not browser._popup.isVisible()
    assert browser._current == tree
    assert not browser.parent().keys


def test_the_marks_popup_hides_with_the_browser(browser, tree):
    browser_module._MARKS["a"] = tree / "alpha"
    send(browser, Qt.Key.Key_M, "m")
    assert browser._popup.isVisible()
    browser.hide()
    assert not browser._popup.isVisible()


def test_marks_tell_upper_and_lower_case_apart(browser, tree):
    browser.set_directory(tree / "alpha")
    type_keys(browser, "ma")
    browser.set_directory(tree / "gamma")
    type_keys(browser, "mA")
    assert browser_module._MARKS == {"a": tree / "alpha", "A": tree / "gamma"}
    type_keys(browser, "'a")
    assert browser._current == tree / "alpha"
    type_keys(browser, "'A")
    assert browser._current == tree / "gamma"


def test_saved_marks_load_without_folders_that_are_gone(tree):
    browser_module._MARKS_FILE.write_text(json.dumps({
        "a": str(tree / "alpha"), "b": str(tree / "gone"),
        "c": str(tree / "gamma" / "notes.txt"), "dd": str(tree / "beta")}))
    browser_module._load_marks()
    assert browser_module._MARKS == {"a": tree / "alpha"}


def test_unknown_marks_and_escape_leave_the_folder_alone(browser, tree):
    browser_module._MARKS["d"] = tree / "gone"
    send(browser, Qt.Key.Key_Apostrophe, "'")
    send(browser, Qt.Key.Key_Z, "z")
    send(browser, Qt.Key.Key_Apostrophe, "'")
    send(browser, Qt.Key.Key_D, "d")
    send(browser, Qt.Key.Key_M, "m")
    send(browser, Qt.Key.Key_Escape)
    assert browser._current == tree and browser._pending_key is None
    assert browser_module._MARKS == {"d": tree / "gone"}
    assert not browser._popup.isVisible()


def test_two_quotes_go_back_and_forth(browser, tree):
    browser.set_directory(tree / "alpha")
    browser.set_directory(tree / "gamma" / "inner")
    type_keys(browser, "''")
    assert browser._current == tree / "alpha"
    type_keys(browser, "''")
    assert browser._current == tree / "gamma" / "inner"


def test_a_hidden_toggle_keeps_the_cursor_on_its_folder(browser, tree, monkeypatch):
    (tree / ".h").mkdir()
    hover(browser, tree / "gamma")
    monkeypatch.setattr(settings, "show_hidden", True)
    browser.set_directory(tree)   # what the window's hidden toggle does
    assert ".h" in listed(browser)
    assert hovered(browser) == tree / "gamma" and cursor_on_screen(browser)


def test_a_relist_keeps_a_committed_filter(browser, tree):
    filter_by(browser, "a")
    send(browser, Qt.Key.Key_Return)
    hover(browser, tree / "gamma")
    browser.set_directory(tree)
    assert browser._filter_text == "a" and listed(browser) == ["alpha", "beta", "gamma"]
    assert hovered(browser) == tree / "gamma"


def test_a_relist_keeps_an_open_prompt(browser, tree):
    filter_by(browser, "al")
    browser.set_directory(tree)
    assert browser._filtering and browser._fbar.isVisible()
    type_keys(browser, "p")
    assert listed(browser) == ["alpha"]


def test_a_relist_puts_the_cursor_beside_a_folder_that_went(browser, tree):
    hover(browser, tree / "beta")
    (tree / "beta").rmdir()
    browser.set_directory(tree)
    assert listed(browser) == ["alpha", "gamma"]
    assert hovered(browser) == tree / "gamma"


def test_a_relist_keeps_a_list_scrolled_by_hand(browser, tree):
    for i in range(40):
        (tree / "many" / f"d{i:02d}").mkdir(parents=True)
    browser.set_directory(tree / "many")
    settle()
    bar = pane(browser).verticalScrollBar()
    wheel(pane(browser), 3)
    scrolled = bar.value()
    (tree / "many" / "d99").mkdir()
    browser.set_directory(tree / "many")
    settle()
    assert bar.value() == scrolled and "d99" in listed(browser)


def test_a_browser_opened_again_on_its_folder_starts_at_the_top(browser, tree):
    hover(browser, tree / "gamma")
    browser.hide()
    browser.set_directory(tree)   # the window points it at the open folder, then shows it
    browser.show()
    assert browser._cursor == 0


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(settings, "live_refresh", True)


def rows_of(folders) -> list[str]:
    return [r.text for r in folders._rows]


def test_an_open_browser_lists_a_folder_made_in_it(live, browser, tree):
    hover(browser, tree / "gamma")
    (tree / "2026-11-06-new-round").mkdir()
    (tree / "2026-11-06-new-round" / "A-1-morning.png").touch()
    wait_until(lambda: "2026-11-06-new-round" in listed(browser))
    assert hovered(browser) == tree / "gamma" and cursor_on_screen(browser)
    assert count(browser, tree / "2026-11-06-new-round") == 1
    (tree / "beta").rmdir()
    wait_until(lambda: "beta" not in listed(browser))
    assert hovered(browser) == tree / "gamma"


def test_an_open_browser_counts_photos_landing_in_a_subfolder(live, browser, tree):
    (tree / "alpha" / "A-2-noon.png").touch()
    wait_until(lambda: count(browser, tree / "alpha") == 3)


@overlay_only
def test_the_overlay_side_panes_follow_their_folders(live, browser, tree):
    hover(browser, tree / "gamma")
    (tree / "gamma" / "B-2-noon.png").touch()
    wait_until(lambda: "B-2-noon.png" in rows_of(browser._right))
    browser.set_directory(tree / "alpha")
    (tree / "delta").mkdir()
    wait_until(lambda: "delta/" in rows_of(browser._left))
    assert here_on_screen(browser)


def test_a_closed_browser_stops_watching(live, browser, tree):
    assert browser._watch is not None and str(tree) in browser._watch.directories()
    browser.hide()
    assert browser._watch is None
    (tree / "delta").mkdir()
    browser.show()
    assert browser._watch is not None


def test_no_watch_with_live_refresh_off(browser, tree):
    assert browser._watch is None


def test_relisting_the_same_folder_keeps_the_way_back(browser, tree):
    browser.set_directory(tree / "alpha")
    browser.set_directory(tree / "gamma")
    browser.set_directory(tree / "gamma")   # the window relists on every open
    type_keys(browser, "''")
    assert browser._current == tree / "alpha"


@pytest.fixture(autouse=True)
def fresh_nav(monkeypatch):
    """Empty folder history and name order, which most tests here list in.
    The saved sort goes back to the default after."""
    monkeypatch.setattr(browser_module, "_HISTORY", browser_module._History())
    monkeypatch.setattr(settings, "browser_sort", "name")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    yield
    settings.set_browser_sort("mtime", False)


def back(browser):
    send(browser, Qt.Key.Key_H, "H", SHIFT)


def forward(browser):
    send(browser, Qt.Key.Key_L, "L", SHIFT)


def test_shift_h_and_l_step_back_and_forward_through_visited_folders(browser, tree):
    browser.set_directory(tree / "alpha")
    browser.set_directory(tree / "gamma")
    browser.set_directory(tree / "gamma" / "inner")
    back(browser)
    assert browser._current == tree / "gamma"
    back(browser)
    assert browser._current == tree / "alpha"
    forward(browser)
    assert browser._current == tree / "gamma"
    forward(browser)
    forward(browser)
    assert browser._current == tree / "gamma" / "inner"


def test_two_quotes_after_going_back_return_to_the_folder_left(browser, tree):
    browser.set_directory(tree / "alpha")
    browser.set_directory(tree / "gamma")
    back(browser)
    type_keys(browser, "''")
    assert browser._current == tree / "gamma"


def test_history_runs_back_to_the_first_folder_and_stops(browser, tree, tmp_path):
    browser.set_directory(tree / "alpha")
    back(browser)
    assert browser._current == tree
    for _ in range(3):
        back(browser)
    assert browser._current == tmp_path / "home"
    forward(browser)
    assert browser._current == tree


def test_h_and_l_follow_keyed_moves_and_land_on_the_folder_they_left(browser, tree):
    hover(browser, tree / "gamma")
    send(browser, Qt.Key.Key_L, "l")
    hover(browser, tree / "gamma" / "inner")
    send(browser, Qt.Key.Key_L, "l")
    assert browser._current == tree / "gamma" / "inner"
    send(browser, Qt.Key.Key_H, "h")
    send(browser, Qt.Key.Key_H, "h")
    back(browser)
    assert browser._current == tree / "gamma"
    back(browser)
    assert browser._current == tree / "gamma" / "inner"
    back(browser)
    back(browser)
    assert browser._current == tree and hovered(browser) == tree / "gamma"


def test_a_new_folder_after_going_back_drops_the_way_forward(browser, tree):
    browser.set_directory(tree / "alpha")
    browser.set_directory(tree / "gamma")
    back(browser)
    browser.set_directory(tree / "beta")
    forward(browser)
    assert browser._current == tree / "beta"
    back(browser)
    assert browser._current == tree / "alpha"
    back(browser)
    assert browser._current == tree


def test_history_skips_folders_that_are_gone(browser, tree):
    browser.set_directory(tree / "alpha")
    browser.set_directory(tree / "beta")
    browser.set_directory(tree / "gamma")
    (tree / "beta").rmdir()
    back(browser)
    assert browser._current == tree / "alpha"


def test_history_keeps_the_last_hundred_folders(browser, tree):
    many = [tree / "many" / f"d{i:03d}" for i in range(150)]
    for path in many:
        path.mkdir(parents=True)
        browser.set_directory(path)
    for _ in range(160):
        back(browser)
    assert browser._current == many[50]


def test_other_shifted_letters_act_as_their_plain_key(browser, tree):
    hover(browser, tree / "alpha")
    send(browser, Qt.Key.Key_J, "J", SHIFT)
    assert hovered(browser) == tree / "beta"
    send(browser, Qt.Key.Key_K, "K", SHIFT)
    assert hovered(browser) == tree / "alpha" and browser._current == tree


def test_both_browsers_share_one_history(browser, tree):
    browser.set_directory(tree / "alpha")
    browser.set_directory(tree / "gamma")
    host = Host()
    lay = QVBoxLayout(host)
    other = (ThreePaneBrowser if isinstance(browser, FileBrowserWidget) else FileBrowserWidget)()
    lay.addWidget(other)
    other.set_directory(tree / "beta")   # as the window does, before showing it
    host.show()
    back(other)
    assert other._current == tree / "gamma"
    back(other)
    assert other._current == tree / "alpha"
    forward(browser)
    assert browser._current == tree / "beta"
    host.close()
    host.deleteLater()


def test_gh_goes_home(browser, tree, tmp_path):
    send(browser, Qt.Key.Key_G, "g")
    send(browser, Qt.Key.Key_J, "j")
    assert browser._current == tree and browser._cursor == 0
    send(browser, Qt.Key.Key_G, "g")
    send(browser, Qt.Key.Key_H, "h")
    assert browser._current == tmp_path / "home"


def test_gj_and_gk_step_to_the_folders_beside_this_one(browser, tree):
    browser.set_directory(tree / "alpha")
    type_keys(browser, "gj")
    assert browser._current == tree / "beta"   # no photos, still a stop
    type_keys(browser, "gjgj")
    assert browser._current == tree / "gamma"   # the last one: it stays
    type_keys(browser, "gkgkgk")
    assert browser._current == tree / "alpha"
    assert browser._pending_key is None and not browser._popup.isVisible()
    browser.set_directory(Path("/"))
    type_keys(browser, "gj")
    assert browser._current == Path("/")


def test_gk_reaches_a_hidden_folder_only_with_show_hidden(browser, tree, monkeypatch):
    browser.set_directory(tree / "alpha")
    type_keys(browser, "gk")
    assert browser._current == tree / "alpha"
    monkeypatch.setattr(settings, "show_hidden", True)
    type_keys(browser, "gk")
    assert browser._current == tree / ".secret"


def test_gj_follows_the_order_the_parent_pane_shows(browser, aged):
    browser.set_directory(aged / "gamma")
    type_keys(browser, "om")   # newest first: beta gamma alpha x.b y.a
    type_keys(browser, "gj")
    assert browser._current == aged / "alpha"
    type_keys(browser, "gkgk")
    assert browser._current == aged / "beta"


def test_gj_is_a_visit_that_history_and_quotes_go_back_through(browser, tree):
    browser.set_directory(tree / "alpha")
    type_keys(browser, "gj")
    back(browser)
    assert browser._current == tree / "alpha"
    forward(browser)
    assert browser._current == tree / "beta"
    type_keys(browser, "''")
    assert browser._current == tree / "alpha"


def test_gj_steps_in_pick_mode_too(browser, tree):
    browser.set_mode("pick")
    browser.set_directory(tree / "alpha")
    type_keys(browser, "gj")
    assert browser._current == tree / "beta" and browser._mode == "pick"


def test_a_relist_drops_a_half_typed_sequence(browser, tree):
    send(browser, Qt.Key.Key_G, "g")
    browser.set_directory(tree / "gamma")
    assert browser._pending_key is None and not browser._popup.isVisible()
    send(browser, Qt.Key.Key_H, "h")
    assert browser._current == tree


def test_n_creates_a_folder_and_hovers_it(browser, tree):
    send(browser, Qt.Key.Key_N, "n")
    assert browser._naming
    type_keys(browser, "hix")
    send(browser, Qt.Key.Key_Backspace)
    type_keys(browser, "gh")
    assert browser._current == tree
    send(browser, Qt.Key.Key_Return)
    assert (tree / "high").is_dir() and hovered(browser) == tree / "high"
    assert not browser._naming and browser._current == tree


def test_n_makes_nested_folders_and_hovers_the_top_one(browser, tree):
    send(browser, Qt.Key.Key_N, "n")
    type_keys(browser, "trip/day 1")
    send(browser, Qt.Key.Key_Return)
    assert (tree / "trip" / "day 1").is_dir() and hovered(browser) == tree / "trip"


@pytest.mark.parametrize("name, error", [("alpha", "already exists"), ("../x", "invalid name")])
def test_n_refuses_bad_names_and_keeps_asking(browser, tree, name, error):
    send(browser, Qt.Key.Key_N, "n")
    type_keys(browser, name)
    send(browser, Qt.Key.Key_Return)
    assert browser._naming and browser._nerr.text() == error
    assert not (tree.parent / "x").exists()
    send(browser, Qt.Key.Key_Escape)
    assert not browser._naming and browser._current == tree


def test_n_with_no_name_cancels(browser, tree):
    send(browser, Qt.Key.Key_N, "n")
    send(browser, Qt.Key.Key_Return)
    assert not browser._naming and sorted(p.name for p in tree.iterdir()) == [
        ".secret", "alpha", "beta", "gamma"]


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Enter])
def test_enter_steps_into_a_folder_as_l_does(browser, tree, key):
    opened = []
    browser.directory_selected.connect(opened.append)
    hover(browser, tree / "alpha")
    send(browser, key)
    assert browser._current == tree / "alpha" and not opened


def test_e_is_no_browser_key_and_goes_on_to_the_window(browser, tree):
    opened = []
    browser.directory_selected.connect(opened.append)
    hover(browser, tree / "alpha")
    send(browser, Qt.Key.Key_E, "e")
    assert browser._current == tree and not opened
    assert [k for k, _ in browser.parent().keys] == [Qt.Key.Key_E]


def test_pick_mode_picks_destinations(browser, tree):
    opened, picked = [], []
    browser.directory_selected.connect(opened.append)
    browser.destination_picked.connect(picked.append)
    browser.set_mode("pick")
    assert browser._mode_lbl.text() == "PICK DESTINATION"
    hover(browser, tree / "beta")
    send(browser, Qt.Key.Key_E, "E", SHIFT)   # the folder under the cursor
    send(browser, Qt.Key.Key_Return)          # the folder it is in
    assert picked == [tree / "beta", tree] and not opened and browser._current == tree
    send(browser, Qt.Key.Key_L, "l")
    assert browser._current == tree / "beta" and len(picked) == 2
    browser.set_mode("open")
    assert browser._mode_lbl.text() == "BROWSE"


@pytest.mark.parametrize("show", [False, True])
def test_hidden_folders_and_images_only_with_show_hidden(browser, tree, monkeypatch, show):
    monkeypatch.setattr(settings, "show_hidden", show)
    browser.set_directory(tree)
    assert (".secret" in listed(browser)) == show
    assert count(browser, tree / "alpha") == (3 if show else 2)


def test_uppercase_camera_extensions_count_as_images(browser, tree):
    opened = []
    browser.directory_selected.connect(opened.append)
    (tree / "camera").mkdir()
    for name in ("IMG_0001.JPG", "IMG_0002.HEIC", "MVI_0003.THM"):
        (tree / "camera" / name).touch()
    browser.set_directory(tree)
    assert count(browser, tree / "camera") == 2
    hover(browser, tree / "camera")
    send(browser, Qt.Key.Key_L, "l")
    assert listed(browser) == ["IMG_0001.JPG", "IMG_0002.HEIC"] and not opened


def test_images_list_under_the_folders_by_name(browser, tree):
    for name in ("b.PNG", "A.jpg", "c.HEIC", "notes.txt", "clip.srt"):
        (tree / name).touch()
    browser.set_directory(tree)
    assert listed(browser) == ["alpha", "beta", "gamma", "A.jpg", "b.PNG", "c.HEIC"]
    assert [e for e in browser._entries if not e.is_dir] == [
        Entry(tree / n, 0, is_dir=False) for n in ("A.jpg", "b.PNG", "c.HEIC")]


@pytest.mark.parametrize("show", [False, True])
def test_videos_list_and_count_with_the_photos_unless_hidden(browser, tree, monkeypatch, show):
    monkeypatch.setattr(settings, "show_videos", show)
    for name in ("MVI_0003.MOV", "a.mp4"):
        (tree / "alpha" / name).touch()
    browser.set_directory(tree)
    assert count(browser, tree / "alpha") == (4 if show else 2)
    browser.set_directory(tree / "alpha")
    photos = ["IMG_0.jpg", "IMG_1.jpg"]
    assert listed(browser) == (["a.mp4", *photos, "MVI_0003.MOV"] if show else photos)


@pytest.mark.parametrize("show", [False, True])
def test_hidden_images_list_only_with_show_hidden(browser, tree, monkeypatch, show):
    monkeypatch.setattr(settings, "show_hidden", show)
    browser.set_directory(tree / "alpha")
    names = [".hidden.jpg", "IMG_0.jpg", "IMG_1.jpg"]
    assert listed(browser) == (names if show else names[1:])


def test_image_rows_paint_dimmer_than_folders_and_without_a_badge(browser, tree):
    lit, dim, image = map(hex_color, (theme.fg_dir_hex, theme.fg_dim_hex, theme.fg_file_hex))
    date = hex_color(theme.fg_date_hex)
    (tree / "gamma" / "inner" / "IMG_0.jpg").touch()
    browser.set_directory(tree / "gamma")
    inner, photo = dates(pane(browser))
    rows = [[("inner/", lit), (inner, date), ("1", hex_color(theme.accent_hex))],
            [("IMG_0.jpg", image), (photo, date)]]
    if isinstance(browser, FileBrowserWidget):
        rows.insert(0, [("../", dim)])
    assert drawn(pane(browser)) == dict(enumerate(rows))
    assert QColor(dim).lightness() < QColor(image).lightness() < QColor(lit).lightness()


@pytest.mark.parametrize("key, text", [
    (Qt.Key.Key_Return, ""), (Qt.Key.Key_Enter, ""), (Qt.Key.Key_L, "l")],
    ids=["return", "enter", "l"])
def test_enter_and_l_on_an_image_open_it(browser, tree, key, text):
    opened = []
    browser.directory_selected.connect(opened.append)
    browser.set_directory(tree / "gamma")
    hover(browser, tree / "gamma" / "IMG_0.jpg")
    send(browser, key, text)
    assert opened == [tree / "gamma" / "IMG_0.jpg"] and browser._current == tree / "gamma"


def test_the_filter_matches_image_names(browser, tree):
    browser.set_directory(tree / "alpha")
    filter_by(browser, "_1")
    assert listed(browser) == ["IMG_1.jpg"]


def test_pick_mode_lists_folders_only(browser, tree):
    browser.set_directory(tree / "gamma")
    hover(browser, tree / "gamma" / "inner")
    browser.set_mode("pick")
    assert listed(browser) == ["inner"] and hovered(browser) == tree / "gamma" / "inner"
    browser.set_directory(tree / "alpha")
    assert listed(browser) == []
    browser.set_mode("open")
    assert listed(browser) == ["IMG_0.jpg", "IMG_1.jpg"]


@pytest.mark.parametrize("sort", ["name", "mtime"])
def test_a_folder_of_3000_images_lists_with_one_stat_per_file(browser, tree, monkeypatch, sort):
    monkeypatch.setattr(settings, "browser_sort", sort)
    big = tree / "big"
    big.mkdir()
    for i in range(3000):
        (big / f"IMG_{i:04d}.jpg").touch()
    stats = []
    real = os.stat
    monkeypatch.setattr(os, "stat", lambda *a, **k: stats.append(a) or real(*a, **k))
    browser.set_directory(big)
    assert len(listed(browser)) == 3000 and len(stats) < 3000 + 50   # one for sort and date


def test_set_directory_ignores_files(browser, tree):
    browser.set_directory(tree / "alpha" / "IMG_0.jpg")
    assert browser._current == tree


def test_escape_dismisses_and_o_does_not(browser):
    dismissed = []
    browser.dismissed.connect(lambda: dismissed.append(True))
    send(browser, Qt.Key.Key_O, "o")
    assert not dismissed
    send(browser, Qt.Key.Key_Escape)
    assert not dismissed and browser._pending_key is None
    send(browser, Qt.Key.Key_Escape)
    assert dismissed == [True]


def test_q_dismisses_and_stays_in_the_browser(browser):
    dismissed = []
    browser.dismissed.connect(lambda: dismissed.append(True))
    send(browser, Qt.Key.Key_Q, "q")
    assert dismissed == [True] and browser.parent().keys == []


def test_keys_it_does_not_use_reach_the_window(browser, tree):
    for key, ch in ((Qt.Key.Key_X, "x"), (Qt.Key.Key_S, "s")):
        send(browser, key, ch)
    send(browser, Qt.Key.Key_H, mods=CTRL)
    send(browser, Qt.Key.Key_U, "U", SHIFT)   # clears every selection, unlike u
    assert browser.parent().keys == [
        (Qt.Key.Key_X, NONE), (Qt.Key.Key_S, NONE), (Qt.Key.Key_H, CTRL), (Qt.Key.Key_U, SHIFT)]
    assert browser._pending_key is None
    assert browser._current == tree


def test_ctrl_jkl_go_to_the_window(browser, tree):
    for key in (Qt.Key.Key_J, Qt.Key.Key_K, Qt.Key.Key_L):
        send(browser, key, mods=CTRL)
    assert [k for k, _ in browser.parent().keys] == [
        Qt.Key.Key_J, Qt.Key.Key_K, Qt.Key.Key_L]
    assert browser._cursor == 0 and browser._current == tree


@pytest.mark.parametrize("key", [
    Qt.Key.Key_N, Qt.Key.Key_E, Qt.Key.Key_F, Qt.Key.Key_O, Qt.Key.Key_M, Qt.Key.Key_G,
    Qt.Key.Key_Q, Qt.Key.Key_Slash, Qt.Key.Key_Apostrophe])
@pytest.mark.parametrize("mods", [CTRL, CTRL | SHIFT])
def test_ctrl_with_a_key_the_browser_binds_bare_does_nothing(browser, tree, key, mods):
    signals = []
    for signal in (browser.dismissed, browser.directory_selected, browser.tree_selected):
        signal.connect(lambda *a: signals.append(a))
    send(browser, key, mods=mods)
    assert not browser.owns_next_key() and not browser._nbar.isVisible()
    assert not signals and browser.parent().keys == []
    assert browser._current == tree and browser._cursor == 0


def test_ctrl_d_and_ctrl_r_still_reach_the_window(browser, tree):
    send(browser, Qt.Key.Key_D, mods=CTRL)
    send(browser, Qt.Key.Key_R, mods=CTRL)
    assert [k for k, _ in browser.parent().keys] == [Qt.Key.Key_D, Qt.Key.Key_R]


def test_the_cursor_stays_in_view(browser, tree):
    for i in range(40):
        (tree / "many" / f"d{i:02d}").mkdir(parents=True)
    browser.set_directory(tree / "many")
    assert cursor_on_screen(browser)
    for _ in range(45):
        send(browser, Qt.Key.Key_J, "j")
    assert hovered(browser) == tree / "many" / "d39" and cursor_on_screen(browser)
    for _ in range(45):
        send(browser, Qt.Key.Key_K, "k")
    assert browser._cursor == 0 and cursor_on_screen(browser)


def test_h_back_into_a_long_folder_shows_the_folder_it_left(browser, tree):
    for i in range(40):
        (tree / "many" / f"d{i:02d}").mkdir(parents=True)
    browser.set_directory(tree / "many" / "d39")
    settle()
    send(browser, Qt.Key.Key_H, "h")
    assert hovered(browser) == tree / "many" / "d39" and cursor_on_screen(browser)


def test_a_list_scrolled_by_hand_stays_put_when_a_prompt_opens_or_the_window_resizes(
        browser, tree):
    for i in range(40):
        (tree / "many" / f"d{i:02d}").mkdir(parents=True)
    browser.set_directory(tree / "many")
    settle()
    bar = pane(browser).verticalScrollBar()
    wheel(pane(browser), 3)
    scrolled = bar.value()
    assert scrolled > 0 and not cursor_on_screen(browser)
    for key, ch in ((Qt.Key.Key_M, "m"), (Qt.Key.Key_Escape, ""),
                    (Qt.Key.Key_Apostrophe, "'"), (Qt.Key.Key_Escape, ""),
                    (Qt.Key.Key_G, "g"), (Qt.Key.Key_Escape, ""),
                    (Qt.Key.Key_N, "n"), (Qt.Key.Key_Escape, ""),
                    (Qt.Key.Key_F, "f")):
        send(browser, key, ch)
        settle()
        assert bar.value() == scrolled
    host = browser.parent()
    host.resize(host.width(), 300)
    settle()
    assert bar.value() == scrolled
    send(browser, Qt.Key.Key_Escape)
    send(browser, Qt.Key.Key_J, "j")
    assert cursor_on_screen(browser)


@overlay_only
def test_overlay_parent_pane_scrolled_by_hand_stays_put_when_a_prompt_opens(browser, tree):
    for i in range(40):
        (tree / "many" / f"d{i:02d}").mkdir(parents=True)
    browser.set_directory(tree / "many" / "d00")
    settle()
    bar = browser._left.verticalScrollBar()
    wheel(browser._left, 3)
    scrolled = bar.value()
    assert scrolled > 0 and not here_on_screen(browser)
    send(browser, Qt.Key.Key_Apostrophe, "'")
    settle()
    assert bar.value() == scrolled


@overlay_only
def test_overlay_parent_pane_scrolls_to_the_current_folder(browser, tree):
    for i in range(40):
        (tree / "many" / f"d{i:02d}").mkdir(parents=True)
    browser.set_directory(tree / "many" / "d39")
    assert here_on_screen(browser)


def reopen(browser, height, path):
    """Close the browser, resize the window, then open it on path, as the window does."""
    host = browser.parent()
    browser.hide()
    browser.setParent(None)
    host.resize(host.width(), height)
    settle()
    browser.set_directory(path)
    host.layout().addWidget(browser)
    browser.show()
    settle()


def test_a_folder_listed_while_closed_scrolls_its_cursor_in_at_the_new_size(browser, tree):
    for i in range(400):
        (tree / "big" / f"d{i:03d}").mkdir(parents=True)
    reopen(browser, 1000, tree / "big" / "d300")
    reopen(browser, 700, tree / "big")
    assert hovered(browser) == tree / "big" / "d300" and cursor_on_screen(browser)


@overlay_only
def test_overlay_parent_pane_listed_while_closed_shows_the_current_folder(browser, tree):
    for i in range(400):
        (tree / "big" / f"d{i:03d}").mkdir(parents=True)
    reopen(browser, 1000, tree / "big")
    browser.set_directory(tree / "big" / "d300")
    reopen(browser, 500, tree / "big" / "d300")
    assert here_on_screen(browser)


def test_a_big_folder_does_not_cost_a_widget_per_row(browser, tree):
    for i in range(500):
        (tree / "big" / f"d{i:03d}").mkdir(parents=True)
    browser.set_directory(tree / "big")
    settle()
    assert len(browser.findChildren(QWidget)) < 100


def test_rows_paint_their_names_dates_counts_and_the_cursor(browser, tree):
    hover(browser, tree / "beta")
    lit, dim, accent = map(hex_color, (theme.fg_dir_hex, theme.fg_dim_hex, theme.accent_hex))
    date, dim_date = map(hex_color, (theme.fg_date_hex, theme.fg_date_dim_hex))
    alpha, beta, gamma = dates(pane(browser))
    rows = [[("alpha/", lit), (alpha, date), ("2", accent)], [("beta/", dim), (beta, dim_date)],
            [("gamma/", lit), (gamma, date), ("1", accent)]]
    if isinstance(browser, FileBrowserWidget):
        rows.insert(0, [("../", dim)])
    assert drawn(pane(browser)) == dict(enumerate(rows))
    assert cursor_on_screen(browser)


def test_restyle_paints_the_cursor_in_the_new_accent(browser, monkeypatch):
    monkeypatch.setattr(theme, "_active", theme.PRESETS["orange"])
    browser.restyle()
    assert cursor_on_screen(browser)


NOW = datetime(2026, 12, 5, 12, 0)   # a Saturday


@pytest.mark.parametrize("when, text", [
    (datetime(2026, 12, 5, 10, 14), "10:14"),
    (datetime(2026, 12, 5, 0, 0), "00:00"),
    (datetime(2026, 12, 5, 23, 5), "23:05"),        # later today: a clock running ahead
    (datetime(2026, 12, 4, 23, 59), "Fri"),
    (datetime(2026, 11, 29, 0, 0), "Sun"),          # 6 days back
    (datetime(2026, 11, 28, 23, 59), "28 Nov"),     # 7
    (datetime(2026, 11, 9, 8, 0), "9 Nov"),
    (datetime(2025, 12, 6, 8, 0), "6 Dec"),         # 364, in the year before
    (datetime(2025, 12, 5, 23, 59), "5 Dec 2025"),  # 365
    (datetime(2025, 8, 20, 22, 31), "20 Aug 2025"),
    (datetime(2026, 12, 6, 0, 30), "6 Dec"),        # a later day
    (datetime(2027, 1, 2, 9, 0), "2 Jan 2027"),
])
def test_the_overlay_dates_read_as_in_ranger(when, text):
    assert browser_module._date_text(when.timestamp(), NOW) == text


@pytest.mark.parametrize("ago, text", [
    (0, "now"), (59 * 60, "now"), (-3600, "now"),
    (3600, "1h"), (5 * 3600, "5h"), (86399, "23h"),
    (86400, "1d"), (14 * 86400 - 1, "13d"), (14 * 86400, "2w"),
    (60 * 86400 - 1, "8w"), (60 * 86400, "2mo"),
    (365 * 86400 - 1, "12mo"), (365 * 86400, "1y"), (800 * 86400, "2y"),
])
def test_the_sidebar_dates_rows_by_age(ago, text):
    assert browser_module._age_text(NOW.timestamp() - ago, NOW) == text


@pytest.mark.parametrize("when, text", [
    (datetime(2026, 12, 5, 13, 1), "13:01"),
    (datetime(2026, 12, 9, 8, 0), "9 Dec"),
    (datetime(2027, 3, 1, 8, 0), "1 Mar 2027"),
])
def test_an_age_over_an_hour_ahead_shows_the_date(when, text):
    assert browser_module._age_text(when.timestamp(), NOW) == text


def test_rows_carry_their_times_a_folder_its_newest_photo_s(browser, tree):
    (tree / "top.jpg").touch()
    for path, stamp in (("alpha/IMG_0.jpg", 1000), ("alpha/IMG_1.jpg", 2000), ("alpha", 9000),
                        ("beta", 3000), ("gamma/IMG_0.jpg", 4000), ("gamma", 500),
                        ("top.jpg", 6000)):
        os.utime(tree / path, (stamp, stamp))
    browser.set_directory(tree)
    up = {"../": None} if isinstance(browser, FileBrowserWidget) else {}
    assert {r.text: r.time for r in pane(browser)._rows} == up | {
        "alpha/": 2000, "beta/": 3000, "gamma/": 4000, "top.jpg": 6000}
    assert len(dates(pane(browser))) == 4   # none on the ../ row


def test_the_sidebar_shows_an_age_and_the_overlay_a_day(browser, tree):
    stamp = time.time() - 3 * 86400 - 600
    os.utime(tree / "gamma" / "IMG_0.jpg", (stamp, stamp))
    browser.set_directory(tree / "gamma")
    day = f"{datetime.fromtimestamp(stamp):%a}"
    assert dates(pane(browser))[-1] == ("3d" if isinstance(browser, FileBrowserWidget) else day)


def test_dates_line_up_badge_or_not_and_sit_at_the_edge_with_none(browser, tree):
    calls = painted(pane(browser))
    edges = {r.x() + r.width() for r, px, *_ in calls if px == 11}
    badges = [r for r, px, text, _ in calls if px == 10 and text.isdigit()]
    assert len(edges) == 1 and len(badges) == 2 and edges.pop() < min(r.x() for r in badges)
    browser.set_directory(tree / "alpha")
    edges = {r.x() + r.width() for r, px, *_ in painted(pane(browser)) if px == 11}
    assert edges == {pane(browser).viewport().width() - 8}


def test_a_row_whose_stat_fails_shows_no_date(browser, tree, monkeypatch):
    real = browser_module._listing

    def vanishing(path):   # each went between the listing and its stat
        dirs, images = real(path)
        return dirs + [path / "gone"], images + [path / "gone.jpg"]

    monkeypatch.setattr(browser_module, "_listing", vanishing)
    browser.set_directory(tree)
    times = {r.text: r.time for r in pane(browser)._rows}
    assert times["gone/"] is None and times["gone.jpg"] is None
    assert len(dates(pane(browser))) == 3   # alpha, beta and gamma only


@pytest.mark.parametrize("stamp", [253402300800, 1e20])   # the year 10000, past time_t
def test_a_time_out_of_the_calendar_shows_no_date(browser, tree, monkeypatch, stamp):
    monkeypatch.setattr(browser_module, "_entry_time", lambda entry: stamp)
    browser.set_directory(tree / "alpha")
    assert listed(browser) == ["IMG_0.jpg", "IMG_1.jpg"] and dates(pane(browser)) == []
    assert all(px != 11 for _, px, *_ in painted(pane(browser)))


def test_a_filter_key_reads_no_times_again(browser, tree, monkeypatch):
    (tree / "top.jpg").touch()
    browser.set_directory(tree)
    stats = []
    real = os.stat
    monkeypatch.setattr(os, "stat", lambda *a, **k: stats.append(a) or real(*a, **k))
    filter_by(browser, "a")
    assert listed(browser) == ["alpha", "beta", "gamma"] and len(dates(pane(browser))) == 3
    assert stats == []


@overlay_only
def test_the_overlay_side_panes_list_no_dates(browser, tree):
    (tree / "gamma" / "inner" / "IMG_0.jpg").touch()
    browser.set_directory(tree / "gamma")
    hover(browser, tree / "gamma" / "inner")
    for side in (browser._left, browser._right):
        assert side._rows and all(r.time is None for r in side._rows) and not side._dates


@sidebar_only
def test_sidebar_lists_a_parent_row_that_l_and_enter_follow(browser, tree):
    opened = []
    browser.directory_selected.connect(opened.append)
    browser.set_directory(tree / "gamma")
    first = browser._entries[browser._filtered[0]]
    assert first[0] == tree and first[1] == -1 and browser._cursor == 0
    send(browser, Qt.Key.Key_L, "l")
    assert browser._current == tree and hovered(browser) == tree / "gamma"
    browser.set_directory(tree / "gamma")
    send(browser, Qt.Key.Key_Return)
    assert browser._current == tree and not opened


@sidebar_only
def test_sidebar_pick_mode_E_on_the_parent_row_goes_up(browser, tree):
    picked = []
    browser.destination_picked.connect(picked.append)
    browser.set_mode("pick")
    browser.set_directory(tree / "gamma")
    send(browser, Qt.Key.Key_E, "E", SHIFT)
    assert browser._current == tree and not picked
    browser.set_directory(tree / "gamma")
    send(browser, Qt.Key.Key_Return)   # on the parent row too, Enter picks the folder it is in
    assert picked == [tree / "gamma"]


@sidebar_only
def test_sidebar_filter_keeps_the_parent_row(browser, tree):
    send(browser, Qt.Key.Key_F, "f")
    type_keys(browser, "zzz")
    assert listed(browser) == [] and len(browser._filtered) == 1


@overlay_only
def test_overlay_parent_pane_lists_the_parent_and_marks_the_current_folder(browser, tree):
    dim = hex_color(theme.fg_dim_hex)
    browser.set_directory(tree / "gamma")
    assert drawn(browser._left) == {
        0: [("alpha/", dim)], 1: [("beta/", dim)], 2: [("gamma/", "#ffffff")]}
    assert here_on_screen(browser)
    browser.set_directory(Path("/"))
    assert drawn(browser._left) == {0: [("  /", dim)]}


@overlay_only
def test_overlay_preview_follows_the_cursor(browser, tree):
    accent, lit, dim, image = map(hex_color, (
        theme.accent_hex, theme.fg_dir_hex, theme.fg_dim_hex, theme.fg_file_hex))
    (tree / "gamma" / "inner" / "IMG_0.jpg").touch()
    browser.set_directory(tree)
    assert drawn(browser._right) == {0: [("IMG_0.jpg", image)], 1: [("IMG_1.jpg", image)]}
    send(browser, Qt.Key.Key_J, "j")
    assert drawn(browser._right) == {0: [("  empty", dim)]}
    send(browser, Qt.Key.Key_J, "j")
    assert drawn(browser._right) == {
        0: [("inner/", lit), ("1", accent)], 1: [("IMG_0.jpg", image)]}


@overlay_only
def test_overlay_preview_is_redrawn_with_the_folder(browser, tree):
    dim, image = hex_color(theme.fg_dim_hex), hex_color(theme.fg_file_hex)
    browser.set_directory(tree / "gamma")
    assert drawn(browser._right) == {0: [("  empty", dim)]}
    send(browser, Qt.Key.Key_H, "h")
    assert drawn(browser._right) == {0: [("inner/", dim)], 1: [("IMG_0.jpg", image)]}
    browser.set_directory(tree / "beta")
    assert drawn(browser._right) == {0: [("  empty", dim)]}


def tall(browser):
    browser.parent().resize(browser.parent().width(), 1200)
    settle()


@overlay_only
def test_overlay_preview_lists_the_first_30_subfolders(browser, tree):
    tall(browser)
    for i in range(35):
        (tree / "many" / f"d{i:02d}").mkdir(parents=True)
    browser.set_directory(tree)
    hover(browser, tree / "many")
    assert [r.text for r in browser._right._rows] == (
        [f"d{i:02d}/" for i in range(30)] + ["  +5 more"])


@overlay_only
def test_overlay_preview_lists_folders_then_images_up_to_30(browser, tree):
    tall(browser)
    many = tree / "many"
    for i in range(20):
        (many / f"d{i:02d}").mkdir(parents=True)
        (many / f"IMG_{i:02d}.jpg").touch()
    browser.set_directory(tree)
    hover(browser, many)
    assert [r.text for r in browser._right._rows] == (
        [f"d{i:02d}/" for i in range(20)] + [f"IMG_{i:02d}.jpg" for i in range(10)]
        + ["  +10 more"])
    assert browser._side.currentWidget() is browser._right


@overlay_only
def test_overlay_preview_keeps_its_more_line_on_screen_in_a_short_pane(browser, tree):
    (tree / "many").mkdir()
    for i in range(35):
        (tree / "many" / f"IMG_{i:02d}.jpg").touch()
    browser.set_directory(tree)
    hover(browser, tree / "many")
    right = browser._right
    rows = right._rows
    assert 1 < len(rows) < 30 and rows[-1].text == f"  +{35 - len(rows) + 1} more"
    assert 2 * right._TOP + len(rows) * right.ROW_H <= right.viewport().height()
    tall(browser)
    assert len(right._rows) == 31 and right._rows[-1].text == "  +5 more"


@pytest.fixture
def loader(qapp):
    from photocull.loader import ImageLoader
    made = ImageLoader()
    yield made
    made._thumb_pool.waitForDone(10000)   # a loader freed under a worker crashes
    made._full_pool.waitForDone(10000)


@pytest.fixture
def photos(tree):
    """gamma/IMG_0.jpg and IMG_1.jpg as real photos, 640 x 480 and 300 x 600"""
    save_photo(scene(0), tree / "gamma" / "IMG_0.jpg")
    save_photo(scene(1, (300, 600)), tree / "gamma" / "IMG_1.jpg")
    return tree / "gamma"


def size_text(path):
    kb = path.stat().st_size / 1024
    return f"{kb / 1024:.1f} MB" if kb >= 1024 else f"{kb:.0f} KB"


@overlay_only
def test_overlay_preview_shows_the_hovered_image_name_and_sizes(browser, photos):
    browser.set_directory(photos)
    hover(browser, photos / "IMG_1.jpg")
    preview = browser._preview
    assert browser._side.currentWidget() is preview and not browser._right._rows
    assert preview._name == "IMG_1.jpg"
    assert preview._info == f"{size_text(photos / 'IMG_1.jpg')}  ·  300 × 600"
    assert preview._pixmap is None   # no loader, no thumbnail
    hover(browser, photos / "inner")
    assert browser._side.currentWidget() is browser._right


@pytest.fixture
def badges(monkeypatch):
    """The lengths drawn on videos."""
    drawn = []
    monkeypatch.setattr(browser_module, "paint_badge", lambda _p, _rect, seconds: drawn.append(seconds))
    return drawn


@overlay_only
def test_overlay_preview_of_a_video_adds_its_length_and_badge(browser, photos, badges):
    clip = save_clip(photos / "clip.mp4", "turned")
    browser.set_directory(photos)
    hover(browser, clip)
    preview = browser._preview
    assert preview._info == f"{size_text(clip)}  ·  120 × 160  ·  0:02"
    badges.clear()
    preview.grab()   # no picture yet: a dark cell in the video's shape
    cell = preview._image_rect()
    assert badges == [2.0] and abs(cell.width() / cell.height() - 0.75) < 0.02
    preview.set_pixmap(QPixmap(30, 40))
    preview.grab()
    assert badges == [2.0, 2.0]
    hover(browser, photos / "IMG_1.jpg")
    preview.grab()
    assert len(badges) == 2 and preview._image_rect().isEmpty()


@overlay_only
def test_overlay_preview_of_a_video_that_says_nothing_shows_its_size(browser, photos, badges):
    clip = photos / "clip.mkv"
    clip.write_bytes(b"x" * 2048)
    browser.set_directory(photos)
    hover(browser, clip)
    browser._preview.grab()
    assert browser._preview._info == "2 KB" and badges[-1] is None


def test_the_find_preview_badges_a_video_and_counts_it_in_its_folder(tree, badges, qapp):
    clip = save_clip(tree / "alpha" / "clip.mp4", "turned")
    still = browser_module._Preview()
    still.resize(300, 300)
    still.show_image(clip, "", None)
    still.grab()
    assert badges == [2.0]
    folder = browser_module._FolderPeek()
    folder.resize(500, 400)
    folder.show_folder(tree / "alpha", "alpha/")
    folder.grab()
    assert folder._count == "3 files" and badges == [2.0, 2.0]


@pytest.mark.parametrize("size, text", [
    (900, "1 KB"), (3 * 1024 ** 2, "3.0 MB"), (int(2.3 * 1024 ** 3), "2.3 GB")])
def test_sizes_step_up_to_gigabytes(size, text):
    assert browser_module._size_text(size) == text


@overlay_only
@pytest.mark.parametrize("ext", [".jpg", ".tif"])
@pytest.mark.parametrize("orientation, size", [
    (3, "640 × 480"), (6, "480 × 640"), (8, "480 × 640")])
def test_overlay_preview_sizes_a_turned_shot_the_way_it_shows(browser, tree, ext, orientation, size):
    shot = save_photo(scene(0), tree / "gamma" / f"IMG_0{ext}", orientation=orientation)
    browser.set_directory(tree / "gamma")
    hover(browser, shot)
    assert browser._preview._info.endswith(f"  ·  {size}")


@overlay_only
def test_overlay_preview_follows_a_cursor_the_filter_moves(browser, photos, loader):
    browser.set_loader(loader)
    browser.set_directory(photos)
    hover(browser, photos / "IMG_1.jpg")
    filter_by(browser, "_0")
    assert hovered(browser) == photos / "IMG_0.jpg" and browser._preview._name == "IMG_0.jpg"
    loader.thumbnail_ready.emit(photos / "IMG_1.jpg", QPixmap(20, 20))
    assert browser._preview._pixmap is None
    send(browser, Qt.Key.Key_Escape)
    assert hovered(browser) == photos / "inner" and browser._preview_path is None
    assert browser._side.currentWidget() is browser._right


@overlay_only
def test_overlay_preview_loads_the_thumbnail_and_fits_it_to_the_pane(browser, photos, loader):
    browser.set_loader(loader)
    browser.set_directory(photos)
    hover(browser, photos / "IMG_1.jpg")
    preview = browser._preview
    wait_until(lambda: preview._pixmap is not None)
    settle()
    fit = preview._image_rect()
    assert preview.rect().contains(fit) and fit.height() > THUMB_SIZE[1]
    assert abs(fit.width() / fit.height() - 0.5) < 0.02
    send(browser, Qt.Key.Key_K, "k")
    send(browser, Qt.Key.Key_J, "j")
    assert preview._pixmap is not None   # a cache hit lands at once


@pytest.fixture
def big(tree):
    """gamma/big.png at 1600 x 1200, beside IMG_0.jpg and IMG_1.jpg"""
    for i in range(2):
        save_photo(scene(i), tree / "gamma" / f"IMG_{i}.jpg")
    return save_photo(scene(2, (1600, 1200)), tree / "gamma" / "big.png")


def preview_size(browser):
    pixmap = browser._preview._pixmap
    return None if pixmap is None else (pixmap.width(), pixmap.height())


@overlay_only
def test_overlay_preview_swaps_in_the_full_image_once_the_cursor_rests(browser, big, loader):
    browser.set_loader(loader)
    browser.set_directory(big.parent)
    hover(browser, big)
    wait_until(lambda: preview_size(browser) == (1600, 1200))
    loader.thumbnail_ready.emit(big, QPixmap(20, 20))   # a late thumbnail
    assert preview_size(browser) == (1600, 1200)
    send(browser, Qt.Key.Key_J, "j")
    send(browser, Qt.Key.Key_K, "k")
    assert preview_size(browser) == (1600, 1200)   # a cache hit lands at once


@overlay_only
def test_overlay_preview_asks_for_the_full_image_only_where_the_cursor_rests(
        browser, big, loader, monkeypatch):
    asked = []
    real = loader.request_full
    monkeypatch.setattr(loader, "request_full", lambda path: asked.append(path) or real(path))
    browser.set_loader(loader)
    browser.set_directory(big.parent)
    hover(browser, big)
    send(browser, Qt.Key.Key_J, "j")
    send(browser, Qt.Key.Key_J, "j")
    rest = hovered(browser)
    wait_until(lambda: loader.get_full(rest) is not None)
    assert asked == [rest]
    loader.full_ready.emit(big, QPixmap(30, 30))   # one for an image it left
    assert preview_size(browser) == (640, 480)


@overlay_only
def test_overlay_preview_keeps_the_old_pixels_while_a_rewrite_loads(browser, big, loader):
    browser.set_loader(loader)
    browser.set_directory(big.parent)
    hover(browser, big)
    wait_until(lambda: preview_size(browser) == (1600, 1200))
    save_photo(scene(3, (800, 600)), big)
    os.utime(big, (5000, 5000))
    browser.set_directory(big.parent)   # what a relist after the rewrite does
    assert preview_size(browser) == (1600, 1200)
    wait_until(lambda: preview_size(browser) == (800, 600))


@overlay_only
def test_overlay_preview_reloads_an_image_written_over_in_place(live, browser, big, loader):
    browser.set_loader(loader)
    browser.set_directory(big.parent)
    hover(browser, big)
    wait_until(lambda: preview_size(browser) == (1600, 1200))
    wait_until(lambda: not browser._relist_timer.isActive())   # the fixture's own writes
    save_photo(scene(3, (800, 600)), big)   # the same inode: no event on the folder
    # A full-decode timer still running can bring the pixels before the relist brings the info line
    info = f"{size_text(big)}  ·  800 × 600"
    wait_until(lambda: preview_size(browser) == (800, 600) and browser._preview._info == info)
    assert hovered(browser) == big
    hover(browser, big.parent / "inner")
    assert not browser._watch.files()


@overlay_only
def test_overlay_preview_ignores_a_thumbnail_for_an_image_it_left(browser, photos, loader):
    browser.set_loader(loader)
    browser.set_directory(photos)
    hover(browser, photos / "IMG_1.jpg")
    loader.thumbnail_ready.emit(photos / "IMG_0.jpg", QPixmap(20, 20))
    assert browser._preview._pixmap is None


@overlay_only
def test_overlay_preview_of_an_unreadable_image_shows_its_name(browser, tree, loader):
    browser.set_loader(loader)
    browser.set_directory(tree / "alpha")
    hover(browser, tree / "alpha" / "IMG_0.jpg")
    wait_until(lambda: tree / "alpha" / "IMG_0.jpg" in loader._thumb_failed)
    settle()
    preview = browser._preview
    assert preview._name == "IMG_0.jpg" and preview._pixmap is None
    assert preview._image_rect().isEmpty()


@overlay_only
def test_overlay_enter_in_an_empty_folder_does_nothing_and_shift_enter_opens_it(browser, tree):
    opened, trees = [], []
    browser.directory_selected.connect(opened.append)
    browser.tree_selected.connect(trees.append)
    browser.set_directory(tree / "beta")
    send(browser, Qt.Key.Key_Return)
    assert not opened and not trees and browser._current == tree / "beta"
    send(browser, Qt.Key.Key_Return, mods=SHIFT)
    assert trees == [tree / "beta"]


# ── inside the main window ────────────────────────────────────────────────────

@pytest.fixture
def win(open_window, folder):
    save_photo(scene(0), folder / "IMG_0.jpg")
    w = open_window(folder)
    w.show()
    w.activateWindow()
    QApplication.processEvents()
    return w


def test_a_z_chord_takes_the_next_key_from_the_sidebar(win, monkeypatch):
    monkeypatch.setattr(settings, "persist_marks", True)
    monkeypatch.setattr(browser_module, "_MARKS", {})
    win._open_sidebar()
    send(win._sidebar, Qt.Key.Key_Z, "z")
    assert win._chord_prefix == "z"
    send(win._sidebar, Qt.Key.Key_M, "m")
    assert not settings.persist_marks and win._chord_prefix is None
    assert win._sidebar._pending_key is None and not browser_module._MARKS


@pytest.fixture
def depth(monkeypatch):
    """How deep the overlay's key handler ever nested, so a key bouncing
    between the window and the browser shows up instead of recursing."""
    seen = {"now": 0, "max": 0}
    real = ThreePaneBrowser.keyPressEvent

    def tracked(self, event):
        seen["now"] += 1
        seen["max"] = max(seen["max"], seen["now"])
        try:
            if seen["now"] < 3:   # cut a loop short, so it fails instead of crashing
                real(self, event)
        finally:
            seen["now"] -= 1

    monkeypatch.setattr(ThreePaneBrowser, "keyPressEvent", tracked)
    return seen


def chord_menu(win) -> list[str]:
    return [cell.text for cell in win._chord_menu._cells]


def test_zh_in_the_overlay_toggles_hidden_files(win, folder, monkeypatch, depth):
    monkeypatch.setattr(settings, "show_hidden", False)
    (folder / ".trips").mkdir()
    win._open_overlay("open")
    browser = win._embedded_browser
    send(browser, Qt.Key.Key_Z, "z")
    assert win._chord_prefix == "z" and win._chord_menu.isVisible()
    assert "hidden files" in chord_menu(win) and "marking" not in chord_menu(win)
    send(browser, Qt.Key.Key_H, "h")
    assert settings.show_hidden and win._chord_prefix is None and not win._chord_menu.isVisible()
    assert ".trips" in listed(browser) and win._browser_active and browser._current == folder
    type_keys(browser, "zh")
    assert not settings.show_hidden and ".trips" not in listed(browser)
    assert depth["max"] == 1


@pytest.mark.parametrize("where", ["sidebar", "overlay"])
def test_a_hidden_toggle_in_the_window_keeps_the_browser_cursor(win, folder, monkeypatch, where):
    monkeypatch.setattr(settings, "show_hidden", False)
    for name in (".h", "b", "d"):
        (folder / name).mkdir()
    if where == "sidebar":
        win._open_sidebar()
        browser = win._sidebar
    else:
        win._open_overlay("open")
        browser = win._embedded_browser
    hover(browser, folder / "d")
    send(browser, Qt.Key.Key_H, mods=CTRL)
    assert settings.show_hidden and ".h" in listed(browser)
    assert hovered(browser) == folder / "d"
    send(browser, Qt.Key.Key_H, mods=CTRL)   # back off, as it is saved
    assert not settings.show_hidden and hovered(browser) == folder / "d"


@pytest.mark.parametrize("key, text", [
    (Qt.Key.Key_J, "j"), (Qt.Key.Key_Z, "z"), (Qt.Key.Key_M, "m"), (Qt.Key.Key_D, "d"),
    (Qt.Key.Key_Escape, ""), (Qt.Key.Key_H, "H")], ids=["j", "z", "m", "d", "esc", "H"])
def test_z_then_another_key_in_the_overlay_does_nothing(win, folder, depth, key, text):
    (folder / "a").mkdir()
    (folder / "b").mkdir()
    win._open_overlay("open")
    browser = win._embedded_browser
    before = (settings.show_hidden, settings.dynamic_select, settings.persist_marks)
    cursor = browser._cursor
    send(browser, Qt.Key.Key_Z, "z")
    mods = SHIFT if text == "H" else NONE
    send(browser, key, text, mods)
    assert win._chord_prefix is None and not win._chord_menu.isVisible()
    assert win._browser_active and browser._cursor == cursor and browser._pending_key is None
    assert (settings.show_hidden, settings.dynamic_select, settings.persist_marks) == before
    assert depth["max"] == 1


def test_z_in_the_overlay_opens_its_popup_where_the_browser_keys_go(win, folder):
    win._open_overlay("open")
    browser = win._embedded_browser
    send(browser, Qt.Key.Key_Z, "z")
    menu = win._chord_menu
    assert menu.isVisible() and menu._title == "SETTINGS" and chord_menu(win) == ["hidden files", "videos"]
    assert menu.geometry().bottomLeft() == browser.popup_area(win).bottomLeft()


@pytest.mark.parametrize("key, title, keys", [
    (Qt.Key.Key_Z, "SETTINGS", "hvdsmgbfl"), (Qt.Key.Key_Y, "COPY TO CLIPBOARD", "ynp")])
def test_z_and_y_list_their_keys_over_the_panels(win, key, title, keys):
    win.setFocus()
    settle()
    press(win, key, chr(key).lower())
    menu = win._chord_menu
    assert menu.isVisible() and menu._title == title
    assert "".join(cell.key for cell in menu._cells) == keys
    holder = win._comp_wrapper
    assert menu.geometry().bottomLeft() == holder.mapTo(win, holder.rect().bottomLeft())
    assert menu.geometry().bottom() < win.thumb_bar.mapTo(win, QPoint(0, 0)).y()
    if key == Qt.Key.Key_Z:   # each setting as it stands, after its name
        hidden = next(cell for cell in menu._cells if cell.key == "h")
        assert hidden.value == ("shown" if settings.show_hidden else "hidden")
    press(win, Qt.Key.Key_Escape)
    assert not menu.isVisible() and win._chord_prefix is None


def test_z_typed_into_the_overlay_filter_stays_in_the_filter(win, folder):
    win._open_overlay("open")
    browser = win._embedded_browser
    filter_by(browser, "a")
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Z, NONE, "z"))
    assert browser._filter_text == "az" and win._chord_prefix is None


def test_q_closes_a_browser_and_never_asks_to_quit(win, monkeypatch):
    asked = []
    monkeypatch.setattr(win, "_ask", lambda *args: asked.append(args))
    win._open_sidebar()
    send(win._sidebar, Qt.Key.Key_Q, "q")
    assert not win._sidebar.isVisible()
    win._open_overlay("open")
    send(win._embedded_browser, Qt.Key.Key_Q, "q")
    assert not win._browser_active and not win._embedded_browser.isVisible()
    assert not asked and win.isVisible()


def test_a_sort_in_one_browser_resorts_the_other(win, folder):
    for name in ("a", "b"):
        (folder / name).mkdir()
    win._open_sidebar()
    win._open_overlay("open")
    type_keys(win._embedded_browser, "oN")
    assert win._browser_active and listed(win._embedded_browser) == ["b", "a", "IMG_0.jpg"]
    assert listed(win._sidebar) == ["b", "a", "IMG_0.jpg"]
    assert win._sidebar._sort_lbl.text() == "name Z-A"
    type_keys(win._sidebar, "on")
    assert listed(win._embedded_browser) == ["a", "b", "IMG_0.jpg"]


def test_the_overlay_takes_keys_the_window_forwards(win, folder):
    (folder / "a").mkdir()
    (folder / "b").mkdir()
    win._open_overlay("open")   # on the photo, under the folders
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_K, NONE, "k"))
    assert win._embedded_browser._current == folder
    assert hovered(win._embedded_browser) == folder / "b"


@pytest.mark.parametrize("where", ["sidebar", "overlay"])
def test_ctrl_u_in_a_browser_undoes(win, monkeypatch, where):
    undone = []
    monkeypatch.setattr(win, "_undo", lambda: undone.append(True))
    if where == "sidebar":
        win._open_sidebar()
        browser = win._sidebar
    else:
        win._open_overlay("open")
        browser = win._embedded_browser
    send(browser, Qt.Key.Key_U, mods=CTRL)
    assert undone == [True] and browser._pending_key is None and not browser._popup.isVisible()


@pytest.mark.parametrize("where", ["sidebar", "overlay"])
def test_an_image_picked_in_a_browser_opens_its_folder_at_it(win, tmp_path, where):
    other = tmp_path / "other"
    other.mkdir()
    for i in range(3):
        save_photo(scene(i), other / f"IMG_{i}.jpg")
    if where == "sidebar":
        win._open_sidebar()
        browser = win._sidebar
    else:
        win._open_overlay("open")
        browser = win._embedded_browser
    browser.set_directory(other)
    hover(browser, other / "IMG_1.jpg")
    send(browser, Qt.Key.Key_L, "l")
    assert win.state.directory == other and not win._browser_active
    assert win.state.images[win.panel_imgs[0]] == other / "IMG_1.jpg"


def test_the_overlay_previews_with_the_window_loader(win):
    assert win._embedded_browser._loader is win.loader


@pytest.mark.parametrize("where", ["sidebar", "overlay"])
def test_the_marks_popup_floats_above_the_thumbnail_strip(win, folder, monkeypatch, where):
    deep = folder / "a folder name too long for the sidebar"
    deep.mkdir()
    monkeypatch.setattr(browser_module, "_MARKS", {
        ch: deep if i % 2 else folder for i, ch in enumerate(string.ascii_lowercase[:14])})
    win.resize(1366, 768)
    settle()
    if where == "sidebar":
        win._open_sidebar()
        browser, close = win._sidebar, win._on_sidebar_dismissed
    else:
        win._open_overlay("open")
        browser, close = win._embedded_browser, win._close_browser
    settle()
    send(browser, Qt.Key.Key_Apostrophe, "'")
    popup = browser._popup
    strip = QRect(win.thumb_bar.mapTo(win, QPoint(0, 0)), win.thumb_bar.size())
    assert popup.isVisible() and popup.parentWidget() is win and win.thumb_bar.isVisible()
    assert popup_rect(browser).bottom() < strip.top()
    assert marks_listed(browser)[::2] == list(string.ascii_lowercase[:14])
    assert marks_listed(browser)[3] == str(deep)
    if where == "sidebar":
        assert popup.width() > browser.width()
    assert_nothing_clipped(browser)
    close()
    assert not popup.isVisible()


def test_tab_in_the_sidebar_leaves_the_panels_behind_it_alone(win):
    win._set_mode(2)
    win._set_active(0)
    win._open_sidebar()
    for key, mods in ((Qt.Key.Key_Tab, NONE), (Qt.Key.Key_Backtab, SHIFT)):
        send(win._sidebar, key, mods=mods)
        assert win.active_panel == 0 and win._sidebar_has_focus()


def test_shift_enter_and_shift_e_open_with_every_subfolder(browser, tree):
    opened, trees = [], []
    browser.directory_selected.connect(opened.append)
    browser.tree_selected.connect(trees.append)
    send(browser, Qt.Key.Key_Return, mods=SHIFT)
    send(browser, Qt.Key.Key_Enter, mods=SHIFT)
    hover(browser, tree / "beta")   # no images of its own, so e would drill in
    send(browser, Qt.Key.Key_E, "E", SHIFT)
    assert trees == [tree, tree, tree / "beta"]
    assert not opened and browser._current == tree


def test_shift_enter_and_shift_e_pick_like_the_plain_keys(browser, tree):
    trees, picked = [], []
    browser.tree_selected.connect(trees.append)
    browser.destination_picked.connect(picked.append)
    browser.set_mode("pick")
    hover(browser, tree / "beta")
    send(browser, Qt.Key.Key_E, "E", SHIFT)
    send(browser, Qt.Key.Key_Return, mods=SHIFT)
    assert picked == [tree / "beta", tree] and not trees


def test_shift_e_on_an_image_opens_it_like_e(browser, tree):
    opened, trees = [], []
    browser.directory_selected.connect(opened.append)
    browser.tree_selected.connect(trees.append)
    browser.set_directory(tree / "alpha")
    hover(browser, tree / "alpha" / "IMG_1.jpg")
    send(browser, Qt.Key.Key_E, "E", SHIFT)
    assert opened == [tree / "alpha" / "IMG_1.jpg"] and not trees


@sidebar_only
def test_shift_e_on_the_up_row_goes_to_the_parent(browser, tree):
    trees = []
    browser.tree_selected.connect(trees.append)
    browser.set_directory(tree / "gamma")
    hover(browser, tree)
    send(browser, Qt.Key.Key_E, "E", SHIFT)
    assert browser._current == tree and not trees


# ── the sidebar follows the photo ─────────────────────────────────────────────

def press(win, key, text="", mods=NONE):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, mods, text))


def photo(win):
    return win._current_path(win.active_panel)


def opened(win):
    win.show()
    win.activateWindow()
    QApplication.processEvents()
    return win


@pytest.fixture
def shots(folder):
    """30 photos, newest first by capture time and file time alike, and a
    subfolder above them in the browser."""
    for i in range(30):
        path = save_photo(scene(i, (64, 48)), folder / f"IMG_{i:02d}.jpg",
                          taken=f"2025:06:14 09:{i:02d}:00")
        os.utime(path, (1_750_000_000 + i * 60,) * 2)
    (folder / "sub").mkdir()
    return folder


@pytest.fixture
def beside(open_window, shots):
    """A flat open with the sidebar up and the focus back on the panels."""
    win = opened(open_window(shots))
    win._toggle_sidebar()
    win.setFocus()
    QApplication.processEvents()
    return win


@pytest.fixture
def rounds(folder, monkeypatch):
    """round-1 and round-2 hold the same names; one loose photo at the top.
    Each is a minute newer than the one before."""
    monkeypatch.setattr(settings, "show_hidden", False)
    for r, rnd in enumerate(("round-1", "round-2")):
        (folder / rnd).mkdir()
        for i, name in enumerate(("A.png", "B.png", "C.png")):
            path = save_photo(scene(r * 10 + i, (64, 48)), folder / rnd / name,
                              taken=f"2025:06:14 10:{r * 10 + i:02d}:00")
            os.utime(path, (1_750_000_000 + (r * 10 + i) * 60,) * 2)
    top = save_photo(scene(50, (64, 48)), folder / "top.png", taken="2025:06:14 11:00:00")
    os.utime(top, (1_750_000_000 + 3600,) * 2)
    return folder


@pytest.fixture
def tree_win(open_window, rounds):
    win = opened(open_window(rounds, recursive=True))
    win._toggle_sidebar()
    win.setFocus()
    QApplication.processEvents()
    return win


def follows(win) -> bool:
    bar = win._sidebar
    return (bar._current == photo(win).parent and hovered(bar) == photo(win)
            and cursor_on_screen(bar) and not win._sidebar_has_focus())


def test_the_sidebar_follows_the_photo_through_the_main_view(beside):
    assert follows(beside)
    for key, text, mods in ((Qt.Key.Key_K, "k", NONE), (Qt.Key.Key_K, "k", NONE),
                            (Qt.Key.Key_J, "j", NONE), (Qt.Key.Key_G, "G", SHIFT)):
        press(beside, key, text, mods)
        assert follows(beside)
    assert photo(beside) == beside.state.images[-1]
    press(beside, Qt.Key.Key_G, "g")
    press(beside, Qt.Key.Key_G, "g")
    assert photo(beside) == beside.state.images[0] and follows(beside)


def test_the_sidebar_follows_a_strip_click_and_the_grid_cursor(beside):
    beside.thumb_bar.image_selected.emit(20)
    assert photo(beside) == beside.state.images[20] and follows(beside)
    press(beside, Qt.Key.Key_Return)
    assert beside._slot_mode[0] == "grid"
    press(beside, Qt.Key.Key_L, "l")
    press(beside, Qt.Key.Key_J, "j")
    assert photo(beside) == beside.state.images[beside._grid_panels[0].selection]
    assert follows(beside)


def test_the_sidebar_follows_the_focus_between_panels(beside):
    beside._set_mode(2)
    press(beside, Qt.Key.Key_K, "k")
    press(beside, Qt.Key.Key_K, "k")
    left, right = (beside.state.images[i] for i in beside.panel_imgs[:2])
    assert left != right and photo(beside) == right and follows(beside)
    press(beside, Qt.Key.Key_H, mods=CTRL)
    assert beside.active_panel == 0 and photo(beside) == left and follows(beside)
    send(beside, Qt.Key.Key_Tab)   # a real key: Qt's focus chain sees Tab first
    assert beside.active_panel == 1 and photo(beside) == right and follows(beside)
    send(beside, Qt.Key.Key_Backtab, mods=SHIFT)
    assert beside.active_panel == 0 and photo(beside) == left and follows(beside)


def test_the_sidebar_follows_while_a_message_is_up(beside):
    beside._flash("busy", 5000)
    press(beside, Qt.Key.Key_K, "k")
    assert follows(beside)


def test_the_sidebar_follows_the_landing_after_a_delete(beside, monkeypatch):
    monkeypatch.setattr(beside, "_ask", lambda *_: True)
    monkeypatch.setattr(state, "send2trash", lambda p: Path(p).unlink())
    press(beside, Qt.Key.Key_K, "k")
    gone = photo(beside)
    press(beside, Qt.Key.Key_X, "x")
    press(beside, Qt.Key.Key_D, mods=CTRL)
    wait_until(lambda: not beside._ops_busy and gone not in beside.state.images)
    assert photo(beside) != gone and follows(beside)


def test_holding_j_lists_no_folder_again(beside, monkeypatch):
    listings = []
    real = browser_module._listing
    monkeypatch.setattr(browser_module, "_listing", lambda p: listings.append(p) or real(p))
    for _ in range(25):
        press(beside, Qt.Key.Key_K, "k")
    assert follows(beside) and not listings


def nav_state():
    return list(browser_module._HISTORY.paths), browser_module._HISTORY.pos, browser_module._PREV_DIR


def test_in_a_tree_open_the_sidebar_steps_into_the_photos_round(tree_win, rounds):
    assert follows(tree_win)
    before = nav_state()
    folders = [tree_win._sidebar._current]
    for _ in range(len(tree_win.state.images) - 1):
        press(tree_win, Qt.Key.Key_K, "k")
        assert follows(tree_win)
        if folders[-1] != tree_win._sidebar._current:
            folders.append(tree_win._sidebar._current)
    assert folders == [rounds, rounds / "round-2", rounds / "round-1"]   # newest first
    assert nav_state() == before


def test_a_sidebar_browsed_away_stays_where_it_is(beside, shots):
    bar = beside._sidebar
    press(beside, Qt.Key.Key_K, "k")
    assert follows(beside)
    press(beside, Qt.Key.Key_H, mods=CTRL)
    send(bar, Qt.Key.Key_H, "h")
    send(bar, Qt.Key.Key_L, mods=CTRL)
    assert not beside._sidebar_has_focus() and bar._current == shots.parent
    press(beside, Qt.Key.Key_K, "k")
    assert bar._current == shots.parent and hovered(bar) == shots


def test_a_sidebar_in_pick_mode_stays_where_it_is(tree_win, rounds):
    bar = tree_win._sidebar
    assert follows(tree_win)
    press(tree_win, Qt.Key.Key_Space, " ")
    press(tree_win, Qt.Key.Key_M, "m")
    assert tree_win._sidebar_pick_mode and bar._mode == "pick"
    here = bar._current
    tree_win.setFocus()
    for _ in range(len(tree_win.state.images) - 1):
        press(tree_win, Qt.Key.Key_K, "k")
    assert photo(tree_win).parent != here and bar._current == here


def test_a_sidebar_with_its_filter_up_stays_where_it_is(beside):
    bar = beside._sidebar
    press(beside, Qt.Key.Key_K, "k")
    assert follows(beside)
    press(beside, Qt.Key.Key_H, mods=CTRL)
    filter_by(bar, "IMG")
    beside.setFocus()
    cursor = bar._cursor
    press(beside, Qt.Key.Key_K, "k")
    assert bar._filtering and bar._cursor == cursor and hovered(bar) != photo(beside)


def test_a_focused_sidebar_is_not_moved_by_the_main_view(beside):
    bar = beside._sidebar
    press(beside, Qt.Key.Key_K, "k")
    assert follows(beside)
    press(beside, Qt.Key.Key_H, mods=CTRL)
    assert beside._sidebar_has_focus()
    cursor = bar._cursor
    beside._jump_panel(beside.active_panel, 20)   # as a landing after a relist does
    assert photo(beside) == beside.state.images[20]
    assert bar._cursor == cursor and beside._sidebar_has_focus()


def test_a_strip_click_moves_a_focused_sidebar_too(beside):
    bar = focus_sidebar(beside)
    beside.thumb_bar.image_selected.emit(20)
    clicked = beside.state.images[20]
    assert photo(beside) == clicked == hovered(bar) and beside._sidebar_has_focus()
    send(bar, Qt.Key.Key_J, "j")   # on from the photo clicked, not the row before it
    assert photo(beside) == hovered(bar) == clicked.with_name("IMG_10.jpg")


def test_enter_in_the_sidebar_puts_its_cursor_on_the_photo_it_opens(open_window, rounds):
    win = opened(open_window(rounds / "round-1"))
    bar = focus_sidebar(win)
    send(bar, Qt.Key.Key_H, "h")
    hover(bar, rounds / "round-2")
    send(bar, Qt.Key.Key_Return)   # into the folder, as l
    assert bar._current == rounds / "round-2" and win.state.directory == rounds / "round-1"
    hover(bar, rounds / "round-2" / "B.png")
    send(bar, Qt.Key.Key_Return)   # a photo: its folder opens at it
    assert win.state.directory == rounds / "round-2"
    assert photo(win) == rounds / "round-2" / "B.png" and follows(win)
    (rounds / "top.png").unlink()
    win._toggle_sidebar()
    send(bar, Qt.Key.Key_H, "h")
    assert hovered(bar) == rounds / "round-2"
    before = nav_state()
    send(bar, Qt.Key.Key_Return, mods=SHIFT)   # with its rounds
    assert win.state.directory == rounds and win.state.recursive
    assert photo(win) == rounds / "round-2" / "C.png" and follows(win)
    assert nav_state() == before


def test_E_in_the_sidebar_takes_it_into_the_folder_it_opens(open_window, rounds):
    win = opened(open_window(rounds / "round-1"))
    bar = focus_sidebar(win)
    send(bar, Qt.Key.Key_H, "h")
    hover(bar, rounds / "round-2")
    send(bar, Qt.Key.Key_E, "E", SHIFT)
    assert win.state.directory == rounds / "round-2" and win.state.recursive
    assert photo(win) == rounds / "round-2" / "C.png" and follows(win)
    press(win, Qt.Key.Key_K, "k")
    assert photo(win) == rounds / "round-2" / "B.png" and follows(win)
    win._toggle_sidebar()
    back(bar)
    assert bar._current == rounds   # the open was a visit, as l is


@pytest.mark.parametrize("recursive, hit, next_photo", [
    (False, "round-2/C.png", "round-2/B.png"),   # another folder
    (False, "round-1/B.png", "round-1/A.png"),   # the open one: a jump
    (True, "round-2/B.png", "round-2/A.png"),    # in the tree, into its round
])
def test_a_photo_found_in_the_sidebar_takes_it_along(open_window, rounds,
                                                      recursive, hit, next_photo):
    win = opened(open_window(rounds if recursive else rounds / "round-1", recursive))
    bar = focus_sidebar(win)
    send(bar, Qt.Key.Key_H, "h")   # above the open folder
    start = bar._current
    rel = str((rounds / hit).relative_to(start))
    send(bar, Qt.Key.Key_Slash, "/")
    type_keys(bar, Path(hit).name)
    wait_until(lambda: rel in [h.path for h in bar._hits])
    while bar._hits[bar._hit].path != rel:
        send(bar, Qt.Key.Key_Up)   # up the screen is down the ranking
    send(bar, Qt.Key.Key_Return)
    assert photo(win) == rounds / hit and follows(win)
    press(win, Qt.Key.Key_K, "k")
    assert photo(win) == rounds / next_photo and follows(win)
    win._toggle_sidebar()
    back(bar)
    assert bar._current == start   # the open was a visit, as l is


def test_gj_in_the_main_view_takes_the_sidebar_along(open_window, rounds):
    win = opened(open_window(rounds / "round-1"))
    win._toggle_sidebar()
    win.setFocus()
    assert follows(win)
    before = nav_state()
    press(win, Qt.Key.Key_G, "g")
    press(win, Qt.Key.Key_J, "j")
    assert win.state.directory == rounds / "round-2" and follows(win)
    assert nav_state() == before
    win._toggle_sidebar()
    send(win._sidebar, Qt.Key.Key_H, "h")
    send(win._sidebar, Qt.Key.Key_H, "h")
    win.setFocus()
    press(win, Qt.Key.Key_G, "g")
    press(win, Qt.Key.Key_K, "k")   # browsed away, so it stays
    assert win.state.directory == rounds / "round-1" and win._sidebar._current == rounds.parent


def unsaved_hidden_toggle(monkeypatch):
    monkeypatch.setattr(settings, "set_show_hidden",
                        lambda value: setattr(settings, "show_hidden", value))


def test_hiding_the_round_the_sidebar_followed_into_moves_it_on(open_window, rounds,
                                                                monkeypatch):
    monkeypatch.setattr(settings, "show_hidden", True)
    unsaved_hidden_toggle(monkeypatch)
    secret = rounds / ".secret" / "S.png"
    secret.parent.mkdir()
    save_photo(scene(60, (64, 48)), secret)   # the newest by file time
    win = opened(open_window(rounds, recursive=True))
    win._toggle_sidebar()
    win.setFocus()
    assert photo(win) == secret and follows(win)
    win._toggle_hidden()
    assert photo(win) == rounds / "top.png" and follows(win)
    press(win, Qt.Key.Key_K, "k")
    assert photo(win) == rounds / "round-2" / "C.png" and follows(win)


def test_showing_a_hidden_photo_under_the_panel_moves_the_sidebar_onto_it(beside, shots,
                                                                        monkeypatch):
    monkeypatch.setattr(settings, "show_hidden", False)
    unsaved_hidden_toggle(monkeypatch)
    hidden = shots / ".IMG_99.jpg"
    save_photo(scene(99, (64, 48)), hidden, taken="2025:06:14 12:00:00")
    assert settings.show_hidden is False and photo(beside) == shots / "IMG_29.jpg"
    beside._toggle_hidden()
    assert photo(beside) == hidden and follows(beside)


def test_b_and_o_open_on_the_photo_in_view(open_window, shots):
    win = opened(open_window(shots))
    win.thumb_bar.image_selected.emit(12)
    win._toggle_sidebar()
    assert hovered(win._sidebar) == photo(win) and cursor_on_screen(win._sidebar)
    win._toggle_sidebar()   # focused, so it closes
    win._open_overlay("open")
    browser = win._embedded_browser
    assert browser._current == shots and hovered(browser) == photo(win)
    assert browser._preview_path == photo(win)


def test_in_a_tree_open_b_and_o_open_in_the_photos_round(open_window, rounds):
    win = opened(open_window(rounds, recursive=True))
    shown = rounds / "round-1" / "B.png"
    win.thumb_bar.image_selected.emit(win.state.images.index(shown))
    win._toggle_sidebar()
    assert win._sidebar._current == shown.parent and hovered(win._sidebar) == shown
    win._toggle_sidebar()
    win._open_overlay("open")
    browser = win._embedded_browser
    assert browser._current == shown.parent and hovered(browser) == shown
    win._close_browser()
    win._open_overlay("pick")
    assert browser._current == rounds   # a destination starts from the open folder, as before


# ── the sidebar cursor shows the photo ────────────────────────────────────────

def focus_sidebar(win):
    win._toggle_sidebar()   # b on an open sidebar focuses it
    assert win._sidebar_has_focus()
    return win._sidebar


def strip_on(win) -> set:
    return win.thumb_bar.selected_paths()


def test_sidebar_k_onto_a_photo_shows_it_and_keeps_the_focus(beside):
    bar = focus_sidebar(beside)
    start = photo(beside)
    for _ in range(2):
        send(bar, Qt.Key.Key_K, "k")
        assert hovered(bar) != start and photo(beside) == hovered(bar)
        assert strip_on(beside) == {photo(beside)} and beside._sidebar_has_focus()
    assert photo(beside) == beside.state.images[2]


def test_sidebar_k_moves_the_grid_cursor(beside):
    press(beside, Qt.Key.Key_Return)
    bar = focus_sidebar(beside)
    send(bar, Qt.Key.Key_K, "k")
    assert beside._slot_mode[0] == "grid" and photo(beside) == hovered(bar)
    assert beside._grid_panels[0].selection == 1 and beside._sidebar_has_focus()


def test_a_click_away_from_the_sidebar_drops_a_waiting_key(beside):
    bar = focus_sidebar(beside)
    type_keys(bar, "Gg")
    assert bar._pending_key == "g" and bar._popup.isVisible()
    beside.setFocus()   # what a click on a panel does
    QApplication.processEvents()
    assert bar._pending_key is None and not bar._popup.isVisible()
    end = bar._cursor
    focus_sidebar(beside)
    type_keys(bar, "g")
    assert bar._cursor == end and bar._pending_key == "g"


@pytest.mark.parametrize("reason, kept", [
    (Qt.FocusReason.MouseFocusReason, False), (Qt.FocusReason.TabFocusReason, False),
    (Qt.FocusReason.ActiveWindowFocusReason, True), (Qt.FocusReason.PopupFocusReason, True)])
def test_a_waiting_key_outlasts_a_window_switch_but_not_a_click(browser, tree, reason, kept):
    send(browser, Qt.Key.Key_M, "m")
    QApplication.sendEvent(browser, QFocusEvent(QEvent.Type.FocusOut, reason))
    assert (browser._pending_key == "m") == kept and browser._popup.isVisible() == kept


def test_sidebar_shift_g_shows_its_last_photo_and_gg_goes_to_the_top(beside):
    bar = focus_sidebar(beside)
    type_keys(bar, "G")
    assert bar._cursor == len(bar._filtered) - 1 and photo(beside) == hovered(bar)
    assert beside._sidebar_has_focus()
    last = photo(beside)
    type_keys(bar, "gg")
    assert bar._cursor == 0 and photo(beside) == last and beside._sidebar_has_focus()


def test_a_filter_narrowing_onto_a_photo_shows_it(beside, shots):
    bar = focus_sidebar(beside)
    filter_by(bar, "IMG_07")
    assert hovered(bar) == shots / "IMG_07.jpg" == photo(beside)


def test_a_photo_that_is_not_open_changes_nothing(beside, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    save_photo(scene(70, (64, 48)), other / "a.jpg")
    bar = focus_sidebar(beside)
    send(bar, Qt.Key.Key_K, "k")
    shown = photo(beside)
    assert shown == hovered(bar)
    bar.set_directory(other)
    send(bar, Qt.Key.Key_J, "j")
    assert hovered(bar) == other / "a.jpg" and photo(beside) == shown


def test_a_photo_outside_a_focus_changes_nothing(beside, shots):
    newest, next_one = shots / "IMG_29.jpg", shots / "IMG_28.jpg"
    for path in (newest, next_one):
        beside.state.toggle_select(path, Mark.SELECT_A)
    press(beside, Qt.Key.Key_V, "v")
    assert set(beside.state.images) == {newest, next_one}
    beside._jump_panel(beside.active_panel, beside.state.images.index(newest))
    bar = focus_sidebar(beside)
    assert hovered(bar) == newest
    send(bar, Qt.Key.Key_K, "k")
    assert photo(beside) == next_one
    send(bar, Qt.Key.Key_K, "k")
    assert hovered(bar) == shots / "IMG_27.jpg" and photo(beside) == next_one


def test_folder_rows_change_nothing(beside, shots):
    bar = focus_sidebar(beside)
    for _ in range(len(bar._filtered)):
        if hovered(bar) == shots / "sub":
            break
        send(bar, Qt.Key.Key_K, "k")
    assert photo(beside) == shots / "IMG_00.jpg"   # the last photo it passed
    send(bar, Qt.Key.Key_K, "k")
    assert hovered(bar) == shots.parent and photo(beside) == shots / "IMG_00.jpg"


def test_a_found_photo_shows_in_the_find_preview_not_the_panels(beside, shots):
    bar = focus_sidebar(beside)
    before = photo(beside)
    send(bar, Qt.Key.Key_Slash, "/")
    type_keys(bar, "05.jpg")
    finder_panel = bar._find_panel
    wait_until(lambda: finder_panel._shown == shots / "IMG_05.jpg")
    assert photo(beside) == before and bar._finding and beside._sidebar_has_focus()


def test_no_loop_between_the_sidebar_and_the_main_view(beside, monkeypatch):
    bar = beside._sidebar
    emitted, followed = [], []
    bar.image_hovered.connect(emitted.append)
    real = bar.follow
    monkeypatch.setattr(bar, "follow", lambda path: followed.append(path) or real(path))
    for _ in range(3):
        press(beside, Qt.Key.Key_K, "k")
    assert len(followed) >= 3 and not emitted
    followed.clear()
    focus_sidebar(beside)
    for _ in range(3):
        send(bar, Qt.Key.Key_K, "k")
    assert len(emitted) == 3 and not followed and photo(beside) == hovered(bar)
