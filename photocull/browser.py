"""
File browser for directory navigation and move/copy destination picking.
"""
import json
import shutil
from pathlib import Path
from functools import lru_cache
from typing import NamedTuple

from PyQt6.QtCore import Qt, QObject, QRect, QRectF, QRunnable, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QKeyEvent, QPainter
from PyQt6.QtWidgets import (
    QAbstractScrollArea, QHBoxLayout, QLabel, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from .state import SUPPORTED_EXTS, trash
from . import paths, settings, theme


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
    """Executes a move or copy operation in a thread pool."""

    def __init__(self, paths: list[Path], dest: Path, op: str):
        super().__init__()
        self.signals = _FileOpSignals()
        self._paths = paths
        self._dest = dest
        self._op = op  # "move" | "copy"

    def run(self) -> None:
        done, failed = 0, []
        for src in self._paths:
            try:
                target = self._dest / src.name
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


def _visible(path: Path) -> bool:
    return settings.show_hidden or not settings.is_hidden(path)


def _subdirs(path: Path) -> list[Path]:
    """Visible subdirectories by name. Raises OSError when unreadable."""
    return sorted((p for p in path.iterdir() if p.is_dir() and _visible(p)),
                  key=lambda p: p.name.lower())


def _image_count(path: Path) -> int:
    try:
        return sum(1 for f in path.iterdir()
                   if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS and _visible(f))
    except OSError:
        return 0


def _by_name(path: Path) -> tuple[str, str]:
    return path.name.lower(), path.name


def sibling(path: Path, step: int) -> Path | None:
    """The nearest folder with images beside path, by name: after it for
    step 1, before it for -1. Hidden ones only when hidden files are shown."""
    if path.parent == path:
        return None
    try:
        dirs = sorted(_subdirs(path.parent), key=_by_name)
    except OSError:
        return None
    here = _by_name(path)
    if step > 0:
        ahead = [d for d in dirs if _by_name(d) > here]
    else:
        ahead = [d for d in reversed(dirs) if _by_name(d) < here]
    return next((d for d in ahead if _image_count(d)), None)


# ── Sorting (ranger's o chord) ────────────────────────────────────────────────

def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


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
    "mtime": lambda e: -_mtime(e.path),
    "size": lambda e: -_size(e),
    "ext": lambda e: e.path.suffix.lower(),
}
_SORT_CHORDS = {"n": "name", "m": "mtime", "s": "size", "e": "ext"}
_SORT_NAMES = {   # header text; the default, name A-Z, shows none
    ("name", True): "name Z-A",
    ("mtime", False): "newest first", ("mtime", True): "oldest first",
    ("size", False): "largest first", ("size", True): "smallest first",
    ("ext", False): "ext A-Z", ("ext", True): "ext Z-A",
}

# A keyboard sends Shift on its own before a capital, so a pending chord skips these
_MODIFIER_KEYS = {
    Qt.Key.Key_Shift, Qt.Key.Key_Control, Qt.Key.Key_Alt, Qt.Key.Key_AltGr,
    Qt.Key.Key_Meta, Qt.Key.Key_Super_L, Qt.Key.Key_Super_R,
}


def _sorted(group: list[Entry]) -> list[Entry]:
    by, rev = settings.browser_sort, settings.browser_sort_reverse
    out = sorted(group, key=lambda e: _by_name(e.path), reverse=rev and by == "name")
    if by in _SORT_KEYS:
        out.sort(key=_SORT_KEYS[by], reverse=rev)   # stable, so ties stay A-Z
    return out


def _sort_entries(entries: list[Entry]) -> list[Entry]:
    """Entries in the browser sort: the ../ row on top, then folders, then files."""
    up = [e for e in entries if e.count == -1]
    dirs = _sorted([e for e in entries if e.is_dir and e.count != -1])
    files = _sorted([e for e in entries if not e.is_dir])
    return up + dirs + files


# ── Painted folder list ───────────────────────────────────────────────────────

