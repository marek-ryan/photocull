"""The image info panel: Folder and File rows on top, sized to fit inside its
panel and refitted as the panel or the photo changes."""

import os
import threading

import pytest
from PIL import Image
from PIL.TiffImagePlugin import IFDRational
from PyQt6.QtCore import QEvent, QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QKeyEvent
from PyQt6.QtWidgets import QApplication, QLabel

from photocull import session, settings, theme, video
from photocull.image_panel import name_band
from photocull.window import InfoOverlay, _breakable

from conftest import save_clip, save_photo, scene
from test_clip_window import wait_for
from test_panel_label import contrast

LONG = "4-inventory-C-tall-scroll-loadout-and-crafting-queue-final-pass.png"
IPHONE = "iPhone 15 Pro Max back triple camera 6.765mm f/1.78"
CANON = "RF24-105mm F4 L IS USM"
DEEP = "2026-08-lofoten-norway/day-3-reine-hamnoy-sakrisoy/raw-exports-from-phone-backup"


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


def camera_jpeg(path, lens=IPHONE):
    """A JPEG with the EXIF a phone or camera writes: eleven info rows."""
    exif = Image.Exif()
    exif[0x010F], exif[0x0110] = "Apple", "iPhone 15 Pro Max"
    exif.get_ifd(0x8769).update({
        0x9003: "2026:08:14 18:22:05", 0xA434: lens, 0x8827: 80,
        0x829D: IFDRational(178, 100), 0x829A: IFDRational(1, 120),
        0x920A: IFDRational(6765, 1000), 0xA405: 24, 0x9204: IFDRational(-1, 3),
    })
    scene(0).save(path, "JPEG", exif=exif.tobytes())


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


def with_sidebar(win):
    win._open_sidebar()
    win.setFocus()
    for _ in range(3):
        QApplication.processEvents()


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


def row(overlay, key) -> QLabel:
    return overlay._grid.itemAtPosition(keys(overlay).index(key), 1).widget()


def lines(label: QLabel) -> float:
    return label.height() / label.fontMetrics().lineSpacing()


def share(overlay) -> int:
    return min(InfoOverlay._MAX_W, int(overlay.parentWidget().width() * InfoOverlay._MAX_SHARE))


def within_cap(overlay) -> bool:
    """No wider than its share of the panel, unless that leaves a wrapped line short of _MIN_WRAP."""
    return overlay.width() <= share(overlay) or row(overlay, "File").width() <= InfoOverlay._MIN_WRAP + 1


def fits_its_panel(overlay) -> bool:
    return overlay.parentWidget().rect().contains(overlay.geometry())


def shown_keys(overlay) -> list[str]:
    return [k for k in keys(overlay) if any(
        lbl.text() == k and not lbl.isHidden() for lbl in overlay.findChildren(QLabel))]


def clipped(overlay) -> list[str]:
    """Visible labels whose text does not fit where the layout put them."""
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    bad = []
    for lbl in overlay.findChildren(QLabel):
        if lbl.isHidden():
            continue
        box = QRect(lbl.mapTo(overlay, QPoint()), lbl.size())
        if lbl.wordWrap():
            short = (lbl.heightForWidth(lbl.width()) > lbl.height()
                     or lbl.minimumSizeHint().width() > lbl.width())
        else:
            short = lbl.sizeHint().width() > lbl.width()
        if short or not overlay.rect().contains(box):
            bad.append(plain(lbl))
    return bad


def test_a_tree_open_lists_the_round_folder_then_the_file(open_window, tree):
    overlay = info_on(shown(open_window, tree), "A-1-morning.png")
    assert keys(overlay)[:4] == ["Folder", "File", "Size", "Dimensions"]
    assert plain(row(overlay, "Folder")) == "round-1"
    assert plain(row(overlay, "File")) == "A-1-morning.png"


def test_a_top_photo_or_a_flat_open_names_the_open_folder(open_window, tree):
    overlay = info_on(shown(open_window, tree), "top.png")
    assert plain(row(overlay, "Folder")) == tree.name

    overlay = info_on(shown(open_window, tree / "round-1", recursive=False), "A-1-morning.png")
    assert plain(row(overlay, "Folder")) == "round-1"


