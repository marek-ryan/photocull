"""
File browser for directory navigation and move/copy destination picking.
"""
import json
import os
import shutil
from datetime import datetime
from pathlib import Path
from functools import lru_cache
from typing import NamedTuple

from PIL import Image
from PyQt6.QtCore import (
    Qt, QEvent, QFileSystemWatcher, QObject, QPoint, QRect, QRectF, QRunnable, QSize, QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QKeyEvent, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QAbstractScrollArea, QHBoxLayout, QLabel, QStackedWidget, QVBoxLayout, QWidget,
)

from .clip_badge import paint_badge
from .exif import _EXIF_EXTS
from .finder import Finder, Search
from .state import has_images, listed_name, trash
from . import media, paths, settings, theme


# ── Shared browser state ──────────────────────────────────────────────────────

_MARKS: dict[str, Path] = {}   # char → absolute directory path
_PREV_DIR: Path | None = None  # last directory before most recent navigation


class _History:
    """Folders the browsers went to, oldest first. H / L walk it, as in ranger."""

    CAP = 100

    def __init__(self):
        self.paths: list[Path] = []
        self.pos = -1

    def add(self, path: Path) -> None:
        if self.paths and self.paths[self.pos] == path:
            return
        del self.paths[self.pos + 1:]   # a new folder after going back ends the way forward
        self.paths.append(path)
        del self.paths[:-self.CAP]
        self.pos = len(self.paths) - 1

    def step(self, current: Path, step: int) -> Path | None:
        """The nearest folder still there before (-1) or after (1) current.
        Steps from current's own place in the list: the other browser may
        have moved the position on."""
        here = [i for i, p in enumerate(self.paths) if p == current]
        i = min(here, key=lambda h: abs(h - self.pos), default=self.pos) + step
        while 0 <= i < len(self.paths):
            if self.paths[i] != current and self.paths[i].is_dir():
                self.pos = i
                return self.paths[i]
            i += step
        return None


_HISTORY = _History()

_MARKS_FILE = paths.DATA / "marks.json"


def _load_marks() -> None:
    global _MARKS
    try:
        if _MARKS_FILE.exists():
            data = json.loads(_MARKS_FILE.read_text())
            _MARKS = {k: Path(v) for k, v in data.items()
                      if isinstance(k, str) and len(k) == 1 and Path(v).is_dir()}
    except Exception:
        pass


def marks() -> dict[str, Path]:
    """The folder marks the browsers set with m, by key."""
    return _MARKS


def _save_marks() -> None:
    try:
        _MARKS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _MARKS_FILE.write_text(
            json.dumps({k: str(v) for k, v in _MARKS.items()}, indent=2)
        )
    except Exception:
        pass


_load_marks()


# ── File operation worker ─────────────────────────────────────────────────────

class _FileOpSignals(QObject):
    done = pyqtSignal(int, list)  # n_done, list[Path] failed


class FileOpWorker(QRunnable):
    """Executes a move or copy operation in a thread pool. Every file lands
    straight in dest, so of two with one name (rounds of a subfolder open)
    only the first goes and the second is refused. `taken` holds the names
    of batch files already in dest, so their namesakes are refused too. So is
    a file whose name a folder in dest has: it would land inside that one."""

    def __init__(self, paths: list[Path], dest: Path, op: str, taken=()):
        super().__init__()
        self.signals = _FileOpSignals()
        self._paths = paths
        self._dest = dest
        self._op = op  # "move" | "copy"
        self._taken = set(taken)

    def run(self) -> None:
        done, failed, taken = 0, [], set(self._taken)
        for src in self._paths:
            if src.name in taken:
                failed.append(src)
                continue
            taken.add(src.name)
            try:
                target = self._dest / src.name
                if target.is_dir():
                    failed.append(src)
                    continue
                if self._op == "move":
                    shutil.move(str(src), str(target))
                else:
                    shutil.copy2(str(src), str(target))
                done += 1
            except Exception:
                failed.append(src)
        self.signals.done.emit(done, failed)


class TrashWorker(QRunnable):
    """Sends files to the trash in a thread pool."""

    def __init__(self, paths: list[Path]):
        super().__init__()
        self.signals = _FileOpSignals()
        self._paths = paths

    def run(self) -> None:
        failed = trash(self._paths)
        self.signals.done.emit(len(self._paths) - len(failed), failed)


# ── Directory listing ─────────────────────────────────────────────────────────

class Entry(NamedTuple):
    path: Path
    count: int            # images inside; -1 marks the sidebar's ../ row
    is_dir: bool = True


def _is_image(entry: os.DirEntry) -> bool:
    return listed_name(entry.name) and entry.is_file()


def _by_name(path: Path) -> tuple[str, str]:
    return path.name.lower(), path.name


def _listing(path: Path) -> tuple[list[Path], list[Path]]:
    """
    Visible subdirectories and images, each by name. One scandir pass: the
    entry types come from the directory itself, so a folder of thousands of
    photos costs no stat per file. Raises OSError when unreadable.
    """
    dirs, images = [], []
    with os.scandir(path) as it:
        for e in it:
            if not settings.visible(e):
                continue
            try:
                if e.is_dir():
                    dirs.append(Path(e.path))
                elif _is_image(e):
                    images.append(Path(e.path))
            except OSError:
                pass
    return sorted(dirs, key=_by_name), sorted(images, key=_by_name)


def _subdirs(path: Path) -> list[Path]:
    """Visible subdirectories by name. Raises OSError when unreadable."""
    return _listing(path)[0]


def _image_count(path: Path) -> int:
    try:
        with os.scandir(path) as it:
            return sum(1 for e in it if settings.visible(e) and _is_image(e))
    except OSError:
        return 0


def _counted(dirs: list[Path], count: bool) -> list[Entry]:
    """Folder entries, with their image counts only when asked: each costs a scan."""
    return [Entry(d, _image_count(d) if count else 0) for d in dirs]


def _size_text(size: int) -> str:
    kb = size / 1024
    if kb >= 1024 ** 2:
        return f"{kb / 1024 ** 2:.1f} GB"
    return f"{kb / 1024:.1f} MB" if kb >= 1024 else f"{kb:.0f} KB"


@lru_cache(maxsize=4096)
def _pixel_size(path: Path, mtime_ns: int, size: int) -> str:
    """Width x height as shown, from the file header, and a video's length
    after it. The mtime and size key out stale entries; a rotation keeps the
    mtime."""
    if media.is_video_name(path.name):
        head = media.head(path)
        if head is None:
            return ""
        return "  ·  ".join(filter(None, (
            f"{head.width} × {head.height}" if head.width and head.height else "",
            media.length_text(head.duration) if head.duration else "")))
    try:
        with Image.open(path) as img:
            w, h = img.size
            # Orientations 5-8 turn the shot a quarter; PNG/BMP have none to read,
            # and Pillow's TIFF reader already reports the turned size
            if (path.suffix.lower() in _EXIF_EXTS and img.format != "TIFF"
                    and img.getexif().get(0x0112) in (5, 6, 7, 8)):
                w, h = h, w
            return f"{w} × {h}"
    except Exception:
        return ""


def _in_sort(dirs: list[Path], times: dict[Path, float | None] | None = None) -> list[Path]:
    """Folders in the browser sort. Counts cost a scan each, so only a size sort
    reads them. `times` stands in for the mtime sort's time of the folders it names."""
    return [e.path for e in _sorted(_counted(dirs, settings.browser_sort == "size"), times)]


def _beside(path: Path) -> list[Path]:
    """The folders in path's parent, in the browser sort, as the overlay's left pane lists them."""
    try:
        return _in_sort(_subdirs(path.parent))
    except OSError:
        return []


def sibling(path: Path, step: int, recursive: bool = False,
            anchor: float | None = None) -> Path | None:
    """The nearest folder with images beside path, in the order the browser
    lists them: after it for step 1, before it for -1. With `recursive` the
    images may sit in any folder below it. Hidden ones only when hidden
    files are shown. `anchor` is path's time for the mtime sort when it was
    opened, so trashing its newest photo does not move it. A folder gone
    with no anchor has no time to sort by, so the walk goes by name."""
    if path.parent == path:
        return None
    try:
        dirs = _subdirs(path.parent)
    except OSError:
        return None
    if path not in dirs:   # hidden while hidden files are off, or gone: it keeps its place
        dirs.append(path)
    if anchor is None and not path.is_dir():
        order = sorted(dirs, key=_by_name)
    else:
        order = _in_sort(dirs, None if anchor is None else {path: anchor})
    i = order.index(path)
    ahead = order[i + 1:] if step > 0 else order[:i][::-1]
    holds = (lambda d: has_images(d, True)) if recursive else _image_count
    return next((d for d in ahead if holds(d)), None)


# ── Sorting (ranger's o chord) ────────────────────────────────────────────────

def _entry_time(entry: Entry) -> float | None:
    """A file's mtime; a folder's newest photo's, else its own. None when the stat fails."""
    try:
        st = entry.path.stat()
    except OSError:
        return None
    if not entry.is_dir:
        return st.st_mtime
    newest = _newest_photo(entry.path, st.st_mtime_ns, settings.show_hidden, settings.show_videos)
    return st.st_mtime if newest is None else newest


def folder_mtime(path: Path) -> float:
    """A folder's time for the mtime sort: its newest photo's, else its own.
    Its own moves on every trash or move out of it, which would lift the
    folder being culled to the top."""
    return _entry_time(Entry(path, 0)) or 0.0


@lru_cache(maxsize=4096)
def _newest_photo(path: Path, mtime_ns: int, show_hidden: bool,
                  show_videos: bool) -> float | None:
    """mtime of the newest photo directly in path. The folder's own mtime and
    the two settings key out stale entries; a photo rewritten in place
    moves neither, so its folder keeps the old time until an entry comes or goes."""
    newest = None
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    if settings.visible(e) and _is_image(e):
                        t = e.stat().st_mtime
                        newest = t if newest is None else max(newest, t)
                except OSError:
                    pass
    except OSError:
        pass
    return newest


def _size(entry: Entry) -> int:
    """Folders by image count, which their badge already shows; files by bytes."""
    if entry.is_dir:
        return entry.count
    try:
        return entry.path.stat().st_size
    except OSError:
        return 0


# Each in its natural order: newest first, largest first, extension A-Z
_SORT_KEYS = {
    "mtime": lambda e: -(_entry_time(e) or 0.0),
    "size": lambda e: -_size(e),
    "ext": lambda e: e.path.suffix.lower(),
}
_SORT_CHORDS = {"n": "name", "m": "mtime", "s": "size", "e": "ext"}
_SORT_LABELS = {"name": "name", "mtime": "modified", "size": "size", "ext": "extension"}
_SORT_NAMES = {   # header text; the default, newest first, shows none
    ("name", False): "name A-Z", ("name", True): "name Z-A",
    ("mtime", True): "oldest first",
    ("size", False): "largest first", ("size", True): "smallest first",
    ("ext", False): "ext A-Z", ("ext", True): "ext Z-A",
}

# A keyboard sends Shift on its own before a capital, so a pending chord skips these
MODIFIER_KEYS = {
    Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_AltGr,
    Qt.Key.Key_Meta, Qt.Key.Key_Super_L, Qt.Key.Key_Super_R,
}


def _sorted(group: list[Entry], times: dict[Path, float | None] | None = None) -> list[Entry]:
    by, rev = settings.browser_sort, settings.browser_sort_reverse
    out = sorted(group, key=lambda e: _by_name(e.path), reverse=rev and by == "name")
    key = _SORT_KEYS.get(by)
    if key and by == "mtime" and times:
        key = lambda e, own=key: -(times[e.path] or 0.0) if e.path in times else own(e)
    if key:
        out.sort(key=key, reverse=rev)   # stable, so ties stay A-Z
    return out