class _Row(NamedTuple):
    text: str
    count: int = 0      # image count, drawn as a badge when > 0
    kind: str = "dir"   # dir | up (the ../ row) | here (current dir) | summary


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


class _FolderList(QAbstractScrollArea):
    """
    Folder rows painted straight onto the viewport, so a folder with thousands
    of entries costs one widget. Text metrics follow QLabel's, so the rows line
    up with the labels in the bars around them.
    """

    ROW_H = 28
    _TOP = 2        # gap above the first row
    _MARGIN = 50    # context kept around the cursor, as QScrollArea.ensureWidgetVisible

    def __init__(self, gap: int, line: str, bar: tuple[int, int], cursor=None):
        super().__init__()
        self._gap = gap
        self._line = line
        self._cursor_bg = cursor   # () -> color of the cursor row, read at paint time
        self._rows: list[_Row] = []
        self._cursor = -1
        self._shown = -1    # row kept in view, scrolled to again on a resize
        self._note: tuple[str, int, int] | None = None   # text, px, padding
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.viewport().setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.verticalScrollBar().setSingleStep(20)
        self.verticalScrollBar().actionTriggered.connect(self._scrolled_by_hand)
        width, radius = bar
        self.setStyleSheet(f"""
            QAbstractScrollArea{{border:none;background:{theme.bg_browser};}}
            QScrollBar:vertical{{background:#181818;width:{width}px;border:none;}}
            QScrollBar::handle:vertical{{background:#333;border-radius:{radius}px;min-height:20px;}}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0;}}
        """)

    def set_rows(self, rows: list[_Row], cursor: int = -1,
                 note: tuple[str, int, int] | None = None) -> None:
        """Note is shown in place of the rows when there are none."""
        self._rows = rows
        self._cursor = cursor
        self._shown = -1
        self._note = note
        self._update_range()
        self.viewport().update()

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
            self._paint_row(p, self._rows[i], y, width, i == self._cursor)

    def _paint_row(self, p: QPainter, row: _Row, y: int, width: int, under_cursor: bool) -> None:
        if row.kind == "here":
            bg = theme.bg_parent_sel
        elif under_cursor and self._cursor_bg:
            bg = self._cursor_bg()
        else:
            bg = theme.bg_browser
        p.fillRect(0, y, width, self.ROW_H, QColor(bg))
        p.fillRect(0, y + self.ROW_H - 1, width, 1, QColor(self._line))

        if row.kind == "summary":
            self._text(p, QRect(0, y, width, self.ROW_H), 13, theme.accent_hex, row.text)
            return

        lit = row.count > 0
        if row.kind == "up":
            glyph, glyph_c, text_c, x = "↑", theme.fg_dim_hex, theme.fg_dim_hex, 6
        elif row.kind == "here":
            glyph, glyph_c, text_c, x = "▶", theme.accent_hex, "#ffffff", 10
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
        self._text(p, QRect(x, y, right - x, self.ROW_H), 14, text_c, row.text)

    def _paint_badge(self, p: QPainter, right: int, y: int, text: str) -> int:
        # QLabel's framed-text box: an x-width of indent in the size, half of
        # it drawn before the text, then 1 px border and 4 px padding a side.
        indent = _metrics(10).horizontalAdvance("x")
        w = _width(10, text) + indent + 10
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


# ── Browser base ──────────────────────────────────────────────────────────────