def test_a_short_name_keeps_one_line_at_its_natural_width(open_window, tree):
    overlay = info_on(shown(open_window, tree), "top.png")
    name = row(overlay, "File")
    assert overlay.width() < share(overlay)
    assert lines(name) < 1.5
    assert name.width() >= name.fontMetrics().horizontalAdvance("top.png")


def test_a_long_name_wraps_inside_its_panel_in_4_up(open_window, tree):
    win = shown(open_window, tree)
    press(win, Qt.Key.Key_4, "4")
    overlay = info_on(win, LONG)
    assert within_cap(overlay)
    assert fits_its_panel(overlay)
    assert lines(row(overlay, "File")) > 1.5
    assert plain(row(overlay, "File")) == LONG
    assert not clipped(overlay)


def test_the_panel_refits_on_layout_change_navigation_and_resize(open_window, tree):
    win = shown(open_window, tree, size=(1920, 1080))
    overlay = info_on(win, LONG)
    slot = win._info_overlays.index(overlay)
    wide = overlay.width()
    assert within_cap(overlay)

    press(win, Qt.Key.Key_4, "4")
    assert overlay.isVisible()
    wrapped = overlay.width()
    assert wrapped < wide
    assert within_cap(overlay) and fits_its_panel(overlay)

    win._move_panel(slot, -1)   # to top.png, the newest
    assert plain(row(overlay, "File")) == "top.png"
    assert overlay.width() < wrapped
    assert lines(row(overlay, "File")) < 1.5

    win._move_panel(slot, 1)
    win.resize(1100, 700)
    for _ in range(3):
        QApplication.processEvents()
    assert within_cap(overlay) and fits_its_panel(overlay)


def test_keys_and_hint_read_on_the_panel_and_a_theme_switch_restyles(open_window, tree, monkeypatch):
    bg = QColor("#0e0e0e")
    assert contrast(QColor(InfoOverlay._KEY), bg) >= 4
    assert 3 <= contrast(QColor(InfoOverlay._HINT), QColor("#090909")) < 4.5   # still a hint

    win = shown(open_window, tree)
    overlay = info_on(win, "top.png")
    monkeypatch.setattr(theme, "_active", theme.PRESETS["orange"])
    win._apply_theme()
    assert theme.PRESETS["orange"].accent_hex in overlay._title_lbl.styleSheet()
    assert overlay.isVisible() and fits_its_panel(overlay)


@pytest.mark.parametrize("sidebar", [False, True])
def test_full_camera_exif_fits_a_4_up_panel_at_1366_clear_of_the_name(open_window, folder, sidebar):
    for i in range(4):
        camera_jpeg(folder / f"IMG_47{30 + i}.JPG")
    win = shown(open_window, folder, recursive=False)
    press(win, Qt.Key.Key_4, "4")
    if sidebar:
        with_sidebar(win)
    overlay = info_on(win, "IMG_4730.JPG")
    assert len(keys(overlay)) == 13
    assert fits_its_panel(overlay)
    assert overlay.geometry().bottom() < overlay.parentWidget().height() - name_band()
    assert not clipped(overlay)
    assert shown_keys(overlay)[:5] == ["Folder", "File", "Size", "Dimensions", "Date"]


@pytest.mark.parametrize("size, mode, sidebar, name", [
    ((1366, 768), 3, True, "IMG_4735.JPG"),
    ((1366, 768), 3, True, "IMG_4734.JPG"),
    ((960, 1040), 3, False, "IMG_4734.JPG"),
    ((960, 1040), 3, False, "IMG_4736.JPG"),
    ((960, 1040), 2, False, "IMG_4735.JPG"),
])
def test_a_narrow_panel_keeps_the_title_keys_and_values_whole(open_window, folder, size, mode, sidebar, name):
    save_photo(scene(1), folder / "IMG_4734.JPG")
    camera_jpeg(folder / "IMG_4735.JPG", lens=CANON)
    camera_jpeg(folder / "IMG_4736.JPG")
    win = shown(open_window, folder, recursive=False, size=size)
    press(win, getattr(Qt.Key, f"Key_{mode}"), str(mode))
    if sidebar:
        with_sidebar(win)
    overlay = info_on(win, name)
    assert fits_its_panel(overlay)
    assert not clipped(overlay)
    values = [row(overlay, k) for k in keys(overlay)[InfoOverlay._WRAPS:]]
    assert all(lines(v) < 1.5 for v in values if not v.isHidden())


