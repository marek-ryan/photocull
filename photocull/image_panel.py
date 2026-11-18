from pathlib import Path

from PyQt6.QtCore import QPoint, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QApplication, QSizePolicy, QWidget

from .state import AppState, Mark
from . import theme

_DELETE_TINT    = theme.delete_tint
_BG             = theme.bg
_PLACEHOLDER_FG = theme.fg_dim
_ZOOM_FG        = QColor(220, 220, 220, 200)
_ZOOM_BG        = QColor(0, 0, 0, 120)
_NAME_FG        = QColor(226, 226, 232)
_FOLDER_FG      = QColor(165, 165, 178)
_NAME_BG        = QColor(40, 40, 44)   # opaque, so it keeps one tone across a letterbox edge

# Fixed selection badge colors — mark_b and mark_c are invariant across themes.
# mark_a tracks the accent; read from theme at paint time.
_SEL_BADGE_FIXED = {
    Mark.SELECT_B: (theme.mark_b,  theme.mark_b_fg, "B"),
    Mark.SELECT_C: (theme.mark_c,  theme.mark_c_fg, "C"),
}

_ZOOM_MIN  = 1.0
_ZOOM_MAX  = 12.0
_ZOOM_STEP = 1.3
_HOLD_MS   = 400   # press and hold this long when zoomed to drag the file instead

_NAME_MARGIN = 8
_NAME_PAD_X  = 7
_NAME_PAD_Y  = 3


def _name_font() -> QFont:
    font = QFont()
    font.setPointSize(10)
    return font


def name_band() -> int:
    """Height of the strip along a panel's bottom edge that the name pill takes."""
    return _NAME_MARGIN + QFontMetrics(_name_font()).height() + 2 * _NAME_PAD_Y


def _fit_name(fm: QFontMetrics, rel: str, room: int) -> tuple[str, str]:
    """(folder, name) of `rel` cut to `room` px. The folder gives way first,
    keeping its deepest end, down to '…/'; only then is the name cut in the middle."""
    cut = rel.rfind("/") + 1
    folder, name = rel[:cut], rel[cut:]
    name_w = fm.horizontalAdvance(name)
    if fm.horizontalAdvance(folder) + name_w <= room:
        return folder, name
    if folder:
        left = room - name_w
        if left >= fm.horizontalAdvance("…/") + fm.averageCharWidth() * 6:
            return fm.elidedText(folder, Qt.TextElideMode.ElideLeft, left), name
        folder = "…/"
    left = max(0, room - fm.horizontalAdvance(folder))
    return folder, fm.elidedText(name, Qt.TextElideMode.ElideMiddle, left)


