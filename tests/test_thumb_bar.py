"""The thumbnail strip: one painted widget, the cells in view loaded first
and the rest of the list in the background."""

import itertools
import os
import shutil
import threading
import time
from pathlib import Path

from PIL import Image
from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt6.QtGui import QHelpEvent, QKeyEvent, QMouseEvent, QPainter
from PyQt6.QtWidgets import QApplication, QToolTip, QWidget

from photocull import loader, session, thumb_bar, video
from photocull.state import Mark
from photocull.thumb_bar import CELL_W, FEED, MARGIN_X, PITCH

from conftest import cache_thumb, save_clip, scene

LEFT = Qt.MouseButton.LeftButton
NONE = Qt.KeyboardModifier.NoModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier


def wait_for(cond, secs: float = 5.0) -> bool:
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    return bool(cond())


def shots(folder: Path, n: int) -> None:
    first = folder / "IMG_000.jpg"
    Image.new("RGB", (160, 120), (90, 120, 150)).save(first, "JPEG")
    for i in range(1, n):
        shutil.copyfile(first, folder / f"IMG_{i:03d}.jpg")
    session.forget(folder)


def shown(open_window, folder: Path):
    win = open_window(folder)
    win.resize(1366, 768)
    win.show()
    return win


def all_loaded(win) -> bool:
    return all(win.thumb_bar.thumb(p) is not None for p in win.state.images)


def in_view(bar) -> list[Path]:
    strip = bar.widget()
    return [p for i, p in enumerate(bar.shown())
            if bar.cell_rect(i).translated(strip.pos()).intersects(bar.viewport().rect())]


def record_requests(win, monkeypatch) -> list[Path]:
    asked = []
    real = win.loader.request_thumbnail

    def request(path, *args):
        asked.append(path)
        real(path, *args)

    monkeypatch.setattr(win.loader, "request_thumbnail", request)
    return asked


class HeldPool:
    """Stands in for the loader's decode pool: holds every job until the test
    runs one, highest priority first and in order within one, as Qt's would."""

    def __init__(self):
        self._jobs = []
        self._order = itertools.count()

    def start(self, job, priority: int = 0) -> None:
        self._jobs.append((priority, -next(self._order), job))

    def clear(self) -> None:
        self._jobs.clear()

    def run_next(self) -> Path | None:
        if not self._jobs:
            return None
        top = max(self._jobs, key=lambda j: j[:2])
        self._jobs.remove(top)
        top[2].run()   # lands on this thread, straight into the loader
        return top[2].path

    def waitForDone(self, _msecs: int = -1) -> bool:
        return True


def press_v(win) -> None:
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_V, NONE, "v"))


def mouse(strip, kind, at: QPoint, buttons=LEFT, mods=NONE) -> None:
    pos = QPointF(at)
    button = LEFT if kind != QEvent.Type.MouseMove else Qt.MouseButton.NoButton
    QApplication.sendEvent(strip, QMouseEvent(kind, pos, QPointF(strip.mapToGlobal(at)),
                                              button, buttons, mods))


def tip(strip, at: QPoint) -> str:
    QApplication.sendEvent(strip, QHelpEvent(QEvent.Type.ToolTip, at, strip.mapToGlobal(at)))
    return QToolTip.text() if QToolTip.isVisible() else ""


def test_a_focus_round_trip_decodes_nothing_the_strip_holds(open_window, folder, monkeypatch):
    monkeypatch.setattr(loader, "THUMB_CACHE_MAX", 4)   # the loader alone would decode them again
    shots(folder, 40)
    win = shown(open_window, folder)
    bar = win.thumb_bar
    assert wait_for(lambda: all_loaded(win), 20)
    picked = win.state.images[5:8]
    for path in picked:
        win.state.toggle_select(path, Mark.SELECT_A)
    asked = record_requests(win, monkeypatch)
    press_v(win)
    QApplication.processEvents()
    assert bar.shown() == picked
    press_v(win)
    wait_for(lambda: False, 0.3)   # repaints and feeder ticks
    assert bar.shown() == win.state.images and len(bar.shown()) == 40
    assert asked == []
    assert all_loaded(win)
    assert not bar.widget().findChildren(QWidget)