@pytest.mark.parametrize("name", [
    "ThisIsAVeryLongCamelCaseScreenshotNameWithoutAnySeparatorsAtAll.png",
    "a8f3e9c2b1d44f0e9a7c3b2d1e0f9a8bc4d2e1f0a9b8c7d6e5f4a3b2.png",
])
def test_a_long_name_without_separators_wraps_whole_under_its_folder(open_window, folder, name):
    sub = folder / "2026-11-06-achievements-rarity-cards-and-trophy-shelf-review-round-3-final"
    sub.mkdir()
    save_photo(scene(0), sub / name)
    for i in (1, 2):   # three photos, so 3-up makes narrow panels
        save_photo(scene(i), folder / f"filler-{i}.png")
    win = shown(open_window, folder)
    press(win, Qt.Key.Key_3, "3")
    overlay = info_on(win, name)
    for key, text in (("Folder", sub.name), ("File", name)):
        assert plain(row(overlay, key)) == text
        assert lines(row(overlay, key)) > 1.5
    assert row(overlay, "Folder").geometry().bottom() < row(overlay, "File").y()
    file = row(overlay, "File")
    assert file.width() >= file.fontMetrics().horizontalAdvance("x" * 20)   # not a sliver beside the keys
    assert not clipped(overlay)
    assert fits_its_panel(overlay)


@pytest.mark.parametrize("size, sub", [
    ((697, 1040), DEEP),
    ((683, 768), DEEP + "/second-pass-after-the-trip-with-the-picks-sorted"),
])
def test_a_deep_folder_and_a_long_name_widen_the_panel_before_rows_go(open_window, folder, size, sub):
    path = folder / sub / LONG
    path.parent.mkdir(parents=True)
    save_photo(scene(0), path)
    win = shown(open_window, folder, size=size)
    press(win, Qt.Key.Key_4, "4")
    overlay = info_on(win, LONG)
    assert shown_keys(overlay) == ["Folder", "File", "Size", "Dimensions"]
    assert plain(row(overlay, "Folder")) == sub
    assert plain(row(overlay, "File")) == LONG
    assert overlay.geometry().bottom() < overlay.parentWidget().height() - name_band()
    assert not clipped(overlay)


CLIP_ROWS = ["Length", "Dimensions", "FPS", "Codec", "Audio", "Bitrate", "Date", "Camera"]


@pytest.fixture
def described(monkeypatch):
    """Stands in for ffprobe: the names it was asked about, and a gate its answers wait at."""
    class Probe:
        asked, answered, gate = [], [], threading.Event()

    def describe(path):
        Probe.asked.append(path.name)
        Probe.gate.wait(5)
        Probe.answered.append(path.name)
        return [(key, f"{key} of {path.name}") for key in CLIP_ROWS]

    Probe.gate.set()
    monkeypatch.setattr(video, "describe", describe)
    yield Probe
    Probe.gate.set()


def clips(folder, *names):
    """Newest first, as named, and a photo last."""
    for i, name in enumerate(names):
        os.utime(save_clip(folder / name, "turned"), (1_750_000_100 - i,) * 2)
    os.utime(save_photo(scene(0), folder / "photo.jpg"), (1_750_000_000,) * 2)
    session.forget(folder)
    return folder


def test_a_video_shows_its_rows_as_they_land_without_holding_the_window(open_window, folder, described):
    described.gate.clear()
    win = shown(open_window, clips(folder, "a.mp4"), recursive=False)
    overlay = info_on(win, "a.mp4")   # back before the rows are read
    assert overlay._title_lbl.text() == "VIDEO INFO"
    assert keys(overlay) == ["Folder", "File", "Size"]
    described.gate.set()
    assert wait_for(lambda: keys(overlay) == ["Folder", "File", "Size", *CLIP_ROWS])
    assert fits_its_panel(overlay) and not clipped(overlay)

    win._move_panel(0, 1)
    assert overlay._title_lbl.text() == "IMAGE INFO"
    assert keys(overlay) == ["Folder", "File", "Size", "Dimensions"]