def _sort_entries(entries: list[Entry],
                  times: dict[Path, float | None] | None = None) -> list[Entry]:
    """Entries in the browser sort: the ../ row on top, then folders, then files.
    `times` holds the entries' times already read, for the mtime sort."""
    up = [e for e in entries if e.count == -1]
    dirs = _sorted([e for e in entries if e.is_dir and e.count != -1], times)
    files = _sorted([e for e in entries if not e.is_dir], times)
    return up + dirs + files


# ── Painted folder list ───────────────────────────────────────────────────────

class _Row(NamedTuple):
    text: str
    count: int = 0      # image count, drawn as a badge when > 0
    kind: str = "dir"   # dir | file | up (../) | here (current dir) | summary
    time: float | None = None   # mtime, shown as a date by a list that dates its rows


_ALIGN = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter


@lru_cache(maxsize=None)
def _font(px: int) -> QFont:
    font = QFont("JetBrains Mono")
    font.setPixelSize(px)
    return font


@lru_cache(maxsize=None)
def _metrics(px: int) -> QFontMetrics:
    return QFontMetrics(_font(px))


def _width(px: int, text: str) -> int:
    return _metrics(px).boundingRect(0, 0, 2000, 2000, int(_ALIGN), text).width()


def _badge_width(text: str) -> int:
    """A count badge's width, as _paint_badge frames it."""
    return _width(10, text) + _metrics(10).horizontalAdvance("x") + 10


def _date_text(t: float, now: datetime) -> str:
    """t as ranger's humanreadablemtime: 10:14 today, Thu this week, 9 Nov within
    the year, 20 Aug 2025 before that. A later day shows its date."""
    d = datetime.fromtimestamp(t)
    days = (now.date() - d.date()).days
    if days == 0:
        return f"{d:%H:%M}"
    if 0 < days < 7:
        return f"{d:%a}"
    if days >= 365 or (days < 0 and d.year != now.year):
        return f"{d.day} {d:%b %Y}"
    return f"{d.day} {d:%b}"


