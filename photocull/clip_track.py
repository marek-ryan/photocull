"""The seek bar over a video: a thin line until the video is opened, then a
tall track with its sound where the panel has room for one. Where its parts
lie, what is under the pointer, and how it all looks. The panel keeps the
state and the mouse."""

from math import ceil
from typing import NamedTuple

from PyQt6.QtCore import QPointF, QRectF, QSize, QSizeF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap

from . import media, theme
from .waveform import BUCKET_MS

MARGIN = 8    # of the pills to the panel's edge
PAD_X  = 7
PAD_Y  = 3

START, END, SAVE, CLEAR, SEEK = "start", "end", "save", "clear", "seek"
HANDLES = START, END
BUTTONS = SAVE, CLEAR

_CATCH = 8    # how far beside a handle a press still takes it

_LINE       = 4
_KNOB       = 5     # radius
_LINE_MIN   = 40    # a shorter line than this and the time gives way
_THIN_SHARE = 110   # and than this, the buttons
_THIN       = 28    # an opened bar's height, so its handles are easy to take
_THIN_GRIP  = QSizeF(10, 20)
_BOUND      = 7     # a trim bound's reach above and below the line's middle
_FOOT       = 3     # its hooks, turned toward the range
_DIM        = 0.65  # how far the line outside the bounds fades

_TALL       = 58
_TALL_ROOM  = QSize(420, 320)   # a panel smaller than this keeps the thin bar
_TALL_SHARE = 160               # a shorter track than this and the buttons give way
_TALL_PAD   = 6
_TALL_GRIP  = 11    # a handle's width
_TIME_GAP   = 22    # beside the time
_STEP       = 4     # from one bar of the sound to the next
_STROKE     = 2.6
_QUIET      = 180   # a clip that never gets this loud, of 255, is drawn lower
_FAINTEST   = 1.8   # contrast of the sound outside the trim to the pill

_BUTTON     = 22


class View(NamedTuple):
    """What the bar shows, in ms."""
    pos: int
    dur: int                             # 0 while unknown
    trim: tuple[int, int | None] | None  # None ends it with the video
    opened: bool
    held: bool                           # a handle moves, and the picture shows where it is


class Bar(NamedTuple):
    """Where the parts lie. The texts are empty on a panel too narrow for them."""
    pill: QRectF
    line: QRectF     # from the video's start to its end, as high as the sound
    now: str
    total: str
    time: QRectF
    save: QRectF     # empty like `clear` when there is no room, or nothing to save
    clear: QRectF
    tall: bool

    def x_at(self, share: float) -> float:
        return self.line.left() + self.line.width() * min(1.0, share)

    def share_at(self, x: float) -> float:
        return min(1.0, max(0.0, (x - self.line.left()) / (self.line.width() or 1)))


def label_font() -> QFont:
    font = QFont()
    font.setPointSize(10)
    return font


def height(panel: QSize, opened: bool) -> int:
    if opened:
        return _TALL if _is_tall(panel, opened) else _THIN
    return QFontMetrics(label_font()).height() + 2 * PAD_Y


def _is_tall(panel: QSize, opened: bool) -> bool:
    return opened and panel.width() >= _TALL_ROOM.width() and panel.height() >= _TALL_ROOM.height()


# ── geometry ──────────────────────────────────────────────────────────────────