class _BrowserBase(QWidget):
    """
    State, keys and the header/prompt bars shared by both browsers.
    Subclasses build the body between the bars and the hints, and render it.

    Key bindings:
      j / k    move cursor down / up
      h        go to parent directory
      l        enter directory
      H / L    back / forward through visited directories
      o{c}     sort by n name, m mtime, s size, e extension (capital: reversed), r reverse
      Enter    select: load dir (open mode) or pick as destination (pick mode)
      e        open the hovered dir, or drill into it when it has no images
      m{c}     set mark, '{c} jump to mark, '' previous dir, gh home
      n        new directory
      /        start name filter
      Esc / q  emit dismissed
    """

    directory_selected = pyqtSignal(Path)
    destination_picked = pyqtSignal(Path)
    dismissed = pyqtSignal()
    sort_changed = pyqtSignal()

    _BG   = theme.bg_browser
    _HDR  = theme.bg_header
    _BORD = theme.border_hex
    _PICK = theme.pick_color_hex
    _DIR  = theme.fg_dir_hex
    _DIM  = theme.fg_dim_hex

    _PAD = 10       # side margin of the header, bars, marks and hints
    _HDR_GAP = 8
    _HINTS = ""
    _SORT_HINT = "o →  n name  m modified  s size  e extension  r reverse    ⇧ the other way"

    def __init__(self, mode: str = "open", parent=None):
        super().__init__(parent)
        self._mode = mode
        self._current = Path.home()
        self._entries: list[Entry] = []
        self._filtered: list[int] = []
        self._cursor = 0
        self._filter_text = ""
        self._filtering = False
        self._pending_key: str | None = None
        self._naming = False
        self._new_name = ""
        self._keys = {
            Qt.Key.Key_J: lambda: self._move_cursor(1),
            Qt.Key.Key_Down: lambda: self._move_cursor(1),
            Qt.Key.Key_K: lambda: self._move_cursor(-1),
            Qt.Key.Key_Up: lambda: self._move_cursor(-1),
            Qt.Key.Key_H: self._go_parent,
            Qt.Key.Key_L: self._enter_dir,
            Qt.Key.Key_Return: self._select_current,
            Qt.Key.Key_Enter: self._select_current,
            Qt.Key.Key_E: self._select,
            Qt.Key.Key_O: lambda: self._set_pending('o'),
            Qt.Key.Key_Escape: self.dismissed.emit,
            Qt.Key.Key_Q: self.dismissed.emit,
            Qt.Key.Key_G: lambda: self._set_pending('g'),
            Qt.Key.Key_M: lambda: self._set_pending('m'),
            Qt.Key.Key_Apostrophe: lambda: self._set_pending("'"),
            Qt.Key.Key_N: self._start_new_dir,
            Qt.Key.Key_Slash: self._start_filter,
        }
        self._shift_keys = {
            Qt.Key.Key_H: lambda: self._history_step(-1),
            Qt.Key.Key_L: lambda: self._history_step(1),
        }
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setStyleSheet(f"background:{self._BG};")
        self._build_ui()
        self._navigate(Path.home())

    # ── public ────────────────────────────────────────────────────────────────

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        self._update_header()

    def set_directory(self, path: Path) -> None:
        if path.is_dir():
            self._navigate(path)

    def restyle(self) -> None:
        self._update_header()
        self._render()

    def resort(self) -> None:
        """Re-order the list in the current sort, the cursor kept on its entry."""
        entry = self._hovered()
        self._entries = _sort_entries(self._entries)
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

    # ── UI construction ───────────────────────────────────────────────────────

    def _bar(self, height: int, bg: str) -> tuple[QWidget, QHBoxLayout]:
        bar = QWidget()
        bar.setFixedHeight(height)
        bar.setStyleSheet(f"background:{bg};border-bottom:1px solid {self._BORD};")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(self._PAD, 0, self._PAD, 0)
        return bar, lay

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr, hl = self._bar(36, self._HDR)
        hl.setSpacing(self._HDR_GAP)
        self._mode_lbl = QLabel()
        self._path_lbl = QLabel()
        self._path_lbl.setStyleSheet(f"color:{self._DIM};font:13px 'JetBrains Mono';")
        self._path_lbl.setMinimumWidth(0)
        self._sort_lbl = QLabel()
        hl.addWidget(self._mode_lbl)
        hl.addWidget(self._path_lbl, 1)
        hl.addWidget(self._sort_lbl)

        self._fbar, fl = self._bar(26, theme.bg_overlay)
        self._fbar.hide()
        fl.setSpacing(4)
        sl = QLabel("/")
        sl.setStyleSheet(f"color:{theme.accent_hex};font:bold 14px 'JetBrains Mono';")
        self._ftxt = QLabel("")
        self._ftxt.setStyleSheet("color:#e0e0e0;font:14px 'JetBrains Mono';")
        self._ftxt.setMinimumWidth(0)
        fl.addWidget(sl)
        fl.addWidget(self._ftxt, 1)

        self._nbar, nl = self._bar(26, theme.bg_overlay)
        self._nbar.hide()
        nl.setSpacing(4)
        nprompt = QLabel("mkdir")
        nprompt.setStyleSheet(f"color:{theme.accent_hex};font:bold 14px 'JetBrains Mono';")
        self._ntxt = QLabel("")
        self._ntxt.setStyleSheet("color:#e0e0e0;font:14px 'JetBrains Mono';")
        self._ntxt.setMinimumWidth(0)
        self._nerr = QLabel("")
        self._nerr.setStyleSheet("color:#d05c5c;font:12px 'JetBrains Mono';")
        nl.addWidget(nprompt)
        nl.addWidget(self._ntxt, 1)
        nl.addWidget(self._nerr)

        # Pending-key prompt bar for the g and o sequences
        self._pbar, pl = self._bar(24, "#0e0e18")
        self._pbar.hide()
        self._plbl = QLabel("")
        self._plbl.setStyleSheet(f"color:{theme.accent_hex};font:bold 11px 'JetBrains Mono';")
        pl.addWidget(self._plbl)

        # Marks panel (shown when m/' pressed)
        self._marks_panel = QWidget()
        self._marks_panel.setStyleSheet(
            f"background:{theme.bg_marks};border-top:1px solid {self._BORD};"
        )
        self._marks_panel.hide()
        mp_lay = QVBoxLayout(self._marks_panel)
        mp_lay.setContentsMargins(0, 0, 0, 0)
        mp_lay.setSpacing(0)
        self._marks_hdr = QLabel()
        self._marks_hdr.setFixedHeight(22)
        self._marks_hdr.setStyleSheet(
            f"color:{theme.accent_hex};font:900 10px 'JetBrains Mono';letter-spacing:1px;"
            f"padding:0 {self._PAD}px;background:{theme.bg_marks_header};"
            f"border-bottom:1px solid {self._BORD};"
        )
        self._marks_body = QWidget()
        self._marks_body.setStyleSheet(f"background:{theme.bg_marks};")
        self._marks_vbox = QVBoxLayout(self._marks_body)
        self._marks_vbox.setContentsMargins(0, 2, 0, 2)
        self._marks_vbox.setSpacing(0)
        marks_scroll = QScrollArea()
        marks_scroll.setFixedHeight(120)
        marks_scroll.setWidgetResizable(True)
        marks_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        marks_scroll.setStyleSheet(f"QScrollArea{{border:none;background:{theme.bg_marks};}}")
        marks_scroll.setWidget(self._marks_body)
        mp_lay.addWidget(self._marks_hdr)
        mp_lay.addWidget(marks_scroll)

        hints = QLabel(self._HINTS)
        hints.setFixedHeight(20)
        hints.setStyleSheet(
            f"color:#303040;font:10px 'JetBrains Mono';padding:0 {self._PAD}px;"
            f"background:{self._HDR};border-top:1px solid {self._BORD};"
        )

        root.addWidget(hdr)
        root.addWidget(self._fbar)
        root.addWidget(self._pbar)
        root.addWidget(self._nbar)
        root.addWidget(self._build_body(), 1)
        root.addWidget(self._marks_panel)
        root.addWidget(hints)
        self._update_header()

    def _update_header(self) -> None:
        accent = self._PICK if self._mode == "pick" else theme.accent_hex
        text = "PICK DESTINATION" if self._mode == "pick" else "BROWSE"
        self._mode_lbl.setText(text)
        self._mode_lbl.setStyleSheet(
            f"color:{accent};font:900 11px 'JetBrains Mono';letter-spacing:2px;"
        )
        self._path_lbl.setText(str(self._current))
        sort = _SORT_NAMES.get((settings.browser_sort, settings.browser_sort_reverse), "")
        self._sort_lbl.setText(sort)
        self._sort_lbl.setStyleSheet(f"color:{theme.accent_hex};font:11px 'JetBrains Mono';")
        self._sort_lbl.setVisible(bool(sort))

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
        self._fbar.hide()
        self._pbar.hide()
        self._nbar.hide()
        self._marks_panel.hide()
        self._ftxt.setText("")
        self._cursor = 0
        self._path_lbl.setText(str(path))
        self._scan()
        if came_from != path and came_from.parent == path:
            self._hover(came_from)
        self._render()

    def _scan(self) -> None:
        entries = self._leading_entries()
        try:
            entries += [Entry(d, _image_count(d)) for d in _subdirs(self._current)]
        except OSError:
            pass
        self._entries = _sort_entries(entries)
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

    # ── key handling ──────────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()

        # A z chord armed in the main window owns the next key — otherwise zm
        # would be eaten here as "set mark" and leave the browser waiting.
        win = self.window()
        if getattr(win, "_chord_prefix", None) and not self._filtering and not self._naming:
            win.keyPressEvent(event)
        elif self._pending_key is not None:
            if key not in _MODIFIER_KEYS:
                self._resolve_pending(key, event.text())
        elif self._naming:
            self._naming_key(key, event.text())
        elif self._filtering:
            self._filter_key(key, event.text())
        elif event.modifiers() & Qt.KeyboardModifier.ControlModifier and key in (
                Qt.Key.Key_H, Qt.Key.Key_J, Qt.Key.Key_K, Qt.Key.Key_L):
            event.ignore()   # the window's: hidden files on h, pane focus on the rest
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            pass   # kept, or the window would cycle the panels behind the browser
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
            self._fbar.hide()
            self._refilter()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._filtering = False
            self._fbar.hide()
        elif key == Qt.Key.Key_Backspace:
            self._set_filter(self._filter_text[:-1])
        elif text and text.isprintable():
            self._set_filter(self._filter_text + text)

    def _start_filter(self) -> None:
        self._filtering = True
        self._filter_text = ""
        self._ftxt.setText("")
        self._fbar.show()

    def _set_filter(self, text: str) -> None:
        self._filter_text = text
        self._ftxt.setText(text)
        self._refilter()

    def _refilter(self) -> None:
        self._apply_filter()
        self._render_list()

    def _move_cursor(self, step: int) -> None:
        if not self._filtered:
            return
        old = self._cursor
        self._cursor = max(0, min(self._cursor + step, len(self._filtered) - 1))
        if self._cursor != old:
            self._cursor_moved()

    def _go_parent(self) -> None:
        if self._current.parent != self._current:
            self._navigate(self._current.parent)

    def _enter_dir(self) -> None:
        entry = self._hovered()
        if entry:
            self._navigate(entry.path)

    def _history_step(self, step: int) -> None:
        target = _HISTORY.step(self._current, step)
        if target:
            self._navigate(target, record=False)

    # ── marks and two-key sequences ───────────────────────────────────────────

    def _set_pending(self, pk: str) -> None:
        self._pending_key = pk
        if pk in ('g', 'o'):
            prompt = "g →  h = home" if pk == 'g' else self._SORT_HINT
            self._plbl.setText(prompt)
            self._plbl.ensurePolished()
            extra = prompt.count("\n")   # the sidebar's sort prompt takes two lines
            self._pbar.setFixedHeight(24 + extra * self._plbl.fontMetrics().lineSpacing())
            self._marks_panel.hide()
            self._pbar.show()
        else:
            self._pbar.hide()
            self._rebuild_marks_panel(pk)
            self._marks_panel.show()

    def _rebuild_marks_panel(self, action: str) -> None:
        self._marks_hdr.setText(
            "SET MARK  —  press any letter or digit" if action == 'm'
            else "JUMP TO MARK  —  press key, ' ' = prev"
        )
        while self._marks_vbox.count():
            item = self._marks_vbox.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        if _MARKS:
            for ch in sorted(_MARKS.keys()):
                path = _MARKS[ch]
                is_cur = path == self._current
                row = QWidget()
                row.setFixedHeight(22)
                row.setStyleSheet(
                    "background:#12122a;" if is_cur else "background:transparent;"
                )
                rl = QHBoxLayout(row)
                rl.setContentsMargins(self._PAD, 0, 8, 0)
                rl.setSpacing(10)
                kl = QLabel(ch)
                kl.setFixedWidth(14)
                kl.setStyleSheet(
                    f"color:{theme.pick_color_hex};font:bold 11px 'JetBrains Mono';background:transparent;"
                    if is_cur else
                    f"color:{theme.accent_hex};font:bold 11px 'JetBrains Mono';background:transparent;"
                )
                pl = QLabel(str(path))
                pl.setStyleSheet(
                    "color:#ffffff;font:11px 'JetBrains Mono';background:transparent;"
                    if is_cur else
                    f"color:{self._DIR};font:11px 'JetBrains Mono';background:transparent;"
                )
                pl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                rl.addWidget(kl)
                rl.addWidget(pl, 1)
                self._marks_vbox.addWidget(row)
        else:
            el = QLabel("  (no marks set — press a key to create one)")
            el.setStyleSheet(f"color:{self._DIM};font:11px 'JetBrains Mono';padding:4px 0;")
            self._marks_vbox.addWidget(el)
        self._marks_vbox.addStretch()

    def _resolve_pending(self, key: int, text: str) -> None:
        pk, self._pending_key = self._pending_key, None
        self._pbar.hide()
        self._marks_panel.hide()
        if key == Qt.Key.Key_Escape:
            return
        if pk == 'g':
            if key == Qt.Key.Key_H:
                self._navigate(Path.home())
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
        self._nbar.show()

    def _set_new_name(self, name: str) -> None:
        self._new_name = name
        self._ntxt.setText(name)
        self._nerr.setText("")

    def _cancel_new_dir(self) -> None:
        self._naming = False
        self._new_name = ""
        self._nbar.hide()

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

    # ── selection ─────────────────────────────────────────────────────────────

    def _select(self) -> None:
        entry = self._hovered()
        if entry is None:
            self._select_current()
        elif entry.count == -1:
            self._navigate(self._current.parent)
        elif self._mode != "open":
            self.destination_picked.emit(entry.path)
        elif entry.count == 0:
            self._navigate(entry.path)  # nothing to open here — drill in instead
        else:
            self.directory_selected.emit(entry.path)

    def _select_current(self) -> None:
        if self._mode == "open":
            self.directory_selected.emit(self._current)
        else:
            self.destination_picked.emit(self._current)


