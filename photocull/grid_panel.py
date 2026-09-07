from pathlib import Path

from PyQt6.QtCore import Qt, QRect, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QSizePolicy, QWidget

from .loader import ImageLoader
from .state import AppState, Mark
from . import theme

CELL_W = 180
CELL_H = 140      # image portion
TEXT_H = 18       # filename row below image
FULL_H = CELL_H + TEXT_H  # total cell height including label
PAD = 6

_BG          = theme.bg
_CELL_BG     = theme.bg_cell
_DEL_OVERLAY = QColor(0, 0, 0, 145)
_DEL_FG      = theme.delete_label
_NAME_FG     = theme.fg_label
_NAME_DEL_FG = QColor(110, 55, 55)
_HINT_FG     = QColor(65, 65, 65)

# Fixed badge colors — mark_b and mark_c are invariant across themes.
# mark_a tracks the accent; read from theme at paint time.
_FILE_SEL_BADGE_FIXED = {
    Mark.SELECT_B: (theme.mark_b,  theme.mark_b_fg, "B"),
    Mark.SELECT_C: (theme.mark_c,  theme.mark_c_fg, "C"),
}


class GridPanel(QWidget):
    """Full-panel grid of thumbnails. hjkl to navigate, Enter/double-click to select."""

    panel_clicked = pyqtSignal()
    image_confirmed = pyqtSignal(int)   # image index — confirmed selection
    selection_changed = pyqtSignal(int) # image index — fires on every navigation step

    def __init__(self, state: AppState, loader: ImageLoader, parent=None):
        super().__init__(parent)
        self.state = state
        self.loader = loader
        self._sel = 0
        self._scroll_row = 0
        self._active = False
        self._file_marks: dict[Path, Mark] = {}
        self.setMinimumSize(100, 100)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        loader.thumbnail_ready.connect(self._on_thumb_ready)

    # ── public API ────────────────────────────────────────────────────────────

    @property
    def selection(self) -> int:
        return self._sel

    def set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            self.update()

    def set_file_selection(self, marks: dict[Path, Mark]) -> None:
        self._file_marks = marks
        self.update()

    def set_selection(self, idx: int) -> None:
        n = len(self.state.images)
        if not n:
            return
        self._sel = max(0, min(n - 1, idx))
        self._ensure_visible()
        self.update()
        self.selection_changed.emit(self._sel)

    def move(self, dcol: int, drow: int) -> None:
        n = len(self.state.images)
        if not n:
            return
        if dcol and not drow:
            # h/l: linear move so reaching end of a row wraps to adjacent row
            self.set_selection(max(0, min(n - 1, self._sel + dcol)))
            return
        cols = self._n_cols()
        row, col = divmod(self._sel, cols)
        col = max(0, min(cols - 1, col + dcol))
        row = max(0, row + drow)
        new_idx = min(n - 1, row * cols + col)
        self.set_selection(new_idx)

    # ── geometry helpers ─────────────────────────────────────────────────────

    def row_bounds(self) -> tuple[int, int]:
        n = len(self.state.images)
        cols = self._n_cols()
        start = (self._sel // cols) * cols
        return start, min(start + cols - 1, n - 1)

    def move_row_edge(self, to_end: bool) -> None:
        if not len(self.state.images):
            return
        start, end = self.row_bounds()
        self.set_selection(end if to_end else start)

    def _n_cols(self) -> int:
        w = self.width()
        return max(1, (w - PAD) // (CELL_W + PAD))

    def _n_visible_rows(self) -> int:
        h = self.height()
        return max(1, (h - PAD) // (FULL_H + PAD))

    def _ensure_visible(self) -> None:
        cols = self._n_cols()
        sel_row = self._sel // cols
        vis = self._n_visible_rows()
        if sel_row < self._scroll_row:
            self._scroll_row = sel_row
        elif sel_row >= self._scroll_row + vis:
            self._scroll_row = sel_row - vis + 1

    def _idx_at(self, pos) -> int | None:
        cols = self._n_cols()
        rx = pos.x() - PAD
        ry = pos.y() - PAD
        if rx < 0 or ry < 0:
            return None
        step_x = CELL_W + PAD
        step_y = FULL_H + PAD
        if rx % step_x > CELL_W or ry % step_y > FULL_H:
            return None  # clicked in gap
        col = rx // step_x
        row = ry // step_y + self._scroll_row
        if col >= cols:
            return None
        idx = row * cols + col
        return idx if 0 <= idx < len(self.state.images) else None

    # ── paint ─────────────────────────────────────────────────────────────────

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), _BG)

        n = len(self.state.images)
        if not n:
            p.setPen(_HINT_FG)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "No images")
            p.end()
            return

        cols = self._n_cols()

        for idx in range(n):
            row, col = divmod(idx, cols)
            vis_row = row - self._scroll_row
            cy = PAD + vis_row * (FULL_H + PAD)
            if cy + FULL_H < 0 or cy > self.height():
                continue

            cx = PAD + col * (CELL_W + PAD)
            cell_rect = QRect(cx, cy, CELL_W, FULL_H)
            img_rect = QRect(cx, cy, CELL_W, CELL_H)

            p.fillRect(cell_rect, _CELL_BG)

            path = self.state.images[idx]
            thumb = self.loader.get_thumbnail(path)
            if thumb is None:
                # Evicted or never decoded — ask again; _on_thumb_ready repaints.
                self.loader.request_thumbnail(path)

            if thumb and not thumb.isNull():
                scaled = thumb.scaled(
                    img_rect.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                dx = img_rect.x() + (img_rect.width() - scaled.width()) // 2
                dy = img_rect.y() + (img_rect.height() - scaled.height()) // 2
                p.drawPixmap(dx, dy, scaled)
            # else: placeholder remains _CELL_BG

            if self.state.is_delete(path):
                p.fillRect(img_rect, _DEL_OVERLAY)
                font = QFont()
                font.setPointSize(8)
                font.setBold(True)
                p.setFont(font)
                p.setPen(_DEL_FG)
                p.drawText(img_rect.adjusted(4, 4, 0, 0), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft, "DEL")

            sel_mark = self._file_marks.get(path)
            if sel_mark:
                if sel_mark == Mark.SELECT_A:
                    badge_bg, badge_fg, letter = theme.mark_a, theme.mark_a_fg, "A"
                elif sel_mark in _FILE_SEL_BADGE_FIXED:
                    badge_bg, badge_fg, letter = _FILE_SEL_BADGE_FIXED[sel_mark]
                else:
                    badge_bg = None
                if badge_bg is not None:
                    bsz = 18
                    p.fillRect(cx + CELL_W - bsz, cy, bsz, bsz, badge_bg)
                    font = QFont()
                    font.setPointSize(8)
                    font.setBold(True)
                    p.setFont(font)
                    p.setPen(badge_fg)
                    p.drawText(cx + CELL_W - bsz, cy, bsz, bsz, Qt.AlignmentFlag.AlignCenter, letter)

            if idx == self._sel:
                pen = QPen(theme.accent, 3)
                p.setPen(pen)
                p.drawRect(cell_rect.adjusted(1, 1, -2, -2))

            # Filename label
            name = path.name
            if len(name) > 22:
                name = name[:19] + "…"
            font = QFont()
            font.setPointSize(8)
            p.setFont(font)
            fg = _NAME_DEL_FG if self.state.is_delete(path) else _NAME_FG
            p.setPen(fg)
            label_rect = QRect(cx + 3, cy + CELL_H + 2, CELL_W - 6, TEXT_H - 2)
            p.drawText(label_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name)

        # Active panel border (outermost frame)
        if self._active:
            pen = QPen(theme.accent, 3)
            p.setPen(pen)
            p.drawRect(self.rect().adjusted(1, 1, -2, -2))

        # Hint line at bottom right
        p.setPen(_HINT_FG)
        font = QFont()
        font.setPointSize(8)
        p.setFont(font)
        hint = f"{self._sel + 1}/{n}  hjkl navigate · Enter select · Esc cancel"
        p.drawText(
            self.rect().adjusted(0, 0, -8, -6),
            Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight,
            hint,
        )

        p.end()

    # ── events ────────────────────────────────────────────────────────────────

    def resizeEvent(self, event):
        self._ensure_visible()
        super().resizeEvent(event)

    def wheelEvent(self, event):
        n = len(self.state.images)
        if not n:
            return
        cols = self._n_cols()
        max_row = max(0, (n - 1) // cols - self._n_visible_rows() + 1)
        if event.angleDelta().y() > 0:
            self._scroll_row = max(0, self._scroll_row - 1)
        else:
            self._scroll_row = min(max_row, self._scroll_row + 1)
        self.update()

    def mousePressEvent(self, event):
        self.panel_clicked.emit()
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._idx_at(event.pos())
            if idx is not None:
                self.set_selection(idx)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._idx_at(event.pos())
            if idx is not None:
                self._sel = idx
                self.image_confirmed.emit(idx)

    def _on_thumb_ready(self, _path, _pixmap) -> None:
        self.update()
