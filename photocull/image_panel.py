from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QSizePolicy, QWidget

from .state import AppState

_DELETE_TINT = QColor(180, 30, 30, 110)
_ACTIVE_BORDER = QColor(65, 145, 235)
_BG = QColor(18, 18, 18)
_LABEL_FG = QColor(200, 200, 200)
_PLACEHOLDER_FG = QColor(75, 75, 75)


class ImagePanel(QWidget):
    panel_clicked = pyqtSignal()

    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.state = state
        self._pixmap: QPixmap | None = None
        self._path: Path | None = None
        self._active = False
        self.setMinimumSize(160, 120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    # ── public API ────────────────────────────────────────────────────────────

    def set_image(self, path: Path | None, pixmap: QPixmap | None) -> None:
        self._path = path
        self._pixmap = pixmap
        self.update()

    def set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            self.update()

    @property
    def current_path(self) -> Path | None:
        return self._path

    # ── paint ─────────────────────────────────────────────────────────────────

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = self.rect()

        p.fillRect(rect, _BG)

        if self._pixmap and not self._pixmap.isNull():
            scaled = self._pixmap.scaled(
                rect.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = (rect.width() - scaled.width()) // 2
            y = (rect.height() - scaled.height()) // 2
            p.drawPixmap(x, y, scaled)

            if self._path and self.state.is_delete(self._path):
                p.fillRect(x, y, scaled.width(), scaled.height(), _DELETE_TINT)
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
        else:
            p.setPen(_PLACEHOLDER_FG)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "—")

        if self._active:
            pen = QPen(_ACTIVE_BORDER, 3)
            p.setPen(pen)
            p.drawRect(rect.adjusted(1, 1, -2, -2))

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

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.panel_clicked.emit()
        super().mousePressEvent(event)