def lay_out(panel: QSize, view: View) -> Bar:
    fm = QFontMetrics(label_font())
    tall, bar_h = _is_tall(panel, view.opened), height(panel, view.opened)
    pill = QRectF(MARGIN, panel.height() - MARGIN - bar_h, max(0, panel.width() - 2 * MARGIN), bar_h)
    now = media.length_text(view.pos // 1000)
    total = " / " + media.length_text(view.dur / 1000) if view.dur else ""
    # Room for the longest position, so the line keeps its length while it plays.
    widest = "0" * len(media.length_text(max(view.pos, view.dur) / 1000))
    time_w = fm.horizontalAdvance(widest + total)
    save_w = fm.horizontalAdvance(f"Save {widest}") + 16
    if tall:
        left, right = pill.left() + _TALL_PAD + _TALL_GRIP + 3, pill.right() - 10
        gap, time_gap, share, end_pad = _TIME_GAP - 2, _TIME_GAP, _TALL_SHARE, _TIME_GAP - 10
    else:
        left, right = pill.left() + PAD_X + _KNOB, pill.right() - PAD_X
        gap, share, end_pad = 12, _THIN_SHARE, 0
        time_gap = 2 * PAD_X + (_THIN_GRIP.width() - _KNOB if view.opened else 0)

    save = clear = QRectF()
    buttons_w = save_w + 6 + _BUTTON + gap
    if view.opened and right - buttons_w - time_w - time_gap - left >= share:
        # Their room is kept without a trim too, so the line never changes its length.
        if view.trim:
            top = pill.center().y() - _BUTTON / 2
            clear = QRectF(right - _BUTTON, top, _BUTTON, _BUTTON)
            save = QRectF(clear.left() - 6 - save_w, top, save_w, _BUTTON)
        right -= buttons_w
    else:
        right -= end_pad
    if not tall and right - time_w - time_gap - left < _LINE_MIN:
        now, total, time_w, time_gap = "", "", 0, _KNOB
    line_h = _TALL - 2 * _TALL_PAD if tall else _LINE
    line = QRectF(left, pill.center().y() - line_h / 2, max(0.0, right - time_w - time_gap - left), line_h)
    return Bar(pill, line, now, total, QRectF(right - time_w, pill.top(), time_w, bar_h), save, clear, tall)


def span(view: View) -> tuple[int, int]:
    """What the trim keeps, the whole video without one."""
    start, end = view.trim or (0, None)
    return start, view.dur if end is None else min(end, view.dur)


def _ends(bar: Bar, view: View) -> tuple[float, float]:
    return tuple(bar.x_at(ms / view.dur) for ms in span(view))


def _grips(bar: Bar, view: View) -> tuple[QRectF, QRectF]:
    """The two handles. They lie outside what is kept, so they never overlap."""
    first, last = _ends(bar, view)
    w, h = (_TALL_GRIP, bar.line.height()) if bar.tall else (_THIN_GRIP.width(), _THIN_GRIP.height())
    top = bar.line.center().y() - h / 2
    return QRectF(first - w, top, w, h), QRectF(last, top, w, h)


def grab_x(bar: Bar, view: View, part: str) -> float:
    """Where a handle stands on the line."""
    return _ends(bar, view)[part == END]


def part_at(bar: Bar, view: View, x: float, y: float) -> str | None:
    """What a press there takes. None off the bar, "" for the bar's idle parts."""
    if y < bar.pill.top():
        return None
    for part, button in ((SAVE, bar.save), (CLEAR, bar.clear)):
        if button.contains(x, y):
            return part
    if view.opened and view.dur:
        first, last = _grips(bar, view)
        off = [max(grip.left() - x, x - grip.right(), 0) for grip in (first, last)]
        if min(off) <= _CATCH:
            if off[0] == off[1]:
                return START if x < (first.right() + last.left()) / 2 else END
            return START if off[0] < off[1] else END
    return SEEK if x <= bar.line.right() + _KNOB else ""


# ── paint ─────────────────────────────────────────────────────────────────────

def _faded(share: float) -> QColor:
    """The pill's own tone turned `share` of the way to its dim text."""
    back, front = theme.bg_panel_name, theme.fg_panel_folder
    return QColor(*(round(b + (f - b) * share) for b, f in zip(back.getRgb()[:3], front.getRgb()[:3])))


def _outside() -> QColor:
    """The faintest tone that still shows on the pill, whatever the theme."""
    tones = (_faded(share / 100) for share in range(30, 100))
    return next((tone for tone in tones if theme.contrast(tone, theme.bg_panel_name) >= _FAINTEST),
                theme.fg_panel_folder)


class Sound:
    """How loud a video is, as bars drawn once in each of their two colors.
    Flat while it is unknown."""

    def __init__(self, peaks: bytes = b""):
        self.peaks = peaks
        self._key: tuple | None = None
        self._bars: tuple[QPixmap, QPixmap] | None = None

    def bars(self, size: QSizeF, ratio: float, dur: int) -> tuple[QPixmap, QPixmap]:
        """(outside the trim, inside it), over the whole length."""
        colors = _outside(), theme.accent
        key = size.width(), size.height(), ratio, dur, *(c.rgba() for c in colors)
        if key != self._key:
            heights = self._heights(int(size.width() // _STEP), size.height() - 4, dur)
            self._bars = tuple(self._drawn(size, ratio, heights, color) for color in colors)
            self._key = key
        return self._bars

    def _heights(self, count: int, most: float, dur: int) -> list[float]:
        each = dur / BUCKET_MS / (count or 1)
        loud = (max(self.peaks[int(i * each):ceil((i + 1) * each)], default=0) for i in range(count))
        # The peaks go in even steps of dB, which alone look much the same all along.
        top = max(_QUIET, max(self.peaks, default=0))
        return [max(2, (peak / top) ** 3 * most) for peak in loud]

    def _drawn(self, size: QSizeF, ratio: float, heights: list[float], color: QColor) -> QPixmap:
        out = QPixmap(ceil(size.width() * ratio) or 1, ceil(size.height() * ratio) or 1)
        out.setDevicePixelRatio(ratio)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        for i, h in enumerate(heights):
            p.drawRoundedRect(QRectF(i * _STEP, (size.height() - h) / 2, _STROKE, h),
                              _STROKE / 2, _STROKE / 2)
        p.end()
        return out


def paint(p: QPainter, bar: Bar, view: View, sound: Sound) -> None:
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(theme.bg_panel_name)
    p.drawRoundedRect(bar.pill, 6 if bar.tall else 5, 6 if bar.tall else 5)
    (_paint_track if bar.tall else _paint_line)(p, bar, view, sound)
    _paint_time(p, bar)
    if bar.save:
        first, last = span(view)
        length = media.length_text((last - first) / 1000)
        _paint_button(p, bar.save, f"Save {length}", theme.accent, theme.fg_accent)
        _paint_button(p, bar.clear, "×", _faded(0.35), theme.fg_panel_name)
    p.restore()


def _paint_track(p: QPainter, bar: Bar, view: View, sound: Sound) -> None:
    line = bar.line
    first, last = _ends(bar, view) if view.dur else (line.left(), line.right())
    outside, inside = sound.bars(line.size(), p.device().devicePixelRatioF(), view.dur)
    for bars, left, right in ((outside, line.left(), first), (inside, first, last),
                              (outside, last, line.right())):
        if right > left:
            p.setClipRect(QRectF(left, line.top(), right - left, line.height()))
            p.drawPixmap(line.topLeft(), bars)
    p.setClipping(False)
    if not view.dur:
        return
    p.setBrush(theme.accent if view.trim else _faded(0.55))
    p.drawRect(QRectF(first, line.top(), last - first, 2))
    p.drawRect(QRectF(first, line.bottom() - 2, last - first, 2))
    _paint_grips(p, bar, view)
    if not view.held:
        p.setBrush(QColor(theme.text_bright_hex))
        p.drawRoundedRect(QRectF(bar.x_at(view.pos / view.dur) - 1, line.top() - 2, 2, line.height() + 4), 1, 1)


def _paint_line(p: QPainter, bar: Bar, view: View, _sound: Sound) -> None:
    line = bar.line
    p.setBrush(theme.bg_seek)
    p.drawRoundedRect(line, 2, 2)
    if not view.dur:
        return
    at, kept = bar.x_at(view.pos / view.dur), view.opened and view.trim
    first, last = _ends(bar, view) if kept else (line.left(), at)
    p.setBrush(theme.accent)
    p.drawRoundedRect(QRectF(first, line.top(), last - first, line.height()), 2, 2)
    if view.trim and not kept:
        _dim_outside(p, bar, view)
    if not view.held:
        p.setBrush(QColor(theme.text_bright_hex) if kept else theme.accent)
        p.drawEllipse(QPointF(at, line.center().y()), _KNOB, _KNOB)
    # Over the knob, which sits on a bound just set
    if view.opened:
        _paint_grips(p, bar, view)
    elif view.trim:
        _paint_bounds(p, bar, view)


def _dim_outside(p: QPainter, bar: Bar, view: View) -> None:
    line, (left, right) = bar.line, _ends(bar, view)
    p.setBrush(theme.bg_panel_name)
    p.setOpacity(_DIM)
    p.drawRect(QRectF(line.left(), line.top(), left - line.left(), line.height()))
    p.drawRect(QRectF(right, line.top(), line.right() - right, line.height()))
    p.setOpacity(1.0)


def _paint_bounds(p: QPainter, bar: Bar, view: View) -> None:
    p.setBrush(theme.fg_panel_name)
    middle = bar.line.center().y()
    for x, foot in zip(_ends(bar, view), (_FOOT, -_FOOT)):
        p.drawRect(QRectF(x - 1, middle - _BOUND, 2, 2 * _BOUND))
        for y in (middle - _BOUND, middle + _BOUND - 2):
            p.drawRect(QRectF(x, y, foot, 2).normalized())


def _paint_grips(p: QPainter, bar: Bar, view: View) -> None:
    radius = 3 if bar.tall else 2
    for grip in _grips(bar, view):
        p.setBrush(theme.accent)
        p.drawRoundedRect(grip, radius, radius)
        p.setBrush(theme.fg_accent)
        reach = min(8, grip.height() / 4)
        p.drawRoundedRect(QRectF(grip.center().x() - 1, grip.center().y() - reach, 2, 2 * reach), 1, 1)


def _paint_time(p: QPainter, bar: Bar) -> None:
    p.setFont(label_font())
    now = QRectF(bar.time)
    now.setRight(now.right() - p.fontMetrics().horizontalAdvance(bar.total))
    align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextDontClip
    p.setPen(theme.fg_panel_folder)
    p.drawText(bar.time, align, bar.total)
    p.setPen(theme.fg_panel_name)
    p.drawText(now, align, bar.now)


def _paint_button(p: QPainter, rect: QRectF, text: str, back: QColor, front: QColor) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(back)
    p.drawRoundedRect(rect, 5, 5)
    p.setPen(front)
    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
