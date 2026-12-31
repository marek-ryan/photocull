from pathlib import Path

from PyQt6.QtCore import Qt, QEvent, QPoint, QRect, QSize, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QScrollArea, QToolTip, QWidget

from .clip_badge import paint_badge
from .loader import ImageLoader, _stamp
from .media import duration, is_video_name
from .state import AppState, Mark
from . import theme

THUMB_W = 130
THUMB_H = 95
# Cell dimensions — the box that holds one thumbnail
CELL_W = THUMB_W + 10   # 140
CELL_H = THUMB_H + 20   # 115  (image + text row)
# Strip height must fit: margins (top 4 + bot 4 = 8) + cell (115) + scrollbar (~18) + 4 buffer
STRIP_H = CELL_H + 34   # 149
SPACING = 4
MARGIN_X, MARGIN_Y = 6, 4
PITCH = CELL_W + SPACING

VIEW_MARGIN = 2   # cells past each edge of the view asked for along with it
FEED = 6          # decodes kept queued for the rest of the list, about the pool size
FEED_CLIPS = 3    # the same for videos, which take longer and must not fill the photos' share
FEED_MS = 30
FEED_SCAN = 64    # photos one feed looks at, so a long cached or failed stretch never holds up a frame

_DEL_OVERLAY = QColor(0, 0, 0, 165)
_DEL_LABEL   = theme.delete_label

# Fixed selection border colors — mark_b and mark_c are invariant.
# mark_a (SELECT_A) tracks the accent; read from theme at paint time.
_FILE_SEL_BORDER_FIXED = {
    Mark.SELECT_B: QColor(theme.mark_b_hex),
    Mark.SELECT_C: QColor(theme.mark_c_hex),
}


class _Strip(QWidget):
    """Every cell drawn on one widget, and only the cells a repaint covers."""

    def __init__(self, bar: "ThumbBar"):
        super().__init__()
        self._bar = bar
        self._press: tuple[QPoint, Path] | None = None
        self._hand = False
        self._name_font = QFont()
        self._name_font.setPointSize(7)
        self._del_font = QFont(self._name_font)
        self._del_font.setBold(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)   # the hand cursor shows over cells, not the gaps
        # The bar's style sheet paints the background and top edge, as it did
        # for the plain container the cells used to sit in.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

    def paintEvent(self, event):
        bar = self._bar
        bar._ask_in_view()
        rect = event.rect()
        p = QPainter(self)
        # A scaled display stretches the cell-sized pixmaps again.
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        for idx in bar._span(rect.left(), rect.right()):
            p.save()
            p.translate(MARGIN_X + idx * PITCH, MARGIN_Y)
            p.setClipRect(0, 0, CELL_W, CELL_H)
            self._paint_cell(p, bar._paths[idx])
            p.restore()
        p.end()

    def _paint_cell(self, p: QPainter, path: Path) -> None:
        bar = self._bar
        img_x, img_y = 5, 3

        pixmap = bar._current(path)
        if pixmap is not None and not pixmap.isNull():
            dx = img_x + (THUMB_W - pixmap.width()) // 2
            dy = img_y + (THUMB_H - pixmap.height()) // 2
            p.drawPixmap(dx, dy, pixmap)

            if bar.state.is_delete(path):
                p.fillRect(dx, dy, pixmap.width(), pixmap.height(), _DEL_OVERLAY)
                p.setFont(self._del_font)
                p.setPen(_DEL_LABEL)
                p.drawText(dx + 3, dy + 11, "DEL")
        else:
            p.fillRect(img_x, img_y, THUMB_W, THUMB_H, theme.bg_thumb_cell)

        if is_video_name(path.name):
            paint_badge(p, QRect(img_x, img_y, THUMB_W, THUMB_H), duration(path))

        mark = bar._marks.get(path)
        if mark == Mark.SELECT_A:
            border_color = QColor(theme.mark_a_hex)
        else:
            border_color = _FILE_SEL_BORDER_FIXED.get(mark)
        if border_color is not None:
            p.setPen(QPen(border_color, 2))
            p.drawRect(img_x - 3, img_y - 3, THUMB_W + 6, THUMB_H + 6)

        if path in bar._selected:
            p.setPen(QPen(theme.accent, 2))
            p.drawRect(img_x, img_y, THUMB_W, THUMB_H)

        p.setFont(self._name_font)
        name = bar.state.rel(path)
        if "/" in name:
            # Rounds share file names, so the folder's tail is what tells them apart.
            name = p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideLeft, THUMB_W)
        elif len(name) > 18:
            name = name[:15] + "…"
        p.setPen(QColor(theme.fg_thumb_hex))
        # text sits below the image, within the remaining cell height
        p.drawText(img_x, img_y + THUMB_H + 13, name)

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            idx = self._bar.index_at(event.pos())
            if idx is None:
                QToolTip.hideText()
                event.ignore()
            else:
                QToolTip.showText(event.globalPos(), self._bar.state.rel(self._bar._paths[idx]),
                                  self, self._bar.cell_rect(idx))
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._bar.index_at(event.pos())
            self._press = (event.pos(), self._bar._paths[idx]) if idx is not None else None
            if idx is not None:
                self._bar.image_selected.emit(idx)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        hand = self._bar.index_at(event.pos()) is not None
        if hand != self._hand:
            self._hand = hand
            if hand:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            else:
                self.unsetCursor()
        if self._press and event.buttons() & Qt.MouseButton.LeftButton:
            pos, path = self._press
            if (event.pos() - pos).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                self._bar.drag_wanted.emit(path, event.modifiers())
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._press = None
        super().mouseReleaseEvent(event)


