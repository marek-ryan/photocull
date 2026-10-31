import time

import pytest
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QApplication

from photocull import session, window as window_module
from photocull.drag import LeaveWatch
from photocull.history import OpRecord
from photocull.image_panel import ImagePanel
from photocull.loader import ImageLoader
from photocull.state import AppState, Mark
from photocull.window import MainWindow

from conftest import save_photo, scene

LEFT = Qt.MouseButton.LeftButton
SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier


def wait_for(cond, secs: float = 3.0) -> bool:
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    return bool(cond())


class FakeDrag:
    """Stands in for QDrag, whose exec needs a real pointer. during runs
    inside exec, the way the drop target acts while the drag loop spins."""
    last = None
    during = None

    def __init__(self, source):
        FakeDrag.last = self

    def setMimeData(self, mime):
        self.mime = mime

    def setPixmap(self, pixmap):
        self.pixmap = pixmap

    def setHotSpot(self, _point):
        pass

    def exec(self, actions, _default):
        self.actions = actions
        if FakeDrag.during:
            FakeDrag.during()
        return Qt.DropAction.IgnoreAction


@pytest.fixture
def photos(folder):
    for i in range(4):
        save_photo(scene(i), folder / f"IMG_{i}.jpg", taken=f"2025:06:14 09:00:0{i}")
    session.forget(folder)
    return folder


@pytest.fixture
def win(qapp, photos, monkeypatch):
    monkeypatch.setattr(window_module, "QDrag", FakeDrag)
    monkeypatch.setattr(FakeDrag, "during", None)
    w = MainWindow(AppState.from_directory(photos), ImageLoader())
    yield w
    w._leave_watch.clear()
    w.deleteLater()


def dragged(drag) -> list:
    return [u.toLocalFile() for u in drag.mime.urls()]


def test_a_file_moved_out_is_reported(qapp, photos, tmp_path):
    keep, moved = sorted(photos.iterdir())[:2]
    seen = []
    watch = LeaveWatch()
    watch.left.connect(seen.extend)
    watch.watch([keep, moved])
    wait_for(lambda: False, 0.2)   # the first check has run; only the folder watch is left
    moved.rename(tmp_path / moved.name)
    assert wait_for(lambda: seen)
    assert seen == [moved]
    watch.clear()


def test_a_paused_watch_reports_once_resumed(qapp, photos, tmp_path):
    moved = next(photos.iterdir())
    seen = []
    watch = LeaveWatch()
    watch.left.connect(seen.extend)
    watch.watch([moved])
    watch.pause()
    moved.rename(tmp_path / moved.name)
    assert not wait_for(lambda: seen, 0.3)
    watch.resume()
    assert wait_for(lambda: seen)
    watch.clear()


def test_a_plain_drag_copies_the_photo_or_its_selection(win):
    a, b, c, _ = win.state.images
    win.state.toggle_select(c, Mark.SELECT_B)
    win.state.toggle_select(a, Mark.SELECT_B)
    win._drag_out(win.thumb_bar, a, Qt.KeyboardModifier.NoModifier)
    assert dragged(FakeDrag.last) == [str(a), str(c)]
    assert FakeDrag.last.actions == Qt.DropAction.CopyAction
    assert not FakeDrag.last.pixmap.isNull()
    win._drag_out(win.thumb_bar, a, CTRL)
    assert dragged(FakeDrag.last) == [str(a)]
    win._drag_out(win.thumb_bar, b, Qt.KeyboardModifier.NoModifier)
    assert dragged(FakeDrag.last) == [str(b)]
    assert not win._leave_watch._paths


def test_photos_a_drop_moved_away_leave_the_folder(win, tmp_path):
    st = win.state
    a, b, c, d = st.images
    st.toggle_select(a, Mark.SELECT_A)
    st.toggle_select(b, Mark.SELECT_A)
    st.toggle_select(c, Mark.SELECT_C)
    st.toggle_delete(b)
    win._save_session()
    win._drag_out(win.thumb_bar, a, SHIFT)
    assert FakeDrag.last.actions == Qt.DropAction.CopyAction | Qt.DropAction.MoveAction
    for path in (a, b):
        path.rename(tmp_path / path.name)
    assert wait_for(lambda: len(st.images) == 2)
    assert st.images == [c, d]
    assert st.selections == {c: Mark.SELECT_C} and not st.marks
    assert len(win.thumb_bar._cells) == 2


