from pathlib import Path

from PyQt6.QtCore import Qt, QPoint, QSize, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QScrollArea, QWidget

from .loader import ImageLoader, _stamp
from .state import AppState, Mark
from . import theme

THUMB_W = 130
THUMB_H = 95
# Cell dimensions — widget that holds one thumbnail
CELL_W = THUMB_W + 10   # 140
CELL_H = THUMB_H + 20   # 115  (image + text row)
# Strip height must fit: layout margins (top 4 + bot 4 = 8) + cell (115) + scrollbar (~18) + 4 buffer
STRIP_H = CELL_H + 34   # 149

_BG          = theme.bg_thumb
_CELL_BG     = QColor(42, 42, 42)
_DEL_OVERLAY = QColor(0, 0, 0, 165)
_NAME_FG     = QColor(148, 148, 148)
_DEL_LABEL   = theme.delete_label

# Fixed selection border colors — mark_b and mark_c are invariant.
# mark_a (SELECT_A) tracks the accent; read from theme at paint time.
_FILE_SEL_BORDER_FIXED = {
    Mark.SELECT_B: QColor(theme.mark_b_hex),
    Mark.SELECT_C: QColor(theme.mark_c_hex),
}


class _ThumbCell(QWidget):
    clicked = pyqtSignal(int)
    drag_wanted = pyqtSignal(object, object)   # path, keyboard modifiers

    def __init__(self, idx: int, path: Path, state: AppState, parent=None):
        super().__init__(parent)
        self.idx = idx
        self.path = path
        self.state = state
        self._pixmap: QPixmap | None = None
        self._stamp: tuple = ()   # the file's stat when its pixmap came
        self._selected = False
        self._sel_mark: Mark | None = None
        self._press: QPoint | None = None
        self.setFixedSize(CELL_W, CELL_H)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(state.rel(path))

    def set_pixmap(self, pixmap: QPixmap) -> None:
        self._pixmap = pixmap
        self._stamp = _stamp(self.path)
        self.update()

    def set_selected(self, selected: bool) -> None:
        if self._selected != selected:
            self._selected = selected
            self.update()

    def set_sel_mark(self, mark: Mark | None) -> None:
        if self._sel_mark != mark:
            self._sel_mark = mark
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), _BG)

        img_x, img_y = 5, 3

        if self._pixmap and not self._pixmap.isNull():
            scaled = self._pixmap.scaled(
                QSize(THUMB_W, THUMB_H),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            dx = img_x + (THUMB_W - scaled.width()) // 2
            dy = img_y + (THUMB_H - scaled.height()) // 2
            p.drawPixmap(dx, dy, scaled)

            if self.state.is_delete(self.path):
                p.fillRect(dx, dy, scaled.width(), scaled.height(), _DEL_OVERLAY)
                font = QFont()
                font.setPointSize(7)
                font.setBold(True)
                p.setFont(font)
                p.setPen(_DEL_LABEL)
                p.drawText(dx + 3, dy + 11, "DEL")
        else:
            p.fillRect(img_x, img_y, THUMB_W, THUMB_H, _CELL_BG)

        if self._sel_mark:
            if self._sel_mark == Mark.SELECT_A:
                border_color = QColor(theme.mark_a_hex)
            elif self._sel_mark in _FILE_SEL_BORDER_FIXED:
                border_color = _FILE_SEL_BORDER_FIXED[self._sel_mark]
            else:
                border_color = None
            if border_color is not None:
                pen = QPen(border_color, 2)
                p.setPen(pen)
                p.drawRect(img_x - 3, img_y - 3, THUMB_W + 6, THUMB_H + 6)

        if self._selected:
            pen = QPen(theme.accent, 2)
            p.setPen(pen)
            p.drawRect(img_x, img_y, THUMB_W, THUMB_H)

        font = QFont()
        font.setPointSize(7)
        p.setFont(font)
        name = self.state.rel(self.path)
        if "/" in name:
            # Rounds share file names, so the folder's tail is what tells them apart.
            name = p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideLeft, THUMB_W)
        elif len(name) > 18:
            name = name[:15] + "…"
        p.setPen(_NAME_FG)
        # text sits below the image, within the remaining cell height
        p.drawText(img_x, img_y + THUMB_H + 13, name)

        p.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = event.pos()
            self.clicked.emit(self.idx)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if (event.pos() - self._press).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                self.drag_wanted.emit(self.path, event.modifiers())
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
        self._cells: list[_ThumbCell] = []

        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(STRIP_H)
        self.setWidgetResizable(False)
        self.setStyleSheet(
            f"background:{theme.bg_thumb_hex};border:none;border-top:1px solid #2a2a2a;"
        )
        # Never take keyboard focus — arrow keys must reach the main window
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._container = QWidget()
        self._container.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._layout = QHBoxLayout(self._container)
        self._layout.setContentsMargins(6, 4, 6, 4)
        self._layout.setSpacing(4)
        self._container.setFixedHeight(CELL_H + 8)  # match layout margins exactly
        self.setWidget(self._container)

        loader.thumbnail_ready.connect(self._on_thumb_ready)
        self._build_cells()

    def _build_cells(self, keep: dict | None = None):
        for idx, path in enumerate(self.state.images):
            cell = self._make_cell(idx, path, keep)
            self._layout.addWidget(cell)
            self._cells.append(cell)
        self._fit_width()

    def _make_cell(self, idx: int, path: Path, keep: dict | None = None) -> _ThumbCell:
        cell = _ThumbCell(idx, path, self.state)
        cell.clicked.connect(self.image_selected.emit)
        cell.drag_wanted.connect(self.drag_wanted.emit)
        # A rebuild keeps the pixmaps the old cells held, so a delete or a
        # re-sort does not re-decode a whole folder the cache has evicted.
        carried = (keep or {}).get(path)
        cached = (carried[0] if carried and carried[1] == _stamp(path)
                  else self.loader.get_thumbnail(path))
        if cached is not None:
            cell.set_pixmap(cached)
        else:
            self.loader.request_thumbnail(path)  # will arrive via signal
        return cell

    def _fit_width(self) -> None:
        spacing = self._layout.spacing()
        margins = self._layout.contentsMargins()
        total_w = (
            len(self._cells) * CELL_W
            + max(0, len(self._cells) - 1) * spacing
            + margins.left()
            + margins.right()
        )
        self._container.setFixedWidth(max(total_w, 1))

    def rebuild(self) -> None:
        keep = {cell.path: (cell._pixmap, cell._stamp)
                for cell in self._cells if cell._pixmap}
        for cell in self._cells:
            self._layout.removeWidget(cell)
            cell.deleteLater()
        self._cells.clear()
        self._build_cells(keep)

    def insert(self, paths) -> None:
        """Add cells for photos new to the list, the rest left as they are.
        Scrolled along, the cells in view stay put when some land before
        them; at the start of the strip the new ones show up in view."""
        at = {p: i for i, p in enumerate(self.state.images)}
        bar = self.horizontalScrollBar()
        pitch = CELL_W + self._layout.spacing()
        # The first cell wholly in view, not the sliver of one cut off at the edge.
        first = max(0, -(-(bar.value() - self._layout.contentsMargins().left()) // pitch))
        anchor = (self._cells[first].path
                  if bar.value() and first < len(self._cells) else None)
        for idx in sorted(at[p] for p in paths if p in at):
            cell = self._make_cell(idx, self.state.images[idx])
            self._layout.insertWidget(idx, cell)
            self._cells.insert(idx, cell)
        for idx, cell in enumerate(self._cells):
            cell.idx = idx
        self._fit_width()
        if anchor in at and at[anchor] > first:
            bar.setValue(bar.value() + (at[anchor] - first) * pitch)

    def _on_thumb_ready(self, path: Path, pixmap: QPixmap) -> None:
        for cell in self._cells:
            if cell.path == path:
                cell.set_pixmap(pixmap)
                break

    def set_selected(self, indices: set[int]) -> None:
        for cell in self._cells:
            cell.set_selected(cell.idx in indices)

    def set_file_selection(self, marks: dict[Path, Mark]) -> None:
        for cell in self._cells:
            cell.set_sel_mark(marks.get(cell.path))

    def refresh_marks(self) -> None:
        for cell in self._cells:
            cell.update()

    def scroll_to(self, idx: int) -> None:
        if 0 <= idx < len(self._cells):
            # Placed by index: cells from a rebuild just now have no position yet.
            x = self._layout.contentsMargins().left() + idx * (CELL_W + self._layout.spacing())
            self.ensureVisible(x + CELL_W // 2, 0, CELL_W // 2 + 50, 0)