class ThumbBar(QScrollArea):
    image_selected = pyqtSignal(int)
    drag_wanted = pyqtSignal(object, object)

    def __init__(self, state: AppState, loader: ImageLoader, parent=None):
        super().__init__(parent)
        self.state = state
        self.loader = loader
        self._paths: list[Path] = []
        self._at: dict[Path, int] = {}
        self._listed: set[Path] = set()   # the strip's photos plus the full list behind a focus
        self._directory: Path | None = None
        # path -> (pixmap scaled to the cell, the file's stamp when it came).
        # It outlives a rebuild, so a focus round trip or a trash decodes
        # nothing the strip has already shown.
        self._thumbs: dict[Path, tuple[QPixmap, tuple]] = {}
        self._selected: set[Path] = set()
        self._marks: dict[Path, Mark] = {}

        # The view asks for its own cells as it paints; the feeder works
        # through the rest of the list, nearest the view first, a few at a
        # time, so whatever comes into view next never waits behind them.
        self._queues: dict[bool, list[Path]] = {False: [], True: []}   # photos, videos
        self._asked: set[Path] = set()
        # Bumped whenever the view or the list changes. The view's asks carry
        # it as their priority, so the newest view starts ahead of older ones.
        self._epoch = 0
        self._planned = -1     # the epoch the feeder's queue was ordered for
        self._waiting = False  # cells in view left for the feeder to ask once there is room
        self._feeder = QTimer(self)
        self._feeder.setInterval(FEED_MS)
        self._feeder.timeout.connect(self._feed)

        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(STRIP_H)
        self.setWidgetResizable(False)
        theme.style(self, lambda: (
            f"background:{theme.bg_thumb_hex};border:none;"
            f"border-top:1px solid {theme.border_thumb_hex};"
        ))
        # Never take keyboard focus — arrow keys must reach the main window
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._strip = _Strip(self)
        self.setWidget(self._strip)
        self.horizontalScrollBar().valueChanged.connect(self._on_scrolled)

        loader.thumbnail_ready.connect(self._on_thumb_ready)
        self.rebuild()

    # ── geometry ──────────────────────────────────────────────────────────────

    def cell_rect(self, idx: int) -> QRect:
        """Where cell idx sits on the strip widget, the scroll area's content."""
        return QRect(MARGIN_X + idx * PITCH, MARGIN_Y, CELL_W, CELL_H)

    def index_at(self, pos: QPoint) -> int | None:
        """The cell under a point on the strip widget; None in a gap or margin."""
        x, y = pos.x() - MARGIN_X, pos.y() - MARGIN_Y
        if x < 0 or not 0 <= y < CELL_H or x % PITCH >= CELL_W:
            return None
        idx = x // PITCH
        return idx if idx < len(self._paths) else None

    def _span(self, left: int, right: int) -> range:
        return range(max(0, (left - MARGIN_X) // PITCH),
                     min(len(self._paths), (right - MARGIN_X) // PITCH + 1))

    def _in_view(self, margin: int = 0) -> range:
        left = self.horizontalScrollBar().value() - margin * PITCH
        return self._span(left, left + self.viewport().width() - 1 + 2 * margin * PITCH)

    def _fit_width(self) -> None:
        n = len(self._paths)
        width = n * CELL_W + max(0, n - 1) * SPACING + 2 * MARGIN_X
        self._strip.setFixedSize(max(width, 1), CELL_H + 2 * MARGIN_Y)

    # ── what the strip shows ──────────────────────────────────────────────────

    def shown(self) -> list[Path]:
        return list(self._paths)

    def thumb(self, path: Path) -> QPixmap | None:
        held = self._thumbs.get(path)
        return held[0] if held else None

    def selected_paths(self) -> set[Path]:
        return set(self._selected)

    def mark_of(self, path: Path) -> Mark | None:
        return self._marks.get(path)

    # ── list changes ──────────────────────────────────────────────────────────

    def rebuild(self) -> None:
        st = self.state
        if st.directory != self._directory:
            self._directory = st.directory
            self._thumbs.clear()
        self._paths = list(st.images)
        self._at = {p: i for i, p in enumerate(self._paths)}
        self._listed = set(self._paths).union(st.full_images or ())
        self._thumbs = {p: held for p, held in self._thumbs.items() if p in self._listed}
        self._selected = set()
        self._fit_width()
        self._asked.clear()
        self._epoch += 1
        self._feeder.start()
        self._strip.update()

    def insert(self, paths) -> None:
        """Add the photos new to the list, the rest left as they are.
        Scrolled along, the cells in view stay put when some land before
        them; at the start of the strip the new ones show up in view."""
        images = self.state.images
        at = {p: i for i, p in enumerate(images)}
        bar = self.horizontalScrollBar()
        # The first cell wholly in view, not the sliver of one cut off at the edge.
        first = max(0, -(-(bar.value() - MARGIN_X) // PITCH))
        anchor = (self._paths[first]
                  if bar.value() and first < len(self._paths) else None)
        for idx in sorted(at[p] for p in paths if p in at):
            self._paths.insert(idx, images[idx])
        if self._paths != images:   # the new ones moved some of the rest
            self.rebuild()
            return
        self._at = {p: i for i, p in enumerate(self._paths)}
        self._listed.update(self._paths)
        self._fit_width()
        if anchor in at and at[anchor] > first:
            bar.setValue(bar.value() + (at[anchor] - first) * PITCH)
        self._epoch += 1
        self._feeder.start()
        self._strip.update()

    # ── thumbnails ────────────────────────────────────────────────────────────

    def _store(self, path: Path, pixmap: QPixmap) -> None:
        scaled = pixmap.scaled(QSize(THUMB_W, THUMB_H), Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        self._thumbs[path] = (scaled, _stamp(path))
        idx = self._at.get(path)
        if idx is not None and idx in self._in_view():
            self._strip.update(self.cell_rect(idx))

    def _from_cache(self, path: Path) -> bool:
        cached = self.loader.get_thumbnail(path)
        if cached is not None:
            self._store(path, cached)
        return cached is not None

    def _fetch(self, path: Path) -> None:
        if not self._from_cache(path):
            self.loader.request_thumbnail(path)   # lands in _on_thumb_ready

    def _current(self, path: Path) -> QPixmap | None:
        """The pixmap to paint for path. A file rewritten since keeps its old
        one on screen until the new one lands, and none once the new bytes
        turn out not to decode."""
        held = self._thumbs.get(path)
        if held is None:
            return None
        if held[1] != _stamp(path):
            if self.loader.thumb_failed(path):
                del self._thumbs[path]
                return None
            self._fetch(path)
            held = self._thumbs[path]
        return held[0]

    def _ask_in_view(self) -> None:
        """Ask for the cells in view and just past it, ahead of the rest.
        Capped, so a scrollbar dragged across a folder still loading leaves
        only a few stale decodes queued; the feeder asks for what had to
        wait as room frees up."""
        view = self._in_view()
        around = self._in_view(VIEW_MARGIN)
        caps = {False: FEED + len(around), True: FEED_CLIPS + len(around)}
        self._waiting = False
        for idx in [*view, *(i for i in around if i not in view)]:
            path = self._paths[idx]
            if path in self._thumbs or self._from_cache(path):
                continue
            video = is_video_name(path.name)
            if self.loader.thumbs_in_flight(video) < caps[video]:
                self.loader.request_thumbnail(path, self._epoch)
            else:
                self._waiting = True
        if self._waiting and not self._feeder.isActive():
            self._feeder.start()

    def _on_thumb_ready(self, path: Path, pixmap: QPixmap) -> None:
        if path not in self._listed:
            return
        self._store(path, pixmap)
        if self._feeder.isActive():
            self._feed()

    def _on_scrolled(self, _value: int) -> None:
        self._epoch += 1

    def _feed(self) -> None:
        """Ask for the photos not loaded yet, the view first and then outward
        from it, once each, never more than a few queued at a time."""
        if self._waiting:
            self._ask_in_view()
        if self._planned != self._epoch:
            self._planned = self._epoch
            view = self._in_view()
            mid = (view.start + view.stop) // 2
            todo = [i for i, p in enumerate(self._paths)
                    if p not in self._thumbs and p not in self._asked]
            # Popped from the end: the view, then nearest the middle of it.
            todo.sort(key=lambda i: (i in view, -abs(i - mid)))
            self._queues = {False: [], True: []}
            for i in todo:
                self._queues[is_video_name(self._paths[i].name)].append(self._paths[i])
        self._feed_from(False, FEED)
        self._feed_from(True, FEED_CLIPS)
        if not any(self._queues.values()) and not self._waiting:
            self._feeder.stop()

    def _feed_from(self, videos: bool, most: int) -> None:
        queue = self._queues[videos]
        looked = 0
        while queue and looked < FEED_SCAN and self.loader.thumbs_in_flight(videos) < most:
            path = queue.pop()
            looked += 1
            if path in self._thumbs or path in self._asked or path not in self._at:
                continue
            # Asked once: a file the loader cannot read is not asked again
            # until the next rebuild.
            self._asked.add(path)
            self._fetch(path)

    # ── selection ─────────────────────────────────────────────────────────────

    def set_selected(self, indices: set[int]) -> None:
        selected = {self._paths[i] for i in indices if 0 <= i < len(self._paths)}
        if selected != self._selected:
            self._selected = selected
            self._strip.update()

    def set_file_selection(self, marks: dict[Path, Mark]) -> None:
        if marks != self._marks:
            self._marks = dict(marks)
            self._strip.update()

    def refresh_marks(self) -> None:
        self._strip.update()

    def scroll_to(self, idx: int) -> None:
        if 0 <= idx < len(self._paths):
            # Placed by index: the strip from a rebuild just now has no width on screen yet.
            x = MARGIN_X + idx * PITCH
            self.ensureVisible(x + CELL_W // 2, 0, CELL_W // 2 + 50, 0)
