"""The mark of a video on its still: a dark pill with a play triangle and the length."""

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPolygonF

from . import media

_INSET = 5   # clear of the grid's cursor frame
_PILL = QColor(0, 0, 0, 185)
_INK = QColor(240, 240, 240)


def paint_badge(painter: QPainter, rect, seconds: float | None) -> None:
    """At the bottom right of `rect`, sized to it. Without a length the
    triangle stands alone."""
    rect = QRectF(rect)
    font = QFont()
    px = round(max(10, min(16, rect.height() / 12)))
    font.setPixelSize(px)
    font.setBold(True)
    text = "" if seconds is None else media.length_text(seconds)
    text_w = QFontMetricsF(font).horizontalAdvance(text)
    side = px * 0.8   # the triangle's height
    pad, gap = px * 0.5, px * 0.4 if text else 0
    h = px * 1.6
    w = 2 * pad + side * 0.87 + gap + text_w
    pill = QRectF(rect.right() - _INSET - w, rect.bottom() - _INSET - h, w, h)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(_PILL)
    painter.drawRoundedRect(pill, 4, 4)
    x, mid = pill.left() + pad, pill.center().y()
    painter.setBrush(_INK)
    painter.drawPolygon(QPolygonF([QPointF(x, mid - side / 2), QPointF(x, mid + side / 2),
                                   QPointF(x + side * 0.87, mid)]))
    if text:
        painter.setFont(font)
        painter.setPen(_INK)
        painter.drawText(QRectF(x + side * 0.87 + gap, pill.top(), text_w + pad, h),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
    painter.restore()
