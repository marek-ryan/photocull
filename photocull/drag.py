"""Drag photos out into another app: the image under the cursor, and a watch
for the files a drop target moves out of the folder."""

from pathlib import Path

from PyQt6.QtCore import QFileSystemWatcher, QObject, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QPainter, QPixmap

from .clip_badge import paint_badge
from .media import duration, is_video_name
from .state import Mark
from . import theme

CARD = QSize(110, 83)
FAN = 7                # offset between stacked cards
BADGE_H = 22


def _badge_colors(mark: Mark | None):
    if mark is Mark.SELECT_A:
        return theme.mark_a, theme.mark_a_fg
    if mark is Mark.SELECT_B:
        return theme.mark_b, theme.mark_b_fg
    if mark is Mark.SELECT_C:
        return theme.mark_c, theme.mark_c_fg
    return theme.accent, theme.mark_a_fg


def drag_pixmap(thumbs: list, count: int, mark: Mark | None, dpr: float,
                front: Path | None = None) -> QPixmap:
    """One photo's thumbnail, or up to three fanned out with the count on a
    badge in the selection's color. A thumb not decoded yet is None. `front`
    is the first card's file, which wears the video badge if it is one: the
    cards behind it have that corner covered."""
    cards = thumbs[:3] or [None]
    fan = FAN * (len(cards) - 1)
    pad = BADGE_H // 2 if count > 1 else 0   # room for the badge to overhang
    w, h = CARD.width() + fan + pad, CARD.height() + fan + pad
    pm = QPixmap(round(w * dpr), round(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)

    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    for i in reversed(range(len(cards))):   # back card first
        card = QRectF(FAN * i, pad + fan - FAN * i, CARD.width(), CARD.height())
        p.fillRect(card, theme.bg_cell)
        thumb = cards[i]
        if thumb is not None and not thumb.isNull():
            fit = thumb.size().scaled(CARD, Qt.AspectRatioMode.KeepAspectRatio)
            target = QRectF(card.x() + (CARD.width() - fit.width()) / 2,
                            card.y() + (CARD.height() - fit.height()) / 2,
                            fit.width(), fit.height())
            p.drawPixmap(target, thumb, QRectF(thumb.rect()))
        p.setPen(theme.border)
        p.drawRect(card.adjusted(0.5, 0.5, -0.5, -0.5))
        if i == 0 and front is not None and is_video_name(front.name):
            paint_badge(p, card, duration(front))

    if count > 1:
        bg, fg = _badge_colors(mark)
        font = QFont()
        font.setPointSize(9)
        font.setBold(True)
        p.setFont(font)
        text = str(count)
        bw = max(BADGE_H, p.fontMetrics().horizontalAdvance(text) + 12)
        badge = QRectF(w - bw, 0, bw, BADGE_H)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(badge, BADGE_H / 2, BADGE_H / 2)
        p.setPen(fg)
        p.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
    p.end()
    return pm


class LeaveWatch(QObject):
    """Reports dragged files once they are gone from disk. The drop target
    moves them in its own time (Thunar moving to another disk copies first,
    then deletes), so this watches their folder until they are all gone or
    the window opens another folder, rather than checking once."""

    left = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._paused = False
        self._paths: set[Path] = set()
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self.check)

    def watch(self, paths: list[Path]) -> None:
        self._paths.update(paths)
        dirs = {str(p.parent) for p in paths} - set(self._watcher.directories())
        if dirs:
            self._watcher.addPaths(sorted(dirs))
        QTimer.singleShot(0, self.check)   # it may have happened during the drag

    def pause(self) -> None:
        """Hold reports while a drag runs: the refresh rebuilds the widget
        whose mouse handler is still on the stack."""
        self._paused = True

    def resume(self) -> None:
        self._paused = False
        QTimer.singleShot(0, self.check)

    def check(self, *_) -> None:
        if self._paused or not self._paths:
            return
        gone = [p for p in self._paths if not p.exists()]
        if gone:
            self._paths.difference_update(gone)
            self.left.emit(gone)
        if not self._paths:
            self.clear()

    def clear(self) -> None:
        self._paths.clear()
        if self._watcher.directories():
            self._watcher.removePaths(self._watcher.directories())