def test_nothing_refreshes_until_the_drag_ends(win, tmp_path):
    st = win.state
    a, b = st.images[:2]
    win._history.push(OpRecord(kind="rotate", degrees=90))
    win._drag_out(win.thumb_bar, a, SHIFT)
    during = {}

    def drop():
        # the first drop's move lands while a second drag is running
        a.rename(tmp_path / a.name)
        win.load_path(tmp_path)
        wait_for(lambda: False, 0.3)
        during.update(images=len(st.images), queued=win._ipc_pending)
        win._ipc_pending = None

    FakeDrag.during = drop
    win._drag_out(win.thumb_bar, b, Qt.KeyboardModifier.NoModifier)
    assert during == {"images": 4, "queued": tmp_path}
    assert wait_for(lambda: a not in st.images)
    assert win._history.peek_undo() is None


def test_the_apps_own_move_is_not_taken_for_a_drop(win, tmp_path):
    st = win.state
    a = st.images[0]
    record = OpRecord(kind="rotate", degrees=90)
    win._history.push(record)
    win._drag_out(win.thumb_bar, a, SHIFT)
    win._ops_busy = True   # as if m had started moving a
    a.rename(tmp_path / a.name)
    wait_for(lambda: False, 0.3)
    assert a in st.images
    st.remove_images({a})   # the op finishes and drops it itself
    win._ops_busy = False
    wait_for(lambda: False, 0.8)
    assert win._history.peek_undo() is record


def test_a_folder_a_drop_emptied_forgets_its_marks(win, tmp_path):
    st = win.state
    photos = list(st.images)
    for path in photos:
        st.toggle_select(path, Mark.SELECT_A)
    st.toggle_delete(photos[0])
    win._save_session()
    win._drag_out(win._grid_panels[0], photos[1], SHIFT)
    for path in photos:
        path.rename(tmp_path / path.name)
    assert wait_for(lambda: not st.images)
    for path in photos:
        (tmp_path / path.name).rename(path)   # the same files come back unmarked
    assert session.restore(AppState.from_directory(st.directory))[:2] == (0, 0)


def press_and_move(panel: ImagePanel, hold: bool = False) -> list:
    wanted = []
    panel.drag_wanted.connect(lambda path, _mods: wanted.append(path))
    start, end = QPointF(100, 100), QPointF(160, 100)
    panel.mousePressEvent(QMouseEvent(QMouseEvent.Type.MouseButtonPress, start, start,
                                      LEFT, LEFT, Qt.KeyboardModifier.NoModifier))
    if hold:
        assert wait_for(lambda: not panel._hold.isActive(), 1.0)
    panel.mouseMoveEvent(QMouseEvent(QMouseEvent.Type.MouseMove, end, end,
                                     Qt.MouseButton.NoButton, LEFT, Qt.KeyboardModifier.NoModifier))
    return wanted


def zoomed_panel(path) -> ImagePanel:
    panel = ImagePanel(AppState(directory=path.parent, images=[path], marks={}))
    panel.resize(400, 300)
    panel.set_image(path, None)
    panel.zoom_in()
    return panel


def test_the_image_panel_drags_the_file_at_fit(qapp, photos):
    path = next(photos.iterdir())
    panel = zoomed_panel(path)
    panel.reset_zoom()
    assert press_and_move(panel) == [path]


def test_zoomed_in_a_quick_drag_pans_and_a_held_one_drags(qapp, photos):
    path = next(photos.iterdir())
    panel = zoomed_panel(path)
    assert press_and_move(panel) == []
    assert not panel._hold.isActive()
    assert panel._pan_x == 60 and not panel._file_drag
    assert press_and_move(zoomed_panel(path), hold=True) == [path]