# ── Single-pane file browser (sidebar) ───────────────────────────────────────

class FileBrowserWidget(_BrowserBase):
    """Single-pane directory browser for the sidebar, with a ../ row on top."""

    _HINTS = ("h/l parent/child  H/L back/fwd  j/k move  ↵ open here  e child  o sort  "
              "m{c} mark  '{c} jump  '' prev  gh home  / filter  Esc/q close")
    _SORT_HINT = "o →  n name  m modified  s size\n     e ext  r reverse  ⇧ other way"

    def _build_body(self) -> QWidget:
        self._list = _FolderList(gap=5, line="#1e1e1e", bar=(6, 3),
                                 cursor=lambda: theme.bg_cursor)
        return self._list

    def _leading_entries(self) -> list[Entry]:
        if self._current.parent != self._current:
            return [Entry(self._current.parent, -1)]
        return []

    def _render(self) -> None:
        rows = []
        for i in self._filtered:
            entry = self._entries[i]
            rows.append(_Row("../", kind="up") if entry.count == -1
                        else _Row(entry.path.name + "/", entry.count))
        self._list.set_rows(rows, self._cursor)
        self._list.scroll_to(self._cursor)

    def _cursor_moved(self) -> None:
        self._list.set_cursor(self._cursor)


# ── 3-pane file browser (overlay) ────────────────────────────────────────────