class ImagePanel(QWidget):
    panel_clicked = pyqtSignal()
    drag_wanted = pyqtSignal(object, object)   # path, keyboard modifiers

    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.state = state
        self._pixmap: QPixmap | None = None
        self._path: Path | None = None
        self._active = False
        self._sel_mark: Mark | None = None
        self._folder_tag = ""   # the folder ahead of the name while panels show different ones
        self._zoom: float = 1.0
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._drag_start: QPoint | None = None
        self._drag_pan: tuple[float, float] = (0.0, 0.0)
        # A left press drags the file at fit, where there is nothing to pan.
        # Zoomed in it pans, unless held still for _HOLD_MS first.
        self._press: tuple[QPoint, Path] | None = None
        self._file_drag = False
        self._hold = QTimer(self)
        self._hold.setSingleShot(True)
        self._hold.setInterval(_HOLD_MS)
        self._hold.timeout.connect(self._hold_done)
        self.setMinimumSize(160, 120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    # ── public API ────────────────────────────────────────────────────────────

    def set_image(self, path: Path | None, pixmap: QPixmap | None) -> None:
        self._hold.stop()          # the zoom a held press was panning is gone
        self._drag_start = None
        self._path = path
        self._pixmap = pixmap
        self._zoom = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._update_cursor()
        self.update()

    def set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            self.update()

    def set_sel_mark(self, mark: Mark | None) -> None:
        if self._sel_mark != mark:
            self._sel_mark = mark
            self.update()

    def set_folder_tag(self, tag: str) -> None:
        if self._folder_tag != tag:
            self._folder_tag = tag
            self.update()

    @property
    def current_path(self) -> Path | None:
        return self._path

    def zoom_in(self) -> None:
        self._zoom = min(_ZOOM_MAX, self._zoom * _ZOOM_STEP)
        self._update_cursor()
        self.update()

    def zoom_out(self) -> None:
        self._zoom = max(_ZOOM_MIN, self._zoom / _ZOOM_STEP)
        if self._zoom <= 1.0:
            self._pan_x = 0.0
            self._pan_y = 0.0
        self._update_cursor()
        self.update()

    def reset_zoom(self) -> None:
        self._zoom = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._update_cursor()
        self.update()

    def pan(self, dx: int, dy: int) -> None:
        self._pan_x += dx
        self._pan_y += dy
        self.update()  # clamped in _clamped_geometry on next paint

    # ── internal ──────────────────────────────────────────────────────────────

    def _update_cursor(self) -> None:
        if self._zoom > 1.0:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()

    def _clamped_geometry(self) -> tuple[float, float, float, float]:
        """Return (tx, ty, dw, dh) — draw position and display size in screen px."""
        w, h = self.width(), self.height()
        iw, ih = self._pixmap.width(), self._pixmap.height()
        fit_scale = min(w / iw, h / ih)
        scale = fit_scale * self._zoom
        dw, dh = iw * scale, ih * scale
        ox = max(0.0, (dw - w) / 2)
        oy = max(0.0, (dh - h) / 2)
        self._pan_x = max(-ox, min(ox, self._pan_x))
        self._pan_y = max(-oy, min(oy, self._pan_y))
        tx = (w - dw) / 2 + self._pan_x
        ty = (h - dh) / 2 + self._pan_y
        return tx, ty, dw, dh

    # ── paint ─────────────────────────────────────────────────────────────────

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = self.rect()
        w, h = rect.width(), rect.height()

        p.fillRect(rect, _BG)

        if self._pixmap and not self._pixmap.isNull():
            iw, ih = self._pixmap.width(), self._pixmap.height()
            fit_scale = min(w / iw, h / ih)
            scale = fit_scale * self._zoom
            tx, ty, dw, dh = self._clamped_geometry()

            # Draw image via transform — no temporary scaled pixmap
            p.save()
            p.translate(tx, ty)
            p.scale(scale, scale)
            p.drawPixmap(0, 0, self._pixmap)
            p.restore()

            if self._path and self.state.is_delete(self._path):
                img_rect = QRect(int(tx), int(ty), int(dw), int(dh))
                p.fillRect(img_rect.intersected(rect), _DELETE_TINT)
                font = QFont()
                font.setPointSize(13)
                font.setBold(True)
                p.setFont(font)
                p.setPen(QColor(255, 75, 75))
                p.drawText(
                    rect.adjusted(0, 0, -10, -8),
                    Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight,
                    "DELETE",
                )

            # Zoom badge — top-left corner
            if self._zoom > 1.005:
                zoom_text = f"{self._zoom:.1f}×"
                font = QFont()
                font.setPointSize(9)
                font.setBold(True)
                p.setFont(font)
                fm = p.fontMetrics()
                badge_rect = fm.boundingRect(zoom_text).adjusted(-5, -3, 5, 3)
                badge_rect.moveTo(10, 10)
                p.fillRect(badge_rect, _ZOOM_BG)
                p.setPen(_ZOOM_FG)
                p.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, zoom_text)

        else:
            p.setPen(_PLACEHOLDER_FG)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "—")

        if self._active:
            pen = QPen(theme.accent, 3)
            p.setPen(pen)
            p.drawRect(rect.adjusted(1, 1, -2, -2))

        if self._sel_mark:
            if self._sel_mark == Mark.SELECT_A:
                badge_bg, badge_fg, letter = theme.mark_a, theme.mark_a_fg, "A"
            elif self._sel_mark in _SEL_BADGE_FIXED:
                badge_bg, badge_fg, letter = _SEL_BADGE_FIXED[self._sel_mark]
            else:
                badge_bg = badge_fg = letter = None
            if badge_bg is not None:
                badge_sz = 22
                p.fillRect(w - badge_sz, 0, badge_sz, badge_sz, badge_bg)
                font = QFont()
                font.setPointSize(10)
                font.setBold(True)
                p.setFont(font)
                p.setPen(badge_fg)
                p.drawText(w - badge_sz, 0, badge_sz, badge_sz, Qt.AlignmentFlag.AlignCenter, letter)

        if self._path:
            self._paint_name(p, w, h)

        p.end()

    def _paint_name(self, p: QPainter, w: int, h: int) -> None:
        p.setFont(_name_font())
        fm = p.fontMetrics()
        room = w - 2 * (_NAME_MARGIN + _NAME_PAD_X)
        if room <= 0:
            return
        folder, name = _fit_name(fm, self._folder_tag + self.state.rel(self._path), room)
        folder_w = fm.horizontalAdvance(folder)
        pill_h = fm.height() + 2 * _NAME_PAD_Y
        pill = QRectF(_NAME_MARGIN, h - _NAME_MARGIN - pill_h,
                      folder_w + fm.horizontalAdvance(name) + 2 * _NAME_PAD_X, pill_h)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_NAME_BG)
        p.drawRoundedRect(pill, 5, 5)
        p.restore()
        text = pill.adjusted(_NAME_PAD_X, 0, -_NAME_PAD_X, 0)
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        if folder:
            p.setPen(_FOLDER_FG)
            p.drawText(text, align, folder)
            text.setLeft(text.left() + folder_w)
        p.setPen(_NAME_FG)
        p.drawText(text, align, name)

    # ── interaction ───────────────────────────────────────────────────────────

    def wheelEvent(self, event):
        if self._pixmap and not self._pixmap.isNull():
            if event.angleDelta().y() > 0:
                self.zoom_in()
            else:
                self.zoom_out()
        else:
            super().wheelEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.panel_clicked.emit()
            self._press = (event.pos(), self._path) if self._path else None
            self._file_drag = False
            if self._zoom > 1.0:
                self._drag_start = event.pos()
                self._drag_pan = (self._pan_x, self._pan_y)
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self._hold.start()
            else:
                self._file_drag = True
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        moved = (self._press is not None and
                 (event.pos() - self._press[0]).manhattanLength() >= QApplication.startDragDistance())
        if self._file_drag:
            if moved and event.buttons() & Qt.MouseButton.LeftButton:
                path = self._press[1]
                self._end_press()   # the drag eats the release
                if path == self._path:   # not if the photo changed under the press
                    self.drag_wanted.emit(path, event.modifiers())
            return
        if self._drag_start is not None and self._zoom > 1.0:
            if moved:
                self._hold.stop()
            delta = event.pos() - self._drag_start
            self._pan_x = self._drag_pan[0] + delta.x()
            self._pan_y = self._drag_pan[1] + delta.y()
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._end_press()
        super().mouseReleaseEvent(event)

    def _hold_done(self) -> None:
        if self._drag_start is None or self._press is None:
            return
        self._pan_x, self._pan_y = self._drag_pan   # drop the jitter of the hold
        self._drag_start = None
        self._file_drag = True
        self.setCursor(Qt.CursorShape.DragCopyCursor)
        self.update()

    def _end_press(self) -> None:
        self._hold.stop()
        self._press = None
        self._drag_start = None
        self._file_drag = False
        self._update_cursor()
