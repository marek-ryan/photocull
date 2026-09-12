from pathlib import Path

from PyQt6.QtCore import Qt, QRect, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QSizePolicy, QWidget

from .loader import ImageLoader
from .state import AppState, Mark
from . import exif, settings, theme

CELL_W = 180
CELL_H = 140      # image portion
TEXT_H = 18       # filename row below image
FULL_H = CELL_H + TEXT_H  # total cell height including label
PAD = 6
HEADER_H = 26     # date band when grouping is on

_BG          = theme.bg
_CELL_BG     = theme.bg_cell
_DEL_OVERLAY = QColor(0, 0, 0, 145)
_DEL_FG      = theme.delete_label
_NAME_FG     = theme.fg_label
_NAME_DEL_FG = QColor(110, 55, 55)
_HINT_FG     = QColor(65, 65, 65)
_HEADER_FG   = theme.fg_dim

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
        # Rows are either ("h", label) or ("i", [image indices]); with grouping
        # off it is one plain run of image rows.
        self._rows: list[tuple] = []
        self._pos: dict[int, tuple[int, int]] = {}   # image index -> (row, col)
        self._sig = None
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

    def invalidate_layout(self) -> None:
        self._sig = None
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
            # h/l: linear move so reaching the end of a row steps to the next
            self.set_selection(max(0, min(n - 1, self._sel + dcol)))
            return
        self._build_layout()
        row, col = self._pos.get(self._sel, (0, 0))
        target = self._step_image_row(row, drow)
        if target is None:
            return
        cells = self._rows[target][1]
        self.set_selection(cells[min(col, len(cells) - 1)])

    def jump_day(self, forward: bool) -> int | None:
        """Index of the first image of the next/previous day, or None."""
        images = self.state.images
        if not images:
            return None
        here = exif.day_of(images[self._sel])
        rng = range(self._sel + 1, len(images)) if forward else range(self._sel - 1, -1, -1)
        for i in rng:
            if exif.day_of(images[i]) != here:
                if forward:
                    return i
                day = exif.day_of(images[i])
                while i > 0 and exif.day_of(images[i - 1]) == day:
                    i -= 1
                return i
        return None

    # ── geometry helpers ─────────────────────────────────────────────────────

    def row_bounds(self) -> tuple[int, int]:
        self._build_layout()
        row, _ = self._pos.get(self._sel, (0, 0))
        if row >= len(self._rows) or self._rows[row][0] != "i":
            return self._sel, self._sel
        cells = self._rows[row][1]
        return cells[0], cells[-1]

    def move_row_edge(self, to_end: bool) -> None:
        if not len(self.state.images):
            return
        start, end = self.row_bounds()
        self.set_selection(end if to_end else start)

    def _n_cols(self) -> int:
        w = self.width()
        return max(1, (w - PAD) // (CELL_W + PAD))

    def _build_layout(self) -> None:
        cols = self._n_cols()
        images = self.state.images
        n = len(images)
        grouped = settings.group_by_date
        sig = (n, cols, grouped, images[0].name if n else "",
               images[-1].name if n else "", self.state.sort_key)
        if sig == self._sig:
            return
        self._sig = sig

        rows: list[tuple] = []
        if grouped:
            day = None
            run: list[int] = []
            for idx in range(n):
                d = exif.day_of(images[idx])
                if d != day:
                    if run:
                        rows.extend(("i", run[i:i + cols]) for i in range(0, len(run), cols))
                        run = []
                    day = d
                    rows.append(("h", d))
                run.append(idx)
            if run:
                rows.extend(("i", run[i:i + cols]) for i in range(0, len(run), cols))
        else:
            rows = [("i", list(range(i, min(i + cols, n)))) for i in range(0, n, cols)]

        self._rows = rows
        self._pos = {idx: (r, c)
                     for r, (kind, payload) in enumerate(rows) if kind == "i"
                     for c, idx in enumerate(payload)}

    def _row_height(self, row: int) -> int:
        return HEADER_H if self._rows[row][0] == "h" else FULL_H

    def _step_image_row(self, row: int, drow: int) -> int | None:
        """Next image row in the given direction, skipping date headers."""
        if not drow:
            return row if 0 <= row < len(self._rows) else None
        step = 1 if drow > 0 else -1
        r = row + step
        while 0 <= r < len(self._rows):
            if self._rows[r][0] == "i":
                return r
            r += step
        return None

    def _visible_rows(self) -> int:
        """How many rows fit below _scroll_row."""
        y, count = PAD, 0
        for r in range(self._scroll_row, len(self._rows)):
            h = self._row_height(r)
            if y + h > self.height():
                break
            y += h + PAD
            count += 1
        return max(1, count)

    def _ensure_visible(self) -> None:
        self._build_layout()
        row, _ = self._pos.get(self._sel, (0, 0))
        if row < self._scroll_row:
            # Pull the date header above it into view as well.
            self._scroll_row = row - 1 if row and self._rows[row - 1][0] == "h" else row
            return
        while row >= self._scroll_row + self._visible_rows():
            self._scroll_row += 1

    def _idx_at(self, pos) -> int | None:
        self._build_layout()
        rx, y = pos.x() - PAD, PAD
        if rx < 0:
            return None
        col = rx // (CELL_W + PAD)
        if rx % (CELL_W + PAD) > CELL_W or col >= self._n_cols():
            return None
        for r in range(self._scroll_row, len(self._rows)):
            h = self._row_height(r)
            if y <= pos.y() < y + h:
                kind, payload = self._rows[r]
                if kind != "i" or col >= len(payload):
                    return None
                return payload[col]
            y += h + PAD
            if y > self.height():
                break
        return None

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

        self._build_layout()

        header_font = QFont()
        header_font.setPointSize(9)
        header_font.setBold(True)

        cy = PAD
        for row in range(self._scroll_row, len(self._rows)):
            kind, payload = self._rows[row]
            if cy > self.height():
                break

            if kind == "h":
                p.setFont(header_font)
                p.setPen(_HEADER_FG)
                count = self._day_count(row)
                label = payload.strftime("%a %-d %b %Y") + f"  ·  {count}"
                p.drawText(QRect(PAD + 2, cy, self.width() - PAD * 2, HEADER_H),
                           Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)
                p.setPen(QPen(QColor(theme.border_hex), 1))
                p.drawLine(PAD + 2, cy + HEADER_H - 1, self.width() - PAD - 2, cy + HEADER_H - 1)
                cy += HEADER_H + PAD
                continue

            for col, idx in enumerate(payload):
                cx = PAD + col * (CELL_W + PAD)
                self._paint_cell(p, idx, cx, cy)
            cy += FULL_H + PAD

        self._paint_chrome(p, n)
        p.end()

    def _day_count(self, header_row: int) -> int:
        total = 0
        for kind, payload in self._rows[header_row + 1:]:
            if kind == "h":
                break
            total += len(payload)
        return total

    def _paint_cell(self, p: QPainter, idx: int, cx: int, cy: int) -> None:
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

    def _paint_chrome(self, p: QPainter, n: int) -> None:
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

    # ── events ────────────────────────────────────────────────────────────────

    def resizeEvent(self, event):
        self._ensure_visible()
        super().resizeEvent(event)

    def wheelEvent(self, event):
        if not self.state.images:
            return
        self._build_layout()
        if event.angleDelta().y() > 0:
            self._scroll_row = max(0, self._scroll_row - 1)
        else:
            self._scroll_row = min(max(0, len(self._rows) - 1), self._scroll_row + 1)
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