class ThreePaneBrowser(_BrowserBase):
    """
    Ranger-style 3-pane directory browser for the main overlay.

    Left pane:   parent directory, current dir highlighted.
    Center pane: current directory, fully interactive (cursor, filter).
    Right pane:  preview of the hovered entry (image count + subdirs).
    """

    _SEP = theme.sep_hex
    _PAD = 12
    _HDR_GAP = 10
    _HINTS = ("h/l parent/child  H/L back/fwd  j/k cursor  ↵ open here  e child  o sort  "
              "m{c} mark  '{c} jump  '' prev  gh home  / filter  Esc/q close")

    _EMPTY = ("  empty", 14, 8)   # note text, px, padding
    _ROOT = ("  /", 13, 6)

    def _build_body(self) -> QWidget:
        cols = QWidget()
        cols.setStyleSheet(f"background:{self._BG};")
        cols_lay = QHBoxLayout(cols)
        cols_lay.setContentsMargins(0, 0, 0, 0)
        cols_lay.setSpacing(0)

        self._left = self._pane()
        self._center = self._pane(cursor=lambda: theme.bg_cursor_3p)
        self._right = self._pane()
        cols_lay.addWidget(self._left,   1)
        cols_lay.addWidget(self._make_sep())
        cols_lay.addWidget(self._center, 2)
        cols_lay.addWidget(self._make_sep())
        cols_lay.addWidget(self._right,  1)
        return cols

    @staticmethod
    def _pane(cursor=None) -> _FolderList:
        return _FolderList(gap=6, line="#1a1a1a", bar=(5, 2), cursor=cursor)

    def _make_sep(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(1)
        w.setStyleSheet(f"background:{self._SEP};")
        return w

    # ── pane rebuilding ───────────────────────────────────────────────────────

    def _render(self) -> None:
        self._render_list()
        self._rebuild_left()
        self._rebuild_right()

    def _render_list(self) -> None:
        rows = [_Row(self._entries[i].path.name + "/", self._entries[i].count)
                for i in self._filtered]
        self._center.set_rows(rows, self._cursor)
        self._center.scroll_to(self._cursor)

    def _cursor_moved(self) -> None:
        self._center.set_cursor(self._cursor)
        self._rebuild_right()

    def _rebuild_left(self) -> None:
        parent = self._current.parent
        if parent == self._current:
            self._left.set_rows([], note=self._ROOT)
            return
        try:
            dirs = _subdirs(parent)
        except OSError:
            dirs = []
        # The parent listing skips image counts, so its rows stay dim.
        rows = [_Row(d.name + "/", kind="here" if d == self._current else "dir") for d in dirs]
        self._left.set_rows(rows)
        if self._current in dirs:
            self._left.scroll_to(dirs.index(self._current))

    def _rebuild_right(self) -> None:
        entry = self._hovered()
        if entry is None:
            self._right.set_rows([], note=self._EMPTY)
            return

        rows = []
        # Image count summary (data already scanned, no extra I/O)
        if entry.count > 0:
            rows.append(_Row(f"  {entry.count} image{'s' if entry.count != 1 else ''}",
                             kind="summary"))
        try:
            subdirs = _subdirs(entry.path)
        except OSError:
            subdirs = []
        rows += [_Row(d.name + "/", _image_count(d)) for d in subdirs[:30]]
        self._right.set_rows(rows, note=self._EMPTY)
