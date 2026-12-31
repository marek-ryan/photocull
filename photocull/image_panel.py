from pathlib import Path

from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QPixmap, QPolygonF, QTransform
from PyQt6.QtWidgets import QApplication, QSizePolicy, QWidget

from .state import AppState, Mark
from . import media, theme

_DELETE_TINT    = theme.delete_tint
_ZOOM_FG        = QColor(220, 220, 220, 200)
_ZOOM_BG        = QColor(0, 0, 0, 120)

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

_BAR_GAP    = 4    # between the name pill and the seek bar under it
_BAR_LINE   = 4
_BAR_KNOB   = 5    # radius
_BAR_MIN    = 40   # a shorter line than this and the time gives way
_BAR_BOUND  = 7    # a trim bound's reach above and below the line's middle
_BAR_FOOT   = 3    # its hooks, turned toward the range
_BAR_DIM    = 0.65 # how far the line outside the bounds fades
_GLYPH_MAX  = 34   # radius


def _name_font() -> QFont:
    font = QFont()
    font.setPointSize(10)
    return font


def name_band() -> int:
    """Height of the strip along a panel's bottom edge that the name pill takes."""
    return _NAME_MARGIN + QFontMetrics(_name_font()).height() + 2 * _NAME_PAD_Y


def _bar_height() -> int:
    return QFontMetrics(_name_font()).height() + 2 * _NAME_PAD_Y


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
    clip_clicked = pyqtSignal()
    clip_seek = pyqtSignal(int)                # ms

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
        # A clip shows its still in _pixmap until the player sends a frame.
        self._clip = False
        self._clear_clip()
        self.setMinimumSize(160, 120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    # ── public API ────────────────────────────────────────────────────────────

    def set_image(self, path: Path | None, pixmap: QPixmap | None) -> None:
        self._hold.stop()          # the zoom a held press was panning is gone
        self._drag_start = None
        self._path = path
        self._pixmap = pixmap
        self._clip = False
        self._clear_clip()
        self._zoom = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._update_cursor()
        self.update()

    def set_clip(self, path: Path, still: QPixmap | None, duration_ms: int | None) -> None:
        """Show a video by its still. For the clip already here only the still
        changes, so a refresh never interrupts it."""
        if not self._clip or path != self._path:
            self.set_image(path, still)
            self._clip = True
        self._pixmap = still or self._pixmap
        self._clip_dur = duration_ms or self._clip_dur
        self.update()

    def restart_clip(self) -> None:
        """The clip's file was written over: back to its start, on the picture
        in view until the new still comes."""
        picture = self._picture()
        if isinstance(picture, QImage):
            picture = QPixmap.fromImage(picture)
        self.set_image(self._path, picture)
        self._clip = True

    def set_clip_frame(self, image: QImage) -> None:
        if self._clip:
            self._frame = image
            self.update()

    def set_clip_clock(self, pos_ms: int, dur_ms: int) -> None:
        if self._clip:
            self._clip_pos = pos_ms
            self._clip_dur = dur_ms or self._clip_dur
            self.update()

    def set_clip_playing(self, playing: bool) -> None:
        if self._clip and self._clip_playing != playing:
            self._clip_playing = playing
            self.update()

    def set_clip_range(self, start_ms: int | None, end_ms: int | None) -> None:
        """Mark a range on the seek bar. None is the clip's own start or end,
        None twice no range."""
        if self._clip:
            self._clip_range = None if start_ms is None and end_ms is None else (start_ms or 0, end_ms)
            self.update()

    def turn_clip(self, degrees: int) -> None:
        """The clip's file was turned: so is what shows, until the new still comes."""
        turn = QTransform().rotate(degrees)
        if self._frame is not None:
            self._frame = self._frame.transformed(turn)
        if self._pixmap is not None:
            self._pixmap = self._pixmap.transformed(turn)
        self.reset_zoom()

    @property
    def is_clip(self) -> bool:
        return self._clip

    @property
    def clip_position(self) -> int:
        return self._clip_pos

    @property
    def clip_duration(self) -> int:
        """In ms, 0 while unknown."""
        return self._clip_dur

    @property
    def is_zoomed(self) -> bool:
        return self._zoom > 1.0

    def bottom_band(self) -> int:
        """Height along the bottom edge that the name pill and a seek bar take."""
        return name_band() + (_bar_height() + _BAR_GAP if self._clip else 0)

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
        if self._zoom < 1.005:   # rounding leaves a hair over 1.0
            self._zoom = 1.0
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

    def _clear_clip(self) -> None:
        self._frame: QImage | None = None
        self._clip_pos = 0
        self._clip_dur = 0
        self._clip_playing = False
        self._clip_range: tuple[int, int | None] | None = None
        self._bar_press = False
        self._click = False   # the press may still turn out to be a click on the clip

    def _picture(self) -> QPixmap | QImage | None:
        if self._frame is not None:
            return self._frame
        return self._pixmap if self._pixmap and not self._pixmap.isNull() else None

    def _update_cursor(self) -> None:
        if self._zoom > 1.0:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.unsetCursor()

    def _clamped_geometry(self) -> tuple[float, float, float, float]:
        """Return (tx, ty, dw, dh) — draw position and display size in screen px."""
        w, h = self.width(), self.height()
        picture = self._picture()
        iw, ih = picture.width(), picture.height()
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
        # Smoothing a 4K frame takes longer than the frame lasts.
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, not self._clip_playing)
        rect = self.rect()
        w, h = rect.width(), rect.height()

        p.fillRect(rect, theme.bg_photo)

        picture = self._picture()
        if picture is not None:
            iw, ih = picture.width(), picture.height()
            fit_scale = min(w / iw, h / ih)
            scale = fit_scale * self._zoom
            tx, ty, dw, dh = self._clamped_geometry()

            # Draw image via transform — no temporary scaled pixmap
            p.save()
            p.translate(tx, ty)
            p.scale(scale, scale)
            if self._frame is not None:
                p.drawImage(0, 0, self._frame)
            else:
                p.drawPixmap(0, 0, self._pixmap)
            p.restore()

            if self._path and self.state.is_delete(self._path):
                img_rect = QRect(int(tx), int(ty), int(dw), int(dh))
                self._paint_delete(p, img_rect.intersected(rect), rect)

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

        elif self._clip:   # no still without ffmpeg
            if self.state.is_delete(self._path):
                self._paint_delete(p, rect, rect)

        else:
            p.setPen(theme.fg_dim)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "—")

        if self._clip and self._frame is None and not self._clip_playing:
            self._paint_glyph(p, w, h)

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
        if self._clip:
            self._paint_bar(p)

        p.end()

    def _paint_delete(self, p: QPainter, tinted: QRect, rect: QRect) -> None:
        p.fillRect(tinted, _DELETE_TINT)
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

    def _paint_glyph(self, p: QPainter, w: int, h: int) -> None:
        r = min(_GLYPH_MAX, min(w, h) / 8)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.bg_play)
        p.translate(w / 2, h / 2)
        p.drawEllipse(QPointF(0, 0), r, r)
        p.setBrush(theme.fg_play)
        p.drawPolygon(QPolygonF([QPointF(-r * 0.29, -r * 0.46), QPointF(-r * 0.29, r * 0.46),
                                 QPointF(r * 0.51, 0)]))
        p.restore()

    def _bar_geometry(self) -> tuple[QRectF, QRectF, str, str]:
        """(pill, line, position, length) of the seek bar. The texts are empty
        on a panel too narrow for them."""
        fm = QFontMetrics(_name_font())
        bar_h = _bar_height()
        pill = QRectF(_NAME_MARGIN, self.height() - _NAME_MARGIN - bar_h,
                      max(0, self.width() - 2 * _NAME_MARGIN), bar_h)
        inner = pill.adjusted(_NAME_PAD_X + _BAR_KNOB, 0, -_NAME_PAD_X, 0)
        now = media.length_text(self._clip_pos // 1000)
        total = " / " + media.length_text(self._clip_dur / 1000) if self._clip_dur else ""
        # Room for the longest position, so the line keeps its length while it plays.
        widest = media.length_text(max(self._clip_pos, self._clip_dur) / 1000)
        text_w = fm.horizontalAdvance("0" * len(widest) + total) + 2 * _NAME_PAD_X
        if inner.width() - text_w < _BAR_MIN:
            now, total, text_w = "", "", _BAR_KNOB
        line = QRectF(inner.left(), pill.center().y() - _BAR_LINE / 2,
                      max(0.0, inner.width() - text_w), _BAR_LINE)
        return pill, line, now, total

    def _paint_bar(self, p: QPainter) -> None:
        pill, line, now, total = self._bar_geometry()
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.bg_panel_name)
        p.drawRoundedRect(pill, 5, 5)
        p.setBrush(theme.bg_seek)
        p.drawRoundedRect(line, 2, 2)
        if self._clip_dur:
            done = QRectF(line)
            done.setWidth(line.width() * min(1.0, self._clip_pos / self._clip_dur))
            p.setBrush(theme.accent)
            p.drawRoundedRect(done, 2, 2)
            if self._clip_range:
                self._dim_outside(p, line)
                p.setBrush(theme.accent)
            p.drawEllipse(QPointF(done.right(), line.center().y()), _BAR_KNOB, _BAR_KNOB)
            if self._clip_range:   # over the knob, which sits on a bound just set
                self._paint_bounds(p, line)
        p.setFont(_name_font())
        fm = p.fontMetrics()
        right = pill.right() - _NAME_PAD_X
        top, bar_h = pill.top(), pill.height()
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        total_w = fm.horizontalAdvance(total)
        p.setPen(theme.fg_panel_folder)
        p.drawText(QRectF(right - total_w, top, total_w, bar_h), align, total)
        now_w = fm.horizontalAdvance(now)
        p.setPen(theme.fg_panel_name)
        p.drawText(QRectF(right - total_w - now_w, top, now_w, bar_h), align, now)
        p.restore()

    def _bounds(self, line: QRectF) -> tuple[float, float]:
        """Where the range starts and ends on the seek bar's line."""
        start, end = self._clip_range
        if end is None:
            end = self._clip_dur
        return tuple(line.left() + line.width() * min(1.0, ms / self._clip_dur) for ms in (start, end))

    def _dim_outside(self, p: QPainter, line: QRectF) -> None:
        left, right = self._bounds(line)
        p.setBrush(theme.bg_panel_name)
        p.setOpacity(_BAR_DIM)
        p.drawRect(QRectF(line.left(), line.top(), left - line.left(), line.height()))
        p.drawRect(QRectF(right, line.top(), line.right() - right, line.height()))
        p.setOpacity(1.0)

    def _paint_bounds(self, p: QPainter, line: QRectF) -> None:
        p.setBrush(theme.fg_panel_name)
        middle = line.center().y()
        for x, foot in zip(self._bounds(line), (_BAR_FOOT, -_BAR_FOOT)):
            p.drawRect(QRectF(x - 1, middle - _BAR_BOUND, 2, 2 * _BAR_BOUND))
            for y in (middle - _BAR_BOUND, middle + _BAR_BOUND - 2):
                p.drawRect(QRectF(x, y, foot, 2).normalized())

    def _paint_name(self, p: QPainter, w: int, h: int) -> None:
        p.setFont(_name_font())
        fm = p.fontMetrics()
        room = w - 2 * (_NAME_MARGIN + _NAME_PAD_X)
        if room <= 0:
            return
        folder, name = _fit_name(fm, self._folder_tag + self.state.rel(self._path), room)
        folder_w = fm.horizontalAdvance(folder)
        pill_h = fm.height() + 2 * _NAME_PAD_Y
        pill = QRectF(_NAME_MARGIN, h - self.bottom_band(),
                      folder_w + fm.horizontalAdvance(name) + 2 * _NAME_PAD_X, pill_h)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.bg_panel_name)
        p.drawRoundedRect(pill, 5, 5)
        p.restore()
        text = pill.adjusted(_NAME_PAD_X, 0, -_NAME_PAD_X, 0)
        align = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        if folder:
            p.setPen(theme.fg_panel_folder)
            p.drawText(text, align, folder)
            text.setLeft(text.left() + folder_w)
        p.setPen(theme.fg_panel_name)
        p.drawText(text, align, name)

    # ── interaction ───────────────────────────────────────────────────────────

    def wheelEvent(self, event):
        if self._picture() is not None:
            if event.angleDelta().y() > 0:
                self.zoom_in()
            else:
                self.zoom_out()
        else:
            super().wheelEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._end_press()   # one whose release never came
            self.panel_clicked.emit()
            if self._clip and event.pos().y() >= self._bar_geometry()[0].top():
                self._bar_press = True
                self._seek_to(event.pos(), press=True)
                super().mousePressEvent(event)
                return
            self._click = self._clip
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
        if self._bar_press:
            self._seek_to(event.pos())
            return
        moved = (self._press is not None and
                 (event.pos() - self._press[0]).manhattanLength() >= QApplication.startDragDistance())
        if moved:
            self._click = False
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
            clicked = self._click and self._press is not None and self._press[1] == self._path
            self._end_press()
            if clicked:
                self.clip_clicked.emit()
        super().mouseReleaseEvent(event)

    def hideEvent(self, event):
        self._end_press()   # the release goes to whatever shows instead
        super().hideEvent(event)

    def _hold_done(self) -> None:
        if self._drag_start is None or self._press is None:
            return
        self._pan_x, self._pan_y = self._drag_pan   # drop the jitter of the hold
        self._drag_start = None
        self._click = False
        self._file_drag = True
        self.setCursor(Qt.CursorShape.DragCopyCursor)
        self.update()

    def _end_press(self) -> None:
        self._hold.stop()
        self._press = None
        self._drag_start = None
        self._file_drag = False
        self._bar_press = False
        self._click = False
        self._update_cursor()

    def _seek_to(self, pos: QPoint, press: bool = False) -> None:
        line = self._bar_geometry()[1]
        if not self._clip_dur or line.width() <= 0:
            return
        if press and pos.x() > line.right() + _BAR_KNOB:   # on the time, not the line
            self._bar_press = False
            return
        share = min(1.0, max(0.0, (pos.x() - line.left()) / line.width()))
        self.clip_seek.emit(round(share * self._clip_dur))