def test_a_videos_rows_are_read_once_until_the_file_changes(open_window, folder, described):
    win = shown(open_window, clips(folder, "a.mp4"), recursive=False)
    overlay = info_on(win, "a.mp4")
    assert wait_for(lambda: "Camera" in keys(overlay))
    win._move_panel(0, 1)
    win._move_panel(0, -1)
    assert "Camera" in keys(overlay)   # at once
    assert described.asked == ["a.mp4"]

    save_clip(folder / "a.mp4")
    win._files_rewritten([folder / "a.mp4"])
    assert keys(overlay) == ["Folder", "File", "Size"]   # none of the old file's
    assert wait_for(lambda: "Camera" in keys(overlay))
    assert described.asked == ["a.mp4"] * 2


def test_running_past_videos_reads_only_the_one_landed_on(open_window, folder, described):
    described.gate.clear()
    win = shown(open_window, clips(folder, *(f"{c}.mp4" for c in "abcdef")), recursive=False)
    overlay = info_on(win, "a.mp4")
    for _ in range(5):
        win._move_panel(0, 1)
    described.gate.set()
    assert wait_for(lambda: "Camera" in keys(overlay))
    assert plain(row(overlay, "Camera")) == "Camera of f.mp4"
    assert described.asked == ["a.mp4", "f.mp4"]


def test_quitting_waits_for_the_rows_being_read(open_window, folder, described):
    described.gate.clear()
    win = shown(open_window, clips(folder, "a.mp4"), recursive=False)
    info_on(win, "a.mp4")
    threading.Timer(0.2, described.gate.set).start()
    assert win.close()
    assert described.answered == ["a.mp4"]   # a worker still running aborts the exit


def test_two_panels_on_videos_both_get_their_rows(open_window, folder, described):
    win = shown(open_window, clips(folder, "a.mp4", "b.mp4"), recursive=False)
    press(win, Qt.Key.Key_2, "2")
    overlays = []
    for slot, name in enumerate(("a.mp4", "b.mp4")):
        win._set_active(slot)
        overlays.append(info_on(win, name))
    assert wait_for(lambda: all("Camera" in keys(o) for o in overlays))
    assert [plain(row(o, "File")) for o in overlays] == ["a.mp4", "b.mp4"]


def test_a_video_no_tool_can_read_shows_its_size_alone(open_window, folder, monkeypatch):
    def fails(path):
        raise RuntimeError
    monkeypatch.setattr(video, "describe", fails)
    win = shown(open_window, clips(folder, "a.mp4"), recursive=False)
    overlay = info_on(win, "a.mp4")
    assert wait_for(lambda: win._clip_rows)
    assert keys(overlay) == ["Folder", "File", "Size"] and overlay.isVisible()


@pytest.mark.parametrize("sidebar", [False, True])
def test_a_videos_rows_stay_clear_of_the_seek_bar_in_4_up(open_window, folder, described, sidebar):
    win = shown(open_window, clips(folder, *(f"{c}.mp4" for c in "abcd")), recursive=False)
    press(win, Qt.Key.Key_4, "4")
    if sidebar:
        with_sidebar(win)
    overlay = info_on(win, "a.mp4")
    assert wait_for(lambda: "Camera" in keys(overlay))
    panel = win._img_panels[win.active_panel]
    assert panel.bottom_band() > name_band()
    assert overlay.geometry().bottom() < panel.height() - panel.bottom_band()
    assert not clipped(overlay)


def test_breakable_adds_breaks_only_where_a_run_needs_them(qapp):
    fm = QFontMetrics(QFont("monospace"))
    room = fm.horizontalAdvance("x" * 16)
    assert _breakable("a-b_c/d", fm, room) == "a-\u200bb_\u200bc/\u200bd"
    text = "round-3/ThisIsAVeryLongCamelCaseName" + "q" * 40 + ".png"
    pieces = _breakable(text, fm, room).split("\u200b")
    assert "".join(pieces) == text
    assert all(fm.horizontalAdvance(p) <= room for p in pieces)
    assert "Camel" in pieces
