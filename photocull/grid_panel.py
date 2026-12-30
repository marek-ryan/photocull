from datetime import date
from pathlib import Path

from PyQt6.QtCore import Qt, QRect, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QSizePolicy, QWidget

from .clip_badge import paint_badge
from .loader import ImageLoader
from .state import AppState, Mark
from . import exif, media, settings, similar, theme

CELL_W = 180
CELL_H = 140      # image portion
TEXT_H = 18       # filename row below image
FULL_H = CELL_H + TEXT_H  # total cell height including label
PAD = 6
HEADER_H = 34     # folder or date band when grouping is on
DAY_GAP  = 10     # extra breathing room before a new day

_DEL_OVERLAY = QColor(0, 0, 0, 145)
_DEL_FG      = theme.delete_label
_NAME_DEL_FG = QColor(110, 55, 55)
_DAY_TINT    = QColor(255, 255, 255, 8)    # alternating band behind a day
_GROUP_TINT  = QColor(120, 170, 255, 26)   # run of near-identical shots
_GROUP_EDGE  = QColor(120, 170, 255, 120)

# Fixed badge colors — mark_b and mark_c are invariant across themes.
# mark_a tracks the accent; read from theme at paint time.
_FILE_SEL_BADGE_FIXED = {
    Mark.SELECT_B: (theme.mark_b,  theme.mark_b_fg, "B"),
    Mark.SELECT_C: (theme.mark_c,  theme.mark_c_fg, "C"),
}


def section_of(state: AppState, path: Path):
    """What the grid bands a photo under: its folder, or its day by the date sort."""
    if settings.grouping(state.recursive) == "folder":
        return path.parent
    return exif.day_of(path)


def section_title(state: AppState, key) -> str:
    if isinstance(key, date):
        return key.strftime("%a %-d %b %Y")
    rel = state.rel(key)
    return (state.directory.name if rel == "." else rel) + "/"


def tally(paths) -> str:
    """"10 photos, 2 videos", naming only the kinds there are."""
    videos = sum(media.is_video_name(p.name) for p in paths)
    photos = len(paths) - videos
    return ", ".join(f"{n} {word}{'' if n == 1 else 's'}"
                     for n, word in ((photos, "photo"), (videos, "video")) if n)


def next_section(state: AppState, idx: int, forward: bool) -> int | None:
    """First photo of the band after, or before, the one at `idx`."""
    images = state.images
    here = section_of(state, images[idx])
    rng = range(idx + 1, len(images)) if forward else range(idx - 1, -1, -1)
    for i in rng:
        key = section_of(state, images[i])
        if key != here:
            if not forward:
                while i > 0 and section_of(state, images[i - 1]) == key:
                    i -= 1
            return i
    return None