def _age_text(t: float, now: datetime) -> str:
    """How long ago t was: now, 5h, 3d, 3w, 5mo, 2y. More than an hour ahead shows its date."""
    s = now.timestamp() - t
    if s < -3600:
        return _date_text(t, now)
    if s < 3600:
        return "now"
    if s < 86400:
        return f"{int(s // 3600)}h"
    days = int(s // 86400)
    if days < 14:
        return f"{days}d"
    if days < 60:
        return f"{days // 7}w"
    if days < 365:
        return f"{days // 30}mo"
    return f"{days // 365}y"


class _FolderList(QAbstractScrollArea):
    """
    Folder rows painted straight onto the viewport, so a folder with thousands
    of entries costs one widget. Text metrics follow QLabel's, so the rows line
    up with the labels in the bars around them.
    """

    ROW_H = 28
    _TOP = 2        # gap above the first row
    _MARGIN = 50    # context kept around the cursor, as QScrollArea.ensureWidgetVisible

    def __init__(self, gap: int, line, bar: tuple[int, int], cursor=None, dates=None):
        super().__init__()
        self._gap = gap
        self._line = line
        self._cursor_bg = cursor   # () -> color of the cursor row, read at paint time
        self._date_text = dates    # (time, now) -> a row's date; None paints no dates
        self._rows: list[_Row] = []
        self._now = datetime.now()   # one for the whole listing
        self._dates: dict[int, tuple[str, int] | None] = {}   # row -> date and its width
        self._badge_w = 0   # widest count badge, which the dates line up beside
        self._cursor = -1
        self._shown = -1    # row kept in view, scrolled to again on a resize
        self._note: tuple[str, int, int] | None = None   # text, px, padding
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.verticalScrollBar().setSingleStep(20)
        self.verticalScrollBar().actionTriggered.connect(self._scrolled_by_hand)
        width, radius = bar
        theme.style(self, lambda: f"""
            QAbstractScrollArea{{border:none;background:{theme.bg_browser};}}
            QScrollBar:vertical{{background:{theme.bg_thumb_hex};width:{width}px;border:none;}}
            QScrollBar::handle:vertical{{background:{theme.scroll_handle_hex};border-radius:{radius}px;min-height:20px;}}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0;}}
        """)

    def set_rows(self, rows: list[_Row], cursor: int = -1,
                 note: tuple[str, int, int] | None = None) -> None:
        """Note is shown in place of the rows when there are none."""
        self._rows = rows
        self._cursor = cursor
        self._shown = -1
        self._note = note
        self._date_rows()
        self._update_range()
        self.viewport().update()

    def _date_rows(self) -> None:
        """One now for the listing; each row's date is formatted on its first paint."""
        self._dates = {}
        if self._date_text is None:
            return
        self._now = datetime.now()
        counts = {str(r.count) for r in self._rows if r.count > 0}
        self._badge_w = max(map(_badge_width, counts), default=0)

    def _date(self, i: int) -> tuple[str, int] | None:
        """Row i's date and its width, None for a row without one."""
        t = self._rows[i].time
        if self._date_text is None or t is None:
            return None
        if i not in self._dates:
            try:
                text = self._date_text(t, self._now)
                self._dates[i] = text, _width(11, text)
            except (ValueError, OverflowError, OSError):   # a time past what datetime holds
                self._dates[i] = None
        return self._dates[i]

    def set_cursor(self, index: int) -> None:
        self._cursor = index
        self.scroll_to(index)
        self.viewport().update()

    def scroll_to(self, index: int) -> None:
        self._shown = index
        if not 0 <= index < len(self._rows):
            return
        bar = self.verticalScrollBar()
        view = self.viewport().height()
        top = self._TOP + index * self.ROW_H
        bottom = top + self.ROW_H
        if bar.value() <= top and bottom <= bar.value() + view:
            return
        if self.ROW_H + 2 * self._MARGIN > view:
            bar.setValue(top + (self.ROW_H - 1) // 2 - view // 2)
        elif bottom + self._MARGIN > bar.value() + view:
            bar.setValue(bottom + self._MARGIN - view)
        else:
            bar.setValue(top - self._MARGIN)

    def _scrolled_by_hand(self, _action: int) -> None:
        self._shown = -1   # a resize now keeps the user's scroll, as QScrollArea did

    def view(self) -> tuple[int, int]:
        return self.verticalScrollBar().value(), self._shown

    def restore_view(self, view: tuple[int, int]) -> None:
        value, shown = view
        self.verticalScrollBar().setValue(value)
        self._shown = -1
        if shown >= 0:
            self.scroll_to(shown)   # a relist may have moved its row

    def _content_height(self) -> int:
        if self._rows:
            return 2 * self._TOP + len(self._rows) * self.ROW_H
        if self._note:
            _, px, pad = self._note
            return 2 * self._TOP + _metrics(px).height() + 1 + 2 * pad
        return 0

    def _update_range(self) -> None:
        bar = self.verticalScrollBar()
        view = self.viewport().height()
        bar.setPageStep(view)
        bar.setRange(0, max(0, self._content_height() - view))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_range()
        # A list filled while hidden was scrolled against its old height
        self.scroll_to(self._shown)

    # ── painting ──────────────────────────────────────────────────────────────

    def paintEvent(self, event) -> None:
        p = QPainter(self.viewport())
        area = event.rect()
        p.fillRect(area, QColor(theme.bg_browser))
        width = self.viewport().width()
        scroll = self.verticalScrollBar().value()
        if not self._rows:
            if self._note:
                self._paint_note(p, self._TOP - scroll, width)
            return
        first = max(0, (area.top() + scroll - self._TOP) // self.ROW_H)
        last = min(len(self._rows) - 1, (area.bottom() + scroll - self._TOP) // self.ROW_H)
        for i in range(first, last + 1):
            y = self._TOP + i * self.ROW_H - scroll
            self._paint_row(p, self._rows[i], self._date(i), y, width, i == self._cursor)

    def _paint_row(self, p: QPainter, row: _Row, date: tuple[str, int] | None,
                   y: int, width: int, under_cursor: bool) -> None:
        if row.kind == "here":
            bg = theme.bg_parent_sel
        elif under_cursor and self._cursor_bg:
            bg = self._cursor_bg()
        else:
            bg = theme.bg_browser
        p.fillRect(0, y, width, self.ROW_H, QColor(bg))
        p.fillRect(0, y + self.ROW_H - 1, width, 1, QColor(self._line()))

        if row.kind == "summary":
            self._text(p, QRect(0, y, width, self.ROW_H), 13, theme.accent_hex, row.text)
            return

        lit = row.count > 0
        if row.kind == "file":
            # No glyph, but the name lines up with the folder names above it
            x = 10 + _width(10, "▶") + self._gap
            right = self._paint_date(p, y, width, date, theme.fg_date_hex) if date else width - 8
            self._text(p, QRect(x, y, right - x, self.ROW_H), 14, theme.fg_file_hex, row.text)
            return
        if row.kind == "up":
            glyph, glyph_c, text_c, x = "↑", theme.fg_dim_hex, theme.fg_dim_hex, 6
        elif row.kind == "here":
            glyph, glyph_c, text_c, x = "▶", theme.accent_hex, theme.text_bright_hex, 10
        else:
            glyph, x = "▶", 10
            glyph_c = theme.accent_hex if lit else theme.fg_dim_hex
            text_c = theme.fg_dir_hex if lit else theme.fg_dim_hex
        glyph_w = _width(10, glyph)
        self._text(p, QRect(x, y, glyph_w, self.ROW_H), 10, glyph_c, glyph)
        x += glyph_w + self._gap
        right = width - 8
        if lit:
            right = self._paint_badge(p, right, y, str(row.count)) - self._gap
        if date:
            date_c = theme.fg_date_hex if lit else theme.fg_date_dim_hex
            right = self._paint_date(p, y, width, date, date_c)
        self._text(p, QRect(x, y, right - x, self.ROW_H), 14, text_c, row.text)

    def _paint_date(self, p: QPainter, y: int, width: int, date: tuple[str, int],
                    color: str) -> int:
        """Right-aligns the date left of the widest badge, so the dates line up
        badge or not, and returns where the name stops."""
        text, w = date
        right = width - 8 - (self._badge_w + self._gap if self._badge_w else 0)
        self._text(p, QRect(right - w, y, w, self.ROW_H), 11, color, text)
        return right - w - 12

    def _paint_badge(self, p: QPainter, right: int, y: int, text: str) -> int:
        # QLabel's framed-text box: an x-width of indent in the size, half of
        # it drawn before the text, then 1 px border and 4 px padding a side.
        indent = _metrics(10).horizontalAdvance("x")
        w = _badge_width(text)
        x = right - w
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QColor(theme.cnt_border))
        p.setBrush(QColor(theme.cnt_bg))
        p.drawRoundedRect(QRectF(x + 0.5, y + 0.5, w - 1, self.ROW_H - 1), 2.5, 2.5)
        p.restore()
        self._text(p, QRect(x + 5 + indent // 2, y + 2, w - 10 - indent // 2, self.ROW_H - 4),
                   10, theme.accent_hex, text)
        return x

    def _paint_note(self, p: QPainter, y: int, width: int) -> None:
        text, px, pad = self._note
        # QLabel indents padded text by half an x
        indent = _metrics(px).horizontalAdvance("x") // 2
        rect = QRect(indent, y + pad, width - indent, _metrics(px).height() + 1)
        self._text(p, rect, px, theme.fg_dim_hex, text)

    @staticmethod
    def _text(p: QPainter, rect: QRect, px: int, color: str, text: str) -> None:
        p.setFont(_font(px))
        p.setPen(QColor(color))
        p.drawText(rect, _ALIGN, text)


class _Elided(QLabel):
    """
    One line cut to the room it has, so a long one never widens the window.
    text() keeps the whole line; QLabel.text() is what is shown.
    """

    def __init__(self, text: str = "", mode=Qt.TextElideMode.ElideRight):
        super().__init__()
        self._mode = mode
        self._full = ""
        self.setText(text)

    def text(self) -> str:
        return self._full

    def setText(self, text: str) -> None:
        self._full = text
        self._fit()

    def minimumSizeHint(self) -> QSize:
        return QSize(1, super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        self.ensurePolished()
        fm = self.fontMetrics()
        room = self.contentsRect().width() - fm.horizontalAdvance("x")   # QLabel's indent
        shown = self._full
        if fm.horizontalAdvance(shown) > room:
            shown = fm.elidedText(shown, self._mode, max(0, room))
        if shown != QLabel.text(self):
            super().setText(shown)


class _Preview(QWidget):
    """The hovered image fit to the pane, the name and sizes under it. A
    video shows its still with the badge, or a dark cell while it has none."""

    _PAD = 12
    _GAP = 10   # between the image and the name

    def __init__(self):
        super().__init__()
        self._name = ""
        self._info = ""
        self._clip: Path | None = None        # the file, when it is a video
        self._pixmap: QPixmap | None = None
        self._scaled: QPixmap | None = None   # the pixmap at the size drawn
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def show_image(self, path: Path, info: str, pixmap: QPixmap | None) -> None:
        self._name, self._info = path.name, info
        self._clip = path if media.is_video_name(path.name) else None
        self.set_pixmap(pixmap)

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        if pixmap is not self._pixmap:
            self._pixmap, self._scaled = pixmap, None
        self.update()

    def _fitted(self, size: QSize) -> QPixmap:
        """Scaled once per size with Qt's smooth filter: drawing a full decode
        scaled down on each paint is slow and aliases."""
        dpr = self.devicePixelRatioF()
        if self._scaled is None or self._scaled.size() != size * dpr:
            self._scaled = self._pixmap.scaled(size * dpr, Qt.AspectRatioMode.IgnoreAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation)
            self._scaled.setDevicePixelRatio(dpr)
        return self._scaled

    def _text_h(self) -> int:
        return _metrics(14).height() + 4 + _metrics(12).height()

    def _has_still(self) -> bool:
        return self._pixmap is not None and not self._pixmap.isNull()

    def _image_rect(self) -> QRect:
        if self._has_still():
            shape = self._pixmap.size()
        elif self._clip is not None:
            head = media.head(self._clip)
            shape = QSize(head.width, head.height) if head and head.width and head.height else QSize(16, 9)
        else:
            return QRect()
        room = QSize(self.width() - 2 * self._PAD,
                     self.height() - 2 * self._PAD - self._GAP - self._text_h())
        if room.width() <= 0 or room.height() <= 0:
            return QRect()
        size = shape.scaled(room, Qt.AspectRatioMode.KeepAspectRatio)
        return QRect((self.width() - size.width()) // 2, self._PAD, size.width(), size.height())

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.bg_browser))
        img = self._image_rect()
        y = self._PAD
        if not img.isEmpty():
            if self._has_still():
                p.drawPixmap(img.topLeft(), self._fitted(img.size()))
            else:
                p.fillRect(img, theme.bg_cell)
            if self._clip is not None:
                paint_badge(p, img, media.duration(self._clip))
            y = img.bottom() + 1 + self._GAP
        width = self.width() - 2 * self._PAD
        center = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop
        for text, px, color in ((self._name, 14, theme.text_hex), (self._info, 12, theme.fg_dim_hex)):
            p.setFont(_font(px))
            p.setPen(QColor(color))
            line = _metrics(px).elidedText(text, Qt.TextElideMode.ElideMiddle, width)
            p.drawText(QRect(self._PAD, y, width, _metrics(px).height()), center, line)
            y += _metrics(px).height() + 4


# ── Key popup ─────────────────────────────────────────────────────────────────

class _Cell(NamedTuple):
    rect: QRect
    key: str
    text: str        # a mark's path as painted, elided when the columns run short, or what a key does
    current: bool
    value: str = ""  # a key's setting now, dim after its text
    value_x: int = 0


@lru_cache(maxsize=None)
def _title_font() -> QFont:
    font = QFont(_font(11))
    font.setWeight(QFont.Weight.Black)
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1)
    return font


class KeyPopup(QWidget):
    """
    Ranger's hint panel: what the next key does, over the bottom-left of a
    browser or the panels. Marks are laid out to fit the room given: one
    column while they fit the height, more columns after that, paths elided
    only once the columns run out of width. Whatever still has no room is
    counted in a "+N more" line, never cut off. Display only: the owner keeps
    the keys.
    """

    _HDR_H = 27
    _ROW_H = 26
    _PAD = 12
    _VPAD = 5
    _KEY_W = 16
    _GAP = 12       # key to path
    _COL_GAP = 28
    _MIN_PATH = 100  # narrowest path column before marks go to "+N more"
    _VALUE_GAP = 24
    _PX = 13

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()
        self._title = ""
        self._note = ""
        self._more = ""
        self._more_rect = QRect()
        self._cells: list[_Cell] = []

    def show_marks(self, title: str, marks: list[tuple[str, str, bool]], empty: str,
                   area: QRect, min_w: int = 0) -> None:
        """Marks are (key, path, is current dir). The popup sits on area's bottom-left."""
        fm = _metrics(self._PX)
        self._title, self._cells, self._more = title, [], ""
        self._note = "" if marks else empty
        title_w = self._title_width() + 2 * self._PAD
        if not marks:
            width = max(title_w, fm.horizontalAdvance(empty) + 2 * self._PAD)
            self._place(area, max(width, min_w), 1)
            return

        rows_fit = max(1, (area.height() - self._HDR_H - 2 * self._VPAD) // self._ROW_H)
        key_w = self._KEY_W + self._GAP
        max_cols = max(1, (area.width() - 2 * self._PAD + self._COL_GAP)
                       // (key_w + self._MIN_PATH + self._COL_GAP))
        cols = min(max_cols, -(-len(marks) // rows_fit))
        if len(marks) > cols * rows_fit:
            shown = marks[:cols * rows_fit - 1]
            self._more = f"+{len(marks) - len(shown)} more"
        else:
            shown = marks
        slots = len(shown) + bool(self._more)
        rows = -(-slots // cols)
        cols = -(-slots // rows)   # balanced, so no column stands empty
        # The advance is rounded, and elidedText cuts a text a fraction wider
        natural = max(fm.horizontalAdvance(path) for _, path, _ in shown) + 1
        fit = (area.width() - 2 * self._PAD - (cols - 1) * self._COL_GAP) // cols - key_w
        path_w = max(1, min(natural, fit))
        col_w = key_w + path_w
        width = max(2 * self._PAD + cols * col_w + (cols - 1) * self._COL_GAP, title_w, min_w)

        for i, (key, path, current) in enumerate(shown):
            col, row = divmod(i, rows)
            rect = QRect(self._PAD + col * (col_w + self._COL_GAP),
                         self._HDR_H + self._VPAD + row * self._ROW_H, col_w, self._ROW_H)
            text = fm.elidedText(path, Qt.TextElideMode.ElideMiddle, path_w)
            self._cells.append(_Cell(rect, key, text, current))
        if self._more:
            col, row = divmod(len(shown), rows)
            self._more_rect = QRect(self._PAD + col * (col_w + self._COL_GAP),
                                    self._HDR_H + self._VPAD + row * self._ROW_H,
                                    col_w, self._ROW_H)
        self._place(area, width, rows)

    def show_keys(self, title: str, keys: list[tuple[str, str, str, bool]],
                  area: QRect, min_w: int = 0) -> None:
        """Keys are (key, what it does, its setting now, is the one in use),
        the settings lined up after the longest text. One column while the
        keys fit the height, more after that."""
        fm = _metrics(self._PX)
        self._title, self._note, self._more = title, "", ""
        key_w = self._KEY_W + self._GAP
        text_w = max(fm.horizontalAdvance(text) for _, text, _, _ in keys)
        value_w = max(fm.horizontalAdvance(value) for _, _, value, _ in keys)
        value_x = key_w + text_w + self._VALUE_GAP
        col_w = value_x + value_w if value_w else key_w + text_w
        rows_fit = max(1, (area.height() - self._HDR_H - 2 * self._VPAD) // self._ROW_H)
        cols = -(-len(keys) // rows_fit)
        rows = -(-len(keys) // cols)   # balanced, as the marks are
        width = max(2 * self._PAD + cols * col_w + (cols - 1) * self._COL_GAP,
                    self._title_width() + 2 * self._PAD, min_w)
        if cols == 1:   # a highlight spans the popup
            col_w = min(width, area.width()) - 2 * self._PAD
        self._cells = []
        for i, (key, text, value, current) in enumerate(keys):
            col, row = divmod(i, rows)
            rect = QRect(self._PAD + col * (col_w + self._COL_GAP),
                         self._HDR_H + self._VPAD + row * self._ROW_H, col_w, self._ROW_H)
            self._cells.append(_Cell(rect, key, text, current, value, value_x))
        self._place(area, width, rows)

    def _title_width(self) -> int:
        return QFontMetrics(_title_font()).horizontalAdvance(self._title)

    def _place(self, area: QRect, width: int, rows: int) -> None:
        width = min(width, area.width())
        height = min(self._HDR_H + 2 * self._VPAD + rows * self._ROW_H, area.height())
        self.setGeometry(area.left(), area.bottom() + 1 - height, width, height)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.bg_marks))
        hdr = QRect(0, 0, self.width(), self._HDR_H)
        p.fillRect(hdr, QColor(theme.bg_marks_header))
        p.fillRect(0, self._HDR_H - 1, self.width(), 1, QColor(theme.border_hex))
        p.setFont(_title_font())
        p.setPen(QColor(theme.accent_hex))
        p.drawText(hdr.adjusted(self._PAD, 0, -self._PAD, 0), _ALIGN, self._title)

        if self._note:
            p.setFont(_font(self._PX))
            p.setPen(QColor(theme.fg_dim_hex))
            p.drawText(QRect(self._PAD, self._HDR_H + self._VPAD,
                             self.width() - 2 * self._PAD, self._ROW_H), _ALIGN, self._note)
        for cell in self._cells:
            if cell.current:
                p.fillRect(cell.rect.adjusted(-self._PAD // 2, 0, self._PAD // 2, 0),
                           QColor(theme.bg_marks_cursor_hex))
            key_c = theme.pick_color_hex if cell.current else theme.accent_hex
            bold = QFont(_font(self._PX))
            bold.setBold(True)
            p.setFont(bold)
            p.setPen(QColor(key_c))
            p.drawText(QRect(cell.rect.x(), cell.rect.y(), self._KEY_W, self._ROW_H),
                       _ALIGN, cell.key)
            p.setFont(_font(self._PX))
            p.setPen(QColor(theme.text_bright_hex if cell.current else theme.fg_dir_hex))
            x = cell.rect.x() + self._KEY_W + self._GAP
            p.drawText(QRect(x, cell.rect.y(), cell.rect.right() + 1 - x, self._ROW_H),
                       _ALIGN, cell.text)
            if cell.value:
                p.setPen(QColor(theme.fg_dim_hex))
                x = cell.rect.x() + cell.value_x
                p.drawText(QRect(x, cell.rect.y(), cell.rect.right() + 1 - x, self._ROW_H),
                           _ALIGN, cell.value)
        if self._more:
            p.setFont(_font(self._PX))
            p.setPen(QColor(theme.fg_dim_hex))
            p.drawText(self._more_rect, _ALIGN, self._more)
        p.setPen(QColor(theme.border_hex))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))


# ── Find panel ────────────────────────────────────────────────────────────────

class _FolderPeek(QWidget):
    """A found folder as tree lists it: its subfolders with their counts, its
    photos and videos with their sizes, and the first few of those under them."""

    _PAD = 16
    _ROW_H = 24
    _PX = 13
    _LISTED = 30     # rows read up front, as the overlay's right pane lists at most
    _THUMBS = 3
    _THUMB_GAP = 8

    def __init__(self):
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._loader = None
        self._title = self._count = ""
        self._rows: list[tuple[str, bool, str]] = []   # name, is a folder, count or size
        self._more = 0
        self._thumbs: dict[Path, QPixmap | None] = {}

    def set_loader(self, loader) -> None:
        self._loader = loader
        loader.thumbnail_ready.connect(self._on_thumb)

    def show_folder(self, path: Path, title: str) -> None:
        try:
            dirs, images = _listing(path)
        except OSError:
            dirs, images = [], []
        entries = _sort_entries(_counted(dirs, settings.browser_sort == "size")
                                + [Entry(f, 0, False) for f in images])
        self._rows = [(e.path.name + "/" if e.is_dir else e.path.name, e.is_dir,
                       str(_image_count(e.path)) if e.is_dir else _file_size(e.path))
                      for e in entries[:self._LISTED]]
        self._more = len(entries) - len(self._rows)
        self._title = title
        self._count = media.counted(images, "photo")
        get = self._loader.get_thumbnail if self._loader else lambda _: None
        shots = [e.path for e in entries if not e.is_dir]
        self._thumbs = {img: get(img) for img in shots[:self._THUMBS]}
        self.update()

    def request_thumbs(self) -> None:
        for path, pixmap in self._thumbs.items():
            if pixmap is None and self._loader:
                self._loader.request_thumbnail(path)

    def _on_thumb(self, path: Path, pixmap: QPixmap) -> None:
        if path in self._thumbs:
            self._thumbs[path] = pixmap
            self.update()

    def _thumb_size(self) -> QSize:
        """A tile for each photo, 4:3, smaller in a short box: the title and a
        row stay above them. None when even that leaves too little."""
        if not self._thumbs:
            return QSize()
        width = (self.width() - 2 * self._PAD - (self._THUMBS - 1) * self._THUMB_GAP) // self._THUMBS
        height = min(width * 3 // 4, self.height() - 2 * self._PAD - 2 * self._ROW_H - 12)
        return QSize(height * 4 // 3, height) if height >= 40 else QSize()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.bg_browser))
        tile = self._thumb_size()
        y = self._PAD
        self._line(p, y, "", self._title, theme.accent_hex, self._count)
        y += self._ROW_H
        # The photos go under the list, which gives up rows to keep them on screen
        room = max(1, (self.height() - self._PAD - (0 if tile.isEmpty() else tile.height() + 12) - y)
                   // self._ROW_H)
        more = self._more
        rows = self._rows
        if len(rows) + bool(more) > room:
            more += len(rows) - (room - 1)
            rows = rows[:room - 1]
        for k, (name, is_dir, right) in enumerate(rows):
            branch = "└── " if k == len(rows) - 1 and not more else "├── "
            self._line(p, y, branch, name, theme.fg_dir_hex if is_dir else FindPanel.IMAGE, right)
            y += self._ROW_H
        if more:
            self._line(p, y, "└── ", f"… {more} more", theme.fg_dim_hex, "")
            y += self._ROW_H
        for i, (path, pixmap) in enumerate(self._thumbs.items() if not tile.isEmpty() else ()):
            rect = QRect(QPoint(self._PAD + i * (tile.width() + self._THUMB_GAP), y + 12), tile)
            p.fillRect(rect, theme.bg_thumb)
            if pixmap is not None and not pixmap.isNull():
                fit = pixmap.size().scaled(rect.size(), Qt.AspectRatioMode.KeepAspectRatio)
                at = QRect(QPoint(0, 0), fit)
                at.moveCenter(rect.center())
                p.drawPixmap(at, pixmap)
            if media.is_video_name(path.name):
                paint_badge(p, rect, media.duration(path))

    def _line(self, p: QPainter, y: int, branch: str, text: str, color: str, right: str) -> None:
        fm = _metrics(self._PX)
        p.setFont(_font(self._PX))
        x = self._PAD
        if branch:
            p.setPen(QColor(theme.fg_dim_hex))
            p.drawText(QRect(x, y, self.width(), self._ROW_H), _ALIGN, branch)
            x += fm.horizontalAdvance(branch)
        right_w = fm.horizontalAdvance(right) + 12 if right else 0
        p.setPen(QColor(color))
        room = self.width() - self._PAD - x - right_w
        p.drawText(QRect(x, y, room, self._ROW_H), _ALIGN,
                   fm.elidedText(text, Qt.TextElideMode.ElideMiddle, room))
        if right:
            p.setPen(QColor(theme.fg_dim_hex))
            p.drawText(QRect(x, y, self.width() - self._PAD - x, self._ROW_H),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, right)


def _file_size(path: Path) -> str:
    try:
        return _size_text(path.stat().st_size)
    except OSError:
        return ""


class FindPanel(QWidget):
    """
    fzf over the window above its thumbnail strip: the matches with the best
    one at the bottom, the count and the prompt under them, and a preview box
    on the right. Display and mouse only: the browser keeps the keys.
    """

    picked = pyqtSignal(int)   # a click on a match, or a wheel step
    opened = pyqtSignal(int)   # a double click

    IMAGE = theme.ref("fg_find_image_hex")  # an image's name; a folder's is the folder color
    _DIR_PART = theme.ref("fg_find_dir_hex")  # the folders a match sits in
    _RULE = theme.ref("rule_find_hex")
    _HDR_H = 36
    _ROW_H = 26
    _INFO_H = 24
    _LINE_H = 22             # the prompt, as tall as the browsers' bottom line
    _PX = 14
    _SHARE = 0.56            # of the width, for the matches

    def __init__(self, loader=None):
        super().__init__()
        self.hide()
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._root = Path("/")
        self._hits: list = []
        self._hit = 0
        self._first = 0          # the match on the bottom row
        self._wheel = 0          # a notch's worth not stepped yet
        self._query = ""
        self._count = self._total = 0
        self._searching = False
        self._dirs_only = False
        self._image = _Preview()
        self._folder = _FolderPeek()
        self._side = QStackedWidget(self)
        self._side.addWidget(self._image)
        self._side.addWidget(self._folder)
        self._shown: Path | None = None   # what the preview box shows
        self._full = False                # it shows the full decode, which a thumbnail must not replace
        self._loader = loader
        self._thumb_timer = self._rest_timer(80, self._request_thumb)
        self._full_timer = self._rest_timer(250, self._request_full)
        if loader is not None:
            self._folder.set_loader(loader)
            loader.thumbnail_ready.connect(self._on_thumb)
            loader.full_ready.connect(self._on_full)

    def _rest_timer(self, msecs: int, slot) -> QTimer:
        # Held keys would queue a decode per match passed; ask once the cursor rests
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(msecs)
        timer.timeout.connect(slot)
        return timer

    # ── public ────────────────────────────────────────────────────────────────

    def show_over(self, win: QWidget) -> None:
        if self.parentWidget() is not win:
            if self.parentWidget() is not None:
                self.parentWidget().removeEventFilter(self)
            self.setParent(win)
            win.installEventFilter(self)
        self._fit()
        self.show()
        self.raise_()

    def set_results(self, root: Path, hits: list, hit: int, query: str, count: int,
                    total: int, searching: bool, dirs_only: bool) -> None:
        self._root, self._hits, self._query = root, hits, query
        self._count, self._total = count, total
        self._searching, self._dirs_only = searching, dirs_only
        self.set_hit(hit)

    def set_hit(self, hit: int) -> None:
        self._hit = hit
        rows = self.rows()
        if hit < self._first:
            self._first = hit
        elif hit >= self._first + rows:
            self._first = hit - rows + 1
        self._first = max(0, min(self._first, len(self._hits) - rows))
        self._preview()
        self.update()

    def rows(self) -> int:
        """Matches with room on screen: a page for PgUp and PgDn."""
        return max(1, (self._list_bottom() - self._HDR_H - 4) // self._ROW_H)

    # ── geometry ──────────────────────────────────────────────────────────────

    def eventFilter(self, obj, event) -> bool:
        if obj is self.parentWidget() and event.type() == QEvent.Type.Resize and self.isVisible():
            self._fit()
        return False

    def _fit(self) -> None:
        win = self.parentWidget()
        bottom = win.height()
        strip = getattr(win, "thumb_bar", None)
        if strip is not None and strip.isVisible():
            bottom = strip.mapTo(win, QPoint(0, 0)).y()
        self.setGeometry(0, 0, win.width(), bottom)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._side.setGeometry(self._box().adjusted(3, 3, -3, -3))
        self.set_hit(self._hit)   # the page is another size

    def _list_width(self) -> int:
        return int(self.width() * self._SHARE)

    def _list_bottom(self) -> int:
        """Where the bottom row of matches ends: the count line comes next."""
        return self.height() - self._LINE_H - self._INFO_H

    def _box(self) -> QRect:
        left = self._list_width() + 6
        top = self._HDR_H + 10
        return QRect(left, top, self.width() - left - 12, self.height() - self._LINE_H - 10 - top)

    # ── preview ───────────────────────────────────────────────────────────────

    def _preview(self) -> None:
        hit = self._hits[self._hit] if self._hits else None
        path = self._root / hit.path if hit is not None else None
        if path == self._shown:
            return
        self._shown, self._full = path, False
        self._thumb_timer.stop()
        self._full_timer.stop()
        if hit is None:
            self._side.hide()
            return
        self._side.show()
        if hit.is_dir:
            self._folder.show_folder(path, hit.path + "/")
            self._side.setCurrentWidget(self._folder)
            self._thumb_timer.start()
            return
        try:
            st = path.stat()
            info = "  ·  ".join(filter(None, (
                _size_text(st.st_size), _pixel_size(path, st.st_mtime_ns, st.st_size))))
        except OSError:
            info = ""
        full = thumb = None
        if self._loader is not None:
            full = self._loader.get_full(path)
            thumb = self._loader.get_thumbnail(path) if full is None else None
        self._full = full is not None
        self._image.show_image(path, info, full if full is not None else thumb)
        self._side.setCurrentWidget(self._image)
        if self._loader is not None and full is None:
            if thumb is None:
                self._thumb_timer.start()
            self._full_timer.start()

    def _request_thumb(self) -> None:
        if self._side.currentWidget() is self._folder:
            self._folder.request_thumbs()
        elif self._shown is not None:
            self._loader.request_thumbnail(self._shown)

    def _request_full(self) -> None:
        if self._shown is not None:
            self._loader.request_full(self._shown)

    def _on_thumb(self, path: Path, pixmap: QPixmap) -> None:
        if (path == self._shown and not self._full
                and self._side.currentWidget() is self._image):
            self._image.set_pixmap(pixmap)

    def _on_full(self, path: Path, pixmap: QPixmap) -> None:
        if path == self._shown and self._side.currentWidget() is self._image:
            self._full = True
            self._image.set_pixmap(pixmap)

    # ── mouse ─────────────────────────────────────────────────────────────────

    def _index_at(self, pos: QPoint) -> int | None:
        bottom = self._list_bottom()
        top = bottom - self.rows() * self._ROW_H
        if not (0 <= pos.x() < self._list_width() and top <= pos.y() < bottom):
            return None
        i = self._first + (bottom - 1 - pos.y()) // self._ROW_H
        return i if i < len(self._hits) else None

    def mousePressEvent(self, event) -> None:
        i = self._index_at(event.position().toPoint())
        if i is not None:
            self.picked.emit(i)

    def mouseDoubleClickEvent(self, event) -> None:
        i = self._index_at(event.position().toPoint())
        if i is not None:
            self.opened.emit(i)

    def wheelEvent(self, event) -> None:
        # A touchpad or a free-spinning wheel sends a notch in parts. Up the
        # screen is down the ranking.
        self._wheel += event.angleDelta().y()
        steps = int(self._wheel / 120)   # toward zero, so both ways step alike
        self._wheel -= steps * 120
        if steps and self._hits:
            self.picked.emit(max(0, min(self._hit + steps, len(self._hits) - 1)))

    # ── painting ──────────────────────────────────────────────────────────────

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.bg_browser))
        self._paint_header(p)
        width, bottom = self._list_width(), self._list_bottom()
        for k in range(self.rows()):
            i = self._first + k
            if i >= len(self._hits):
                break
            self._paint_hit(p, self._hits[i], bottom - (k + 1) * self._ROW_H, width, i == self._hit)
        self._paint_count(p, bottom, width)
        self._paint_prompt(p)
        if self._hits:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(QColor(self._RULE))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(self._box()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)

    def _paint_header(self, p: QPainter) -> None:
        p.fillRect(0, 0, self.width(), self._HDR_H, QColor(theme.bg_header))
        p.fillRect(0, self._HDR_H - 1, self.width(), 1, QColor(theme.border_hex))
        title = QFont(_font(11))
        title.setWeight(QFont.Weight.Black)
        title.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2)
        p.setFont(title)
        p.setPen(QColor(theme.accent_hex))
        rect = QRect(12, 0, self.width() - 24, self._HDR_H)
        p.drawText(rect, _ALIGN, "FIND")
        x = 12 + QFontMetrics(title).horizontalAdvance("FIND") + 12
        what = "folders below" if self._dirs_only else "folders, photos and videos below"
        for text, color in ((paths.tilde(self._root), theme.fg_dim_hex), (what, theme.fg_find_what_hex)):
            p.setFont(_font(13))
            p.setPen(QColor(color))
            text = _metrics(13).elidedText(text, Qt.TextElideMode.ElideLeft, self.width() - 12 - x)
            p.drawText(QRect(x, 0, self.width() - 12 - x, self._HDR_H), _ALIGN, text)
            x += _metrics(13).horizontalAdvance(text) + 20

    def _paint_hit(self, p: QPainter, hit, y: int, width: int, selected: bool) -> None:
        if selected:
            p.fillRect(0, y, width, self._ROW_H, QColor(theme.bg_cursor_3p))
            p.fillRect(0, y, 3, self._ROW_H, theme.accent)
        fm = _metrics(self._PX)
        p.setFont(_font(self._PX))
        x = 16
        for part, color in self._segments(hit, width - 8 - x):
            p.setPen(QColor(color))
            p.drawText(QRect(x, y, fm.horizontalAdvance(part) + 1, self._ROW_H), _ALIGN, part)
            x += fm.horizontalAdvance(part)

    def _segments(self, hit, room: int) -> list[tuple[str, str]]:
        """The path in runs of one color: its folders dim, its name bright, the
        matched letters lit. Cut from the left to fit, so the name stays."""
        full = hit.path + "/" if hit.is_dir else hit.path
        text = _metrics(self._PX).elidedText(full, Qt.TextElideMode.ElideLeft, room)
        shift = len(full) - len(text)   # a cut path starts with "…" in place of shift + 1 letters
        lit = {i - shift for i in hit.marks if i - shift >= (1 if shift else 0)}
        name_at = hit.path.rfind("/") + 1 - shift
        name_c = theme.fg_dir_hex if hit.is_dir else self.IMAGE

        def color(i: int) -> str:
            return theme.accent_hex if i in lit else (self._DIR_PART if i < name_at else name_c)

        runs, start = [], 0
        for i in range(1, len(text) + 1):
            if i == len(text) or color(i) != color(start):
                runs.append((text[start:i], color(start)))
                start = i
        return runs

    def _paint_count(self, p: QPainter, y: int, width: int) -> None:
        text = f"{self._count:,}/{self._total:,}" + ("  searching…" if self._searching else "")
        p.setFont(_font(12))
        p.setPen(QColor(theme.fg_dim_hex))
        p.drawText(QRect(16, y, width, self._INFO_H), _ALIGN, text)
        x = 16 + _metrics(12).horizontalAdvance(text) + 12
        if x < width - 12:
            p.fillRect(x, y + self._INFO_H // 2, width - 12 - x, 1, QColor(self._RULE))

    def _paint_prompt(self, p: QPainter) -> None:
        y = self.height() - self._LINE_H
        p.fillRect(0, y, self.width(), self._LINE_H, QColor(theme.bg_header))
        p.fillRect(0, y, self.width(), 1, QColor(theme.border_hex))
        bold = QFont(_font(13))
        bold.setBold(True)
        p.setFont(bold)
        p.setPen(QColor(theme.accent_hex))
        p.drawText(QRect(12, y + 1, 20, self._LINE_H - 1), _ALIGN, ">")
        fm = _metrics(13)
        room = self.width() - 30 - 24
        query = fm.elidedText(self._query, Qt.TextElideMode.ElideLeft, room)
        p.setFont(_font(13))
        p.setPen(QColor(theme.text_hex))
        p.drawText(QRect(30, y + 1, room, self._LINE_H - 1), _ALIGN, query)
        x = 30 + fm.horizontalAdvance(query) + 1
        p.fillRect(x, y + 5, fm.horizontalAdvance("x"), self._LINE_H - 9, theme.accent)


# ── Browser base ──────────────────────────────────────────────────────────────

class _PathLabel(_Elided):
    """The folder in the header, home as ~, cut from the left so the folder
    it ends in stays in view. The tooltip has the whole path."""

    def __init__(self):
        super().__init__(mode=Qt.TextElideMode.ElideLeft)

    def set_path(self, path: Path) -> None:
        self.setText(paths.tilde(path))
        self.setToolTip(self.text())


# fzf's keys. The best match sits at the bottom, so down the screen is up the ranking.
_FIND_STEPS = {Qt.Key.Key_J: -1, Qt.Key.Key_N: -1, Qt.Key.Key_K: 1, Qt.Key.Key_P: 1}   # with Ctrl
_FIND_ARROWS = {Qt.Key.Key_Down: -1, Qt.Key.Key_Up: 1}
_FIND_PAGES = {Qt.Key.Key_PageDown: -1, Qt.Key.Key_PageUp: 1}
_RELIST_MS = 300     # a burst of changes on disk is listed once
_WATCH_MAX = 256     # subfolders watched for their counts

class _BrowserBase(QWidget):
    """
    State, keys, the header, the bottom line and the key popup shared by
    both browsers. Subclasses build the body between header and bottom line,
    and render it.

    Key bindings:
      j / k    move cursor down / up
      gg / G   first / last entry
      h        go to parent directory
      l        enter directory, or open the hovered photo or video
      H / L    back / forward through visited directories
      gj / gk  next / previous folder beside this one, as ranger's ] and [
      o{c}     sort by n name, m mtime, s size, e extension (capital: reversed), r reverse
      Enter    as l, as in ranger; in pick mode, pick the folder here
      ⇧Enter   open the folder here with every folder below it (pick mode: pick it)
      E        open the hovered folder that way (pick mode: pick it)
      m{c}     set mark, '{c} jump to mark, '' previous dir, gh home
      um{c}    delete mark
      n        new directory
      A / F2   rename the hovered photo or video
      f        filter this folder by name
      /        find folders, photos and videos below this folder
      Esc / q  emit dismissed
    """

    directory_selected = pyqtSignal(Path)
    tree_selected = pyqtSignal(Path)        # open with every folder below it
    destination_picked = pyqtSignal(Path)
    dismissed = pyqtSignal()
    sort_changed = pyqtSignal()
    image_hovered = pyqtSignal(Path)        # the cursor landed on it: a key, a relist or a find
    rename_requested = pyqtSignal(Path)     # Shift+A or F2 on the hovered entry

    _BG   = theme.ref("bg_browser")
    _HDR  = theme.ref("bg_header")
    _BORD = theme.ref("border_hex")
    _PICK = theme.ref("pick_color_hex")
    _DIR  = theme.ref("fg_dir_hex")
    _DIM  = theme.ref("fg_dim_hex")

    _PAD = 10       # side margin of the header, the bottom line and the popup
    _HDR_GAP = 8
    _FOOT_H = 22    # the bottom line: the key hints, or a prompt being typed
    _HINTS = ""
    _POPUP_SPAN = False   # the key popup is at least as wide as the browser

    _MARK_TITLES = {
        'm': "SET MARK  —  press any letter or digit",
        "'": "JUMP TO MARK  —  press its key, ' = prev",
        'um': "DELETE MARK  —  press its key",
    }
    _KEY_MENUS = {
        'g': ("GO TO", (("g", "first entry"), ("h", "home folder"),
                        ("j", "next folder beside"), ("k", "previous folder beside"))),
        'u': ("UNSET", (("m", "delete a mark"),)),
    }

    def __init__(self, mode: str = "open", parent=None):
        super().__init__(parent)
        self._mode = mode
        self._panel: int | None = None   # the one panel an open goes to, shown in the header
        self._current = Path.home()
        self._entries: list[Entry] = []
        self._times: dict[Path, float | None] = {}   # read once a scan, for the sort and the dates
        self._filtered: list[int] = []
        self._cursor = 0
        self._filter_text = ""
        self._filtering = False
        self._pending_key: str | None = None
        self._naming = False
        self._new_name = ""
        self._finding = False
        self._search: Search | None = None
        self._hits = []
        self._hit = 0
        self._loader = None
        self._find_panel: FindPanel | None = None
        self._finder = Finder(self)
        self._finder.grew.connect(self._found_more)
        self._finder.finished.connect(self._found_more)
        self._find_timer = QTimer(self)
        self._find_timer.setSingleShot(True)
        self._find_timer.setInterval(80)   # a walk streams faster than it is worth redrawing
        self._find_timer.timeout.connect(lambda: self._show_found(keep=True))
        self._watch: QFileSystemWatcher | None = None   # made while shown: each holds an inotify fd
        self._relist_timer = QTimer(self)
        self._relist_timer.setSingleShot(True)
        self._relist_timer.setInterval(_RELIST_MS)
        self._relist_timer.timeout.connect(self._relist_changed)
        self._keys = {
            Qt.Key.Key_J: lambda: self._move_cursor(1),
            Qt.Key.Key_Down: lambda: self._move_cursor(1),
            Qt.Key.Key_K: lambda: self._move_cursor(-1),
            Qt.Key.Key_Up: lambda: self._move_cursor(-1),
            Qt.Key.Key_H: self._go_parent,
            Qt.Key.Key_L: self._enter_dir,
            Qt.Key.Key_Return: self._enter,
            Qt.Key.Key_Enter: self._enter,
            Qt.Key.Key_O: lambda: self._set_pending('o'),
            Qt.Key.Key_Escape: self.dismissed.emit,
            Qt.Key.Key_Q: self.dismissed.emit,
            Qt.Key.Key_G: lambda: self._set_pending('g'),
            Qt.Key.Key_M: lambda: self._set_pending('m'),
            Qt.Key.Key_Apostrophe: lambda: self._set_pending("'"),
            Qt.Key.Key_U: lambda: self._set_pending('u'),
            Qt.Key.Key_N: self._start_new_dir,
            Qt.Key.Key_F: self._start_filter,
            Qt.Key.Key_Slash: self._start_find,
            Qt.Key.Key_F2: self._ask_rename,
        }
        self._shift_keys = {
            Qt.Key.Key_G: lambda: self._cursor_to(len(self._filtered) - 1),
            Qt.Key.Key_H: lambda: self._history_step(-1),
            Qt.Key.Key_L: lambda: self._history_step(1),
            Qt.Key.Key_Return: self._select_current_tree,
            Qt.Key.Key_Enter: self._select_current_tree,
            Qt.Key.Key_E: self._select_tree,
            Qt.Key.Key_A: self._ask_rename,
        }
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        theme.style(self, lambda: f"background:{self._BG};")
        self._build_ui()
        self._navigate(Path.home())

    # ── public ────────────────────────────────────────────────────────────────

    def set_mode(self, mode: str, panel: int | None = None) -> None:
        if self._finding:
            self._end_find()   # pick mode finds folders only
        changed = mode != self._mode
        self._mode = mode
        self._panel = panel
        self._update_header()
        if changed:   # pick mode lists folders only
            entry = self._hovered()
            self._scan()
            if entry:
                self._hover(entry.path)
            self._render()

    def set_directory(self, path: Path) -> None:
        if not path.is_dir():
            return
        # The same folder on screen is a relist, as after a hidden toggle. A
        # browser pointed at it before it opens starts fresh at the top.
        if path == self._current and self.isVisible():
            self.relist()
        else:
            self._navigate(path)

    def follow(self, path: Path) -> None:
        """Hover the image at path, stepping into its folder first. The step is
        no visit: H / L and '' pass it by. A kept filter holds the folder."""
        global _PREV_DIR
        if path.parent != self._current:
            if self._filter_text:
                return
            prev = _PREV_DIR
            self._navigate(path.parent, record=False)
            _PREV_DIR = prev
        if self._filtered and self._entries[self._filtered[self._cursor]].path == path:
            return
        old = self._cursor
        self._hover(path)
        if self._cursor != old:
            self._cursor_moved()

    def relist(self) -> None:
        """
        List the folder again, the cursor kept on its entry, or beside it when
        that went. The filter, an open prompt and a find stay up.
        """
        here = self._current
        while not here.is_dir() and here.parent != here:
            here = here.parent
        if here != self._current:
            self._navigate(here)
            return
        old = self._cursor
        entry = self._entries[self._filtered[old]].path if self._filtered else None
        self._scan()
        if entry is not None:
            self._hover(entry)
        view = self._list_pane().view()
        self._render()
        if view[1] == -1:
            self._list_pane().restore_view(view)   # scrolled by hand: it stays put
        index = self._finder.index
        if index is not None and (index.hidden, index.videos) != (settings.show_hidden, settings.show_videos):
            if self._finding:
                self._open_find(self._search.query)
            else:
                self._finder.stop()   # a walk still running would mix the two settings
        self._update_watch()

    def renamed(self, old: Path, new: Path) -> None:
        """A photo took a new name. A browser up in its folder lists it again,
        the cursor going with it."""
        if self.isHidden() or old.parent != self._current:
            return
        on = self._hovered()
        self.relist()
        if on is not None and on.path == old:
            self._hover(new)
            self._render()

    def restyle(self) -> None:
        self._update_header()
        self._render()
        if self._finding:
            self._show_found(keep=True)

    def stop_walk(self) -> None:
        """A walk still running when the interpreter tears down aborts the process."""
        self._finder.stop()
        self._finder.wait(5000)

    def owns_next_key(self) -> bool:
        """A pending key, the filter, the finder or the name prompt waits for the next key."""
        return self._pending_key is not None or self._filtering or self._naming or self._finding

    def resort(self) -> None:
        """Re-order the list in the current sort, the cursor kept on its entry."""
        entry = self._entries[self._filtered[self._cursor]] if self._filtered else None
        self._entries = _sort_entries(self._entries, self._times)
        self._apply_filter()
        if entry:
            self._hover(entry.path)
        self._update_header()
        self._render()

    # ── subclass hooks ────────────────────────────────────────────────────────

    def _build_body(self) -> QWidget:
        raise NotImplementedError

    def _leading_entries(self) -> list[Entry]:
        return []

    def _render(self) -> None:
        """Redraw everything after the folder or the theme changed."""
        raise NotImplementedError

    def _render_list(self) -> None:
        """Redraw the cursor list after the filter changed."""
        self._render()

    def _cursor_moved(self) -> None:
        raise NotImplementedError

    def _list_pane(self) -> _FolderList:
        """The list the cursor moves in."""
        raise NotImplementedError

    def set_loader(self, loader) -> None:
        """The window's loader, for the find panel's preview."""
        self._loader = loader

    # ── UI construction ───────────────────────────────────────────────────────

    def _bar(self, height: int) -> tuple[QWidget, QHBoxLayout]:
        bar = QWidget()
        bar.setFixedHeight(height)
        theme.style(bar, lambda: f"background:{self._HDR};border-bottom:1px solid {self._BORD};")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(self._PAD, 0, self._PAD, 0)
        return bar, lay

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr, hl = self._bar(36)
        hl.setSpacing(self._HDR_GAP)
        self._mode_lbl = QLabel()
        self._path_lbl = _PathLabel()
        theme.style(self._path_lbl, lambda: f"color:{self._DIM};font:13px 'JetBrains Mono';")
        self._sort_lbl = QLabel()
        hl.addWidget(self._mode_lbl)
        hl.addWidget(self._path_lbl, 1)
        hl.addWidget(self._sort_lbl)

        # Floats over the window once shown, so it can be wider than the sidebar
        self._popup = KeyPopup(self)

        # The bottom line shows the key hints, or a prompt being typed, as
        # ranger's console does. One height for both, so the list never moves.
        self._hints = _Elided(self._HINTS)
        theme.style(self._hints, lambda: (
            f"color:{theme.fg_console_hint_hex};font:10px 'JetBrains Mono';padding:0 {self._PAD}px;"
            f"background:{self._HDR};border-top:1px solid {self._BORD};"
        ))
        self._fbar, self._ftxt, _ = self._console(":filter")
        self._nbar, self._ntxt, self._nerr = self._console(":mkdir")
        theme.style(self._nerr, lambda: (
            f"color:{theme.error_hex};font:12px 'JetBrains Mono';background:transparent;"))
        self._foot = QStackedWidget()
        self._foot.setFixedHeight(self._FOOT_H)
        for line in (self._hints, self._fbar, self._nbar):
            self._foot.addWidget(line)

        self._hdr = hdr
        root.addWidget(hdr)
        root.addWidget(self._build_body(), 1)
        root.addWidget(self._foot)
        self._update_header()

    def _console(self, prompt: str) -> tuple[QWidget, _Elided, QLabel]:
        """A bottom line to type into: the prompt, the text, a note on the right."""
        line = QWidget()
        line.setObjectName("console")
        theme.style(line, lambda: (
            f"#console {{ background:{self._HDR}; border-top:1px solid {self._BORD}; }}"))
        lay = QHBoxLayout(line)
        lay.setContentsMargins(self._PAD, 1, self._PAD, 0)
        lay.setSpacing(8)
        label = QLabel(prompt)
        theme.style(label, lambda: (
            f"color:{theme.accent_hex};font:bold 13px 'JetBrains Mono';background:transparent;"))
        text = _Elided(mode=Qt.TextElideMode.ElideLeft)
        theme.style(text, lambda: (
            f"color:{theme.text_hex};font:13px 'JetBrains Mono';background:transparent;"))
        note = QLabel("")
        note.setStyleSheet("background:transparent;")
        lay.addWidget(label)
        lay.addWidget(text, 1)
        lay.addWidget(note)
        return line, text, note

    def _show_line(self, line: QWidget | None = None) -> None:
        """Put a prompt on the bottom line, or the key hints back."""
        self._foot.setCurrentWidget(line or self._hints)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_watch()

    def hideEvent(self, event) -> None:
        self._popup.hide()   # it lives on the window, not inside the browser
        super().hideEvent(event)
        if not event.spontaneous():
            if self._finding:
                self._end_find()
            self._finder.stop()
            self._relist_timer.stop()
            if self._watch is not None:
                self._watch.blockSignals(True)
                self._watch.deleteLater()
                self._watch = None

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._popup.isVisible() and self._pending_key is not None:
            self._show_pending()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        # A click away drops a waiting key, or its popup would stay over the
        # panels; switching to another window and back keeps it, as in ranger
        if self._pending_key is not None and event.reason() not in (
                Qt.FocusReason.PopupFocusReason, Qt.FocusReason.ActiveWindowFocusReason):
            self._pending_key = None
            self._popup.hide()

    def _update_header(self) -> None:
        accent = self._PICK if self._mode == "pick" else theme.accent_hex
        text = "PICK DESTINATION" if self._mode == "pick" else "BROWSE"
        if self._panel is not None:
            text += f"  →  PANEL {self._panel}"
        self._mode_lbl.setText(text)
        self._mode_lbl.setStyleSheet(
            f"color:{accent};font:900 11px 'JetBrains Mono';letter-spacing:2px;"
        )
        self._path_lbl.set_path(self._current)
        sort = _SORT_NAMES.get((settings.browser_sort, settings.browser_sort_reverse), "")
        self._sort_lbl.setText(sort)
        self._sort_lbl.setStyleSheet(f"color:{theme.accent_hex};font:11px 'JetBrains Mono';")
        self._sort_lbl.setVisible(bool(sort))

    # ── live relist ───────────────────────────────────────────────────────────

    def _watched(self) -> set[Path]:
        """The folder, and the ones listed in it for their counts."""
        dirs = [e.path for e in self._entries if e.is_dir and e.count != -1]
        return {self._current, *dirs[:_WATCH_MAX]}

    def _update_watch(self) -> None:
        if not settings.live_refresh or not self.isVisible():
            return
        if self._watch is None:
            self._watch = QFileSystemWatcher(self)
            self._watch.directoryChanged.connect(self._folder_changed)
            self._watch.fileChanged.connect(self._file_changed)
        want = {str(p) for p in self._watched()}
        have = {*self._watch.directories(), *self._watch.files()}
        if have - want:
            self._watch.removePaths(sorted(have - want))
        if want - have:
            self._watch.addPaths(sorted(want - have))

    def _folder_changed(self, _path: str) -> None:
        if not self._relist_timer.isActive():
            self._relist_timer.start()

    def _file_changed(self, _path: str) -> None:
        self._relist_timer.start()   # restarted per write, so a rewrite is read once it is done

    def _relist_changed(self) -> None:
        if self.isVisible():
            shown = self._hovered_image()
            self.relist()
            self._report_hover(shown)

    # ── directory scanning ────────────────────────────────────────────────────

    def _navigate(self, path: Path, record: bool = True) -> None:
        global _PREV_DIR
        if path != self._current:
            _PREV_DIR = self._current
            if record:
                # The folder left counts once it was on screen; a browser
                # pointed somewhere before it opens never showed its old one.
                if self.isVisible():
                    _HISTORY.add(self._current)
                _HISTORY.add(path)
        came_from = self._current
        self._current = path
        self._filter_text = ""
        self._filtering = False
        self._pending_key = None
        self._naming = False
        self._finding = False
        self._search = None
        self._hits = []
        self._find_timer.stop()
        self._show_line()
        self._popup.hide()
        if self._find_panel is not None:
            self._find_panel.hide()
        self._ftxt.setText("")
        self._cursor = 0
        self._path_lbl.set_path(path)
        self._scan()
        if came_from != path and came_from.parent == path:
            self._hover(came_from)
        self._render()
        self._update_watch()

    def _scan(self) -> None:
        entries = self._leading_entries()
        try:
            dirs, images = _listing(self._current)
        except OSError:
            dirs, images = [], []
        entries += [Entry(d, _image_count(d)) for d in dirs]
        if self._mode == "open":
            entries += [Entry(f, 0, is_dir=False) for f in images]
        self._times = {e.path: _entry_time(e) for e in entries if e.count != -1}
        self._entries = _sort_entries(entries, self._times)
        self._apply_filter()

    def _apply_filter(self) -> None:
        ft = self._filter_text.lower()
        if ft:
            self._filtered = [
                i for i, e in enumerate(self._entries)
                if e.count == -1 or ft in e.path.name.lower()
            ]
        else:
            self._filtered = list(range(len(self._entries)))
        self._cursor = max(0, min(self._cursor, len(self._filtered) - 1))

    def _hover(self, path: Path) -> None:
        for disp_i, entry_i in enumerate(self._filtered):
            if self._entries[entry_i].path == path:
                self._cursor = disp_i
                return

    def _hovered(self) -> Entry | None:
        return self._entries[self._filtered[self._cursor]] if self._filtered else None

    def _hovered_image(self) -> Path | None:
        """The image row under the cursor; none while the find panel is up."""
        if self._finding or not self._filtered:
            return None
        entry = self._entries[self._filtered[self._cursor]]
        return None if entry.is_dir else entry.path

    def _report_hover(self, before: Path | None) -> None:
        path = self._hovered_image()
        if path is not None and path != before:
            self.image_hovered.emit(path)

    @staticmethod
    def _row(entry: Entry, time: float | None = None) -> _Row:
        if not entry.is_dir:
            return _Row(entry.path.name, kind="file", time=time)
        if entry.count == -1:
            return _Row("../", kind="up")
        return _Row(entry.path.name + "/", entry.count, time=time)

    def _dated_rows(self) -> list[_Row]:
        """The filtered rows, dated by the times the scan read."""
        entries = [self._entries[i] for i in self._filtered]
        return [self._row(e, self._times.get(e.path)) for e in entries]

    # ── key handling ──────────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:
        shown = self._hovered_image()
        self._key(event)
        self._report_hover(shown)

    def _key(self, event: QKeyEvent) -> None:
        key = event.key()

        # A z chord armed in the main window owns the next key — otherwise zm
        # would be eaten here as "set mark" and leave the browser waiting.
        win = self.window()
        if (getattr(win, "_chord_prefix", None) and not self._filtering
                and not self._naming and not self._finding):
            win.keyPressEvent(event)
        elif self._pending_key is not None:
            if key not in MODIFIER_KEYS:
                self._resolve_pending(key, event.text())
        elif self._naming:
            self._naming_key(key, event.text())
        elif self._finding:
            self._find_key(event)
        elif self._filtering:
            self._filter_key(key, event.text())
        elif event.modifiers() & Qt.KeyboardModifier.ControlModifier and key in (
                Qt.Key.Key_H, Qt.Key.Key_J, Qt.Key.Key_K, Qt.Key.Key_L):
            event.ignore()   # the window's: hidden files on h, pane focus on the rest
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            pass   # kept, or the window would cycle the panels behind the browser
        elif key == Qt.Key.Key_U and event.modifiers() & (
                Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier):
            event.ignore()   # the window's: undo, or clear every selection
        elif event.modifiers() & Qt.KeyboardModifier.ControlModifier and (
                key in self._keys or key in self._shift_keys):
            pass   # no bare key: Ctrl+N after a find must not open mkdir, nor Ctrl+Shift+E a tree
        elif event.modifiers() & Qt.KeyboardModifier.ShiftModifier and key in self._shift_keys:
            self._shift_keys[key]()
        elif key in self._keys:
            self._keys[key]()
        else:
            super().keyPressEvent(event)   # x, s and friends reach the window

    def _naming_key(self, key: int, text: str) -> None:
        if key == Qt.Key.Key_Escape:
            self._cancel_new_dir()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._create_dir()
        elif key == Qt.Key.Key_Backspace:
            self._set_new_name(self._new_name[:-1])
        elif text and text.isprintable():
            self._set_new_name(self._new_name + text)

    def _filter_key(self, key: int, text: str) -> None:
        if key == Qt.Key.Key_Escape:
            self._filter_text = ""
            self._filtering = False
            self._show_line()
            self._refilter()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._filtering = False
            self._show_line()
        elif key == Qt.Key.Key_Backspace:
            self._set_filter(self._filter_text[:-1])
        elif text and text.isprintable():
            self._set_filter(self._filter_text + text)

    def _start_filter(self) -> None:
        self._filtering = True
        self._filter_text = ""
        self._ftxt.setText("")
        self._show_line(self._fbar)

    def _set_filter(self, text: str) -> None:
        self._filter_text = text
        self._ftxt.setText(text)
        self._refilter()

    def _refilter(self) -> None:
        self._apply_filter()
        self._render_list()

    # ── find ──────────────────────────────────────────────────────────────────

    def _find_key(self, event: QKeyEvent) -> None:
        key, text, mods = event.key(), event.text(), event.modifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            # Only Ctrl+H goes on, to show hidden files and find again. The
            # window would take any other Ctrl key as a bare one on the photo.
            if key in _FIND_STEPS:
                self._move_hit(_FIND_STEPS[key])
            elif key == Qt.Key.Key_W:   # the last word, as a shell's Ctrl+W
                query = self._search.query.rstrip()
                self._set_find(query[:query.rfind(" ") + 1])
            elif key == Qt.Key.Key_H and not mods & Qt.KeyboardModifier.ShiftModifier:
                event.ignore()
        elif key == Qt.Key.Key_Escape:
            self._end_find()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._open_hit()
        elif key in _FIND_ARROWS:
            self._move_hit(_FIND_ARROWS[key])
        elif key in _FIND_PAGES:
            self._move_hit(_FIND_PAGES[key] * self._find_panel.rows())
        elif key == Qt.Key.Key_Backspace:
            if self._search.query:
                self._set_find(self._search.query[:-1])
            else:
                self._end_find()
        elif text and text.isprintable():
            self._set_find(self._search.query + text)

    def _start_find(self) -> None:
        self._open_find("")

    def _open_find(self, query: str) -> None:
        self._finding = True
        index = self._finder.open(self._current, settings.show_hidden)
        self._search = Search(index, dirs_only=self._mode != "open")
        if self._find_panel is None:
            self._find_panel = FindPanel(self._loader)
            self._find_panel.picked.connect(lambda i: self._move_hit(i - self._hit))
            self._find_panel.opened.connect(self._open_found)
        self._find_panel.show_over(self.window())
        self._set_find(query)

    def _set_find(self, query: str) -> None:
        self._search.set_query(query)
        self._show_found()

    def _found_more(self) -> None:
        if not self._finding:
            return
        index = self._finder.index
        if index is not None and index is not self._search.index:
            # A walk again replaced the index: the same query over what is there now
            query = self._search.query
            self._search = Search(index, dirs_only=self._search.dirs_only)
            self._search.set_query(query)
        if self._finder.searching:
            if not self._find_timer.isActive():
                self._find_timer.start()
        else:
            self._find_timer.stop()
            self._show_found(keep=True)

    def _show_found(self, keep: bool = False) -> None:
        """Keep holds the cursor on its hit while the walk adds more."""
        if not self._finding:
            return
        held = self._hits[self._hit].path if keep and self._hits else None
        self._search.sync()
        self._hits = self._search.top()
        self._hit = next((i for i, h in enumerate(self._hits) if h.path == held), 0)
        index, dirs_only = self._search.index, self._search.dirs_only
        self._find_panel.set_results(
            self._current, self._hits, self._hit, self._search.query, self._search.count,
            sum(index.dirs) if dirs_only else len(index), self._finder.searching, dirs_only)

    def _move_hit(self, step: int) -> None:
        hit = max(0, min(self._hit + step, len(self._hits) - 1))
        if self._hits and hit != self._hit:
            self._hit = hit
            self._find_panel.set_hit(hit)

    def _open_found(self, hit: int) -> None:
        self._move_hit(hit - self._hit)
        self._open_hit()

    def _open_hit(self) -> None:
        if not self._hits:
            return
        hit = self._hits[self._hit]
        path = self._current / hit.path
        if not path.exists():
            return   # gone since the walk
        if hit.is_dir:
            self._navigate(path)
        else:
            self._end_find()
            self.directory_selected.emit(path)

    def _end_find(self) -> None:
        self._finding = False
        self._search = None
        self._hits = []
        self._find_timer.stop()
        if self._find_panel is not None:
            self._find_panel.hide()

    def _move_cursor(self, step: int) -> None:
        self._cursor_to(self._cursor + step)

    def _cursor_to(self, index: int) -> None:
        if not self._filtered:
            return
        old = self._cursor
        self._cursor = max(0, min(index, len(self._filtered) - 1))
        if self._cursor != old:
            self._cursor_moved()

    def _go_parent(self) -> None:
        if self._current.parent != self._current:
            self._navigate(self._current.parent)

    def _enter_dir(self) -> None:
        entry = self._hovered()
        if entry is None:
            return
        if entry.is_dir:
            self._navigate(entry.path)
        else:
            self.directory_selected.emit(entry.path)

    def _step_sibling(self, step: int) -> None:
        if self._current.parent == self._current:
            return
        dirs = _beside(self._current)
        if self._current in dirs:   # a hidden one is not while hidden files are not shown
            i = dirs.index(self._current) + step
            if 0 <= i < len(dirs):
                self._navigate(dirs[i])

    def _history_step(self, step: int) -> None:
        target = _HISTORY.step(self._current, step)
        if target:
            self._navigate(target, record=False)

    # ── marks and two-key sequences ───────────────────────────────────────────

    def _set_pending(self, pk: str) -> None:
        self._pending_key = pk
        self._show_pending()

    def _show_pending(self) -> None:
        """The popup for the waiting key: the marks, or what the next key does."""
        pk = self._pending_key
        win = self.window()
        popup = self._popup
        if popup.parentWidget() is not win:
            popup.setParent(win)
        area, min_w = self.popup_area(win), self.width() if self._POPUP_SPAN else 0
        if pk in self._MARK_TITLES:
            marks = [(ch, paths.tilde(path), path == self._current)
                     for ch, path in sorted(_MARKS.items())]
            empty = ("(no marks set — press a key to create one)" if pk == 'm'
                     else "(no marks set)")
            popup.show_marks(self._MARK_TITLES[pk], marks, empty, area, min_w)
        else:
            popup.show_keys(*self._key_menu(pk), area, min_w)
        popup.show()
        popup.raise_()

    def _key_menu(self, pk: str) -> tuple[str, list[tuple[str, str, str, bool]]]:
        """The popup's title and rows for g, o or u; o marks the sort in use."""
        if pk == 'o':
            by, rev = settings.browser_sort, settings.browser_sort_reverse
            keys = [(ch, _SORT_LABELS[name], "", name == by) for ch, name in _SORT_CHORDS.items()]
            return "SORT BY  —  a capital sorts the other way", keys + [("r", "reverse", "", rev)]
        title, keys = self._KEY_MENUS[pk]
        return title, [(ch, text, "", False) for ch, text in keys]

    def popup_area(self, win: QWidget) -> QRect:
        """Where a key popup goes: from under the header down to the bottom
        line, never onto the window's thumbnail strip; the right edge is the window's."""
        left = self.mapTo(win, QPoint(0, 0)).x()
        top = self._hdr.mapTo(win, QPoint(0, self._hdr.height())).y()
        bottom = self._foot.mapTo(win, QPoint(0, 0)).y()
        strip = getattr(win, "thumb_bar", None)
        if strip is not None and strip.isVisible():
            bottom = min(bottom, strip.mapTo(win, QPoint(0, 0)).y())
        return QRect(left, top, win.width() - 8 - left, bottom - top)

    def _resolve_pending(self, key: int, text: str) -> None:
        pk, self._pending_key = self._pending_key, None
        self._popup.hide()
        if key == Qt.Key.Key_Escape:
            return
        if pk == 'g':
            if key == Qt.Key.Key_G:
                self._cursor_to(0)
            elif key == Qt.Key.Key_H:
                self._navigate(Path.home())
            elif key in (Qt.Key.Key_J, Qt.Key.Key_K):
                self._step_sibling(1 if key == Qt.Key.Key_J else -1)
        elif pk == 'u':
            if key == Qt.Key.Key_M:
                self._set_pending('um')
        elif pk == 'um':
            if text in _MARKS:
                del _MARKS[text]
                _save_marks()
        elif pk == 'o':
            if text == "r":
                self._sort(settings.browser_sort, not settings.browser_sort_reverse)
            elif text and text.lower() in _SORT_CHORDS:
                self._sort(_SORT_CHORDS[text.lower()], text.isupper())
        elif pk == 'm':
            if text and (text.isalpha() or text.isdigit()):
                _MARKS[text] = self._current
                _save_marks()
        elif pk == "'":
            if key == Qt.Key.Key_Apostrophe:
                if _PREV_DIR and _PREV_DIR.is_dir():
                    self._navigate(_PREV_DIR)
            elif text and (text.isalpha() or text.isdigit()):
                target = _MARKS.get(text)
                if target and target.is_dir():
                    self._navigate(target)

    def _sort(self, key: str, reverse: bool) -> None:
        settings.set_browser_sort(key, reverse)
        self.resort()
        self.sort_changed.emit()

    # ── new directory ─────────────────────────────────────────────────────────

    def _start_new_dir(self) -> None:
        self._naming = True
        self._new_name = ""
        self._ntxt.setText("")
        self._nerr.setText("")
        self._show_line(self._nbar)

    def _set_new_name(self, name: str) -> None:
        self._new_name = name
        self._ntxt.setText(name)
        self._nerr.setText("")

    def _cancel_new_dir(self) -> None:
        self._naming = False
        self._new_name = ""
        self._show_line()

    def _create_dir(self) -> None:
        name = self._new_name.strip().strip("/")
        if not name:
            self._cancel_new_dir()
            return
        rel = Path(name)
        if rel.is_absolute() or ".." in rel.parts:
            self._nerr.setText("invalid name")
            return
        target = self._current / rel
        try:
            target.mkdir(parents=True)
        except FileExistsError:
            self._nerr.setText("already exists")
            return
        except OSError as exc:
            self._nerr.setText(exc.strerror or "failed")
            return
        self._cancel_new_dir()
        self._scan()
        self._hover(self._current / rel.parts[0])
        self._render()

    # ── rename ────────────────────────────────────────────────────────────────

    def _ask_rename(self) -> None:
        """The hovered entry goes to the window to rename. Pick mode lists
        folders only and renames nothing."""
        entry = self._hovered()
        if self._mode == "open" and entry is not None and entry.count != -1:
            self.rename_requested.emit(entry.path)

    # ── selection ─────────────────────────────────────────────────────────────

    def _enter(self) -> None:
        """Enter does what l does, as in ranger. Picking a destination, it
        takes the folder the browser is in."""
        if self._mode == "open":
            self._enter_dir()
        else:
            self.destination_picked.emit(self._current)

    def _select_tree(self) -> None:
        entry = self._hovered()
        if entry is None:
            self._select_current_tree()
        elif not entry.is_dir:
            self.directory_selected.emit(entry.path)   # the window opens its folder at it
        elif entry.count == -1:
            self._navigate(self._current.parent)
        elif self._mode != "open":
            self.destination_picked.emit(entry.path)
        else:
            # Opened even with no images of its own: its subfolders may have them.
            self.tree_selected.emit(entry.path)

    def _select_current_tree(self) -> None:
        if self._mode == "open":
            self.tree_selected.emit(self._current)
        else:
            self.destination_picked.emit(self._current)


# ── Single-pane file browser (sidebar) ───────────────────────────────────────

class FileBrowserWidget(_BrowserBase):
    """Single-pane directory browser for the sidebar, with a ../ row on top."""

    _POPUP_SPAN = True

    _HINTS = ("h/l parent/child  H/L back/fwd  j/k move, show file  gg/G first/last  ↵ as l  "
              "⇧↵/E +subfolders  o sort  m{c} mark  um{c} unmark  '{c} jump  "
              "'' prev  gh home  gj/gk sibling  A/F2 rename  f filter  / find  zh hidden  "
              "Esc/q close")

    def _build_body(self) -> QWidget:
        self._list = _FolderList(gap=5, line=lambda: theme.rule_sidebar_hex, bar=(6, 3),
                                 cursor=lambda: theme.bg_cursor, dates=_age_text)
        return self._list

    def _leading_entries(self) -> list[Entry]:
        if self._current.parent != self._current:
            return [Entry(self._current.parent, -1)]
        return []

    def _render(self) -> None:
        self._list.set_rows(self._dated_rows(), self._cursor)
        self._list.scroll_to(self._cursor)

    def _cursor_moved(self) -> None:
        self._list.set_cursor(self._cursor)

    def _list_pane(self) -> _FolderList:
        return self._list



# ── 3-pane file browser (overlay) ────────────────────────────────────────────

class ThreePaneBrowser(_BrowserBase):
    """
    Ranger-style 3-pane directory browser for the main overlay.

    Left pane:   parent directory, current dir highlighted.
    Center pane: current directory, fully interactive (cursor, filter, find results).
    Right pane:  the hovered folder's contents, or the hovered image.
    """

    _SEP = theme.ref("sep_hex")
    _PAD = 12
    _HDR_GAP = 10
    _HINTS = ("h/l parent/child  H/L back/fwd  j/k cursor  gg/G first/last  ↵ as l  "
              "⇧↵/E +subfolders  o sort  m{c} mark  um{c} unmark  '{c} jump  "
              "'' prev  gh home  gj/gk sibling  A/F2 rename  f filter  / find  zh hidden  "
              "Esc/q close")

    _EMPTY = ("  empty", 14, 8)   # note text, px, padding
    _ROOT = ("  /", 13, 6)
    _PEEK = 30   # most rows listed for the hovered folder; fewer when the pane is short
    _peeked = 0  # rows the last listing had room for

    _preview_path: Path | None = None
    _preview_full = False   # the preview shows the full decode, which a thumbnail must not replace

    def set_loader(self, loader) -> None:
        """The image preview comes from the window's loader: its thumbnail
        first, then the full decode, sharp at any pane size."""
        super().set_loader(loader)
        loader.thumbnail_ready.connect(self._on_thumb)
        loader.full_ready.connect(self._on_full)
        # Held j/k would queue a decode per image passed; ask once the cursor rests
        self._thumb_timer = self._rest_timer(80, self._request_thumb)
        self._full_timer = self._rest_timer(250, self._request_full)

    def popup_area(self, win: QWidget) -> QRect:
        area = super().popup_area(win)
        right = self.mapTo(win, QPoint(self.width(), 0)).x()   # inside one panel, not over the next
        area.setRight(min(area.right(), right - 9))
        return area

    def _rest_timer(self, msecs: int, slot) -> QTimer:
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(msecs)
        timer.timeout.connect(slot)
        return timer

    def _build_body(self) -> QWidget:
        cols = QWidget()
        theme.style(cols, lambda: f"background:{self._BG};")
        cols_lay = QHBoxLayout(cols)
        cols_lay.setContentsMargins(0, 0, 0, 0)
        cols_lay.setSpacing(0)

        self._left = self._pane()
        self._center = self._pane(cursor=lambda: theme.bg_cursor_3p, dates=_date_text)
        self._right = self._pane()
        self._preview = _Preview()
        self._side = QStackedWidget()
        self._side.addWidget(self._right)
        self._side.addWidget(self._preview)
        cols_lay.addWidget(self._left,   1)
        cols_lay.addWidget(self._make_sep())
        cols_lay.addWidget(self._center, 2)
        cols_lay.addWidget(self._make_sep())
        cols_lay.addWidget(self._side,   1)
        self._right.viewport().installEventFilter(self)
        return cols

    def eventFilter(self, obj, event) -> bool:
        # Relist when the pane fits a different number of rows, so "+N more" stays on screen
        if (event.type() == QEvent.Type.Resize and obj is self._right.viewport()
                and self._preview_path is None and self._room() != self._peeked):
            self._rebuild_right()
        return super().eventFilter(obj, event)

    @staticmethod
    def _pane(cursor=None, dates=None) -> _FolderList:
        return _FolderList(gap=6, line=lambda: theme.rule_pane_hex, bar=(5, 2), cursor=cursor, dates=dates)

    def _make_sep(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(1)
        theme.style(w, lambda: f"background:{self._SEP};")
        return w

    # ── pane rebuilding ───────────────────────────────────────────────────────

    def _render(self) -> None:
        self._render_list()
        self._rebuild_left()
        self._rebuild_right()

    def _render_list(self) -> None:
        self._center.set_rows(self._dated_rows(), self._cursor)
        self._center.scroll_to(self._cursor)

    def _cursor_moved(self) -> None:
        self._center.set_cursor(self._cursor)
        self._rebuild_right()

    def _list_pane(self) -> _FolderList:
        return self._center

    def _refilter(self) -> None:
        shown = self._hovered()
        super()._refilter()
        if self._hovered() != shown:   # the filter left the cursor on another entry
            self._rebuild_right()

    # The folder the right pane lists, or the image it shows: a rewrite in
    # place keeps the inode and tells its folder nothing.
    _peek: Path | None = None

    def _watched(self) -> set[Path]:
        watched = super()._watched() | {self._current.parent}
        if self._peek is not None:
            watched.add(self._peek)
        return watched

    def _rebuild_left(self) -> None:
        if self._current.parent == self._current:
            self._left.set_rows([], note=self._ROOT)
            return
        dirs = _beside(self._current)   # no image counts, so its rows stay dim
        rows = [_Row(d.name + "/", kind="here" if d == self._current else "dir") for d in dirs]
        self._left.set_rows(rows)
        if self._current in dirs:
            self._left.scroll_to(dirs.index(self._current))

    def _rebuild_right(self) -> None:
        entry = self._hovered()
        self._peek = entry.path if entry is not None else None
        self._update_watch()
        if entry is not None and not entry.is_dir:
            self._preview_image(entry.path)
            return
        self._preview_path = None
        self._side.setCurrentWidget(self._right)
        room = self._peeked = self._room()
        if entry is None:
            self._right.set_rows([], note=self._EMPTY)
            return
        try:
            dirs, images = _listing(entry.path)
        except OSError:
            dirs, images = [], []
        total = len(dirs) + len(images)
        keep = total if total <= min(self._PEEK, room) else min(self._PEEK, room - 1)
        sized = settings.browser_sort == "size"
        entries = _sort_entries(_counted(dirs, sized) + [Entry(f, 0, False) for f in images])
        rows = [self._row(e if sized or not e.is_dir else Entry(e.path, _image_count(e.path)))
                for e in entries[:keep]]
        if total > keep:
            rows.append(_Row(f"  +{total - keep} more", kind="summary"))
        self._right.set_rows(rows, note=self._EMPTY)

    def _room(self) -> int:
        view = self._right.viewport().height() - 2 * _FolderList._TOP
        return max(1, view // _FolderList.ROW_H)

    def _preview_image(self, path: Path) -> None:
        again = path == self._preview_path
        self._preview_path = path
        self._right.set_rows([])
        try:
            st = path.stat()
            info = "  ·  ".join(filter(None, (
                _size_text(st.st_size), _pixel_size(path, st.st_mtime_ns, st.st_size))))
        except OSError:
            info = ""
        full = thumb = None
        if self._loader:
            full = self._loader.get_full(path)
            thumb = self._loader.get_thumbnail(path) if full is None else None
        pixmap = full if full is not None else thumb
        if pixmap is None and again:
            pixmap = self._preview._pixmap   # rewritten: the old pixels hold until the new load
        self._preview_full = full is not None
        self._preview.show_image(path, info, pixmap)
        self._side.setCurrentWidget(self._preview)
        if self._loader and full is None:
            if thumb is None:
                self._thumb_timer.start()
            self._full_timer.start()

    def _request_thumb(self) -> None:
        if self._preview_path is not None:
            self._loader.request_thumbnail(self._preview_path)

    def _request_full(self) -> None:
        if self._preview_path is not None:
            self._loader.request_full(self._preview_path)

    def _on_thumb(self, path: Path, pixmap: QPixmap) -> None:
        # A failed load sends nothing: the name stays alone
        if path == self._preview_path and not self._preview_full:
            self._preview.set_pixmap(pixmap)

    def _on_full(self, path: Path, pixmap: QPixmap) -> None:
        if path == self._preview_path:
            self._preview_full = True
            self._preview.set_pixmap(pixmap)