def test_the_view_loads_first_and_the_rest_follows(open_window, folder, monkeypatch):
    shots(folder, 150)
    win = shown(open_window, folder)
    bar = win.thumb_bar
    asked = record_requests(win, monkeypatch)
    scroll = bar.horizontalScrollBar()
    scroll.setValue(scroll.maximum() // 2)
    bar.rebuild()
    view = in_view(bar)
    assert 5 < len(view) < 20 and win.state.images.index(view[0]) > 50
    first = lambda: list(dict.fromkeys(asked))[:len(view)]   # a slow first paint has the feeder ask too
    assert wait_for(lambda: len(first()) == len(view))
    assert set(first()) == set(view)
    assert wait_for(lambda: all_loaded(win), 30)


def test_a_drag_across_a_loading_folder_loads_where_it_stops_first(open_window, folder, monkeypatch):
    shots(folder, 300)
    win = open_window(folder)
    pool = HeldPool()
    monkeypatch.setattr(win.loader, "_thumb_pool", pool)
    win.resize(1366, 768)
    win.show()
    QApplication.processEvents()
    bar = win.thumb_bar
    scroll = bar.horizontalScrollBar()
    target = scroll.maximum() // 2
    view_size = len(in_view(bar))
    for k in range(1, 41):   # dragged faster than photos decode: one lands per frame
        scroll.setValue(target * k // 40)
        bar.viewport().repaint()
        QApplication.processEvents()
        assert pool.run_next() is not None
        assert win.loader.thumbs_in_flight() <= FEED + 2 * view_size
    view = in_view(bar)
    ran = []
    while not all(bar.thumb(p) is not None for p in view):
        path = pool.run_next()
        assert path is not None
        ran.append(path)
    # What the drag passed waits, bar the one decode whose slot the view takes.
    assert len(set(ran) - set(view)) <= 1


def test_clicks_drags_and_tips_land_on_the_photo_under_the_pointer(open_window, folder, monkeypatch):
    shots(folder, 60)
    win = shown(open_window, folder)
    bar, strip = win.thumb_bar, win.thumb_bar.widget()
    picked, dragged = [], []
    bar.image_selected.connect(picked.append)
    monkeypatch.setattr(win, "_drag_out", lambda _source, path, mods: dragged.append((path, mods)))
    scroll = bar.horizontalScrollBar()
    for value, idx in ((0, 3), (10 * PITCH + 37, 14)):
        scroll.setValue(value)
        QApplication.processEvents()
        # Where the pointer is in the viewport, mapped the way Qt hands it to the strip.
        at = strip.mapFrom(bar.viewport(), QPoint(MARGIN_X + idx * PITCH + 70 - value, 60))
        assert 0 <= at.x() - value < bar.viewport().width()
        path = win.state.images[idx]

        mouse(strip, QEvent.Type.MouseButtonPress, at)
        mouse(strip, QEvent.Type.MouseButtonRelease, at, Qt.MouseButton.NoButton)
        assert picked[-1] == idx
        assert tip(strip, at) == win.state.rel(path)
        mouse(strip, QEvent.Type.MouseMove, at, Qt.MouseButton.NoButton)
        assert strip.cursor().shape() == Qt.CursorShape.PointingHandCursor

        mouse(strip, QEvent.Type.MouseButtonPress, at)
        away = at + QPoint(QApplication.startDragDistance() + 1, 0)
        mouse(strip, QEvent.Type.MouseMove, away, LEFT, SHIFT)
        mouse(strip, QEvent.Type.MouseMove, away + QPoint(5, 0), LEFT, SHIFT)
        mouse(strip, QEvent.Type.MouseButtonRelease, away, Qt.MouseButton.NoButton)
        assert dragged == [(path, SHIFT)]
        dragged.clear()

        clicks = len(picked)
        gap = QPoint(MARGIN_X + idx * PITCH + CELL_W + 1, 60)
        for miss in (gap, QPoint(at.x(), 1)):
            mouse(strip, QEvent.Type.MouseButtonPress, miss)
            mouse(strip, QEvent.Type.MouseMove, miss + QPoint(30, 0))
            mouse(strip, QEvent.Type.MouseButtonRelease, miss, Qt.MouseButton.NoButton)
        assert len(picked) == clicks and not dragged
        assert strip.cursor().shape() == Qt.CursorShape.ArrowCursor
        tip(strip, gap)
        assert wait_for(lambda: not QToolTip.isVisible(), 2)


def test_files_that_never_decode_do_not_hold_up_the_rest(open_window, folder, monkeypatch):
    shots(folder, 30)
    broken = [folder / f"IMG_{i:03d}.jpg" for i in range(10, 20)]   # more than the feeder keeps queued
    for path in broken:
        path.write_bytes(b"not a jpeg")
    win = open_window(folder)   # never shown: the background walk alone loads it
    bar = win.thumb_bar
    asked = record_requests(win, monkeypatch)
    good = [p for p in win.state.images if p not in broken]
    assert len(good) == 20
    assert wait_for(lambda: all(bar.thumb(p) is not None for p in good), 20)
    assert wait_for(lambda: not bar._feeder.isActive())
    assert all(asked.count(p) == 1 for p in broken)
    assert not any(bar.thumb(p) for p in broken)


def test_thumbnails_are_drawn_smooth_for_a_scaled_display(open_window, folder, monkeypatch):
    shots(folder, 5)
    win = shown(open_window, folder)
    assert wait_for(lambda: all_loaded(win))
    smooth, real = [], QPainter.drawPixmap

    def record(painter, *args):
        smooth.append(painter.testRenderHint(QPainter.RenderHint.SmoothPixmapTransform))
        return real(painter, *args)

    monkeypatch.setattr(QPainter, "drawPixmap", record)
    win.thumb_bar.widget().grab()
    assert len(smooth) == 5 and all(smooth)


def test_a_photo_rewritten_into_bytes_that_never_decode_goes_blank(open_window, folder):
    shots(folder, 10)
    win = shown(open_window, folder)
    bar, strip = win.thumb_bar, win.thumb_bar.widget()
    assert wait_for(lambda: all_loaded(win))
    path = win.state.images[2]
    path.write_bytes(b"not a jpeg")   # live refresh is off: only its stamp tells
    bar.rebuild()   # a sort, a trash, a focus change

    def failed() -> bool:
        strip.repaint()   # a paint is what asks for the new bytes
        return win.loader.thumb_failed(path)

    assert wait_for(failed)
    strip.repaint()
    assert bar.thumb(path) is None
    assert all(bar.thumb(p) is not None for p in win.state.images if p != path)


def test_slow_videos_do_not_hold_up_the_photos(open_window, folder, monkeypatch):
    go = threading.Event()

    def poster(_path, _box):
        go.wait(20)
        return scene(0, (64, 48))

    monkeypatch.setattr(video, "poster", poster)
    shots(folder, 20)
    clips = [save_clip(folder / f"A_{i:02d}.mp4") for i in range(12)]   # more than the feeder keeps queued
    for path in clips:
        os.utime(path, (4e9, 4e9))   # newest, so listed first
    try:
        win = open_window(folder)   # never shown: the background walk alone loads it
        bar = win.thumb_bar
        assert set(win.state.images[:12]) == set(clips)
        photos = win.state.images[12:]
        assert wait_for(lambda: all(bar.thumb(p) is not None for p in photos), 20)
        assert not any(bar.thumb(p) for p in clips)
    finally:
        go.set()
    assert wait_for(lambda: all_loaded(win), 20)


def test_the_strip_badges_its_videos(open_window, folder, monkeypatch):
    drawn = []
    monkeypatch.setattr(thumb_bar, "paint_badge", lambda _p, _rect, seconds: drawn.append(seconds))
    shots(folder, 2)
    cache_thumb(save_clip(folder / "a.mp4", "turned"))
    win = open_window(folder)
    win.thumb_bar.widget().grab()
    assert drawn == [2.0]