class GridPanel(QWidget):
    """Full-panel grid of thumbnails. hjkl to navigate, Enter/double-click to select."""

    panel_clicked = pyqtSignal()
    image_confirmed = pyqtSignal(int)   # image index — confirmed selection
    selection_changed = pyqtSignal(int) # image index — fires on every navigation step
    drag_wanted = pyqtSignal(object, object)   # path, keyboard modifiers

    def __init__(self, state: AppState, loader: ImageLoader, parent=None):
        super().__init__(parent)
        self.state = state
        self.loader = loader
        self._sel = 0
        self._scroll_row = 0
        self._active = False
        self._press: tuple | None = None   # (pos, path) of a left press that may become a drag
        self._file_marks: dict[Path, Mark] = {}
        # Rows are either ("h", label) or ("i", [image indices]); with grouping
        # off it is one plain run of image rows.
        self._rows: list[tuple] = []
        self._pos: dict[int, tuple[int, int]] = {}   # image index -> (row, col)
        self._sig = None
        self._groups: dict[int, tuple[int, int, int]] = {}  # idx -> (gid, size, rank)
        self._group_sig = None
        self._day_band: dict[int, int] = {}          # row -> 0/1 for the tint
        self._tallies: dict[int, str] = {}           # header row -> what its band holds
        self._thumbs_seen = 0
        self._regroup_queued = False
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

    def jump_section(self, forward: bool) -> int | None:
        """Index of the first image of the next/previous band, or None."""
        if not self.state.images:
            return None
        return next_section(self.state, self._sel, forward)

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
        mode = settings.grouping(self.state.recursive)
        sig = (n, cols, mode, hash(tuple(images)), self.state.sort_key, settings.date_source)
        if sig == self._sig:
            return
        self._sig = sig

        rows: list[tuple] = []
        self._tallies = {}
        if mode != "off":
            section = None
            run: list[int] = []

            def close_band() -> None:
                if run:
                    self._tallies[len(rows) - 1] = tally([images[i] for i in run])
                    rows.extend(("i", run[i:i + cols]) for i in range(0, len(run), cols))

            for idx in range(n):
                key = section_of(self.state, images[idx])
                if key != section:
                    close_band()
                    run = []
                    section = key
                    rows.append(("h", key))
                run.append(idx)
            close_band()
        else:
            rows = [("i", list(range(i, min(i + cols, n)))) for i in range(0, n, cols)]

        self._rows = rows
        self._pos = {idx: (r, c)
                     for r, (kind, payload) in enumerate(rows) if kind == "i"
                     for c, idx in enumerate(payload)}
        band = 0
        self._day_band = {}
        for r, (kind, _) in enumerate(rows):
            if kind == "h":
                band ^= 1
            self._day_band[r] = band
        self.refresh_groups()
        if self._scroll_row >= len(rows):
            # The list got shorter (trashed, dragged away) under a view
            # scrolled near its end, which would now paint nothing.
            self._scroll_row = 0
            self._ensure_visible()

    def refresh_groups(self) -> None:
        """Runs of consecutive shots that look alike. Cheap: one 64-bit compare
        per neighboring pair, over fingerprints taken from cached thumbnails."""
        images = self.state.images
        if not settings.group_similar or not images:
            self._groups = {}
            self._group_sig = None
            return
        similar.load_dir(images)
        mode = settings.grouping(self.state.recursive)
        sig = (mode, settings.date_source, self._thumbs_seen, hash(tuple(images)))
        if sig == self._group_sig:
            return
        self._group_sig = sig

        groups: dict[int, tuple[int, int, int]] = {}
        days = [exif.day_of(p) for p in images] if mode == "date" else None
        for gid, (first, last) in enumerate(similar.runs(images, days)):
            for idx in range(first, last + 1):
                groups[idx] = (gid, last - first + 1, idx - first)
        self._groups = groups

    def group_bounds(self, idx: int) -> tuple[int, int] | None:
        entry = self._groups.get(idx)
        if entry is None:
            return None
        _, size, rank = entry
        return idx - rank, idx - rank + size - 1

    def jump_group(self, forward: bool) -> int | None:
        """First image of the next / previous run of lookalikes."""
        starts = sorted({i - r for i, (_, _, r) in self._groups.items()})
        if not starts:
            return None
        here = self.group_bounds(self._sel)
        current = here[0] if here else self._sel
        if forward:
            return next((s for s in starts if s > current), None)
        return next((s for s in reversed(starts) if s < current), None)

    def _row_height(self, row: int) -> int:
        return HEADER_H + (DAY_GAP if row else 0) if self._rows[row][0] == "h" else FULL_H

    def _step_image_row(self, row: int, drow: int) -> int | None:
        """Next image row in the given direction, skipping band headers."""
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
            # Pull the band header above it into view as well.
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
        p.fillRect(self.rect(), theme.bg_photo)

        n = len(self.state.images)
        if not n:
            p.setPen(theme.fg_grid_hint)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       "No photos or videos" if settings.show_videos else "No photos")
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
            height = self._row_height(row)

            if self._day_band.get(row):
                p.fillRect(0, cy - PAD // 2, self.width(), height + PAD, _DAY_TINT)

            if kind == "h":
                top = cy + (DAY_GAP if row else 0)
                band = QRect(PAD + 2, top, self.width() - PAD * 2 - 4, HEADER_H - DAY_GAP)
                p.setFont(header_font)
                p.setPen(QColor(theme.accent_hex))
                p.drawText(band, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                           section_title(self.state, payload))
                p.setPen(theme.fg_dim)
                p.drawText(band, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                           self._tallies[row])
                p.setPen(QPen(QColor(theme.accent), 2))
                p.drawLine(PAD + 2, band.bottom(), self.width() - PAD - 2, band.bottom())
                cy += height + PAD
                continue

            for col, idx in enumerate(payload):
                cx = PAD + col * (CELL_W + PAD)
                self._paint_cell(p, idx, cx, cy)
            cy += height + PAD

        self._paint_chrome(p, n)
        p.end()

    def _paint_cell(self, p: QPainter, idx: int, cx: int, cy: int) -> None:
        cell_rect = QRect(cx, cy, CELL_W, FULL_H)
        img_rect = QRect(cx, cy, CELL_W, CELL_H)

        p.fillRect(cell_rect, theme.bg_cell)

        group = self._groups.get(idx)
        if group:
            _, size, rank = group
            p.fillRect(cell_rect, _GROUP_TINT)
            p.setPen(QPen(_GROUP_EDGE, 2))
            p.drawLine(cx, cy, cx + CELL_W, cy)
            if rank == 0:
                p.drawLine(cx, cy, cx, cy + FULL_H)
            if rank == size - 1:
                p.drawLine(cx + CELL_W, cy, cx + CELL_W, cy + FULL_H)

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
        # else: placeholder remains theme.bg_cell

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

        if group and group[2] == 0:
            badge = f"×{group[1]}"
            font = QFont()
            font.setPointSize(8)
            font.setBold(True)
            p.setFont(font)
            width = p.fontMetrics().horizontalAdvance(badge) + 10
            p.fillRect(cx + 2, cy + 2, width, 15, QColor(30, 60, 110, 220))
            p.setPen(QColor(170, 205, 255))
            p.drawText(cx + 2, cy + 2, width, 15, Qt.AlignmentFlag.AlignCenter, badge)

        if media.is_video_name(path.name):
            paint_badge(p, img_rect, media.duration(path))

        if idx == self._sel:
            pen = QPen(theme.accent, 3)
            p.setPen(pen)
            p.drawRect(cell_rect.adjusted(1, 1, -2, -2))

        # Filename label
        font = QFont()
        font.setPointSize(8)
        p.setFont(font)
        fg = _NAME_DEL_FG if self.state.is_delete(path) else theme.fg_label
        p.setPen(fg)
        label_rect = QRect(cx + 3, cy + CELL_H + 2, CELL_W - 6, TEXT_H - 2)
        # A folder band already names the folder.
        folder_bands = settings.grouping(self.state.recursive) == "folder"
        name = path.name if folder_bands else self.state.rel(path)
        if "/" in name:
            name = p.fontMetrics().elidedText(name, Qt.TextElideMode.ElideLeft, label_rect.width())
        elif len(name) > 22:
            name = name[:19] + "…"
        p.drawText(label_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, name)

    def _paint_chrome(self, p: QPainter, n: int) -> None:
        # Active panel border (outermost frame)
        if self._active:
            pen = QPen(theme.accent, 3)
            p.setPen(pen)
            p.drawRect(self.rect().adjusted(1, 1, -2, -2))

        # Hint line at bottom right. It lands on top of whatever row is partly
        # in view, so it gets a backing to stay readable over a thumbnail.
        font = QFont()
        font.setPointSize(8)
        p.setFont(font)
        hint = f"{self._sel + 1}/{n}  hjkl navigate · Enter select · Esc cancel"
        fm = p.fontMetrics()
        w, h = fm.horizontalAdvance(hint) + 12, fm.height() + 4
        box = QRect(self.width() - w - 6, self.height() - h - 4, w, h)
        p.fillRect(box, QColor(10, 10, 10, 215))
        p.setPen(theme.fg_grid_hint)
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, hint)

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
            self._press = (event.pos(), self.state.images[idx]) if idx is not None else None
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press and event.buttons() & Qt.MouseButton.LeftButton:
            pos, path = self._press
            if (event.pos() - pos).manhattanLength() >= QApplication.startDragDistance():
                self._press = None
                self.drag_wanted.emit(path, event.modifiers())
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._press = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            idx = self._idx_at(event.pos())
            if idx is not None:
                self._sel = idx
                self.image_confirmed.emit(idx)

    def _on_thumb_ready(self, _path, _pixmap) -> None:
        self._thumbs_seen += 1
        if settings.group_similar and self.isVisible() and not self._regroup_queued:
            # Coalesce a burst of arrivals into one pass, and never run it for
            # the three panels nobody is looking at.
            self._regroup_queued = True
            QTimer.singleShot(400, self._regroup_now)
        self.update()

    def _regroup_now(self) -> None:
        self._regroup_queued = False
        if settings.group_similar and self.isVisible():
            self.refresh_groups()
            self.update()
