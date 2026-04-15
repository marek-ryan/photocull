from pathlib import Path

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QSizePolicy, QWidget

from .state import AppState, Mark

_DELETE_TINT    = QColor(180, 30, 30, 110)
_ACTIVE_BORDER  = QColor(65, 145, 235)
_BG             = QColor(18, 18, 18)
_LABEL_FG       = QColor(200, 200, 200)
_PLACEHOLDER_FG = QColor(75, 75, 75)
_ZOOM_FG        = QColor(220, 220, 220, 200)
_ZOOM_BG        = QColor(0, 0, 0, 120)

# (badge_bg, badge_fg, letter)
_SEL_BADGE = {
    Mark.SELECT_A: (QColor(65, 145, 235, 210),  QColor(255, 255, 255, 230), "A"),
    Mark.SELECT_B: (QColor(90, 181, 106, 210),   QColor(255, 255, 255, 230), "B"),
    Mark.SELECT_C: (QColor(224, 176, 74, 210),   QColor(30,  30,  30,  230), "C"),
}

_ZOOM_MIN  = 1.0
_ZOOM_MAX  = 12.0
_ZOOM_STEP = 1.3


class ImagePanel(QWidget):
    panel_clicked = pyqtSignal()

    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.state = state
        self._pixmap: QPixmap | None = None
        self._path: Path | None = None
        self._active = False
        self._sel_mark: Mark | None = None
        self._zoom: float = 1.0
        self._pan_x: float = 0.0
        self._pan_y: float = 0.0
        self._drag_start: QPoint | None = None
        self._drag_pan: tuple[float, float] = (0.0, 0.0)
        self.setMinimumSize(160, 120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    # ── public API ────────────────────────────────────────────────────────────

    def set_image(self, path: Path | None, pixmap: QPixmap | None) -> None:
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
                from PyQt6.QtCore import QRect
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
            pen = QPen(_ACTIVE_BORDER, 3)
            p.setPen(pen)
            p.drawRect(rect.adjusted(1, 1, -2, -2))

        if self._sel_mark and self._sel_mark in _SEL_BADGE:
            badge_bg, badge_fg, letter = _SEL_BADGE[self._sel_mark]
            badge_sz = 22
            p.fillRect(w - badge_sz, 0, badge_sz, badge_sz, badge_bg)
            font = QFont()
            font.setPointSize(10)
            font.setBold(True)
            p.setFont(font)
            p.setPen(badge_fg)
            p.drawText(w - badge_sz, 0, badge_sz, badge_sz, Qt.AlignmentFlag.AlignCenter, letter)

        if self._path:
            font = QFont()
            font.setPointSize(8)
            p.setFont(font)
            p.setPen(_LABEL_FG)
            p.drawText(
                rect.adjusted(8, 0, -8, -6),
                Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignLeft,
                self._path.name,
            )

        p.end()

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
            if self._zoom > 1.0:
                self._drag_start = event.pos()
                self._drag_pan = (self._pan_x, self._pan_y)
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_start is not None and self._zoom > 1.0:
            delta = event.pos() - self._drag_start
            self._pan_x = self._drag_pan[0] + delta.x()
            self._pan_y = self._drag_pan[1] + delta.y()
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_start is not None:
            self._drag_start = None
            self._update_cursor()
        super().mouseReleaseEvent(event)
