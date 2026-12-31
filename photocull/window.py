import dataclasses
import os
import re
import stat
import threading
import time
from itertools import product
from pathlib import Path
from typing import NamedTuple

from PIL import Image
from PIL.ExifTags import TAGS
from PyQt6.QtCore import (
    Qt, QEvent, QFileSystemWatcher, QObject, QPoint, QRect, QRunnable, QSize, QThreadPool,
    QTime, QTimer, pyqtSignal,
)
from PyQt6.QtGui import QColor, QDrag, QFontMetrics, QKeyEvent, QPainter, QPen
from PyQt6.QtWidgets import (
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from .browser import (
    MODIFIER_KEYS, FileBrowserWidget, FileOpWorker, KeyPopup, ThreePaneBrowser, TrashWorker,
    _size_text, folder_mtime, marks as folder_marks, sibling,
)
from . import settings, theme
from .paths import tilde
from .drag import LeaveWatch, drag_pixmap
from .history import History, HistoryWorker, Item, OpRecord, identity, pool as history_pool
from .jumps import Jumps, Spot
from .grid_panel import GridPanel, next_section, section_of, section_title
from .image_panel import ImagePanel
from .loader import ImageLoader
from . import dupes, exif, media, session, similar, trim, video, waveform
from .opens import Open, Opens, sharing
from .player import ClipPlayer
from .rotate import RotateError, rotate_file
from .share import build_mime, to_clipboard
from .state import (
    DEFAULT_SORT, AppState, Mark, SortKey, has_images, in_tree, list_folders,
    list_images, listed_name, name_taken, trash,
)
from .thumb_bar import ThumbBar


_BANDS = {"folder": "by folder", "date": "by date", "off": "off"}
_PANEL_BROWSER_MIN = QSize(600, 280)   # a panel this size holds the browser, a full name in view
_CLIP_REST_MS = 250   # a landing on a video this long gets its sharp still, so holding j or k gets none
_NO_RANGE = None, None
_TO_THE_END = 1 << 40    # ms, past any video
_SOUNDS_KEPT = 32        # videos
_END_FRAME_MS = 2        # trim.cut leaves out a frame that starts right at its end, the one in view there


# ── wording ───────────────────────────────────────────────────────────────────

def _counted(paths) -> str:
    """media.counted, for the texts that say "image(s)" when it is all photos."""
    return media.counted(paths) if _any_video(paths) else f"{len(paths)} image(s)"


def _any_video(paths) -> bool:
    return any(media.is_video_name(p.name) for p in paths)


def _shown(path: Path) -> bool:
    """Whether zv and zh let the folders list it now."""
    return listed_name(path.name) and settings.visible(path)


def _noun(path: Path) -> str:
    return "video" if media.is_video_name(path.name) else "photo"


# ── metadata helper ───────────────────────────────────────────────────────────

def _to_float(val):
    try:
        return float(val)
    except (TypeError, ZeroDivisionError, ValueError):
        try:
            return val[0] / val[1]
        except Exception:
            return None


def _read_metadata(path: Path) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []

    try:
        rows.append(("Size", _size_text(path.stat().st_size)))
    except OSError:
        pass
    if media.is_video_name(path.name):
        return rows   # _ClipRowsWorker reads the rest

    try:
        tag_ids = {name: tid for tid, name in TAGS.items()}

        def get(name):
            tid = tag_ids.get(name)
            return exif.get(tid) if tid and exif else None

        with Image.open(path) as img:
            rows.append(("Dimensions", f"{img.width} × {img.height}"))
            exif = img._getexif() if hasattr(img, "_getexif") else None

            dt = get("DateTimeOriginal") or get("DateTime")
            if dt:
                s = str(dt)
                rows.append(("Date", s[:10].replace(":", "-") + " " + s[11:16]))

            make  = str(get("Make")  or "").strip()
            model = str(get("Model") or "").strip()
            if model:
                cam = model if model.startswith(make) else f"{make} {model}".strip()
                rows.append(("Camera", cam))

            lens = get("LensModel")
            if lens:
                rows.append(("Lens", str(lens).strip()))

            iso = get("ISOSpeedRatings")
            if iso is not None:
                rows.append(("ISO", str(iso)))

            fn = _to_float(get("FNumber"))
            if fn is not None:
                rows.append(("Aperture", f"f/{fn:.1f}"))

            et = _to_float(get("ExposureTime"))
            if et is not None:
                if et < 1:
                    rows.append(("Shutter", f"1/{round(1/et)}s"))
                else:
                    rows.append(("Shutter", f"{et:.1f}s"))

            fl = _to_float(get("FocalLength"))
            if fl is not None:
                rows.append(("Focal length", f"{fl:.0f} mm"))

            fl35 = get("FocalLengthIn35mmFilm")
            if fl35:
                rows.append(("35 mm equiv", f"{fl35} mm"))

            ev = _to_float(get("ExposureBiasValue"))
            if ev is not None and ev != 0:
                rows.append(("Exposure comp", f"{ev:+.1f} EV"))

    except Exception:
        pass

    return rows


class _ClipRowsSignals(QObject):
    done = pyqtSignal(object, object, object)   # path, the key it was read under, its rows


class _ClipRowsWorker(QRunnable):
    """Reads a video's info rows, which takes a process."""

    def __init__(self, path: Path, key: tuple):
        super().__init__()
        self.signals = _ClipRowsSignals()
        self._path, self._key = path, key

    def run(self) -> None:
        try:
            rows = video.describe(self._path)
        except Exception:
            rows = []   # an odd file shows its size alone
        self.signals.done.emit(self._path, self._key, rows)


class _EditSignals(QObject):
    done = pyqtSignal(object, str)   # what the edit gave back, and why it failed or ""


class _EditWorker(QRunnable):
    """Runs a cut or a turn of a video, the look for a keyframe or the read of
    its sound."""

    def __init__(self, edit):
        super().__init__()
        self.signals = _EditSignals()
        self._edit = edit

    def run(self) -> None:
        found, reason = None, ""
        try:
            found = self._edit()
        except Exception as exc:
            reason = getattr(exc, "strerror", None) or str(exc) or "it can't be done"
        self.signals.done.emit(found, reason)


class _Range(NamedTuple):
    """What a trim of a video keeps, in ms. None is its own start or end."""
    start: int | None
    end: int | None
    sig: tuple | None   # the file it was set on


class _Snap(NamedTuple):
    """A start asked for that waits for its keyframe."""
    path: Path
    ms: int
    sig: tuple | None   # the file as it was then
    stop: threading.Event


def _cut_span(start: int | None, end: int | None) -> tuple[int, int]:
    """A range as trim.cut takes it."""
    return start or 0, _TO_THE_END if end is None else end + _END_FRAME_MS


def _without_x(rec: list) -> list:
    """A saved record less its delete mark."""
    return [rec[0].replace("x", ""), *rec[1:]]


# ── live refresh ──────────────────────────────────────────────────────────────

RELIST_MS = 400          # quiet time before a changed folder is listed again
RELIST_MAX_WAIT = 2.0    # a folder that never goes quiet is still listed this often
SETTLE_GIVE_UP = 5.0     # a new file that never decodes shows up after this long
FOLDER_CHECK_MS = 1000   # a watched folder that went away or was made again is looked for this often


def _file_sig(path: Path) -> tuple | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns) if st.st_size else None


def _dir_id(path: str) -> tuple | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino) if stat.S_ISDIR(st.st_mode) else None


def _decodes(path: Path) -> bool:
    if media.is_video_name(path.name):
        head = media.head(path)   # None for an mkv, which shows up once its time is up
        return head is not None and head.complete
    try:
        with Image.open(path) as img:
            img.verify()   # walks a PNG to its end; a JPEG only gets its header read
    except Exception:
        return False
    return True


# ── base overlay (child widget — no separate Wayland surface) ─────────────────

class _BaseOverlay(QWidget):
    """Renders inside the parent window. No separate compositor surface,
    so alt-tab, workspace switching, and focus all work normally."""

    _DISMISS: tuple = (Qt.Key.Key_Escape, Qt.Key.Key_Space)

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.hide()

    def _center_on(self, anchor: QWidget) -> None:
        """Position self centered over anchor, clamped to parent bounds."""
        win = self.parentWidget()
        self.adjustSize()
        origin = anchor.mapTo(win, QPoint(0, 0))
        cx = origin.x() + anchor.width()  // 2
        cy = origin.y() + anchor.height() // 2
        x = max(0, min(cx - self.width()  // 2, win.width()  - self.width()))
        y = max(0, min(cy - self.height() // 2, win.height() - self.height()))
        self.move(x, y)
        self.show()
        self.raise_()
        self.setFocus()

    def _dismiss(self) -> None:
        self.hide()
        p = self.parentWidget()
        if p:
            p.setFocus()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in self._DISMISS:
            self._dismiss()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.bg_overlay))
        p.setPen(QPen(theme.border, 1))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.end()


# ── image info overlay ────────────────────────────────────────────────────────

class InfoOverlay(QWidget):
    """Passive info panel pinned to the top-left of its parent stack widget.
    No focus — keyboard events fall through; press i again to dismiss.
    Folder and File wrap at the width cap; the other rows keep one line.
    Short of height it goes wider, then a size smaller, then drops its last rows."""
    _KEY    = theme.ref("fg_key_hex")
    _VAL    = theme.ref("fg_value_hex")
    _HINT   = theme.ref("fg_hint_hex")
    _MAX_W  = 520
    _MAX_SHARE = 0.45   # of the parent panel's width
    _SIZES  = ((13, 5, 10), (12, 3, 8), (11, 0, 6))   # row px, row gap, pad
    _SIDES  = 11 + 17   # left and right text margins
    _WRAPS  = 2         # the Folder and File rows
    _MIN_WRAP = 180     # px a wrapped Folder or File line gets, room allowing

    def __init__(self, parent: QWidget, panel: ImagePanel):
        super().__init__(parent)
        self._panel = panel
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()
        parent.installEventFilter(self)   # refit as the panel resizes
        self._rows: list[tuple[QLabel, QLabel, str]] = []
        root = QVBoxLayout(self)
        root.setContentsMargins(1, 1, 1, 1)   # inside the painted border
        root.setSpacing(0)

        self._hdr = QWidget()
        self._hdr.setFixedHeight(30)
        theme.style(self._hdr, lambda: (
            f"background:{theme.bg_info_header};border-bottom:1px solid {theme.border_hex};"))
        hl = QHBoxLayout(self._hdr)
        hl.setContentsMargins(12, 0, 12, 0)
        self._title_lbl = QLabel("IMAGE INFO")
        self.restyle()
        hint = QLabel("i  close")
        theme.style(hint, lambda: f"color:{self._HINT};font:11px monospace;background:transparent;")
        hl.addWidget(self._title_lbl)
        hl.addStretch()
        hl.addWidget(hint)
        root.addWidget(self._hdr)

        # a plain layout over the painted background, so _fit can invalidate every level
        self._grid = QGridLayout()
        self._grid.setHorizontalSpacing(16)
        self._grid.setColumnStretch(1, 1)
        root.addLayout(self._grid)

    def restyle(self) -> None:
        self._title_lbl.setStyleSheet(
            f"color:{theme.accent_hex};font:900 11px monospace;"
            "letter-spacing:2px;background:transparent;"
        )

    def show_for(self, path: Path, folder: str, clip_rows: list | tuple = ()) -> None:
        self._title_lbl.setText("VIDEO INFO" if media.is_video_name(path.name) else "IMAGE INFO")
        self._populate([("Folder", folder), ("File", path.name), *_read_metadata(path), *clip_rows])
        self._fit()
        if not self.isVisible():
            self.move(8, 8)
            self.show()
            self.raise_()

    def _populate(self, rows: list[tuple[str, str]]) -> None:
        gl = self._grid
        while gl.count():
            item = gl.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._rows = []
        for i, (key, val) in enumerate(rows):
            kl = QLabel(key)
            kl.setObjectName("key")
            kl.setAlignment(Qt.AlignmentFlag.AlignTop)   # level with a wrapped value's first line
            vl = QLabel()
            vl.setObjectName("value")
            vl.setTextFormat(Qt.TextFormat.PlainText)
            vl.setWordWrap(i < self._WRAPS)
            gl.addWidget(kl, i, 0)
            gl.addWidget(vl, i, 1)
            self._rows.append((kl, vl, val))

    def _fit(self) -> None:
        parent = self.parentWidget()
        room_w = parent.width() - 16
        room_h = parent.height() - 12 - self._panel.bottom_band(parent.size())   # clear of the name pill and seek bar
        cap = min(self._MAX_W, int(parent.width() * self._MAX_SHARE))
        for size, limit in product(self._SIZES, (cap, room_w)):
            width, elided = self._set_size(*size, limit, room_w)
            height = self._height(width)
            if height <= room_h and not elided:
                break
        rows = list(self._rows)
        while height > room_h and len(rows) > self._WRAPS:
            for lbl in rows.pop()[:2]:
                lbl.hide()
            height = self._height(width)
        self.resize(width, height)
        self.layout().activate()   # place the labels now, not on the next layout pass

    def _set_size(self, row_px: int, gap: int, pad: int,
                  cap: int, room_w: int) -> tuple[int, bool]:
        """Apply one size step; return the panel width and whether a value had to be cut."""
        self.setStyleSheet(
            "QLabel{background:transparent;}"
            f"QLabel#key{{color:{self._KEY};font:{row_px}px monospace;}}"
            f"QLabel#value{{color:{self._VAL};font:{row_px}px monospace;}}"
        )
        self._grid.setContentsMargins(11, pad, 17, pad + 1)
        self._grid.setVerticalSpacing(gap)
        for key, value, text in self._rows:
            value.setText(text)
            key.show()   # now, not on the queued show, so the sizes below count them
            value.show()
        self.ensurePolished()
        self._height(0)

        side = 2 + self._SIDES + self._grid.horizontalSpacing() + max(
            key.sizeHint().width() for key, _, _ in self._rows)
        wraps, lines = self._rows[:self._WRAPS], self._rows[self._WRAPS:]
        # the advance is rounded, and a label wraps a text a fraction wider
        head = max(value.fontMetrics().horizontalAdvance(text) for _, value, text in wraps) + 1
        rest = max((value.sizeHint().width() for _, value, _ in lines), default=0)
        cap = max(cap, side + self._MIN_WRAP)
        width = min(max(min(side + head, cap), side + rest, self._hdr.sizeHint().width() + 2), room_w)

        room = width - side
        elided = False
        for _, value, text in lines:
            fm = value.fontMetrics()
            if fm.horizontalAdvance(text) > room:
                value.setText(fm.elidedText(text, Qt.TextElideMode.ElideRight, room))
                elided = True
        for _, value, text in wraps:
            value.setText(_breakable(text, value.fontMetrics(), room - 1))   # it measures rounded advances too
        return width, elided

    def _height(self, width: int) -> int:
        lay = self.layout()
        for part in (self._grid, lay):
            part.invalidate()
        return lay.totalHeightForWidth(width)

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Resize and not self.isHidden():
            self._fit()
        return False

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.bg_overlay))
        p.setPen(QPen(theme.border, 1))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.end()


def _breakable(text: str, fm: QFontMetrics, room: int) -> str:
    """`text` with zero-width spaces where it may wrap: after - _ or /, and in a
    run still wider than `room`, at camelCase steps or else wherever the line fills."""
    pieces = []
    for run in re.split(r"(?<=[-_/])", text):
        if fm.horizontalAdvance(run) <= room:
            pieces.append(run)
            continue
        for part in re.split(r"(?<=[a-z\d])(?=[A-Z])", run):
            while len(part) > 1 and fm.horizontalAdvance(part) > room:
                cut = next((n for n in range(len(part) - 1, 1, -1)
                            if fm.horizontalAdvance(part[:n]) <= room), 1)
                pieces.append(part[:cut])
                part = part[cut:]
            pieces.append(part)
    return "\u200b".join(p for p in pieces if p)


# ── help overlay ──────────────────────────────────────────────────────────────

def _key_tokens(key_text: str) -> list[str]:
    for sep in ("·", "/", "+"):
        key_text = key_text.replace(sep, " ")
    return [t for t in key_text.split() if t]


def _key_hit(key_text: str, char: str) -> bool:
    """Single-character query: match a whole key token, or a short one that
    contains it — so 'g' finds gg and gh, and 'c' finds m{c}."""
    for token in _key_tokens(key_text):
        low = token.lower()
        if low == char:
            return True
        if char in low and (len(low) <= 2 or (len(low) <= 4 and not low.isalpha())):
            return True
    return False


class HelpOverlay(_BaseOverlay):
    """Cheatsheet, plus a search line. Empty query shows every section;
    typing narrows it to the matching bindings."""

    _DISMISS    = (Qt.Key.Key_Escape, Qt.Key.Key_Space, Qt.Key.Key_Question)
    _BG         = theme.ref("bg_browser")
    _HEADER_BG  = theme.ref("bg_header")
    _SECTION_BG = theme.ref("bg_section_hex")
    _BORDER     = theme.ref("border_hex")
    _KEY_BG     = theme.ref("bg_hex")
    _KEY_BORDER = theme.ref("border_key_hex")
    _KEY_FG     = theme.ref("fg_help_key_hex")
    _DESC_FG    = theme.ref("fg_help_desc_hex")
    _CLOSE_FG   = theme.ref("fg_help_close_hex")
    _COLS       = 4

    _SECTIONS = [
        ("NAVIGATE", [
            ("j · h",        "prev image"),
            ("k · l",        "next image"),
            ("gg",           "first image"),
            ("gj / gk",      "next / prev folder or tree"),
            ("n / N",        "next / prev day or folder"),
            ("w / W",        "next / prev lookalike run"),
            ("G",            "last image"),
        ]),
        ("PANELS & LAYOUT", [
            ("Ctrl+hjkl",    "move between panels, sidebar"),
            ("⇧ h / l",      "left / right panel (image)"),
            ("⇧ h / l (grid)", "row start / end"),
            ("⇧ j / k",      "down / up panel"),
            ("Tab / ⇧ Tab",  "next / prev panel"),
            ("1 · 2 · 3 · 4", "single / two / three / quad"),
        ]),
        ("VIEW & SORT", [
            ("p",            "preview mode"),
            ("f",            "fullscreen preview"),
            ("Enter",        "open grid"),
            ("Esc",          "exit grid"),
            ("s",            "cycle sort"),
            ("R",            "rotate 90 CW (writes file)"),
        ]),
        ("VIDEO", [
            (";",            "play / pause, as a click"),
            ("← / →",        "back / fwd 5 s, shift 30 s"),
            (", / .",        "back / fwd one frame"),
            ("⇧ m",          "sound on / off"),
            ("[ / ] · \\",    "trim here, or drag · clear"),
            ("Ctrl+S",       "save the trim as a new clip"),
        ]),
        ("MARK & DELETE", [
            ("x",            "toggle delete mark"),
            ("Ctrl+X (grid)", "delete-mark whole row"),
            ("Ctrl+D",       "confirm & trash marked"),
            ("zd",           "static / dynamic marking"),
        ]),
        ("SELECT & FILE OPS", [
            ("Space",        "toggle selection A"),
            ("a",            "select all / none (A)"),
            ("⇧ a · F2",     "rename photo"),
            ("y",            "menu of the y options"),
            ("yy",           "copy image to clipboard"),
            ("yn / yp",      "copy file name / full path"),
            ("Ctrl+Space / e (grid)", "row into A / B"),
            ("e",            "toggle selection B"),
            ("r",            "toggle selection C"),
            ("v",            "focus selection (2-up)"),
            ("⇧ v",          "focus lookalike run"),
            ("m",            "move selection"),
            ("c",            "copy selection"),
            ("d",            "trash selection"),
            ("u",            "clear selection"),
            ("⇧ u",          "clear all selections"),
            ("Esc",          "leave focus / clear selections"),
        ]),
        ("DRAG OUT (MOUSE)", [
            ("drag",         "copy photo, or its whole selection"),
            ("Ctrl+drag",    "just this photo"),
            ("⇧ drag",       "allow a move (Thunar)"),
            ("hold, drag",   "drag the file when zoomed in"),
        ]),
        ("ZOOM & PAN", [
            ("+ / =",        "zoom in"),
            ("-",            "zoom out"),
            ("0",            "reset zoom"),
            ("↑ ↓ ← →",     "pan when zoomed"),
        ]),
        ("BROWSE", [
            ("o",            "overlay browser"),
            ("⇧ o",          "open a folder in this panel only"),
            ("b",            "show / focus / close sidebar"),
            ("h / l",        "parent / enter dir"),
            ("H / L (in browser)", "history back / fwd"),
            ("j / k",        "move cursor, sidebar shows photo"),
            ("gg / G (in browser)", "first / last entry"),
            ("↵ (in browser)", "as l; picking, the folder here"),
            ("⇧ ↵ / E",      "here / hovered, with subfolders"),
            ("l · ↵ (image)", "open its folder at it"),
            ("\'\'",           "back to the last folder"),
            ("Ctrl+O / Ctrl+I", "back / fwd through folders"),
            ("gh · gj / gk", "home dir · next / prev sibling"),
            ("Esc / q (in browser)", "close browser"),
        ]),
        ("BROWSE: MARK, FIND, SORT", [
            ("n (in browser)", "new directory"),
            ("m{c} / \'{c}",  "set / jump to mark"),
            ("um{c}",        "delete mark"),
            ("f (in browser)", "filter entries by name"),
            ("/ (in browser)", "fzf: folders, photos below"),
            ("Ctrl+j/k · Ctrl+n/p", "find results, or ↑ ↓"),
            ("PgUp/PgDn · Ctrl+w", "page · drop a word"),
            ("'x ^x x$ !x", "find: exact, start, end, not"),
            ("on om os oe",  "sort: name, mtime, size, ext"),
            ("oN oM oS oE",  "same sort the other way round"),
            ("or",           "reverse the sort"),
            ("zh · Ctrl+H",  "toggle hidden files"),
        ]),
        ("GLOBAL", [
            ("i",            "image info (per panel)"),
            ("t",            "cycle theme"),
            ("z",            "menu of the z options"),
            ("zv",           "show / hide videos"),
            ("zs",           "date sort: file / shot time"),
            ("zm",           "toggle mark persistence"),
            ("zg",           "grid bands: folder, date, off"),
            ("zb",           "highlight lookalike runs"),
            ("zf",           "find duplicate copies"),
            ("zl",           "panels follow by file name"),
            ("?",            "this help"),
            ("/",            "search keybinds"),
            ("q",            "quit (y / n)"),
        ]),
        ("UNDO", [
            ("Ctrl+U",       "undo file changes, not trash"),
            ("Ctrl+R",       "redo"),
        ]),
    ]

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._dense = False   # tighter rows, so a laptop screen holds the whole sheet
        self._build()
        self._populate("")

    def show_centered(self, search: bool = False) -> None:
        win = self.parentWidget()
        w = max(700, int(win.width()  * 0.92))
        self._dense = win.height() < 1050
        h = max(500, int(win.height() * (0.97 if self._dense else 0.92)))
        self.resize(w, h)
        x = max(0, (win.width()  - w) // 2)
        y = max(0, (win.height() - h) // 2)
        self.move(x, y)
        self._input.clear()
        self._populate("")
        self._scroll.verticalScrollBar().setValue(0)
        self.show()
        self.raise_()
        if search:
            self._focus_search()
        else:
            self._input.clearFocus()
            self.setFocus()

    # ── build ─────────────────────────────────────────────────────────────────

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QWidget()
        header.setFixedHeight(48)
        header.setStyleSheet(f"background:{self._HEADER_BG};")
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(20, 0, 20, 0)
        title_lbl = QLabel("KEYBOARD SHORTCUTS")
        title_lbl.setStyleSheet(f"""
            color:{theme.accent_hex};font-family:monospace;font-size:15px;
            font-weight:800;letter-spacing:2px;background:transparent;
        """)
        self._close_lbl = QLabel("?  Space  Esc  — close")
        self._close_lbl.setStyleSheet(f"""
            color:{self._CLOSE_FG};font-family:monospace;font-size:12px;
            font-style:italic;background:transparent;
        """)
        h_lay.addWidget(title_lbl)
        h_lay.addStretch()
        h_lay.addWidget(self._close_lbl)

        sep = QWidget()
        sep.setFixedHeight(1)
        sep.setStyleSheet(f"background:{self._BORDER};")

        search_bar = QWidget()
        search_bar.setFixedHeight(38)
        search_bar.setStyleSheet(f"background:{self._SECTION_BG};")
        s_lay = QHBoxLayout(search_bar)
        s_lay.setContentsMargins(20, 0, 20, 0)
        s_lay.setSpacing(10)
        self._prompt = QLabel("/")
        self._prompt.setStyleSheet(f"""
            color:{theme.accent_hex};font-family:monospace;font-size:15px;
            font-weight:800;background:transparent;
        """)
        self._input = QLineEdit()
        self._input.setPlaceholderText("press / to search — key or word, e.g. r, ctrl, rotate")
        self._input.setStyleSheet(f"""
            QLineEdit {{
                background:transparent;border:none;color:{theme.fg_help_search_hex};
                font-family:monospace;font-size:13px;
            }}
        """)
        self._input.textChanged.connect(self._populate)
        self._count = QLabel("")
        self._count.setStyleSheet(f"""
            color:{self._CLOSE_FG};font-family:monospace;font-size:11px;
            font-style:italic;background:transparent;
        """)
        s_lay.addWidget(self._prompt)
        s_lay.addWidget(self._input, 1)
        s_lay.addWidget(self._count)

        sep2 = QWidget()
        sep2.setFixedHeight(1)
        sep2.setStyleSheet(f"background:{self._BORDER};")

        self._body = QWidget()
        self._body.setStyleSheet(f"background:{self._BG};")
        lanes = QHBoxLayout(self._body)
        lanes.setSpacing(10)
        self._lanes: list[QVBoxLayout] = []
        for _ in range(self._COLS):
            lane = QVBoxLayout()
            lanes.addLayout(lane, stretch=1)
            self._lanes.append(lane)

        # On a short window the sheet scrolls; squeezed, the tallest card
        # clipped its key labels.
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setWidget(self._body)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(f"""
            QScrollArea{{border:none;background:{self._BG};}}
            QScrollBar:vertical{{background:{theme.bg_thumb_hex};width:6px;border:none;}}
            QScrollBar::handle:vertical{{background:{theme.scroll_handle_hex};border-radius:3px;min-height:20px;}}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0;}}
        """)

        root.addWidget(header)
        root.addWidget(sep)
        root.addWidget(search_bar)
        root.addWidget(sep2)
        root.addWidget(self._scroll, stretch=1)

    # ── search ────────────────────────────────────────────────────────────────

    def _filtered(self, query: str) -> list[tuple[str, list]]:
        q = query.strip().lower()
        if not q:
            return self._SECTIONS

        def keep(items, pred):
            out = []
            for section, entries in self._SECTIONS:
                hits = [e for e in entries if pred(e)]
                if hits:
                    out.append((section, hits))
            return out

        if len(q) == 1:
            hits = keep(self._SECTIONS, lambda e: _key_hit(e[0], q))
            if hits:
                return hits
        return keep(self._SECTIONS,
                    lambda e: q in e[0].lower() or q in e[1].lower())

    def _populate(self, query: str) -> None:
        for lane in self._lanes:
            while lane.count():
                item = lane.takeAt(0)
                w = item.widget()
                if w:
                    w.setParent(None)  # type: ignore[call-overload]
                    w.deleteLater()

        gap = 6 if self._dense else 10
        self._body.layout().setContentsMargins(*(10 if self._dense else 14,) * 4)
        for lane in self._lanes:
            lane.setSpacing(gap)

        sections = self._filtered(query)
        shown = sum(len(items) for _, items in sections)
        total = sum(len(items) for _, items in self._SECTIONS)
        self._count.setText(
            f"{shown} of {total}" if query.strip() else f"{total} bindings"
        )

        if not sections:
            empty = QLabel("no matching keybind")
            empty.setStyleSheet(f"""
                color:{self._CLOSE_FG};font-family:monospace;font-size:13px;
                font-style:italic;background:transparent;
            """)
            self._lanes[0].addWidget(empty)
            for lane in self._lanes:
                lane.addStretch(1)
            return

        # Each card goes to the shortest lane so far. In a plain grid the
        # tallest card set the height of its whole row and the last card sat
        # alone on a third one, which no longer fit a 1000 px window.
        heights = [0] * self._COLS
        for sec_title, items in sections:
            lane = heights.index(min(heights))
            self._lanes[lane].addWidget(self._make_section(sec_title, items))
            heights[lane] += len(items) + 2   # the title and padding take about two rows
        for lane in self._lanes:
            lane.addStretch(1)

    def _make_section(self, title: str, items: list) -> QWidget:
        outer = QWidget()
        outer.setObjectName("sec")
        outer.setStyleSheet(f"""
            QWidget#sec {{
                background:{self._SECTION_BG};
                border:1px solid {self._BORDER};
                border-radius:4px;
            }}
        """)
        dense = self._dense
        vbox = QVBoxLayout(outer)
        vbox.setContentsMargins(10, 5 if dense else 8, 10, 6 if dense else 10)
        vbox.setSpacing(0 if dense else 3)
        sec_title = QLabel(title)
        sec_title.setStyleSheet(f"""
            color:{theme.accent_hex};font-family:monospace;font-size:12px;
            font-weight:900;letter-spacing:1px;padding-bottom:{3 if dense else 5}px;
            border-bottom:1px solid {self._BORDER};background:transparent;
        """)
        vbox.addWidget(sec_title)
        for key_text, desc_text in items:
            row = QWidget()
            row.setStyleSheet("background:transparent;")
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(0, 1 if dense else 2, 0, 1 if dense else 2)
            r_lay.setSpacing(8)
            key_lbl = QLabel(key_text)
            key_lbl.setStyleSheet(f"""
                color:{self._KEY_FG};background:{self._KEY_BG};
                border:1px solid {self._KEY_BORDER};border-radius:3px;
                font-family:monospace;font-size:11px;font-weight:700;
                padding:{1 if dense else 2}px 6px;
            """)
            desc_lbl = QLabel(desc_text)
            desc_lbl.setStyleSheet(f"""
                color:{self._DESC_FG};font-family:monospace;
                font-size:11px;background:transparent;
            """)
            r_lay.addWidget(key_lbl)
            r_lay.addWidget(desc_lbl)
            r_lay.addStretch()
            vbox.addWidget(row)
        vbox.addStretch()
        return outer

    # ── keys ──────────────────────────────────────────────────────────────────

    def _focus_search(self) -> None:
        self._input.setFocus()
        self._close_lbl.setText("Esc — close")

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if self._input.hasFocus():
            if key == Qt.Key.Key_Escape:
                if self._input.text():
                    self._input.clear()
                else:
                    self._dismiss()
                return
            self._input.keyPressEvent(event)
            return
        if key == Qt.Key.Key_Slash:
            self._focus_search()
            return
        step = {Qt.Key.Key_J: 60, Qt.Key.Key_Down: 60,
                Qt.Key.Key_K: -60, Qt.Key.Key_Up: -60}.get(key)
        if step:
            bar = self._scroll.verticalScrollBar()
            bar.setValue(bar.value() + step)
            return
        super().keyPressEvent(event)

    def _dismiss(self) -> None:
        self._input.clear()
        self._input.clearFocus()
        self._close_lbl.setText("?  Space  Esc  — close")
        super()._dismiss()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(self._BG))
        p.setPen(QPen(QColor(self._BORDER), 1))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.end()


# ── selection picker overlay ──────────────────────────────────────────────────

def _gap(height: int, color: str = "transparent") -> QWidget:
    """A spacer, or a rule when given a color."""
    w = QWidget()
    w.setFixedHeight(height)
    w.setStyleSheet(f"background:{color};")
    return w


class _KeyMenu(_BaseOverlay):
    """A card over the middle of the window: a title, one row per key and a
    hint line. A window too narrow for it wraps the text rather than cut it."""

    _DISMISS = (Qt.Key.Key_Escape,)
    _MIN_W = 340

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._wraps: list[QLabel] = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 22, 28, 24)
        outer.setSpacing(0)
        self._vbox = outer

    def _begin(self, title: str) -> None:
        while self._vbox.count():
            item = self._vbox.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        label = QLabel(title)
        label.setStyleSheet(
            f"color:{theme.accent_hex};font:900 14px monospace;letter-spacing:2px;"
            "background:transparent;padding-bottom:12px;"
        )
        self._wraps = [label]
        self._vbox.addWidget(label)
        self._vbox.addWidget(_gap(1, theme.rule_hex))
        self._vbox.addWidget(_gap(12))

    def _add_row(self, key_text: str, text: str, color: str | None = None) -> QWidget:
        """A key in a box, in `color` or dimmed without one, and what it does."""
        row = QWidget()
        row.setStyleSheet("background:transparent;")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 5, 0, 5)
        rl.setSpacing(16)
        key_lbl = QLabel(key_text)
        self._style_key(key_lbl, color or theme.fg_dim_hex, color or theme.border_hex)
        key_lbl.setMinimumWidth(70)
        key_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc_lbl = QLabel(text)
        desc_lbl.setStyleSheet(f"color:{theme.text_hex};font:13px monospace;background:transparent;")
        self._wraps.append(desc_lbl)
        rl.addWidget(key_lbl, 0, Qt.AlignmentFlag.AlignTop)
        rl.addWidget(desc_lbl, 1)
        self._vbox.addWidget(row)
        return row

    @staticmethod
    def _style_key(label: QLabel, fg: str, border: str) -> None:
        label.setStyleSheet(
            f"color:{fg};background:{theme.bg_chip_hex};border:2px solid {border};"
            "border-radius:4px;font:700 13px monospace;padding:4px 10px;"
        )

    def _end(self, hint: str) -> None:
        self._vbox.addWidget(_gap(10))
        self._vbox.addWidget(_gap(1, theme.rule_dim_hex))
        self._vbox.addWidget(_gap(8))
        label = QLabel(hint)
        label.setStyleSheet(f"color:{theme.fg_prompt_hint_hex};font:10px monospace;background:transparent;")
        self._wraps.append(label)
        self._vbox.addWidget(label)
        self._fit()

    def _fit(self) -> None:
        """Its own width where the window has room, else the window's less a
        margin, the text wrapped to it; then centered and shown."""
        win = self.parentWidget()
        for label in self._wraps:
            label.setWordWrap(False)
        natural = max(self._MIN_W, self.sizeHint().width())
        room = win.width() - 40 if win.width() > 360 else win.width()
        width = min(natural, room)
        if width < natural:
            for label in self._wraps:
                label.setWordWrap(True)
        # A child widget does not take its layout's height for a width on its own.
        lay = self._vbox
        self.setFixedWidth(width)
        lay.activate()
        height = (lay.totalHeightForWidth(width) if lay.hasHeightForWidth()
                  else self.sizeHint().height())
        self.resize(width, height)
        self.move(max(0, (win.width() - width) // 2), max(0, (win.height() - height) // 2))
        self.show()
        self.raise_()
        self.setFocus()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.bg_prompt_hex))
        p.setPen(QPen(theme.accent, 2))
        p.drawRect(self.rect().adjusted(1, 1, -2, -2))
        p.end()


class SelectionPickerOverlay(_KeyMenu):
    picked = pyqtSignal(object)  # emits Mark
    picked_focus = pyqtSignal()  # the focused photo rather than a selection
    canceled = pyqtSignal()     # dismissed without choosing

    _COLORS = {
        Mark.SELECT_B: theme.mark_b_hex,
        Mark.SELECT_C: theme.mark_c_hex,
    }
    _KEY_LABELS = {
        Mark.SELECT_A: "Space",
        Mark.SELECT_B: "e",
        Mark.SELECT_C: "r",
    }
    _NAMES = {
        Mark.SELECT_A: "A",
        Mark.SELECT_B: "B",
        Mark.SELECT_C: "C",
    }
    _OP_NAMES = {
        "move":   "MOVE",
        "copy":   "COPY",
        "delete": "TRASH",
        "clear":  "CLEAR",
        "focus":  "FOCUS",
        "yank":   "COPY TO CLIPBOARD",
    }

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._active: list[Mark] = []

    def show_for(self, op: str, active: list[Mark], state: AppState,
                 focus_label: str | None = None) -> None:
        self._active = list(active)
        self._focus_label = focus_label
        self._picked = False
        self._begin(f"PICK SELECTION  →  {self._OP_NAMES[op]}")
        for mark in active:
            color = theme.mark_a_hex if mark == Mark.SELECT_A else self._COLORS[mark]
            self._add_row(self._KEY_LABELS[mark],
                          f"Selection {self._NAMES[mark]}   {media.counted(state.get_selection(mark))}",
                          color)
        if focus_label:
            self._add_row("y", focus_label)
        self._end("Esc  cancel")

    def _dismiss(self) -> None:
        if not getattr(self, "_picked", False):
            self.canceled.emit()
        super()._dismiss()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier
                                | Qt.KeyboardModifier.AltModifier):
            return   # ctrl chords are not selection keys — Ctrl+R is redo, not "pick C"
        if key == Qt.Key.Key_Y and getattr(self, "_focus_label", None):
            self._picked = True
            self.picked_focus.emit()
            self._dismiss()
            return
        if key == Qt.Key.Key_Space and Mark.SELECT_A in self._active:
            self._picked = True
            self.picked.emit(Mark.SELECT_A)
            self._dismiss()
        elif key == Qt.Key.Key_E and Mark.SELECT_B in self._active:
            self._picked = True
            self.picked.emit(Mark.SELECT_B)
            self._dismiss()
        elif key == Qt.Key.Key_R and Mark.SELECT_C in self._active:
            self._picked = True
            self.picked.emit(Mark.SELECT_C)
            self._dismiss()
        else:
            super().keyPressEvent(event)


class ChoiceOverlay(_KeyMenu):
    """One of a few choices, each on a letter key and a click. Enter takes the first."""

    chosen = pyqtSignal(object)

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._rows: list[tuple[QWidget, object]] = []
        self._lit: int | None = None       # the row under the pointer
        self._pressed: int | None = None
        self.setMouseTracking(True)

    def show_for(self, title: str, rows: list[tuple[str, object, str]], hint: str) -> None:
        """Rows are (key letter, value it chooses, what it does)."""
        self._values = {ord(key.upper()): value for key, value, _ in rows}
        self._first = rows[0][1]
        self._begin(title)
        self._rows, self._pressed = [], None
        for key, value, text in rows:
            row = self._add_row(key, text)
            row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self._rows.append((row, value))
        self._light(None)
        self._end(hint)

    def is_up(self) -> bool:
        return not self.isHidden()   # isVisible is false over a window not shown yet

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier
                                | Qt.KeyboardModifier.AltModifier):
            return
        key = event.key()
        value = (self._first if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                 else self._values.get(key))
        if value is None:
            super().keyPressEvent(event)
            return
        self._choose(value)

    def _choose(self, value) -> None:
        self._dismiss()
        self.chosen.emit(value)

    def _band(self, row: QWidget) -> QRect:
        return row.geometry().adjusted(-10, 0, 10, 0)

    def _row_at(self, pos: QPoint) -> int | None:
        return next((i for i, (row, _) in enumerate(self._rows) if self._band(row).contains(pos)), None)

    def _light(self, i: int | None) -> None:
        self._lit = i
        for n, (row, _) in enumerate(self._rows):
            fg, border = ((theme.text_bright_hex, theme.accent_hex) if n == i
                          else (theme.accent_hex,) * 2 if n == 0 else (theme.fg_dim_hex, theme.border_hex))
            self._style_key(row.layout().itemAt(0).widget(), fg, border)
        self.setCursor(Qt.CursorShape.ArrowCursor if i is None else Qt.CursorShape.PointingHandCursor)
        self.update()

    def enterEvent(self, event) -> None:
        self._light(self._row_at(event.position().toPoint()))

    def leaveEvent(self, _event) -> None:
        self._light(None)

    def mouseMoveEvent(self, event) -> None:
        under = self._row_at(event.pos())
        if under != self._lit:
            self._light(under)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._row_at(event.pos())

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        pressed, self._pressed = self._pressed, None
        if pressed is not None and pressed == self._row_at(event.pos()):
            app = QApplication.instance()
            app.installEventFilter(self)
            QTimer.singleShot(app.doubleClickInterval(), self._pass_clicks)
            self._choose(self._rows[pressed][1])

    def mouseDoubleClickEvent(self, _event) -> None:
        """Not an answer: its first click may be the one that opened the question."""

    def eventFilter(self, _obj, event) -> bool:
        """The second click of a double click on a row would go to what lies under it."""
        return event.type() == QEvent.Type.MouseButtonDblClick

    def _pass_clicks(self) -> None:
        QApplication.instance().removeEventFilter(self)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._lit is not None:
            p = QPainter(self)
            p.fillRect(self._band(self._rows[self._lit][0]), QColor(theme.bg_cursor))
            p.end()


# ── rename prompt ─────────────────────────────────────────────────────────────

class _NameField(QLineEdit):
    """Keeps every key it gets. One it has no use for would go on up to the
    window and run there, Ctrl+R as redo."""

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.ignore()   # the prompt's: cancel, or rename
            return
        # Left and Right drop the selection at its edge, so Right lands before
        # the extension. Qt does that only under some platform themes.
        if self.hasSelectedText() and event.modifiers() in (
                Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
            if event.key() == Qt.Key.Key_Left:
                self.setCursorPosition(self.selectionStart())
                return
            if event.key() == Qt.Key.Key_Right:
                self.setCursorPosition(self.selectionEnd())
                return
        super().keyPressEvent(event)
        event.accept()


class RenameOverlay(_BaseOverlay):
    """A line to type a photo's new name in, the name selected up to its
    extension. A name that is refused says why under it and the prompt stays."""

    submitted = pyqtSignal(object, str)   # the photo, the name typed

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._path: Path | None = None
        self._back: QWidget | None = None   # had the focus before, gets it back
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 16)
        lay.setSpacing(10)
        self._title = QLabel("RENAME")
        self._edit = _NameField()
        self._note = QLabel("")
        self._note.setWordWrap(True)   # a narrow window wraps the reason rather than cut it
        theme.style(self._note, lambda: (
            f"color:{theme.error_hex};font:12px monospace;background:transparent;"))
        self._note.hide()
        hint = QLabel("Enter  rename    Esc  cancel")
        theme.style(hint, lambda: (
            f"color:{theme.fg_prompt_hint_hex};font:10px monospace;background:transparent;"))
        lay.addWidget(self._title)
        lay.addWidget(self._edit)
        lay.addWidget(self._note)
        lay.addWidget(hint, 0, Qt.AlignmentFlag.AlignRight)
        self.restyle()

    def restyle(self) -> None:
        self._title.setStyleSheet(
            f"color:{theme.accent_hex};font:900 14px monospace;letter-spacing:2px;"
            "background:transparent;"
        )
        self._edit.setStyleSheet(
            f"QLineEdit {{ background:{theme.bg_hex};color:{theme.text_hex};"
            f"border:1px solid {theme.border_key_hex};"
            "border-radius:3px;padding:4px 6px;font:13px monospace;"
            f"selection-background-color:{theme.accent_hex};selection-color:{theme.on_accent_hex}; }}"
        )
        self.update()

    def show_for(self, path: Path, back: QWidget) -> None:
        self._path, self._back = path, back
        self._note.hide()
        self._edit.setText(path.name)
        win = self.parentWidget()
        self.setFixedWidth(min(560, max(320, win.width() - 40), win.width()))
        self._center_on(win)
        self._edit.setFocus()
        self._edit.setSelection(0, len(path.stem))   # Right lands before the extension

    def is_up(self) -> bool:
        return not self.isHidden()   # isVisible is false over a window not shown yet

    def refuse(self, reason: str) -> None:
        self._note.setText(reason)
        self._note.show()
        # A child widget does not grow with its layout: fit the wrapped note
        # at this width, and keep the prompt inside the window.
        self.resize(self.width(), self.layout().totalHeightForWidth(self.width()))
        win = self.parentWidget()
        self.move(self.x(), max(0, min(self.y(), win.height() - self.height())))

    def close_prompt(self) -> None:
        self.hide()
        back = self._back
        self._path = self._back = None
        (back if back is not None and back.isVisible() else self.parentWidget()).setFocus()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.close_prompt()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.submitted.emit(self._path, self._edit.text())
        else:
            self._edit.keyPressEvent(event)   # a key the window handed on
        event.accept()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(theme.bg_prompt_hex))
        p.setPen(QPen(theme.accent, 2))
        p.drawRect(self.rect().adjusted(1, 1, -2, -2))
        p.end()


@dataclasses.dataclass
class _FocusReturn:
    """The layout a focus goes back to when it ends."""
    mode: int
    active: int
    paths: list                         # what each panel showed
    run_start: int | None = None        # a run: where it sat in the full list
    grids: dict = dataclasses.field(default_factory=dict)   # grid slot -> cursor photo
    preview: bool = False


@dataclasses.dataclass
class _SplitReturn:
    """The split layout a focus or preview of one folder goes back to.
    Each panel is (open, index, photo, view, grid cursor, its photo)."""
    mode: int
    active: int
    panels: list


def _spot(images: list, photo, idx: int | None) -> int | None:
    """Where a panel goes back to in `images`: its photo, else the place it
    was, else nowhere."""
    if photo in images:
        return images.index(photo)
    if idx is None or not images:
        return None
    return min(idx, len(images) - 1)


def _landing(before: list, kept: set, i: int) -> int:
    """Where position i in before lands once only the kept photos are left:
    on the same photo, or on the next one kept when it went."""
    return min(sum(p in kept for p in before[:i]), max(len(kept) - 1, 0))


class MainWindow(QMainWindow):
    def __init__(self, state: AppState, loader: ImageLoader, initial_idx: int | None = None):
        super().__init__()
        self.loader = loader
        self._opens = Opens()
        first = self._opens.add(state, folder_mtime(state.directory))
        self._jumps = Jumps.load()
        self._replaying = False   # a Ctrl+O / Ctrl+I open, which adds nothing to the jump list

        self.mode = 1
        self.active_panel = 0
        n = len(state.images)
        if initial_idx is None:   # no photo asked for: the one last viewed there
            initial_idx = _spot(state.images, self._jumps.photo(state.directory), 0)
        self.panel_imgs: list[int | None] = [
            initial_idx if n else None,
            1 if n > 1 else None,
            2 if n > 2 else None,
            3 if n > 3 else None,
        ]
        self._slot_mode: list[str] = ["image"] * 4  # "image" | "grid"
        self._last_grid_key: tuple[int, bool] | None = None   # for gg detection
        self._last_image_key: tuple[int, bool] | None = None  # for gg detection
        self._preview_mode = False       # grid-left + live-preview-right
        self._preview_fullscreen = False # preview mode with grid hidden
        self._pending_op: str | None = None   # "move" | "copy" | "delete"
        self._pending_sel: Mark | None = None # selection chosen for pending op
        self._sidebar_pick_mode = False
        self._browser_active = False
        self._browser_target: int | None = None   # the panel a pick opens in, None for all
        self._browser_slot: int | None = None     # the panel the browser sits inside, if any
        self._browser_info = False                # that panel's info was up when it opened
        self._op_src: Open | None = None          # the folder a move or copy picks for
        self._parked: list[Open] = []             # folders a focus or preview hides
        self._split_return: _SplitReturn | None = None
        self._chord_prefix: str | None = None
        self._chord_timer = QTimer(self)
        self._chord_timer.setSingleShot(True)
        self._chord_timer.setInterval(4000)
        self._chord_timer.timeout.connect(self._chord_timeout)
        self._flash_until = None
        self._flash_notes: list[str] | None = None   # held for one flash while a layout is put back
        self._history = History()
        self._ops_busy = False
        self._dragging = False
        self._moving_out = False   # in a drag that lets the other app move the files
        self._leave_watch = LeaveWatch(self)
        self._leave_watch.left.connect(self._on_dragged_away)
        self._gone: set[Path] = set()   # moved away by a drop, view not refreshed yet
        self._gone_timer = QTimer(self)
        self._gone_timer.setSingleShot(True)
        self._gone_timer.setInterval(500)
        self._gone_timer.timeout.connect(self._drop_gone)
        self._folder_watch = QFileSystemWatcher(self)
        self._folder_watch.directoryChanged.connect(self._on_folder_changed)
        # A write in place reaches only a watch on the file itself.
        self._folder_watch.fileChanged.connect(self._on_folder_changed)
        self._relist_timer = QTimer(self)
        self._relist_timer.setSingleShot(True)
        self._relist_timer.setInterval(RELIST_MS)
        self._relist_timer.timeout.connect(self._relist)
        self._relist_since: float | None = None
        self._folder_check = QTimer(self)
        self._folder_check.setInterval(FOLDER_CHECK_MS)
        self._folder_check.timeout.connect(self._check_folders)
        self._folder_ids: dict[str, tuple] = {}   # watched folder -> the directory it was then
        self._arriving: dict[Path, tuple] = {}   # new or rewritten file -> (stat seen, since when)
        self._sigs: dict[Path, tuple | None] = {}   # listed photo -> its stat when last loaded
        self._unwatched: set[str] = set()   # photos the watch refused, tried again on a relist
        self._pending_yank: Path | None = None
        self._ipc_pending: tuple | None = None   # (path, recursive), plus the panel for one panel
        self._session_timer = QTimer(self)
        self._session_timer.setSingleShot(True)
        self._session_timer.setInterval(1200)
        self._session_timer.timeout.connect(self._save_session)

        self._player: ClipPlayer | None = None   # made for the first video
        self._clip_at: tuple[int, Path] | None = None   # the panel and video it is on
        self._clip_sigs: list[tuple | None] = [None] * 4   # each panel's video as it was on disk
        self._ranges: dict[Path, _Range] = {}   # set to trim, kept while the app runs
        self._snap: _Snap | None = None
        self._bound_drag: bool | None = None   # a trim handle moves, and whether the video played before
        self._sounds: dict[tuple, bytes | None] = {}   # (video, as it was) -> its peaks, the newest last
        self._sound_reads: dict[tuple, threading.Event] = {}   # and what ends the reads that run
        self._sound_pool = QThreadPool(self)   # its own, or a trim waits behind the reads
        self._sound_pool.setMaxThreadCount(2)
        self._trim_ask: tuple[Path, tuple] | None = None   # the video and range the save prompt is for
        self._edit_stop: threading.Event | None = None   # ends the cut or turn that runs
        self._clip_look = QTimer(self)   # a layout change hides and shows a panel in one call
        self._clip_look.setSingleShot(True)
        self._clip_look.setInterval(0)
        self._clip_look.timeout.connect(self._follow_clip)
        self._clip_rest = QTimer(self)
        self._clip_rest.setSingleShot(True)
        self._clip_rest.setInterval(_CLIP_REST_MS)
        self._clip_rest.timeout.connect(self._clip_rested)

        # the desktop theme switcher flips a symlink; a stat every 2 s follows it
        self._theme_timer = QTimer(self)
        self._theme_timer.setInterval(2000)
        self._theme_timer.timeout.connect(self._follow_desktop_theme)
        self._theme_timer.start()

        self.setWindowTitle("photocull")
        self.resize(1400, 900)
        self._dark_style()
        self._setup_ui(state)
        self._help_overlay = HelpOverlay(self)
        self._chord_menu = KeyPopup(self)
        self._sel_picker = SelectionPickerOverlay(self)
        self._sel_picker.picked.connect(self._on_sel_picked)
        self._sel_picker.picked_focus.connect(self._on_yank_focus)
        self._sel_picker.canceled.connect(self._cancel_pick_mode)
        self._rename_prompt = RenameOverlay(self)
        self._rename_prompt.submitted.connect(self._rename_photo)
        self._layout_prompt = ChoiceOverlay(self)   # which folders fewer panels keep
        self._layout_prompt.chosen.connect(self._on_layout_chosen)
        self._layout_to = 1
        self._layout_from = 0   # the active panel the prompt's rows were named from
        self._trim_prompt = ChoiceOverlay(self)
        self._trim_prompt.chosen.connect(self._on_trim_chosen)
        self._info_overlays: list[InfoOverlay] = [
            InfoOverlay(self._stacks[i], self._img_panels[i]) for i in range(4)
        ]
        self._clip_rows: dict[Path, tuple] = {}   # video -> (key, its info rows)
        self._reading_rows = False
        self._ensure_exif(state)
        self._apply_mode()
        self._refresh_all()
        self._update_status()
        self._restore_session(first)
        self._prefetch_visible()
        self._watch_folder()
        if initial_idx:
            QTimer.singleShot(0, self._scroll_strip_to_active)   # once shown: no width yet
        if not state.images:
            QTimer.singleShot(150, self._open_overlay)   # bound: dropped if the window goes first

        loader.full_ready.connect(self._on_full_ready)

    # ── open folders ──────────────────────────────────────────────────────────

    @property
    def state(self) -> AppState:
        """The active panel's folder."""
        return self._img_panels[self.active_panel].state

    def state_for(self, slot: int) -> AppState:
        return self._img_panels[slot].state

    def slots_of(self, st: AppState) -> list[int]:
        """The panels bound to `st`, the ones past the layout too."""
        return [s for s in range(4) if self._img_panels[s].state is st]

    def _open_of(self, st: AppState) -> Open | None:
        return self._opens.of(st)

    def _held(self) -> list[Open]:
        """The folders the panels show, the main one first, then the ones
        a focus or preview hides."""
        held: list[Open] = []
        for slot in range(4):
            op = self._opens.of(self.state_for(slot))
            if op is not None and op not in held:
                held.append(op)
        return held + [op for op in self._parked if op not in held]

    def _split(self) -> bool:
        """Whether the panels show more than one folder."""
        main = self.state_for(0)
        return any(self.state_for(s) is not main for s in range(1, 4))

    def _multi(self) -> bool:
        """Whether more than one folder is open, shown or hidden by a focus."""
        return self._split() or bool(self._parked)

    def _live(self, st: AppState) -> AppState | None:
        """The state a panel holds now for the folder `st` was, if one does:
        work that finished after a reload lands on the reloaded list."""
        return next((op.state for op in self._held()
                     if op.state.directory == st.directory
                     and op.state.recursive == st.recursive), None)

    def _listing(self, path: Path) -> Open | None:
        """The open folder whose list holds `path`."""
        for op in self._held():
            st = op.state
            if path in (st.full_images if st.full_images is not None else st.images):
                return op
        return None

    def _bind(self, slot: int, st: AppState) -> None:
        self._img_panels[slot].state = st
        self._grid_panels[slot].state = st

    def _rebind(self, slot: int, st: AppState, idx: int | None) -> None:
        """Put a panel on photo `idx` of `st`, back in the image view when
        its folder changes."""
        if self.state_for(slot) is not st:
            if slot == self._browser_slot:
                self._close_browser()   # the page change would hide it with keys still going to it
            self._bind(slot, st)
            self._slot_mode[slot] = "image"
            self._stacks[slot].setCurrentIndex(0)
            self._grid_panels[slot]._sel = idx or 0
        self.panel_imgs[slot] = idx

    def _hide_rest(self) -> None:
        """Panels past the layout follow the main folder and show nothing."""
        main = self.state_for(0)
        for slot in range(self.mode, 4):
            if self.state_for(slot) is not main:
                self._rebind(slot, main, None)
            self.panel_imgs[slot] = None

    def _release(self) -> list[Open]:
        """Save and drop the folders no panel shows any more. Each takes its
        own marks along, and the folders left share theirs anew."""
        held = self._held()
        gone = [op for op in self._opens if op not in held]
        for op in gone:
            self._save_open(op)   # still shared: it saves only the photos it lists
            self._opens.drop(op)
            op.state.unshare()
        if gone:
            self._jumps.save()   # the photo each was left on
        self._opens.regroup(held)
        return gone

    def _marks_per_folder(self, skip: AppState | None = None) -> str:
        """The delete marks in each open folder but that of `skip`, as
        "2 in A/, 1 in C/", or "" when there are none. A photo two folders
        list counts once, under the first."""
        counted = set(skip.marked()) if skip is not None else set()
        parts = []
        for op in self._held():
            if op.state is skip:
                continue
            new = [p for p in op.state.marked() if p not in counted]
            counted.update(new)
            if new:
                parts.append(f"{len(new)} in {op.name}/")
        return ", ".join(parts)

    def _marked_all(self) -> set[Path]:
        """The photos marked for deletion in every open folder."""
        return {p for op in self._held() for p in op.state.marked()}

    def _flash_closed(self, closed: list[Open]) -> None:
        """Name the folders that closed, with the marks they took along that
        no folder still open lists."""
        kept = "kept" if settings.persist_marks else "forgotten"
        shown = {p for op in self._held() for p in self._full_list(op.state)}
        names = []
        for op in closed:
            n = len(set(op.state.marked()) - shown)
            names.append(f"{op.name}/ ({n} marked, {kept})" if n else f"{op.name}/")
        self._flash("Closed " + ", ".join(names), 4000)

    @property
    def _focus_return(self) -> _FocusReturn | None:
        return self._open_of(self.state).focus_return

    @_focus_return.setter
    def _focus_return(self, back: _FocusReturn | None) -> None:
        self._open_of(self.state).focus_return = back

    @property
    def _session_carried(self) -> dict:
        return self._open_of(self.state).carried

    @property
    def _session_seen(self) -> tuple:
        return self._open_of(self.state).seen

    @_session_seen.setter
    def _session_seen(self, seen: tuple) -> None:
        self._open_of(self.state).seen = seen

    # ── style ─────────────────────────────────────────────────────────────────

    def _dark_style(self):
        self.setStyleSheet(f"""
            QMainWindow, QWidget {{ background: {theme.bg_hex}; color: {theme.text_hex}; }}
            QStatusBar {{ background: {theme.bg_thumb_hex}; color: {theme.fg_status_hex}; font-size: 11px; padding: 2px 8px; }}
            QMessageBox {{ background: {theme.bg_section_hex}; color: {theme.text_hex}; }}
            QPushButton {{ background: {theme.bg_button_hex}; color: {theme.text_hex}; border: 1px solid {theme.border_button_hex}; padding: 4px 12px; }}
            QPushButton:hover {{ background: {theme.bg_button_hover_hex}; }}
            QScrollBar:horizontal {{ background: {theme.bg_thumb_hex}; height: 14px; }}
            QScrollBar::handle:horizontal {{ background: {theme.scroll_handle_h_hex}; min-width: 30px; border-radius: 3px; }}
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
        """)

    def _cycle_theme(self) -> None:
        names = list(theme.PRESETS.keys())
        current_name = theme.current().name
        at = names.index(current_name) if current_name in names else -1   # -1: the desktop theme
        next_name = names[(at + 1) % len(names)]
        theme.set_current(next_name)
        self._apply_theme()
        self._flash(f"Theme: {next_name}", 2000)

    def _chord_timeout(self) -> None:
        self._chord_prefix = None
        self._chord_menu.hide()

    def _show_chord_menu(self) -> None:
        entries = [
            ("h", "hidden files", "shown" if settings.show_hidden else "hidden"),
            ("v", "videos", "shown" if settings.show_videos else "hidden"),
            ("d", "marking", "dynamic" if settings.dynamic_select else "static"),
            ("s", "date sort", "shot time" if settings.date_source == "capture" else "file time"),
            ("m", "remember marks", "on" if settings.persist_marks else "off"),
            ("g", "grid bands", _BANDS[settings.grouping(self.state.recursive)]),
            ("b", "lookalike runs", "on" if settings.group_similar else "off"),
            ("f", "find duplicates", ""),
            ("l", "linked panels", "on" if settings.link_names else "off"),
        ]
        # The rest act on the panels, which the overlay browser hides
        self._show_keys("SETTINGS", entries[:2] if self._browser_active else entries)

    def _start_yank_chord(self) -> None:
        self._chord_prefix = "y"
        self._chord_timer.start()
        path = self._current_path(self.active_panel)
        self._show_keys("COPY TO CLIPBOARD", [
            ("y", "video" if path is not None and media.is_video_name(path.name) else "image", ""),
            ("n", "file name", ""),
            ("p", "full path", ""),
        ])

    def _show_keys(self, title: str, entries: list[tuple[str, str, str]]) -> None:
        """A chord's keys in the browsers' popup, over the open browser or the panels."""
        if self._browser_active:
            area = self._embedded_browser.popup_area(self)
        else:
            area = self._panels_area()
        self._chord_menu.show_keys(title, [(*entry, False) for entry in entries], area)
        self._chord_menu.show()
        self._chord_menu.raise_()

    def _show_jump_menu(self) -> None:
        """The folders ' goes to: the one this panel left last, then the marks.
        From a preview the split comes back first, so its active panel's."""
        split = self._split_return
        slot = split.active if split is not None and self._preview_mode else self.active_panel
        back = self._jumps.previous(slot)
        rows = [("'", tilde(back[0]), False)] if back else []
        rows += [(ch, tilde(path), path == self.state.directory)
                 for ch, path in sorted(folder_marks().items())]
        self._chord_menu.show_marks("JUMP TO FOLDER  —  press its mark, ' = last folder", rows,
                                    "(no marks set; set them in the browser with m)",
                                    self._panels_area())
        self._chord_menu.show()
        self._chord_menu.raise_()

    def _panels_area(self) -> QRect:
        return QRect(self._comp_wrapper.mapTo(self, QPoint(0, 0)), self._comp_wrapper.size())

    def _toggle_hidden(self) -> None:
        self._toggle_listed("Hidden files", settings.toggle_show_hidden)

    def _toggle_videos(self) -> None:
        self._toggle_listed("Videos", settings.toggle_show_videos, stay=True)

    def _toggle_listed(self, what: str, toggle, stay: bool = False) -> None:
        """Flip what the folders list, and list the open ones again."""
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        # Flush pending marks before the rebuild re-reads them off disk,
        # otherwise a stale record overwrites what the user just did.
        opens = self._held()
        for op in opens:
            if not os.access(op.state.directory, os.R_OK | os.X_OK):
                self._flash(f"Cannot read {op.state.directory}", 4000)
                return
        self._session_timer.stop()
        self._save_session()
        label = "shown" if toggle() else "hidden"

        tracked = self._sidebar_tracks()
        listed = {p for op in opens for p in self._full_list(op.state)}
        for op in opens:
            self._rescan(op, stay)
        if self._split_return is not None and not self.state.focused and not self._preview_mode:
            self._open_of(self.state).focus_return = None   # the focus went out of view with its photos
            self._resplit(self._current_path(self.active_panel))
        self.thumb_bar.state = self.state
        self.thumb_bar.rebuild()
        self._scroll_strip_to_active()
        self._refresh_all()
        restored = False
        for op in opens:
            restored = self._restore_session(op, listed) or restored
            # A photo just shown in two folders takes the flags of the first
            # restored, as at a layout restore: a saved x is never added on top.
            listed.update(self._full_list(op.state))
        self._update_status()
        self._watch_folder()

        # Re-list whichever browser is open.
        if self._browser_active:
            self._embedded_browser.set_directory(self._embedded_browser._current)
        if self._sidebar.isVisible():
            self._sidebar.set_directory(self._sidebar._current)
            self._carry_sidebar(tracked)   # onto a photo just shown, or out of a round just hidden

        if not restored:
            self._flash(f"{what}: {label}", 2000)

    def _rescan(self, op: Open, stay: bool = False) -> None:
        """List an open folder again, keeping marks, selections and focus for
        the files still there, and its panels on the new list: at the same
        place, or with `stay` on their photo or the next one still listed. A
        video always stays, as it may be playing."""
        old = op.state
        st = AppState.from_directory(old.directory, old.recursive)
        st.shared = old.shared
        keep = set(st.images)
        # Files that just went out of view keep their marks in the carried record,
        # otherwise the next save would drop them for good.
        for path in {p for p, _ in old.owned(old.marks) + old.owned(old.selections)} - keep:
            rec = session.record_for(path, old.marks.get(path), old.selections.get(path))
            if rec:
                op.carried[st.rel(path)] = rec
        if old.shared:
            # The dicts stay shared; they drop only what no folder sharing them lists.
            others = {p for o in self._opens.partners(op) for p in self._full_list(o.state)}
            for flags in (old.marks, old.selections):
                for path in [p for p in flags if p not in keep and p not in others]:
                    del flags[path]
            st.marks, st.selections = old.marks, old.selections
        else:
            st.marks = {p: m for p, m in old.marks.items() if p in keep}
            st.selections = {p: m for p, m in old.selections.items() if p in keep}
        st.sort(old.sort_key)
        if old.focus_mark is not None:
            st.enter_focus(old.focus_mark)
            if not st.images:
                st.exit_focus()
        elif old.focus_run:
            st.enter_run([p for p in old.images if p in keep])
            if not st.images:
                st.exit_focus()

        slots = self.slots_of(old)
        for slot in slots:
            self._bind(slot, st)
        op.state = st
        at = {p: i for i, p in enumerate(st.images)}

        def place(idx: int) -> int | None:
            if not at:
                return None
            here = old.images[idx:]
            if here and (stay or media.is_video_name(here[0].name)):
                return next((at[p] for p in here if p in at), len(at) - 1)
            return min(idx, len(at) - 1)

        for slot in slots:
            if self.panel_imgs[slot] is not None:
                self.panel_imgs[slot] = place(self.panel_imgs[slot])
            self._grid_panels[slot]._sel = place(self._grid_panels[slot].selection) or 0
        if not old.images:
            self._fill_empty_panels(st)

    def _follow_desktop_theme(self) -> None:
        if theme.follow_desktop():
            self._apply_theme()

    def _apply_theme(self) -> None:
        self._dark_style()
        theme.restyle_widgets()
        for panel in self._img_panels:
            panel.update()
        for panel in self._grid_panels:
            panel.update()
        self.thumb_bar.update()
        self._sidebar.restyle()
        self._embedded_browser.restyle()
        # Recreate help overlay so its accent colors pick up the new theme.
        was_visible = self._help_overlay.isVisible()
        self._help_overlay.hide()
        self._help_overlay.deleteLater()
        self._help_overlay = HelpOverlay(self)
        if was_visible:
            self._help_overlay.show_centered()
        for overlay in self._info_overlays:
            overlay.restyle()
        self._sel_picker.update()
        self._layout_prompt.update()
        self._trim_prompt.update()
        self._rename_prompt.restyle()

    # ── UI construction ───────────────────────────────────────────────────────

    def _setup_ui(self, state: AppState):
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Horizontal area: optional sidebar + panels
        h_area = QWidget()
        h_area.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        h_layout = QHBoxLayout(h_area)
        h_layout.setContentsMargins(0, 0, 0, 0)
        h_layout.setSpacing(0)

        self._sidebar = FileBrowserWidget(mode="open")
        self._sidebar.setFixedWidth(260)
        self._sidebar.hide()
        self._sidebar.directory_selected.connect(self._on_sidebar_dir)
        self._sidebar.tree_selected.connect(lambda path: self._on_sidebar_dir(path, True))
        self._sidebar.destination_picked.connect(self._on_sidebar_dest)
        self._sidebar.dismissed.connect(self._on_sidebar_dismissed)
        self._sidebar.image_hovered.connect(self._show_hovered)
        self._sidebar.rename_requested.connect(lambda path: self._start_rename(path, self._sidebar))
        self._sidebar.set_loader(self.loader)

        self._embedded_browser = ThreePaneBrowser(mode="open")
        self._embedded_browser.set_loader(self.loader)
        self._embedded_browser.hide()
        self._embedded_browser.directory_selected.connect(self._on_embedded_dir)
        self._embedded_browser.tree_selected.connect(
            lambda path: self._on_embedded_dir(path, True))
        self._embedded_browser.destination_picked.connect(self._on_embedded_dest)
        self._embedded_browser.dismissed.connect(self._on_embedded_dismissed)
        self._embedded_browser.rename_requested.connect(
            lambda path: self._start_rename(path, self._embedded_browser))
        self._sidebar.sort_changed.connect(self._embedded_browser.resort)
        self._embedded_browser.sort_changed.connect(self._sidebar.resort)

        self._sidebar_sep = QWidget()
        self._sidebar_sep.setFixedWidth(1)
        theme.style(self._sidebar_sep, lambda: f"background:{theme.border_hex};")
        self._sidebar_sep.hide()

        self._comp_wrapper = QWidget()
        self._comp_wrapper.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._comp_holder = QVBoxLayout(self._comp_wrapper)
        self._comp_holder.setContentsMargins(0, 0, 0, 0)
        self._comp_holder.setSpacing(0)

        h_layout.addWidget(self._sidebar)
        h_layout.addWidget(self._sidebar_sep)
        h_layout.addWidget(self._comp_wrapper, 1)

        layout.addWidget(h_area, stretch=1)

        # Per-slot: one ImagePanel + one GridPanel inside a QStackedWidget
        self._img_panels: list[ImagePanel] = [ImagePanel(state) for _ in range(4)]
        self._grid_panels: list[GridPanel] = [GridPanel(state, self.loader) for _ in range(4)]
        self._stacks: list[QStackedWidget] = []

        for i in range(4):
            stack = QStackedWidget()
            stack.addWidget(self._img_panels[i])   # index 0 = image view
            stack.addWidget(self._grid_panels[i])  # index 1 = grid view
            stack.setCurrentIndex(0)
            self._stacks.append(stack)

            self._img_panels[i].panel_clicked.connect(lambda _=None, s=i: self._set_active(s))
            self._grid_panels[i].panel_clicked.connect(lambda _=None, s=i: self._set_active(s))
            self._grid_panels[i].image_confirmed.connect(lambda idx, s=i: self._confirm_grid(s, idx))
            self._grid_panels[i].selection_changed.connect(lambda idx, s=i: self._on_grid_selection_changed(s, idx))
            self._img_panels[i].drag_wanted.connect(
                lambda path, mods, s=i: self._drag_out(self._img_panels[s], path, mods))
            self._img_panels[i].clip_clicked.connect(lambda s=i: self._on_clip_clicked(s))
            self._img_panels[i].clip_seek.connect(lambda ms, s=i: self._on_clip_seek(s, ms))
            self._img_panels[i].bound_moved.connect(
                lambda first, ms, s=i: self._on_bound_moved(s, first, ms))
            self._img_panels[i].bound_set.connect(self._on_bound_set)
            self._img_panels[i].bound_left.connect(self._on_bound_left)
            self._img_panels[i].trim_save.connect(lambda s=i: self._on_trim_button(s, self._ask_trim))
            self._img_panels[i].trim_clear.connect(lambda s=i: self._on_trim_button(s, self._clear_range))
            self._grid_panels[i].drag_wanted.connect(
                lambda path, mods, s=i: self._drag_out(self._grid_panels[s], path, mods))

        self.thumb_bar = ThumbBar(state, self.loader)
        self.thumb_bar.image_selected.connect(self._on_thumb_clicked)
        self.thumb_bar.drag_wanted.connect(
            lambda path, mods: self._drag_out(self.thumb_bar, path, mods))
        layout.addWidget(self.thumb_bar)

        self._status = QStatusBar()
        self.setStatusBar(self._status)

    def _apply_mode(self):
        while self._comp_holder.count():
            item = self._comp_holder.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)  # type: ignore[call-overload]

        for stack in self._stacks:
            stack.hide()
            stack.setParent(None)  # type: ignore[call-overload]

        inner = QWidget()

        if self.mode == 1:
            lay = QHBoxLayout(inner)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.addWidget(self._stacks[0])
            self._stacks[0].show()

        elif self.mode in (2, 3):
            lay = QHBoxLayout(inner)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(2)
            for stack in self._stacks[:self.mode]:
                lay.addWidget(stack)
                stack.show()

        else:  # 4
            lay = QGridLayout(inner)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(2)
            for i, stack in enumerate(self._stacks):
                lay.addWidget(stack, i // 2, i % 2)
                stack.show()

        self._comp_holder.addWidget(inner)

        for panel in self._img_panels[self.mode:]:
            if panel.is_clip:   # its last frame must not be back with the panel
                panel.set_image(None, None)
        if self.active_panel >= self.mode:
            self.active_panel = 0
        self._update_highlights()

    # ── refresh ───────────────────────────────────────────────────────────────

    def _refresh_panel(self, slot: int) -> None:
        idx = self.panel_imgs[slot]
        panel = self._img_panels[slot]
        images = panel.state.images
        path = images[idx] if idx is not None and idx < len(images) else None
        if self._clip_at is not None and self._clip_at[0] == slot and self._clip_at[1] != path:
            self._release_clip()   # at once: the next key may bring the panel back to it
        self._clip_look.start()
        if path is None:
            panel.set_image(None, None)
            return
        if media.is_video_name(path.name):
            self._show_clip(slot, path)
            return
        pixmap = self.loader.get_full(path)
        if pixmap is None:
            panel.set_image(path, self.loader.get_thumbnail(path))
            self.loader.request_full(path)
        else:
            panel.set_image(path, pixmap)

    def _refresh_all(self) -> None:
        for slot in range(self.mode):
            self._refresh_panel(slot)
        self._update_highlights()
        self._sync_thumb_selection()
        self._refresh_file_selection()

    def _tag_panels(self) -> None:
        """While the panels show different folders, each name pill starts with
        its folder, as the photos in them often share names."""
        split = self._split()
        for panel in self._img_panels:
            panel.set_folder_tag(f"{self._open_of(panel.state).name}/" if split else "")

    def _on_full_ready(self, path: Path, pixmap) -> None:
        for slot in range(self.mode):
            idx = self.panel_imgs[slot]
            images = self.state_for(slot).images
            if idx is not None and idx < len(images):
                if images[idx] == path:
                    panel = self._img_panels[slot]
                    if panel.is_clip:
                        panel.set_clip(path, pixmap, None)
                    else:
                        panel.set_image(path, pixmap)

    def _update_highlights(self) -> None:
        for i in range(4):
            active = (i == self.active_panel and i < self.mode)
            self._img_panels[i].set_active(active)
            self._grid_panels[i].set_active(active)
        self._tag_panels()
        self._follow_active()
        self._clip_look.start()

    def _follow_active(self) -> None:
        """The strip shows the active panel's folder, built again when a
        switch of panel lands in another folder."""
        st = self.state
        bar = self.thumb_bar
        if bar.state is st:
            return
        bar.state = st
        bar.rebuild()
        bar.set_file_selection(st.selections)
        self._sync_thumb_selection()
        idx = self.panel_imgs[self.active_panel]
        if idx is not None:
            bar.scroll_to(idx)

    def _sync_thumb_selection(self) -> None:
        st = self.thumb_bar.state
        selected = {
            self.panel_imgs[i]
            for i in range(self.mode)
            if self.panel_imgs[i] is not None and self.state_for(i) is st
        }
        self.thumb_bar.set_selected(selected)

    def _scroll_strip(self, slot: int, idx: int) -> None:
        if self.thumb_bar.state is self.state_for(slot):
            self.thumb_bar.scroll_to(idx)

    def _prefetch_visible(self) -> None:
        paths: list[Path] = []
        for slot in range(self.mode):
            idx = self.panel_imgs[slot]
            if idx is not None:
                images = self.state_for(slot).images
                for offset in range(-2, 4):
                    t = idx + offset
                    if 0 <= t < len(images):
                        paths.append(images[t])
        self.loader.prefetch(paths)

    # ── videos ────────────────────────────────────────────────────────────────

    def _show_clip(self, slot: int, path: Path) -> None:
        """The panel's video, by its still. One already there goes on as it
        is, unless its file was written over."""
        panel, sig = self._img_panels[slot], _file_sig(path)
        if panel.current_path == path and sig not in (None, self._clip_sigs[slot]):
            if self._clip_at == (slot, path):
                self._release_clip()
            panel.restart_clip()
        self._clip_sigs[slot] = sig or self._clip_sigs[slot]
        still, seconds = self.loader.get_full(path), media.duration(path)
        panel.set_clip(path, still or self.loader.get_thumbnail(path),
                       round(seconds * 1000) if seconds else None)
        panel.set_clip_range(*self._range_of(path))
        if still is None:
            self._clip_rest.start()

    def _clip_slot(self) -> int | None:
        """The panel whose video plays: the picture beside a preview's grid,
        else the active one. None while that shows no video."""
        slot = 1 if self._preview_mode else self.active_panel
        return slot if self._img_panels[slot].is_clip and self._in_view(slot) else None

    def _in_view(self, slot: int) -> bool:
        """Whether the panel shows its picture, with no grid or browser over it."""
        stack = self._stacks[slot]
        return stack.currentWidget() is self._img_panels[slot] and not stack.isHidden()

    def _clip_panel(self) -> ImagePanel | None:
        """The panel the player draws in, while it still shows that video."""
        if self._clip_at is None:
            return None
        slot, path = self._clip_at
        panel = self._img_panels[slot]
        return panel if panel.current_path == path else None

    def _follow_clip(self) -> None:
        """The player goes where the clip slot is. A video out of view stays
        open and paused; one the panel left is let go of."""
        self._follow_sounds()
        slot = self._clip_slot()
        if self._trim_prompt.is_up() and not self._asks_of_shown():
            self._trim_prompt._dismiss()
        if slot is None:
            if self._clip_panel() is None:
                self._release_clip()
            else:
                self._pause_clip()
            return
        here = slot, self._img_panels[slot].current_path
        if here != self._clip_at:
            self._release_clip()
            self._clip_at = here
            self._clip_rest.start()

    def _clip_rested(self) -> None:
        """The view rested on a video: get the sharp stills. The video itself
        opens when it is asked for: each open and close holds the window up for
        about 0.1 s, too long when stepping through many."""
        for panel in self._img_panels[:self.mode]:
            if panel.is_clip:
                self.loader.request_full(panel.current_path)

    def _open_clip(self) -> bool:
        """The clip slot's video in the player, from where its panel left off."""
        self._follow_clip()
        if self._clip_slot() is None:
            return False
        if self._player is None:
            self._player = ClipPlayer(self)
            self._player.set_muted(settings.muted)
            self._player.frame.connect(self._on_clip_frame)
            self._player.clock.connect(self._on_clip_clock)
            self._player.landed.connect(self._on_clip_landed)
            self._player.playing_changed.connect(self._on_clip_playing)
            self._player.failed.connect(self._on_clip_failed)
        if self._player.path is None:
            slot, path = self._clip_at
            self._player.load(path, self._img_panels[slot].clip_position)
            self._player.set_range(*self._range_of(path))
        if self._player.path is None:
            return False
        slot = self._clip_at[0]
        if not self._img_panels[slot].has_track:
            self._img_panels[slot].open_track()
            self._update_info_overlay(slot)   # with less room
            self._follow_sounds()
        return True

    def _on_clip(self, act) -> None:
        """Run a key or click on the video in the clip slot, which opens it."""
        self._follow_clip()
        if (self._ops_busy or self._moving_out) and (self._player is None or self._player.path is None):
            self._flash("A file operation is still running.", 2500)   # maybe on this very file
            return
        if self._open_clip():
            act(self._player)

    def _pause_clip(self) -> None:
        self._end_bound_drag()
        if self._player is not None:
            self._player.pause()

    def _release_clip(self) -> None:
        """Let go of the file. The panel keeps the last frame and its place."""
        self._end_bound_drag()
        if self._player is not None:
            self._player.release()
        self._clip_at = None

    def _free_clip(self, paths) -> None:
        """Before `paths` are moved, trashed or written over."""
        if self._clip_at is not None and self._clip_at[1] in paths:
            self._release_clip()

    def _on_clip_frame(self, image) -> None:
        panel = self._clip_panel()
        if panel is not None:
            panel.set_clip_frame(image)

    def _on_clip_clock(self, pos_ms: int, dur_ms: int) -> None:
        panel = self._clip_panel()
        if panel is not None:
            panel.set_clip_clock(pos_ms, dur_ms)

    def _on_clip_playing(self, playing: bool) -> None:
        panel = self._clip_panel()
        if panel is not None:
            panel.set_clip_playing(playing)

    def _on_clip_landed(self, asked: int, at: int) -> None:
        """The ms asked for is on the edge of the frame that came, where a cut may
        take the next one. A bound set there meanwhile moves inside with it."""
        path = self._clip_at[1]
        bounds = self._range_of(path)
        if asked in bounds:
            self._set_range(path, *(at if ms == asked else ms for ms in bounds))
        if self._snap is not None and self._snap.ms == asked:
            self._set_bound(True, at)

    def _on_clip_failed(self, message: str) -> None:
        self._end_bound_drag()
        self._player.release()
        self._flash(message, 4000)

    def _on_clip_clicked(self, slot: int) -> None:
        if slot == self._clip_slot():
            self._on_clip(ClipPlayer.toggle)

    def _on_clip_seek(self, slot: int, ms: int) -> None:
        if slot == self._clip_slot():
            self._on_clip(lambda player: player.seek(ms))

    def _follow_sounds(self) -> None:
        """Every track in view gets its sound, and a read for none of them ends."""
        wanted = {}
        for slot, panel in enumerate(self._img_panels[:self.mode]):
            if panel.is_clip and panel.has_track and self._in_view(slot):
                wanted.setdefault((panel.current_path, self._clip_sigs[slot]), []).append(panel)
        for key in self._sound_reads.keys() - wanted.keys():
            self._sound_reads.pop(key).set()
        for key, panels in wanted.items():
            if key in self._sounds:
                self._sounds[key] = self._sounds.pop(key)
                for panel in panels:
                    panel.set_clip_sound(self._sounds[key])
            elif key not in self._sound_reads:
                self._read_sound(key)

    def _read_sound(self, key: tuple) -> None:
        stop = self._sound_reads[key] = threading.Event()

        def finish(peaks: bytes | None, _reason: str) -> None:
            if self._sound_reads.get(key) is not stop:
                return
            del self._sound_reads[key]
            self._sounds[key] = peaks   # one that can't be read stays flat
            while len(self._sounds) > _SOUNDS_KEPT:
                del self._sounds[next(iter(self._sounds))]
            self._follow_sounds()

        worker = _EditWorker(lambda: waveform.peaks(key[0], cancel=stop))
        worker.signals.done.connect(finish)
        self._sound_pool.start(worker)

    def _toggle_muted(self) -> None:
        muted = settings.toggle_muted()
        if self._player is not None:
            self._player.set_muted(muted)
        self._flash(f"Sound: {'off' if muted else 'on'}", 1500)

    def _handle_clip_key(self, event: QKeyEvent, shift: bool) -> bool:
        """The keys of the video in view, the preview's too. False leaves the
        key to the photo keys, as on every photo."""
        slot = self._clip_slot()
        if slot is None:
            return False
        key = event.key()
        if key == Qt.Key.Key_Semicolon:
            if not event.isAutoRepeat():
                self._on_clip(ClipPlayer.toggle)
        elif (key in (Qt.Key.Key_Left, Qt.Key.Key_Right)
                and not self._img_panels[slot].is_zoomed):
            ms = 30_000 if shift else 5_000
            self._on_clip(lambda player: player.nudge(ms if key == Qt.Key.Key_Right else -ms))
        elif key in (Qt.Key.Key_Comma, Qt.Key.Key_Period):
            self._on_clip(lambda player: player.step(1 if key == Qt.Key.Key_Period else -1))
        elif key == Qt.Key.Key_M and shift:
            self._toggle_muted()
        elif key in (Qt.Key.Key_BracketLeft, Qt.Key.Key_BracketRight):
            if not event.isAutoRepeat():
                self._on_clip(lambda player: self._set_bound(key == Qt.Key.Key_BracketLeft,
                                                             player.position))
        elif key == Qt.Key.Key_Backslash:
            self._clear_range()
        else:
            return False
        self._last_grid_key = None   # g ; j is no gj
        self._last_image_key = None
        return True

    # ── trim ──────────────────────────────────────────────────────────────────

    def _range_of(self, path: Path) -> tuple[int | None, int | None]:
        """The range set on `path`. One set on a file written over since is gone."""
        found = self._ranges.get(path)
        if found is None:
            return _NO_RANGE
        if found.sig != _file_sig(path):
            self._set_range(path, *_NO_RANGE)   # in every panel that shows it
            return _NO_RANGE
        return found.start, found.end

    def _set_range(self, path: Path, start: int | None, end: int | None) -> None:
        if (start, end) == _NO_RANGE:
            self._ranges.pop(path, None)
        else:
            self._ranges[path] = _Range(start, end, _file_sig(path))
        for panel in self._img_panels:
            if panel.is_clip and panel.current_path == path:
                panel.set_clip_range(start, end)
        if self._player is not None and self._player.path is not None and self._clip_at[1] == path:
            self._player.set_range(start, end)

    def _drop_ranges(self, paths) -> None:
        """`paths` left for the trash or another folder."""
        for path in paths:
            self._ranges.pop(path, None)

    def _on_bound_moved(self, slot: int, first: bool, ms: int | None) -> None:
        """A handle is dragged: the picture shows the frame it is on, and the
        range changes once it is let go of."""
        def follow(player: ClipPlayer) -> None:
            if self._bound_drag is None:
                self._bound_drag = player.playing
                if first:
                    self._drop_snap()
                if self._status.currentMessage().startswith("Trim "):
                    self._flash("", 0)   # what it says of the range is over
                player.pause()
            player.seek(ms if ms is not None else 0 if first else self._img_panels[slot].clip_duration)

        if slot == self._clip_slot() and not self._prompt_up():
            self._on_clip(follow)
        if self._bound_drag is None:   # nothing opened to follow it
            self._img_panels[slot].end_grab()

    def _on_bound_set(self, first: bool, ms: int | None) -> None:
        played, self._bound_drag = self._bound_drag, None
        if played is None:
            return
        player = self._player
        # On the frame in view, but an end may lie where only the sound goes on
        if ms is not None and player.settled and (first or ms - player.position <= _END_FRAME_MS):
            ms = player.position
        self._set_bound(first, ms)
        if played:
            player.play()

    def _on_bound_left(self) -> None:
        """The range stays as it was."""
        played, self._bound_drag = self._bound_drag, None
        if played and self._clip_slot() is not None:
            self._player.play()

    def _end_bound_drag(self) -> None:
        """The video stops or goes away, so the handle goes back to its place."""
        if self._bound_drag is not None:
            self._bound_drag = None
            for panel in self._img_panels:
                panel.end_grab()

    def _settle_grabs(self, keep: bool) -> bool:
        """Something else comes in the middle of a drag. True if there was one."""
        dragged = self._bound_drag is not None
        for panel in self._img_panels:
            panel.end_grab(keep)
        return dragged

    def _on_trim_button(self, slot: int, act) -> None:
        if slot == self._clip_slot() and not self._prompt_up():
            self._last_grid_key = None
            self._last_image_key = None
            act()

    def _prompt_up(self) -> bool:
        """Whether one is up that has all the keys."""
        return (self._rename_prompt.is_up() or self._layout_prompt.is_up() or self._trim_prompt.is_up()
                or self._help_overlay.isVisible() or self._sel_picker.isVisible())

    def _clear_range(self) -> None:
        path = self._img_panels[self._clip_slot()].current_path
        self._drop_snap()
        if self._range_of(path) != _NO_RANGE:
            self._set_range(path, *_NO_RANGE)
            self._flash("Trim cleared", 1500)

    def _set_bound(self, first: bool, ms: int | None) -> None:
        """[ or ] at `ms`, or a handle dropped there, with None on the video's
        own end. Without an edit list a cut starts on a keyframe, so there the
        start waits for ffprobe to find it."""
        slot, path = self._clip_at
        if _file_sig(path) != self._clip_sigs[slot]:
            self._flash("Trim failed: the video changed", 4000)
            return
        if first:
            self._drop_snap()
            if ms is not None:   # at the very end no frame is left
                length = self._img_panels[slot].clip_duration
                ms = self._player.clamped(min(ms, length - _END_FRAME_MS) if length else ms)
        if not first or ms is None or media.has_header(path.name):
            self._put_bound(path, first, ms)
            return
        for panel in self._img_panels:
            if panel.current_path == path:
                panel.hold_start(ms)
        self._snap = asked = _Snap(path, ms, self._clip_sigs[slot], threading.Event())
        worker = _EditWorker(lambda: trim.snap_start(path, ms, cancel=asked.stop))
        worker.signals.done.connect(lambda at, reason: self._on_snapped(asked, at, reason))
        QThreadPool.globalInstance().start(worker)

    def _drop_snap(self) -> None:
        """End the look for a keyframe. No answer comes of it."""
        if self._snap is not None:
            self._snap.stop.set()
            self._snap_over()

    def _snap_over(self) -> None:
        self._snap = None
        for panel in self._img_panels:
            panel.hold_start(None)

    def _on_snapped(self, asked: _Snap, at: int | None, reason: str) -> None:
        if asked is not self._snap:
            return
        self._snap_over()
        path, slot = asked.path, self._clip_slot()
        if slot is None or self._img_panels[slot].current_path != path:
            return
        if not reason and _file_sig(path) != asked.sig:
            reason = "the video changed"
        if reason:
            self._flash(f"Trim failed: {reason}", 5000)
        else:
            self._put_bound(path, True, at, " (starts on a keyframe)")
            if not at:
                self._flash("The first keyframe is the start of the video", 5000)

    def _put_bound(self, path: Path, first: bool, ms: int | None, note: str = "") -> None:
        """A bound on the wrong side of the other clears that one, so a new
        range can always be begun. None takes the bound away, and so does a
        start at 0: with nothing else set there is nothing to save."""
        if not first and ms is not None and ms <= 0:
            self._flash("A trim can't end at the very start of the video", 3000)
            return
        start, end = self._range_of(path)
        if ms is None:
            start, end = (None, end) if first else (start or None, None)
        elif first:
            start, end = ms or None, None if end is not None and end <= ms else end
        else:
            start, end = None if start is not None and ms <= start else start, ms
        self._set_range(path, start, end)
        if (start, end) == _NO_RANGE:
            self._flash("Trim cleared" if ms is None else "That is the start of the video", 1500)
            return
        if end is None:
            end = self._img_panels[self._clip_slot()].clip_duration or None
        till = "the end" if end is None else media.length_text(end // 1000)   # as on the seek bar
        self._flash(f"Trim {media.length_text((start or 0) // 1000)} to {till}{note}"
                    "  ·  Ctrl+S saves  ·  \\ clears", 5000)

    def _ask_trim(self) -> None:
        """Ctrl+S: ask what becomes of the original, then cut. Nothing on a photo."""
        slot = self._clip_slot()
        if slot is None:
            return
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        panel = self._img_panels[slot]
        path = panel.current_path
        if self._snap is not None and self._snap.path == path:
            self._flash("Still looking for the keyframe to start on.", 2500)
            return
        start, end = self._range_of(path)
        if (start, end) == _NO_RANGE:
            self._flash("Nothing to save yet  ·  [ and ] set where a trim starts and ends", 3000)
            return
        self._pause_clip()
        self._trim_ask = path, (start, end)
        till = panel.clip_duration if end is None else end
        length = f"  →  {media.length_text((till - (start or 0)) / 1000)}" if till else ""
        self._trim_prompt.show_for(f"SAVE TRIM{length}", [
            ("k", "keep", "Keep the original"),
            ("d", "mark", "Mark the original for deletion"),
        ], "Enter  keep the original    Esc  cancel")

    def _asks_of_shown(self) -> bool:
        """Whether the save question is about the video in view."""
        slot = self._clip_slot()
        return slot is not None and self._img_panels[slot].current_path == self._trim_ask[0]

    def _on_trim_chosen(self, choice: str) -> None:
        path, span = self._trim_ask
        # Written over, gone or out of view while the prompt was up
        if not self._asks_of_shown() or self._range_of(path) != span:
            self._flash("Trim failed: the video changed", 4000)
            return
        start_ms, end_ms = _cut_span(*span)
        self._cut(OpRecord(kind="trim", items=[Item(src=path, dst=path)],
                           marked={path} if choice == "mark" else set(),
                           start_ms=start_ms, end_ms=end_ms))

    def _cut(self, rec: OpRecord, redo: bool = False) -> None:
        """Save the trim `rec` asks for. It holds the clip's path only once
        that is written."""
        src = rec.items[0].src
        was = identity(src)   # now, the worker may have to wait

        def edit(stop: threading.Event) -> Path:
            if identity(src) != was:
                raise trim.TrimError("the video changed")
            return trim.cut(src, rec.start_ms, rec.end_ms, cancel=stop)

        self._flash(f"Trimming {src.name}…", 60000)
        self._run_edit(edit, lambda clip, reason: self._on_cut(rec, redo, was, clip, reason))

    def _run_edit(self, edit, done) -> None:
        """Run a cut or a turn on a worker. `edit` gets the event a quit sets,
        `done` what it gave back and why it failed."""
        self._ops_busy = True
        stop = self._edit_stop = threading.Event()

        def finish(found, reason: str) -> None:
            self._ops_busy = False
            self._edit_stop = None
            done(found, reason)

        worker = _EditWorker(lambda: edit(stop))
        worker.signals.done.connect(finish)
        QThreadPool.globalInstance().start(worker)

    def _on_cut(self, rec: OpRecord, redo: bool, was: tuple | None, clip: Path | None,
                reason: str) -> None:
        """The clip joins every open folder that would list it. The mark on
        the original comes, or goes when it is kept, only now that there is one."""
        src, name = rec.items[0].src, rec.items[0].dst
        asked = bool(rec.marked)
        made = None if reason else identity(clip)
        if not reason and made is None:
            reason = "the clip is gone" + (", the original is not marked" if asked else "")
        if reason:
            if redo:
                self._history.push_redo(rec)
            self._flash(f"Trim failed: {reason}", 5000)
            return
        if self._bound_drag is None and _cut_span(*self._range_of(src)) == (rec.start_ms, rec.end_ms):
            self._set_range(src, *_NO_RANGE)
        for cache in (self.loader, exif, similar):
            cache.invalidate(clip)   # a clip trashed by an undo may have had the name
        same = identity(src) == was
        before = self._mark_original(src, asked) if same else None
        if redo and clip != name:
            self._history.recut(name, clip)
        (self._history.push_undo if redo else self._history.push)(dataclasses.replace(
            rec, items=[Item(src=src, dst=clip, made=made)], before=before))
        over = {clip} if self._listing(clip) is not None else set()   # its file left during the cut
        self._land_in_open([clip], over, skip=None)
        if over:
            self._refresh_file_selection()
        self._update_status()
        msg = f"Saved {clip.name}"
        if not any(op.state.lists(clip) for op in self._held()):
            msg += " in the previous folder"
        if asked and not same:
            msg += f", the original {'changed' if src.exists() else 'is gone'} and is not marked"
        elif asked:
            on = any(op.state.is_delete(src) for op in self._held())
            msg += (", the original is marked for deletion" if on or before is not None
                    else ", the original is not marked")
        elif before is not None:
            msg += ", the original is no longer marked for deletion"
        self._flash(f"{msg}  ·  Ctrl+U undoes it", 5000)

    def _marked_in(self, op: Open, path: Path) -> bool | None:
        """Whether an open folder has `path` marked for deletion, by what it
        carries while zv hides the video. None when it doesn't have it."""
        st = op.state
        if path in self._full_list(st):
            return st.is_delete(path)
        if st.lists(path) and not _shown(path):
            return "x" in op.carried.get(st.rel(path), [""])[0]
        return None

    def _put_mark(self, op: Open, path: Path, on: bool) -> bool:
        """Set or clear the delete mark there. False when that changes nothing."""
        if self._marked_in(op, path) in (on, None):
            return False
        st, mark = op.state, Mark.DELETE if on else None
        if path in self._full_list(st):
            if on:
                st.marks[path] = mark
            else:
                st.unmark(path)
            return True
        rec = op.carried.pop(st.rel(path), [""])
        kept = session.record_for(path, mark, session._picked(rec[0]))
        if kept:
            op.carried[st.rel(path)] = kept
        op.sig = None
        return True

    def _mark_original(self, path: Path, on: bool) -> set | None:
        """Mark a trimmed video in every open folder that lists it, or take the
        mark off. Returns the keys of the folders that had it marked, for the
        undo, or None when nothing changed."""
        held = self._held()
        had = {op.key for op in held if self._marked_in(op, path)}   # some share their marks
        if not any([self._put_mark(op, path, on) for op in held]):
            return None
        if on:
            return had | (session.marking(path) - {op.key for op in held})
        self._amend_records(path, _without_x, had.__contains__)
        return had

    def _restore_mark(self, rec: OpRecord) -> None:
        """Give a trimmed video the mark it had before the save, or take off
        the one that set, in closed folders too."""
        path, had, held = rec.items[0].src, rec.before, self._held()
        for op in held:
            if (op.key in had) is not bool(rec.marked):
                self._put_mark(op, path, not rec.marked)
        if rec.marked:
            self._amend_records(path, _without_x, lambda key: key not in had)
        elif settings.persist_marks:
            before = session._fingerprint()
            session.mark(path, had - {op.key for op in held})
            self._wrote_sessions(before)
        self._repaint_mark_views()
        self.thumb_bar.refresh_marks()
        self._touch_session()

    def _amend_records(self, path: Path, edit, where=lambda key: True) -> None:
        """Change what is saved of `path` for any folder whose key passes
        `where`, and what the open ones carry of it to their next save."""
        before = session._fingerprint()
        session.amend(path, edit, where)
        self._wrote_sessions(before)
        for op in self._held():
            name = session.record_name(op.state, path)
            if name in op.carried and where(op.key):
                op.carried[name] = edit(op.carried[name])
                if not op.carried[name][0]:
                    del op.carried[name]
                op.sig = None

    def _trim_undone(self, rec: OpRecord, failed: list) -> None:
        clip, made = rec.items[0].dst, rec.items[0].made
        if failed:
            there = os.path.isfile(clip)
            if identity(clip) in (made, None) if there else not clip.parent.is_dir():
                self._history.push_undo(rec)   # the clip is only out of reach
                self._flash(f"Trim not undone — {failed[0][1]}.", 5000)
                return
            self._history.clear_redo()   # what came after the trim may name the clip
            msg = f"Trim not undone — {failed[0][1] if there else 'the clip is gone'}"
            if rec.marked and rec.before is not None:   # without the clip the original is all there is
                self._restore_mark(rec)
                msg += ", the original is no longer marked for deletion"
            self._update_status()
            self._flash(f"{msg}.", 5000)
            return
        listing = self._listing(clip)
        if listing is not None:
            self._files_left([clip], st=listing.state)
        msg = f"Undid trim: {clip.name} trashed"
        if rec.before is not None:
            self._restore_mark(rec)
            if not rec.marked:
                msg += ", the original is marked for deletion again"
        self._history.push_redo(rec)
        self._update_status()
        self._flash(f"{msg}.", 4000)

    # ── IPC / directory switching ─────────────────────────────────────────────

    def load_path_str(self, path_str: str, recursive: bool = False) -> None:
        """Slot for IPC signal (receives str, not Path)."""
        self.load_path(Path(path_str), recursive)

    def _open_target(self, path: Path, recursive: bool,
                     st: AppState | None = None) -> tuple[Path, Path | None, bool]:
        """(directory, focus_file, recursive) that opening `path` lands on.
        A file stays in the folder of `st`, the active panel's by default,
        when it lists the file, a subfolder beside its tree too; else in an
        open tree another panel shows whose walk reaches it."""
        st = self.state if st is None else st
        if not path.is_file():
            return path, None, recursive
        if st.lists(path):
            return st.directory, path, st.recursive
        for tree in (op.state for op in self._held() if op.state is not st):
            if tree.recursive and in_tree(path, tree.directory):
                return tree.directory, path, True
        return path.parent, path, False

    def _is_open(self, directory: Path, recursive: bool) -> bool:
        return directory == self.state.directory and recursive == self.state.recursive

    def _remember(self, slot: int) -> None:
        st = self.state_for(slot)
        self._jumps.remember((st.directory, st.recursive), self._current_path(slot))

    def _remember_shown(self) -> None:
        """Note the photo every open folder was left on: the split a focus
        or preview hides first, then the panels in view, the active one last
        so its photo wins in a folder two panels show."""
        back = self._split_return
        for op, _, photo, view, _, grid_photo in (back.panels if back else []):
            st = op.state
            self._jumps.remember((st.directory, st.recursive),
                                 grid_photo if view == "grid" else photo)
        for slot in sorted(range(self.mode), key=lambda s: s == self.active_panel):
            self._remember(slot)

    def _leave(self, slot: int, target: Spot, into: int | None = None) -> None:
        """Panel `slot` opens `target`, shown in panel `into` from now on, by
        default its own: '' there goes back to the folder it leaves."""
        st = self.state_for(slot)
        here = (st.directory, st.recursive)
        if here != target:
            self._jumps.left(slot if into is None else into, here, record=not self._replaying)

    def _leave_for_window(self, target: Spot) -> None:
        """A whole-window open: panel 0 goes on from the active panel and
        the others close, their '' with them."""
        act = self.active_panel
        self._jumps.rebind([act if self._jumps.previous(act) else 0])
        self._leave(act, target, into=0)

    def _remember_past(self, st: AppState, before: list, gone: set) -> None:
        """A folder left on a photo that went is remembered on the next one kept."""
        photo = self._jumps.photo(st.directory)
        if photo in gone and photo in before:
            i = _landing(before, set(st.images), before.index(photo))
            self._jumps.remember((st.directory, st.recursive), st.images[i] if st.images else None)

    def _load(self, path: Path, recursive: bool = False, slot: int | None = None) -> None:
        if slot is None:
            self.load_path(path, recursive)
        else:
            self._load_into(slot, path, recursive)

    def _load_pending(self) -> None:
        """Run the open a confirm or a drag held back, once it lets go."""
        pending, self._ipc_pending = self._ipc_pending, None
        if pending is not None:
            QTimer.singleShot(0, lambda: self._load(*pending))

    def _hold_load(self, pending: tuple) -> bool:
        """Queue an open while a confirm or a drag is up; swapping the state
        now would run it against the wrong folder."""
        if QApplication.activeModalWidget() is None and not self._dragging:
            return False
        self._ipc_pending = pending
        return True

    def _leave_pickers(self) -> None:
        self._close_browser()   # else keys keep going to a detached browser
        if self._rename_prompt.is_up():
            self._rename_prompt.close_prompt()   # its photo belongs to the view left behind
        if self._layout_prompt.is_up():
            self._layout_prompt._dismiss()   # the folders it offers are changing
        if self._trim_prompt.is_up():
            self._trim_prompt._dismiss()
        if self._pending_op or self._sidebar_pick_mode:
            self._cancel_pick_mode()

    def load_path(self, path: Path, recursive: bool = False) -> None:
        """Open a file or directory for the whole window, switching context
        in the running instance. With `recursive` a directory opens with
        every folder below it. Other folders open in panels close."""
        self._leave_pickers()
        if self._hold_load((path, recursive)):
            return
        self._session_timer.stop()
        self._save_session()
        if not settings.show_videos and media.is_video_name(path.name) and path.is_file():
            settings.set_show_videos(True)   # asked for by name, so listed again
        directory, focus_file, recursive = self._open_target(path, recursive)

        # A folder already open — just jump to the file, no full rebuild
        held = self._opens.get(directory, recursive)
        if focus_file and held is not None and self.slots_of(held.state):
            st = held.state
            if focus_file in st.images:
                idx = st.images.index(focus_file)
                self._leave_for_window((directory, recursive))
                self._unpark()
                self._exit_all_modes()
                if st is not self.state_for(0):
                    settings.set_last_dir(directory, recursive)
                for slot in range(4):
                    if self.state_for(slot) is not st:
                        self._rebind(slot, st, None)
                closed = self._release()
                self.mode = 1
                self.active_panel = 0
                self.panel_imgs[0] = idx
                self._apply_mode()
                self._refresh_panel(0)
                self.thumb_bar.scroll_to(idx)
                self._sync_thumb_selection()
                self._update_status()
                if closed:
                    self._watch_folder(listed=False)
                    self._flash_closed(closed)
                self.bring_forward()
                return

        if not os.access(directory, os.R_OK | os.X_OK):
            self._flash(f"Cannot read {directory}", 4000)
            self.bring_forward()
            return   # nothing opened, so the split stays to go back to
        self._leave_for_window((directory, recursive))
        self._unpark()
        settings.set_last_dir(directory, recursive)
        self._leave_watch.clear()
        self._gone.clear()
        self._sigs.clear()

        # Different directory — full reload
        tracked = self._sidebar_tracks()
        self._exit_all_modes()
        self._pending_op = None
        self._pending_sel = None
        self._sidebar_pick_mode = False
        st = AppState.from_directory(directory, recursive)
        op = self._opens.add(st, folder_mtime(directory))
        for slot in range(4):
            self._bind(slot, st)
        self.thumb_bar.state = st
        closed = self._release()

        n = len(st.images)
        initial_idx = _spot(st.images, focus_file or self._jumps.photo(directory), 0)

        self.mode = 1
        self.active_panel = 0
        self.panel_imgs = [
            initial_idx,
            1 if n > 1 else None,
            2 if n > 2 else None,
            3 if n > 3 else None,
        ]
        self._ensure_exif(st)
        self._apply_mode()
        self.thumb_bar.rebuild()
        if initial_idx:
            self.thumb_bar.scroll_to(initial_idx)
        self._refresh_all()
        self._update_status()
        self._carry_sidebar(tracked)   # a new open, gj / gk too, takes it along
        self._restore_session(op)
        self._prefetch_visible()
        self._watch_folder()
        if closed:
            self._flash_closed(closed)
        self.bring_forward()

    def _load_into(self, slot: int, path: Path, recursive: bool = False) -> None:
        """Open a file or folder in one panel only. The layout, the other
        panels, the folder photocull reopens and the main folder's session
        stay as they are. A folder another panel shows is shared with it."""
        self._leave_pickers()
        if self._hold_load((path, recursive, slot)):
            return
        if not self._parked_open():
            return
        if self.mode == 1:
            self.load_path(path, recursive)
            return
        slot = min(slot, self.mode - 1)
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        if self.state_for(0).focused:
            self._flash("Leave the focus first: v", 2500)
            return
        old = self.state_for(slot)
        directory, focus_file, recursive = self._open_target(path, recursive, old)
        if not os.access(directory, os.R_OK | os.X_OK):
            self._flash(f"Cannot read {directory}", 4000)
            return
        for other in range(self.mode):
            if other != slot and sharing(directory, recursive, self.state_for(other)) == "refuse":
                self._flash(f"{directory.name}/ is panel {other + 1}'s folder under another path",
                            4000)
                return
        self._remember_shown()   # a panel sharing the folder notes where it is
        self._leave(slot, (directory, recursive))

        tracked = slot == self.active_panel and self._sidebar_tracks()
        op = self._opens.get(directory, recursive)
        fresh = op is None or not self.slots_of(op.state)
        if fresh:
            op = self._opens.add(AppState.from_directory(directory, recursive),
                                 folder_mtime(directory))
        st = op.state
        if focus_file in st.images:
            idx = st.images.index(focus_file)
        elif st is old:
            idx = self.panel_imgs[slot]
        else:
            idx = _spot(st.images, self._jumps.photo(directory), 0)
        self._rebind(slot, st, idx)
        self._slot_mode[slot] = "image"
        self._stacks[slot].setCurrentIndex(0)
        if slot == 0:
            self._hide_rest()
        closed = self._release()
        if fresh:
            self._ensure_exif(st)
        self._update_highlights()
        if idx is not None:
            self._scroll_strip(slot, idx)
        self._refresh_all()
        self._prefetch_visible()
        self._update_status()
        self._update_info_overlay(slot)
        self._carry_sidebar(tracked)
        if fresh:
            self._restore_session(op)
        self._watch_folder(walk=[op] if fresh else [])
        if closed:
            self._flash_closed(closed)

    def _open_in_panel(self, slot: int) -> None:
        """Shift+O: the browser, its pick opening in this panel only. With one
        panel it opens for the whole window, as o does."""
        if self._split_return is not None:
            if not self._parked_open():
                return
            slot = self.active_panel   # leaving the preview put the split back
        if self.mode == 1:
            self._open_overlay("open")
            return
        if self.state.focused:
            self._flash("Leave the focus first: v", 2500)
            return
        if self._preview_mode:
            self._exit_preview_mode()
        self._open_overlay("open", target=slot)

    def _open_sibling(self, step: int) -> None:
        """gj / gk: the next or previous folder beside this one that has images,
        in the browser's order. From a subfolder open it opens the next tree,
        its photos anywhere below. With other folders open it moves only the
        active panel."""
        if not self._may_open():
            return
        st = self.state
        target = sibling(st.directory, step, st.recursive, self._open_of(st).dir_time)
        if target is None:
            self._flash(f"No {'next' if step > 0 else 'previous'} folder with images", 2500)
            return
        self._open_spot((target, st.recursive))

    def _may_open(self) -> bool:
        """Before a jump moves the active panel: a preview gives the split
        back, a focus refuses it, in one panel too. False when refused."""
        if not self._parked_open():
            return False
        if self.state.focused:
            self._flash("Leave the focus first: v", 2500)
            return False
        return True

    def _open_spot(self, spot: Spot) -> bool:
        """Open a folder in the active panel only, or for the whole window
        while the panels show one folder. False when it did not open."""
        if not self._may_open():
            return False
        directory, recursive = spot
        if self._split():
            self._load_into(self.active_panel, directory, recursive)
        else:
            self.load_path(directory, recursive)
        if not self._is_open(directory, recursive):
            return False
        self._flash(f"{directory.name}/", 1500)   # also clears a no-folder flash still up
        return True

    def _jump_previous(self) -> None:
        """'': back to the folder the active panel left last, on its photo.
        That sets the one left now as the way back, so '' again toggles."""
        if not self._may_open():
            return
        back = self._jumps.previous(self.active_panel)
        if back is None:
            self._flash("No last folder", 2000)
        elif back == (self.state.directory, self.state.recursive):
            self._flash(f"Already in {back[0].name}/", 2000)
        elif not back[0].is_dir():
            self._flash(f"{back[0].name}/ is gone", 2500)
        else:
            self._open_spot(back)

    def _jump_mark(self, ch: str) -> None:
        """'{c}: the folder a browser marked with m{c}, opened the way it was
        last opened. One never opened opens plain when it has photos of its
        own, else in the browser, never as a tree, which could walk all of home."""
        if not self._may_open():
            return
        target = folder_marks().get(ch)
        if target is None:
            self._flash(f"No mark {ch}", 2000)
        elif not target.is_dir():
            self._flash(f"Mark {ch}: {target.name}/ is gone", 2500)
        elif target == self.state.directory:
            self._flash(f"Already in {target.name}/", 2000)
        else:
            tree = self._jumps.tree(target)
            if tree is None and not has_images(target):
                self._open_overlay("open", self.active_panel if self._split() else None)
                self._embedded_browser.set_directory(target)
            else:
                self._open_spot((target, bool(tree)))

    def _step_jumps(self, step: int) -> None:
        """Ctrl+O / Ctrl+I: back or forward through the folders left, in the
        active panel, each on its photo. A refusal that may pass, a file
        operation or a held open, keeps the place in the list; any other
        leaves it moved, so the next press steps past that folder."""
        if not self._may_open():
            return
        here = (self.state.directory, self.state.recursive)
        pos = self._jumps.pos
        spot = self._jumps.step(here, step)
        if spot is None:
            self._flash(f"No {'older' if step < 0 else 'newer'} folder in the jump list", 2000)
            return
        self._replaying = True
        try:
            opened = self._open_spot(spot)
        finally:
            self._replaying = False
        if opened:
            return
        if self._ops_busy or self._ipc_pending is not None:
            self._jumps.pos = pos
        else:
            self._jumps.refused(here)

    def _exit_all_modes(self) -> None:
        if self._browser_slot is not None:
            self._close_browser()
        self._preview_mode = False
        self._preview_fullscreen = False
        self._last_grid_key = None
        self._last_image_key = None
        for slot in range(4):
            self._slot_mode[slot] = "image"
            self._stacks[slot].setCurrentIndex(0)

    def bring_forward(self) -> None:
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()

    # ── sidebar ───────────────────────────────────────────────────────────────

    def _toggle_sidebar(self) -> None:
        if not self._sidebar.isVisible():
            self._open_sidebar()
        elif self._sidebar_has_focus():
            self._on_sidebar_dismissed()
        else:
            self._sidebar.setFocus()

    def _sidebar_has_focus(self) -> bool:
        fw = QApplication.focusWidget()
        return fw is not None and (fw is self._sidebar or self._sidebar.isAncestorOf(fw))

    def _open_sidebar(self) -> None:
        self._sidebar.set_mode("open")
        self._open_at_photo(self._sidebar)
        self._sidebar_sep.show()
        self._sidebar.show()
        self._sidebar.setFocus()

    def _open_at_photo(self, browser) -> None:
        """A browser opens in the folder of the photo in view, its cursor on it."""
        path = self._current_path(self.active_panel)
        if path is None:
            browser.set_directory(self.state.directory)
        else:
            browser.set_directory(path.parent)
            browser.follow(path)

    def _sidebar_free(self, clicked: bool = False) -> bool:
        """Whether the sidebar may be moved to the photo: it is up, picks no
        destination and waits for no key. A focused one only for a strip click,
        which is no move of its own."""
        bar = self._sidebar
        return (bar.isVisible() and not self._sidebar_pick_mode and not bar.owns_next_key()
                and (clicked or not self._sidebar_has_focus()))

    def _sidebar_tracks(self) -> bool:
        """Whether the sidebar shows the photo's folder, the open folder or, in
        a tree open, a folder of the tree."""
        bar = self._sidebar
        path = self._current_path(self.active_panel)
        return path is not None and (path.parent == bar._current
                                     or self.state.lists(bar._current / path.name))

    def _follow_photo(self, clicked: bool = False) -> None:
        """The sidebar's cursor goes to the photo in view while it tracks it."""
        if self._sidebar_free(clicked) and self._sidebar_tracks():
            self._sidebar.follow(self._current_path(self.active_panel))

    def _carry_sidebar(self, tracked: bool) -> None:
        """A sidebar that tracked the photo before a new open or a hidden toggle
        goes to the photo now in view, wherever it sits."""
        path = self._current_path(self.active_panel)
        if tracked and path is not None and self._sidebar_free():
            self._sidebar.follow(path)

    def _show_hovered(self, path: Path) -> None:
        """An open photo the focused sidebar's cursor lands on shows in the
        active panel, or under its grid cursor. The focus stays in the sidebar."""
        if not self._sidebar_has_focus() or path not in self.state.images:
            return
        slot, idx = self.active_panel, self.state.images.index(path)
        if self._slot_mode[slot] == "grid":
            if self._grid_panels[slot].selection != idx:
                self._grid_panels[slot].set_selection(idx)
        elif self.panel_imgs[slot] != idx:
            self._jump_panel(slot, idx)
            self._prefetch_visible()

    def _on_sidebar_dismissed(self) -> None:
        if self._sidebar_pick_mode:
            self._cancel_pick_mode()
        else:
            self._sidebar_sep.hide()
            self._sidebar.hide()
            self.setFocus()

    def _on_sidebar_dir(self, path: Path, recursive: bool = False) -> None:
        self._sidebar_pick_mode = False
        self._sidebar.set_mode("open")
        if not self._parked_open():
            return
        if self._split():
            self._load_into(self.active_panel, path, recursive)
        else:
            self.load_path(path, recursive)
        self.setFocus()
        # The sidebar goes into what it opened, a visit as with l: the folder
        # e / E open, or the opened photo's folder, a find hit's too.
        shown = self._current_path(self.active_panel) == path
        folder = path.parent if shown else path
        if (shown or path == self.state.directory) and folder != self._sidebar._current:
            self._sidebar.set_directory(folder)
        self._follow_photo()

    def _on_sidebar_dest(self, path: Path) -> None:
        op = self._pending_op
        sel = self._pending_sel
        self._cancel_pick_mode()
        if op and sel:
            self._execute_file_op(path, op, sel)

    # ── overlay browser ───────────────────────────────────────────────────────

    def _open_overlay(self, mode: str = "open", target: int | None = None) -> None:
        """The browser over the panels. A pick opens for the whole window, or
        in panel `target` only, and then the browser sits inside that panel
        when it has the room, the others staying in view."""
        self._browser_active = True
        self._browser_target = target
        self._embedded_browser.set_mode(mode, None if target is None else target + 1)
        if mode == "open":
            self._open_at_photo(self._embedded_browser)
        else:
            self._embedded_browser.set_directory(self.state.directory)
        self._clip_look.start()
        if target is not None and mode == "open" and self._panel_holds_browser(target):
            self._browser_into_panel(target)
            return
        # Swap comp_holder content to show embedded browser
        while self._comp_holder.count():
            item = self._comp_holder.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)  # type: ignore[call-overload]
        for stack in self._stacks:
            stack.hide()
            stack.setParent(None)  # type: ignore[call-overload]
        self._comp_holder.addWidget(self._embedded_browser)
        self._embedded_browser.show()
        self._embedded_browser.setFocus()

    def _panel_holds_browser(self, slot: int) -> bool:
        stack = self._stacks[slot]
        need = _PANEL_BROWSER_MIN.expandedTo(self._embedded_browser.minimumSizeHint())
        return (stack.isVisible() and stack.width() >= need.width()
                and stack.height() >= need.height())

    def _browser_into_panel(self, slot: int) -> None:
        """The browser as a page of the panel's stack, over its image or grid."""
        browser, stack, info = self._embedded_browser, self._stacks[slot], self._info_overlays[slot]
        self._browser_slot, self._browser_info = slot, info.isVisible()
        info.hide()
        # Its size hint left out of the stack's, so the panels keep their shares
        browser.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        stack.addWidget(browser)
        stack.setCurrentWidget(browser)
        browser.setFocus()

    def _browser_out_of_panel(self) -> None:
        slot, self._browser_slot = self._browser_slot, None
        browser, stack = self._embedded_browser, self._stacks[slot]
        stack.removeWidget(browser)
        browser.hide()
        browser.setParent(None)  # type: ignore[call-overload]
        browser.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        stack.setCurrentIndex(1 if self._slot_mode[slot] == "grid" else 0)
        self._clip_look.start()
        path = self._current_path(slot)
        if self._browser_info and path is not None:
            self._info_overlays[slot].show_for(path, self._info_folder(path, self.state_for(slot)))

    def _close_browser(self) -> None:
        if not self._browser_active:
            return
        self._browser_active = False
        self._browser_target = None
        if self._browser_slot is not None:
            self._browser_out_of_panel()
        else:
            self._apply_mode()  # cleans up comp_holder and restores panel stacks
        self.setFocus()

    def _on_embedded_dismissed(self) -> None:
        self._close_browser()
        if self._pending_op:
            self._cancel_pick_mode()
            self._update_status()

    def _on_embedded_dir(self, path: Path, recursive: bool = False) -> None:
        target = self._browser_target
        self._close_browser()
        self._load(path, recursive, target)

    def _on_embedded_dest(self, path: Path) -> None:
        op = self._pending_op
        sel = self._pending_sel
        self._close_browser()
        self._cancel_pick_mode()
        if op and sel:
            self._execute_file_op(path, op, sel)

    # ── selection / move / copy / delete ─────────────────────────────────────

    def _toggle_selection(self, mark: Mark) -> None:
        slot = self.active_panel
        if self._slot_mode[slot] == "grid":
            gp = self._grid_panels[slot]
            if gp.selection >= len(self.state.images):
                return
            path = self.state.images[gp.selection]
        else:
            idx = self.panel_imgs[slot]
            if idx is None or idx >= len(self.state.images):
                return
            path = self.state.images[idx]
        self.state.toggle_select(path, mark)
        self._refresh_file_selection()
        self._advance_if_dynamic(slot)

    def _toggle_select_all(self, mark: Mark = Mark.SELECT_A) -> None:
        """Select every image currently listed — the whole directory, or the
        focused subset — so move/copy/trash can act on the lot."""
        if not self.state.images:
            return
        letter = {Mark.SELECT_A: "A", Mark.SELECT_B: "B", Mark.SELECT_C: "C"}[mark]
        n = media.counted(self.state.images)
        if self.state.all_selected(mark):
            if not self._ask(
                "Clear selection",
                f"Unselect all {n}?",
                f"Selection {letter} will be emptied.",
            ):
                return
            self.state.clear_selection(mark)
            self._flash(f"Cleared selection {letter}", 2000)
        else:
            taken = [p for p in self.state.images
                     if self.state.selections.get(p) not in (None, mark)]
            detail = (
                f"{media.counted(taken)} already in another "
                f"selection will move into {letter}." if taken else ""
            )
            if not self._ask(
                "Select all",
                f"Select all {n} into {letter}?",
                detail,
            ):
                return
            self.state.select_all(mark)
            self._flash(f"Selected all {n} into {letter}", 2500)
        self._refresh_file_selection()

    def _advance_if_dynamic(self, slot: int) -> None:
        """Dynamic marking mode: step to the next image right after marking."""
        if not settings.dynamic_select:
            return
        if self._slot_mode[slot] == "grid":
            self._grid_panels[slot].move(1, 0)
        else:
            self._move_panel(slot, 1)

    def _toggle_dynamic_select(self) -> None:
        on = settings.toggle_dynamic_select()
        self._update_status()
        self._flash(
            f"Marking: {'dynamic — advances after mark' if on else 'static'}", 2500)

    def _refresh_file_selection(self) -> None:
        for slot in range(4):
            st = self.state_for(slot)
            idx = self.panel_imgs[slot]
            mark = (
                st.selections.get(st.images[idx])
                if idx is not None and idx < len(st.images)
                else None
            )
            self._img_panels[slot].set_sel_mark(mark)
            self._grid_panels[slot].set_file_selection(st.selections)
        self.thumb_bar.set_file_selection(self.thumb_bar.state.selections)
        self._touch_session()
        self._update_status()

    def _confirm_clear_selection(self) -> None:
        total = [p for m in (Mark.SELECT_A, Mark.SELECT_B, Mark.SELECT_C)
                 for p in self.state.get_selection(m)]
        if not total:
            return
        if self._ask(
            "Clear selection",
            "Clear all selections?",
            f"{media.counted(total)} will be unselected.",
        ):
            self.state.clear_all_selections()
            self._refresh_file_selection()

    def _start_op(self, op: str) -> None:
        active = self.state.active_selections()
        if not active:
            return
        # A panel clicked during the pick must not change whose photos go
        self._op_src = self._open_of(self.state)
        self._pending_op = op
        if len(active) == 1:
            self._pending_sel = active[0]
            self._open_pick_mode_for_sel()
        else:
            self._pause_clip()
            self._sel_picker.show_for(op, active, self.state)

    def _on_sel_picked(self, mark: Mark) -> None:
        self._pending_sel = mark
        self._open_pick_mode_for_sel()

    def _open_pick_mode_for_sel(self) -> None:
        op = self._pending_op
        sel = self._pending_sel
        if op in ("move", "copy"):
            if self._sidebar.isVisible():
                self._sidebar_pick_mode = True
                self._sidebar.set_mode("pick")
                self._sidebar.setFocus()
            else:
                self._open_overlay(mode="pick")
        elif op == "delete" and sel is not None:
            self._confirm_delete_selected(sel)
            self._pending_op = None
            self._pending_sel = None
        elif op == "clear" and sel is not None:
            _names = {Mark.SELECT_A: "A", Mark.SELECT_B: "B", Mark.SELECT_C: "C"}
            self._pending_op = None
            self._pending_sel = None
            chosen = self.state.get_selection(sel)
            if not self._ask(
                "Clear selection",
                f"Clear selection {_names[sel]}?",
                f"{media.counted(chosen)} will be unselected.",
            ):
                return
            self.state.clear_selection(sel)
            self._refresh_file_selection()
            self._flash(f"Selection {_names[sel]} cleared.", 3000)
        elif op == "focus" and sel is not None:
            self._pending_op = None
            self._pending_sel = None
            self._enter_focus(sel)
        elif op == "yank" and sel is not None:
            self._pending_op = None
            self._pending_sel = None
            paths = sorted(self.state.get_selection(sel), key=self.state.rel)
            self._flash(to_clipboard(paths), 3000)

    # ── focus mode ────────────────────────────────────────────────────────────

    def _toggle_focus(self) -> None:
        if self.state.focused:
            self._exit_focus()
            return
        active = self.state.active_selections()
        if not active:
            self._flash("Nothing selected to focus.", 3000)
            return
        if len(active) == 1:
            self._enter_focus(active[0])
        else:
            self._pending_op = "focus"
            self._pause_clip()
            self._sel_picker.show_for("focus", active, self.state)

    def _enter_focus(self, mark: Mark) -> None:
        if self._split():
            self._park()
        if self._preview_mode:
            self._exit_preview_mode(resplit=False)
        self._exit_all_modes()
        prev_layout = _FocusReturn(self.mode, self.active_panel, self._save_panel_paths())
        self.state.enter_focus(mark)
        n = len(self.state.images)
        if not n:
            self.state.exit_focus()
            if self._split_return:
                self._resplit(None)
            self._flash("Selection is empty.", 3000)
            return
        self._focus_return = prev_layout
        self.mode = 2
        self.panel_imgs = [0, 1 if n > 1 else 0, None, None]
        self.active_panel = 1
        self._apply_mode()
        self._clamp_grid_selections()
        self.thumb_bar.rebuild()
        self._refresh_all()
        self._prefetch_visible()
        self._update_status()

    def _toggle_run_focus(self, slot: int) -> None:
        """Narrow the view to the run of lookalikes the current photo is in."""
        if self.state.focused:
            self._exit_focus()
            return
        path = self._current_path(slot)
        if path is None:
            return
        if media.is_video_name(path.name):
            self._flash("Lookalike runs are for photos only.", 2500)
            return
        images = self.state.images
        similar.load_dir(images)
        self._ensure_exif(self.state)
        days = ([exif.day_of(p) for p in images]
                if settings.grouping(self.state.recursive) == "date" else None)
        if similar.hash_of(path) is None:
            # Fingerprints come from thumbnails; a fresh folder may not have them yet.
            self._flash("No thumbnail for this photo yet, so no run to show.", 2500)
            return
        idx = images.index(path)
        bounds = next(((a, b) for a, b in similar.runs(images, days) if a <= idx <= b), None)
        if bounds is None:
            self._flash("This photo is not in a lookalike run.", 2500)
            return
        run = images[bounds[0]:bounds[1] + 1]
        if self._split():
            self._park()
        preview = self._preview_mode
        grids = {} if preview else {
            s: images[min(self._grid_panels[s].selection, len(images) - 1)]
            for s in range(self.mode) if self._slot_mode[s] == "grid"}
        if preview:
            self._exit_preview_mode(resplit=False)
        self._exit_all_modes()
        self._focus_return = _FocusReturn(self.mode, self.active_panel, self._save_panel_paths(),
                                          run_start=bounds[0], grids=grids, preview=preview)
        self.state.enter_run(run)
        # Two or three shots side by side, more in quad; a bigger run pages
        # through the active panel, with the photo you were on in view.
        n = len(run)
        pos = run.index(path)
        first = min(pos, max(0, n - 4))
        self.mode = n if n in (2, 3) else 4
        self.panel_imgs = [first + s if first + s < n else None for s in range(4)]
        self.active_panel = pos - first
        self._apply_mode()
        self._clamp_grid_selections()
        self.thumb_bar.rebuild()
        self._refresh_all()
        self._prefetch_visible()
        self._update_status()

    def _exit_focus(self) -> None:
        if self._preview_mode:
            self._exit_preview_mode()
        self._exit_all_modes()
        saved = self._save_panel_paths()
        viewed = saved[self.active_panel]
        self.state.exit_focus()

        back = self._focus_return or _FocusReturn(self.mode, self.active_panel, saved)
        self._focus_return = None
        if self._split_return and not back.preview:
            self._resplit(viewed)
            return
        self.mode = back.mode
        self.active_panel = back.active
        self._apply_mode()
        # Panels used during a selection focus keep their image and the rest go
        # back to what they held before. A run filled every panel itself, so
        # they all go back. The active panel lands on the last image viewed.
        if back.run_start is None:
            merged = [saved[s] or back.paths[s] for s in range(4)]
        else:
            merged = list(back.paths)
        if viewed is not None:
            merged[back.active] = viewed
        self._restore_panel_positions(merged)
        n = len(self.state.images)
        if back.run_start is not None and n and merged[back.active] not in self.state.images:
            # The whole run went (trashed, moved): land where it was, not at the top.
            self.panel_imgs[back.active] = min(back.run_start, n - 1)
        self._fill_empty_panels()
        self._clamp_grid_selections()
        self.thumb_bar.rebuild()
        self._refresh_all()
        if back.preview:
            self._enter_preview_mode()
        for slot, path in back.grids.items():   # a run opened from the grid goes back to it
            if slot < self.mode:
                self._enter_grid(slot)
                if slot != back.active and path in self.state.images:
                    self._grid_panels[slot].set_selection(self.state.images.index(path))
        self._prefetch_visible()
        self._update_status()

    def _park(self) -> None:
        """A focus or preview of the active folder takes the whole window:
        its layout cannot show two folders. The split is kept to go back to,
        and the other folders stay open, saved and watched meanwhile."""
        st = self.state
        panels = []
        for slot in range(self.mode):
            images = self.state_for(slot).images
            idx, sel = self.panel_imgs[slot], self._grid_panels[slot].selection
            photo = images[idx] if idx is not None and idx < len(images) else None
            panels.append((self._open_of(self.state_for(slot)), idx, photo,
                           self._slot_mode[slot], sel, self._current_grid_path(slot)))
        self._split_return = _SplitReturn(self.mode, self.active_panel, panels)
        self._parked = [op for op in self._held() if op.state is not st]
        path = self._current_path(self.active_panel)
        at = st.images.index(path) if path is not None else None
        for slot in range(4):
            if self.state_for(slot) is not st:
                self._rebind(slot, st, at if slot < self.mode else None)

    def _resplit(self, viewed: Path | None) -> None:
        """Give back the split a focus or preview took the window from, each
        panel on its folder, photo and view, the active one on `viewed`."""
        back = self._split_return
        for slot, (op, idx, photo, view, sel, grid_photo) in enumerate(back.panels):
            st = op.state   # a relist or zh since may have swapped it
            self._rebind(slot, st, _spot(st.images, photo, idx))
            self._slot_mode[slot] = view
            self._stacks[slot].setCurrentIndex(1 if view == "grid" else 0)
            if view == "grid":
                self._grid_panels[slot]._sel = _spot(st.images, grid_photo, sel) or 0
        self._unpark()
        self.mode = back.mode
        self.active_panel = back.active
        st = self.state
        if viewed in st.images:
            at = st.images.index(viewed)
            self.panel_imgs[self.active_panel] = at
            if self._slot_mode[self.active_panel] == "grid":
                self._grid_panels[self.active_panel]._sel = at
        for op in self._held():
            self._fill_empty_panels(op.state)
        self._hide_rest()
        self._apply_mode()
        for slot in range(self.mode):
            if self._slot_mode[slot] == "grid":
                self._grid_panels[slot]._ensure_visible()
        self.thumb_bar.rebuild()   # the same state as in the focus, with its whole list again
        self._refresh_all()
        idx = self.panel_imgs[self.active_panel]
        if idx is not None:
            self.thumb_bar.scroll_to(idx)
        self._follow_names(self.active_panel)
        self._prefetch_visible()
        self._update_status()

    def _unpark(self) -> None:
        """Drop the split a focus or preview keeps. A whole-window open
        closes the folders it hid with the rest, named."""
        self._parked = []
        self._split_return = None

    def _parked_open(self) -> bool:
        """Before a panel opens a folder while a focus or preview holds the
        window: a focus refuses it, a preview gives the split back first.
        False when refused."""
        if self._split_return is None:
            return True
        if self.state.focused:
            self._flash("Leave the focus first: v", 2500)
            return False
        if self._preview_mode:
            self._exit_preview_mode()
        return True

    def _remap_focus_return(self, gone, op: Open) -> None:
        """Move what a focus goes back to off photos about to leave the list."""
        back, full = op.focus_return, op.state.full_images
        if back is None or full is None:
            return
        gone = set(gone)
        kept = [p for p in full if p not in gone]
        if not kept:
            return
        left, pos = set(kept), {p: i for i, p in enumerate(full)}

        def land(path):
            if path not in gone or path not in pos:
                return path
            return kept[_landing(full, left, pos[path])]

        back.paths = [land(p) for p in back.paths]
        back.grids = {slot: land(p) for slot, p in back.grids.items()}
        if back.run_start is not None:
            back.run_start = _landing(full, left, back.run_start)

    def _remap_split_return(self, gone, op: Open, before: list) -> None:
        """Move the panels the split gives back to parked `op` off photos about
        to leave its list, `before`, onto the next one left."""
        gone = set(gone)
        kept = [p for p in before if p not in gone]
        if not kept:
            return
        left, pos = set(kept), {p: i for i, p in enumerate(before)}

        def land(path):
            return kept[_landing(before, left, pos[path])] if path in gone else path

        back = self._split_return
        back.panels = [(o, i, land(p), view, sel, land(g)) if o is op else (o, i, p, view, sel, g)
                       for o, i, p, view, sel, g in back.panels]

    def _exit_focus_if_empty(self, st: AppState) -> None:
        if st.focused and not st.images and st is self.state:
            self._exit_focus()
            self._flash(f"Focus set empty — back to all {'files' if _any_video(self.state.images) else 'images'}.", 4000)

    def _fill_empty_panels(self, st: AppState | None = None) -> None:
        """Give every visible slot of `st` an image, in case one was unused before."""
        st = self.state if st is None else st
        if not st.images:
            return
        slots = [s for s in self.slots_of(st) if s < self.mode]
        if self.active_panel in slots:
            base = self.panel_imgs[self.active_panel]
        else:
            base = next((self.panel_imgs[s] for s in slots
                         if self.panel_imgs[s] is not None), None)
        for slot in slots:
            if self.panel_imgs[slot] is None:
                self.panel_imgs[slot] = base or 0

    def _clamp_grid_selections(self, st: AppState | None = None) -> None:
        """Keep grid cursors in range after the image list changes size."""
        st = self.state if st is None else st
        n = len(st.images)
        for slot in self.slots_of(st):
            gp = self._grid_panels[slot]
            gp._sel = min(gp.selection, max(n - 1, 0))

    def _cancel_pick_mode(self) -> None:
        self._pending_op = None
        self._pending_sel = None
        self._pending_yank = None
        if self._sel_picker.isVisible():
            self._sel_picker.hide()
        self._sidebar_pick_mode = False
        self._sidebar.set_mode("open")
        self.setFocus()

    def _execute_file_op(self, dest: Path, op: str, mark: Mark) -> None:
        src, self._op_src = self._op_src, None
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        st = self.state if src is None else self._live(src.state)
        if st is None:
            return
        selected = st.get_selection(mark)
        try:
            target = dest.resolve()
            there = {d for d in {p.parent for p in selected} if d.resolve() == target}
        except OSError:
            there = set()
        # A file already in dest stays put; it is neither moved nor a failure.
        here = [p for p in selected if p.parent in there]
        paths = sorted((p for p in selected if p.parent not in there),
                       key=lambda p: (p.name, st.rel(p)))
        if not paths:
            self._flash("Destination is the folder you are already in.", 3000)
            return
        blocked = {p for p in paths if (dest / p.name).is_dir()}   # refused by the worker
        paths = [p for p in paths if p not in blocked]
        # The worker refuses a second file of one name. A batch file already
        # in dest holds its name first.
        held = {p.name for p in here}
        names, twins = set(held), set()
        for path in paths:
            if path.name in names:
                twins.add(path)
            names.add(path.name)
        going = [p for p in paths if p not in twins]
        if not going:
            self._flash(f"That folder already holds {'files' if twins else 'folders'} "
                        "of those names.", 3000)
            return
        self._op_dest = dest
        op_name = "Move" if op == "move" else "Copy"
        # shutil.move/copy2 clobber a same-named file without a word — say so first.
        clash = {p.name for p in paths if p not in twins and (dest / p.name).exists()}
        notes = []
        if clash:
            notes.append(f"{len(clash)} file{'s' if len(clash) != 1 else ''} already at "
                         "that name will be overwritten.")
        if twins:
            notes.append(f"{len(twins)} with the same name as another in the selection "
                         f"{'are' if len(twins) != 1 else 'is'} skipped.")
        if blocked:
            notes.append(f"{len(blocked)} with the name of a folder there "
                         f"{'are' if len(blocked) != 1 else 'is'} skipped.")
        if here:
            notes.append(f"{len(here)} already in that folder "
                         f"stay{'s' if len(here) == 1 else ''} put.")
        if not self._ask(
            f"Confirm {op_name}",
            f"{op_name} {media.counted(going)} to\n{dest}?",
            " ".join(notes),
        ):
            return
        self._ops_busy = True
        self._free_clip({dest / p.name for p in paths} | set(paths if op == "move" else ()))
        worker = FileOpWorker(paths, dest, op, held)
        worker.signals.done.connect(
            lambda n_done, failed: self._on_file_op_done(n_done, failed, op, mark, paths,
                                                         clash, st, twins, len(here), dest)
        )
        QThreadPool.globalInstance().start(worker)

    def _confirm_delete_selected(self, mark: Mark) -> None:
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        paths = self.state.get_selection(mark)
        letter = {Mark.SELECT_A: "A", Mark.SELECT_B: "B", Mark.SELECT_C: "C"}[mark]
        where = f" of {self._open_of(self.state).name}/" if self._multi() else ""
        if not self._ask(
            "Trash selected",
            f"Move the {media.counted(paths)}{where} in selection {letter} to trash?",
        ):
            return
        self._start_trash(paths, lambda failed, st: self._finish_selection_trash(paths, failed, st))

    def _start_trash(self, paths: list, on_done) -> None:
        """Trash on a worker: a few hundred files on a slow card would freeze
        the window. The busy flag keeps move and copy off the same files.
        `on_done` gets the files that failed and the state of the folder the
        trash ran in, as a panel holds it by then."""
        self._ops_busy = True
        self._free_clip(paths)
        st = self.state
        worker = TrashWorker(list(paths))
        worker.signals.done.connect(
            lambda _n, failed: self._on_trash_done(st, paths, failed, on_done)
        )
        self._flash(f"Trashing {_counted(paths)}…", 60000)
        QThreadPool.globalInstance().start(worker)

    def _on_trash_done(self, st, paths: list, failed: list, on_done) -> None:
        self._ops_busy = False
        if len(failed) < len(paths):
            self._history.clear()   # send2trash has no restore — undo stops here
        live = self._live(st)
        if live is None:
            gone = [p for p in paths if p not in failed]
            self._flash(f"Finished trashing {_counted(gone)} in the previous folder.", 5000)
            return
        on_done(failed, live)

    def _finish_selection_trash(self, paths: list, failed: list, st: AppState) -> None:
        gone = [p for p in paths if p not in failed]
        self._files_left(gone, st=st)
        msg = f"Deleted {media.counted(gone)}."
        if failed:
            msg += f" {len(failed)} failed."
        self._flash(msg, 5000)

    def _files_left(self, gone: list, st: AppState | None = None,
                    looked: dict | None = None) -> None:
        """Drop files that left the folder of `st`, the active panel's by
        default, from the view, the marks and the session, keeping every
        panel on the photo it showed. A tree or subfolder beside it listing
        them drops them too, and a second call finds nothing left to drop.
        `looked` holds what a relist just found of each folder it looked at:
        True when another folder was swapped in at its path, so its saved
        records stay for when the files come back, and None when it gave no
        listing, so that folder keeps them, flags and all."""
        st = self.state if st is None else st
        looked = looked or {}
        self._drop_ranges(gone)
        for path in gone:
            self.loader.invalidate(path)
        hit = []   # what each panel shows, taken before any list changes
        still = set()   # listed by a folder that keeps them
        for op in self._held():
            if op.state is st and not st.shared:
                mine = list(gone)
            else:
                listed = set(self._full_list(op.state))
                if op.state is not st and op in looked and looked[op] is None:
                    still |= listed
                    continue
                mine = [p for p in gone if p in listed]
                if not mine:
                    continue
            hit.append((op, mine, self._save_panel_paths(op.state), list(op.state.images)))
        # The active folder goes last: a focus it leaves empty gives the split
        # back, which places the panels of a folder parked meanwhile by its list.
        hit.sort(key=lambda h: h[0].state is self.state)
        for op, mine, saved, before in hit:
            st = op.state
            self._remap_focus_return(mine, op)
            if op in self._parked:
                self._remap_split_return(mine, op, before)
            rels = {st.rel(p) for p in mine}
            keep_saved = looked.get(op) is True
            if keep_saved:
                recs = session.saved(st.directory, st.recursive)
                op.carried.update({r: recs[r] for r in rels if r in recs})
            st.remove_images(set(mine), keep=still)
            self._save_open(op, dropped=None if keep_saved else rels)
            self._rebuild_after_removal(saved, before, st)

    # ── drag out ──────────────────────────────────────────────────────────────

    def _drag_out(self, source: QWidget, path: Path, mods) -> None:
        """Drag the photo, or the whole selection it is in, into another app.
        Runs inside the source's mouse handler: Wayland starts a drag only
        on the serial of a press still held, so there is no keyboard drag."""
        st = source.state   # the panel or strip pressed, which need not be the active one
        if self._dragging or path not in st.images:
            return
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        alone = bool(mods & Qt.KeyboardModifier.ControlModifier)
        move = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        paths = [p for p in st.drag_set(path, alone) if p.exists()]
        if not paths:
            self._flash("Nothing to drag — the file is no longer there.", 3000)
            return
        mark = None if alone else st.selections.get(path)
        drag = QDrag(source)
        drag.setMimeData(build_mime(paths))
        drag.setPixmap(drag_pixmap([self.loader.get_thumbnail(p) for p in paths[:3]],
                                   len(paths), mark, source.devicePixelRatioF(),
                                   front=paths[0]))
        drag.setHotSpot(QPoint(12, 12))
        self._flash(f"Dragging {media.counted(paths)}{' to move' if move else ''}",
                    60000)
        # Hyprland reports no drop action back, and Thunar makes any drag that
        # allows a move into one on the same disk. So move is offered only
        # when asked for, and found out afterwards from which files are gone.
        actions = Qt.DropAction.CopyAction
        if move:
            actions |= Qt.DropAction.MoveAction
        self._dragging = True
        self._leave_watch.pause()
        if move:   # another app moves the files
            self._moving_out = True
            self._free_clip(paths)
        try:
            drag.exec(actions, Qt.DropAction.CopyAction)
        finally:
            self._dragging = False
            if move:
                self._moving_out = False
                self._clip_look.start()
                self._leave_watch.watch(paths)
            self._leave_watch.resume()
        self._flash_until = None
        self._update_status()
        self._load_pending()

    def _on_dragged_away(self, gone: list) -> None:
        self._gone.update(gone)
        self._drop_gone()

    def _drop_gone(self) -> None:
        # Wait out anything working on the list: a confirm, a file op of the
        # app's own (its worker removing a watched file is not a drop), a drag
        # whose source widget the rebuild would delete, or the overlay browser,
        # which a focus set going empty would detach.
        if (QApplication.activeModalWidget() is not None or self._ops_busy
                or self._dragging or self._browser_active):
            self._gone_timer.start()
            return
        left = []
        for op in self._held():
            st = op.state
            shown = set(st.full_images if st.full_images is not None else st.images)
            gone = [p for p in self._gone if p in shown and not p.exists()]
            if gone:
                left.append((st, gone))
        self._gone.clear()
        if not left:
            return
        self._history.clear()   # undo can't bring them back, so it stops here
        for st, gone in left:
            self._files_left(gone, st=st)
        away = {p for _, gone in left for p in gone}   # a tree and its subfolder list some alike
        self._flash(f"Moved {media.counted(away)} out of the folder.", 5000)

    # ── live refresh ──────────────────────────────────────────────────────────

    def _watch_folder(self, listed: bool = True, walk: list | None = None) -> bool:
        """Watch every folder the open folders' listings look in, in a
        subfolder open the ones with no photos yet too, and every photo's own
        folder. True when a folder got watched that was not before. `listed`
        says the folders in `walk`, every open one by default, were just
        listed, so the directory now at each path is the one shown, and
        their folders are walked again."""
        if not settings.live_refresh:
            return False
        opens = self._held()
        if listed:
            for op in opens if walk is None else walk:
                st = op.state
                op.listed_id = _dir_id(str(st.directory))
                op.walked = {str(d) for d in list_folders(st.directory, st.recursive)}
        if not self._folder_check.isActive():
            self._folder_check.start()
        want: set[str] = set()
        for op in opens:
            st = op.state
            want.add(str(st.directory))
            want.update(op.walked)
            want.update(str(p.parent) for p in st.full_images or st.images)
        ids = {d: _dir_id(d) for d in want}
        have = set(self._folder_watch.directories())
        # A folder moved away keeps its watch, so one made again at its path
        # (a card put back, a folder recreated) goes unseen until re-added.
        stale = {d for d in have & want if ids[d] and ids[d] != self._folder_ids.get(d)}
        if (have - want) | stale:
            self._folder_watch.removePaths(sorted((have - want) | stale))
        add = sorted(d for d in (want - have) | stale if ids[d])
        failed = set(self._folder_watch.addPaths(add)) if add else set()
        kept = {d: i for d, i in self._folder_ids.items() if d in have & want and d not in stale}
        self._folder_ids = kept | {d: ids[d] for d in add if d not in failed}
        self._watch_files(listed, opens)
        return len(failed) < len(add)

    def _watch_files(self, listed: bool, opens: list[Open]) -> None:
        """Watch every listed photo of every open folder, and note the stat of
        the ones new to the list, so a rewrite under the same name is told
        from the file it was. A file replaced by a rename loses its watch and
        gets a new one here."""
        shown = [p for op in opens for p in op.state.full_images or op.state.images]
        self._sigs = {p: self._sigs[p] if p in self._sigs else _file_sig(p) for p in shown}
        want = {str(p) for p in shown}
        have = set(self._folder_watch.files())
        if have - want:
            self._folder_watch.removePaths(sorted(have - want))
        if listed:
            self._unwatched.clear()
        add = sorted(want - have - self._unwatched)
        if add:
            self._unwatched.update(self._folder_watch.addPaths(add))

    def _check_folders(self) -> None:
        """The watch lets go of a folder that is deleted or unmounted, and
        holds on to one moved away; neither says when the folder is back.
        Look for it, and list what it holds then."""
        if self._watch_folder(listed=False):
            self._on_folder_changed()

    def _on_folder_changed(self, path: str = "") -> None:
        self._mark_changed(path)
        now = time.monotonic()
        if self._relist_since is None:
            self._relist_since = now
        # A folder that never goes quiet still gets listed every so often.
        if now - self._relist_since < RELIST_MAX_WAIT or not self._relist_timer.isActive():
            self._relist_timer.start()

    def _mark_changed(self, path: str = "") -> None:
        """Note the open folders a change at `path` touches, so only those are
        listed again. A path none of them claims touches every one."""
        opens = self._held()
        hit = [op for op in opens if path and (
            path == str(op.state.directory) or path in op.walked
            or op.state.lists(Path(path)))]
        for op in hit or opens:
            op.dirty = True

    def _relist_held(self) -> bool:
        """Something works on the list right now: a confirm, a file op of the
        app's own, a drag, the overlay browser, the selection picker or the
        rename prompt."""
        return (QApplication.activeModalWidget() is not None or self._ops_busy
                or self._dragging or self._browser_active or self._sel_picker.isVisible()
                or self._rename_prompt.is_up())

    def _relist(self) -> None:
        """List the open folders a change was seen in again and fold in the
        files that came and went."""
        if not settings.live_refresh:
            return
        if self._relist_held():
            self._relist_timer.start()   # try again once it lets go
            return
        self._relist_since = None
        listings, silent = {}, []
        for op in self._held():
            if not op.dirty:
                continue
            op.dirty = False
            st = op.state
            if not os.access(st.directory, os.R_OK | os.X_OK):
                silent.append(op)   # unmounted or gone: no sign that any photo left
                continue
            here = _dir_id(str(st.directory))
            listed = list_images(st.directory, st.recursive)
            swapped = here != op.listed_id
            if not listed and swapped:
                # The bare mount point an unmount leaves, or an empty folder made in its place.
                silent.append(op)
                continue
            op.listed_id = here
            listings[op] = (listed, swapped)
        if not listings:
            return
        # A tree's relist leaves its subfolder to what that folder's own one found.
        looked = {op: swapped for op, (_, swapped) in listings.items()} | dict.fromkeys(silent)
        self._leave_watch.check()   # what a drop moved away stays a drop
        self._drop_gone()
        news, rewrites = {}, {}
        for op, (listed, _) in listings.items():
            st = op.state
            present = set(listed)
            gone = [p for p in st.full_images or st.images
                    if p not in present and not p.exists()]
            if gone:
                self._flash(f"{media.counted(gone)} gone from the folder.", 3000)
                # A folder swapped in at the path may still be filling up: keep their
                # records. A focus left empty says so over this.
                self._files_left(gone, st=st, looked=looked)
            known = set(st.full_images or st.images)
            news[op] = [p for p in listed if p not in known]
            rewrites[op] = [p for p in listed if p in known and p in self._sigs
                            and _file_sig(p) != self._sigs[p]]
        ready = set(self._settled([p for op in listings for p in news[op] + rewrites[op]],
                                  list(listings)))
        for op in listings:
            arrived = [p for p in news[op] if p in ready]
            if arrived:
                self._files_arrived(arrived, op.state)
        # Once over every listing: a tree and its subfolder see one rewrite.
        rewritten = list(dict.fromkeys(p for op in listings for p in rewrites[op] if p in ready))
        if rewritten:
            self._files_rewritten(rewritten)
        # A folder new to the watch may have had files land in it after the
        # walk; look again, as for the ones still being written.
        if self._watch_folder(walk=list(listings)):
            self._mark_changed()
        for path in self._arriving:
            self._mark_changed(str(path))
        if any(op.dirty for op in self._held()):
            self._relist_timer.start()

    def _settled(self, paths: list, looked: list[Open]) -> list:
        """The new or rewritten files done being written: the same size and
        mtime as on the last look, and decoding. One that never decodes shows
        up in the end, as a reopen would list it. The files of open folders
        not in `looked` keep waiting as they were."""
        now = time.monotonic()
        ready = []
        others = [op for op in self._held() if op not in looked]
        arriving = {p: seen for p, seen in self._arriving.items()
                    if any(op.state.lists(p) for op in others)}
        for path in paths:
            sig = _file_sig(path)
            seen = self._arriving.get(path)
            if seen is None or seen[0] != sig:
                arriving[path] = (sig, now)
            elif (sig is not None and _decodes(path)) or now - seen[1] >= SETTLE_GIVE_UP:
                ready.append(path)
            else:
                arriving[path] = seen
        self._arriving = arriving
        return ready

    def _files_arrived(self, paths: list, st: AppState | None = None) -> None:
        """Slot new files into the list of `st`, the active panel's by default.
        Its panels, grid cursors and the strip stay on the photo they show,
        and nothing in view reloads."""
        st = self.state if st is None else st
        op = self._open_of(st)
        slots = self.slots_of(st)
        saved, before = self._save_panel_paths(st), list(st.images)
        back, full = op.focus_return, st.full_images
        run_from = (full[back.run_start] if back and back.run_start is not None
                    and full and back.run_start < len(full) else None)
        moved = set(st.add_images(paths))
        restored = self._restore_arrived(paths, op)
        self._ensure_exif(st)
        if run_from is not None:
            back.run_start = st.full_images.index(run_from)
        self._restore_panel_positions(saved, st=st)
        at = {p: i for i, p in enumerate(st.images)}
        for slot in slots:
            gp = self._grid_panels[slot]
            if gp.selection < len(before):
                gp._sel = at[before[gp.selection]]
            if slot < self.mode and self._slot_mode[slot] == "grid":
                gp._ensure_visible()
                gp.update()
        if self.thumb_bar.state is st:
            self.thumb_bar.insert(paths)
        empty = [s for s in slots if s < self.mode and self.panel_imgs[s] is None]
        if empty and st.images:
            self._fill_empty_panels(st)
            for slot in empty:
                self._refresh_panel(slot)
            self._prefetch_visible()
        if restored:
            self._refresh_file_selection()
        self._sync_thumb_selection()
        self._update_status()
        for other in self._held():
            if other is not op and moved.intersection(self._full_list(other.state)):
                self._resort(other.state.sort_key, other.state)

    def _restore_arrived(self, paths: list, op: Open) -> bool:
        """Files back in the folder get the flags saved for them, as a reopen
        would give them."""
        if not settings.persist_marks:
            return False
        restored = False
        st = op.state
        for path in paths:
            rec = op.carried.pop(st.rel(path), None)
            if st.shared and (path in st.marks or path in st.selections):
                continue   # restored already by a folder sharing its marks
            if rec is not None and session.apply_record(st, path, rec) is not None:
                restored = True
        return restored

    def _files_rewritten(self, paths: list) -> None:
        """Photos written over under their own name: every view drops what it
        held of them and loads them again. Each keeps the old picture until
        the new one lands, and the list keeps its order."""
        for path in paths:
            self._sigs[path] = _file_sig(path)
            self.loader.invalidate(path)
            exif.invalidate(path)
            similar.invalidate(path)
        for op in self._held():
            st = op.state
            mine = [p for p in paths if st.lists(p)]
            if not mine:
                continue
            self._ensure_exif(st)
            if any(p in st.marks or p in st.selections for p in mine):
                op.sig = None   # the saved stat is the old file's
                self._touch_session()
        for path in paths:
            self.loader.request_thumbnail(path)   # the strip and the grids repaint on it
        for slot in range(self.mode):
            panel = self._img_panels[slot]
            if panel.is_clip and panel.current_path in paths:   # under a grid too
                self._refresh_panel(slot)
            shown = self._current_path(slot)
            if shown in paths:
                if self._slot_mode[slot] == "image" and not panel.is_clip:
                    self.loader.request_full(shown)
                self._update_info_overlay(slot)

    def _restamp(self, path: Path) -> None:
        """The app rewrote `path` itself and reloads it already."""
        if path in self._sigs:
            self._sigs[path] = _file_sig(path)

    def _rewrote(self, path: Path) -> None:
        """The stat saved for `path` with its folder's marks is the old file's."""
        for op in self._held():
            if op.state.lists(path):
                op.sig = None
        self._touch_session()

    def _on_file_op_done(self, _n_done: int, failed: list, op: str, mark: Mark,
                         paths: list | None = None, clash: set | None = None,
                         st=None, twins: set | None = None, stayed: int = 0,
                         dest: Path | None = None) -> None:
        """A move or copy is done. The folder it ran from drops or keeps the
        photos, and every open folder whose list they land in takes them,
        found by path: the active panel may be another folder by now."""
        self._ops_busy = False
        dest = self._op_dest if dest is None else dest
        live = self.state if st is None else self._live(st)
        chosen = paths if paths is not None else (st if live is None else live).get_selection(mark)
        moved = [p for p in chosen if p not in failed]
        if op == "move":
            self._drop_ranges(moved)
            for path in moved:
                self._history.moved(path, dest / path.name)
        landed = [dest / p.name for p in moved]
        # The newcomer takes the path of a file it overwrote, but none of its
        # marks or cached reads, in the source's own tree or a folder open elsewhere.
        over = {dest / p.name for p in moved if p.name in (clash or ())}
        if live is None:
            # The user switched directories mid-op; touching the new state here
            # would clear its selections and persist the wipe.
            self._land_in_open(landed, over, skip=None)
            self._flash(f"Finished {op} of {_counted(moved)} in the previous folder.", 5000)
            return
        st = live
        if moved and paths is not None:
            # A copy leaves the source's marks alone, so its undo has none to give back.
            marked = {p for p in moved if st.is_delete(p)} if op == "move" else set()
            self._history.push(OpRecord(
                kind=op,
                items=[Item(src=p, dst=dest / p.name,
                            created=p.name not in (clash or set()))
                       for p in moved],
                dest=dest, mark=mark, marked=marked,
            ))
        for path in over:
            st.unmark(path)
            st.selections.pop(path, None)
            exif.invalidate(path)
            similar.invalidate(path)
        if op == "move":
            # Dropped from the records too: a merge with another window's save
            # must not keep theirs. A tree beside the folder lets them go as well.
            self._files_left(moved, st=st)
        for path in chosen:
            if path not in failed and st.selections.get(path) is mark:
                st.selections.pop(path, None)
        for path in moved:
            self.loader.invalidate(path)
            self.loader.invalidate(dest / path.name)
        self._list_landed(landed, st)
        self._refresh_file_selection()
        into = self._land_in_open(landed, over, skip=st)
        verb = "Moved" if op == "move" else "Copied"
        msg = f"{verb} {media.counted(moved)}."
        refused = [p for p in failed if p in (twins or ())]
        if len(failed) > len(refused):
            msg += f" {len(failed) - len(refused)} failed."
        if refused:
            msg += f" {len(refused)} skipped, same name as another."
        if stayed:
            msg += f" {stayed} already there."
        if into:
            msg += f" In {self._where(into)}."
        if moved:
            msg += "  Ctrl+U undoes it."
        self._flash(msg, 5000)

    def _land_in_open(self, landed: list, over: set, skip: AppState | None) -> list[Open]:
        """Photos a move or copy put in folders open in the panels, or hidden
        by a focus, join their lists, every panel there keeping its photo. A
        file they wrote over loses its marks and reloads wherever it shows.
        Returns the open folders, `skip`'s aside, that took any."""
        took = []
        for op in self._held():
            st = op.state
            if st is skip:
                continue
            for path in over:
                if st.lists(path):
                    st.unmark(path)
                    st.selections.pop(path, None)
                    op.sig = None
            mine = [p for p in landed if st.lists(p)]
            for path in mine:
                op.carried.pop(st.rel(path), None)   # the record of a file gone from that name
            self._list_landed(mine, st)
            if any(_shown(p) for p in mine):
                took.append(op)
        rewritten = [p for p in over if self._listing(p) is not None]
        if rewritten:
            self._files_rewritten(rewritten)
        self._repaint_mark_views()
        self.thumb_bar.refresh_marks()
        self._touch_session()
        return took

    def _where(self, opens: list[Open]) -> str:
        """The panels that show `opens`, or their names when a focus hides them."""
        slots = [str(s + 1) for s in range(self.mode) if self._open_of(self.state_for(s)) in opens]
        if slots:
            return f"panel{'s' if len(slots) > 1 else ''} {', '.join(slots)}"
        return ", ".join(f"{op.name}/" for op in opens)

    def _list_landed(self, landed: list, st: AppState) -> None:
        """Photos a move or copy put inside the folder of `st` join its list,
        the full one while a focus is on."""
        shown = st.full_images if st.full_images is not None else st.images
        listed = set(shown)
        new = [p for p in dict.fromkeys(landed) if p not in listed and st.lists(p) and _shown(p)]
        if new:
            shown.extend(new)
            self._resort(st.sort_key, st)

    # ── session persistence ───────────────────────────────────────────────────

    def _ensure_exif(self, st: AppState | None = None) -> None:
        """Day bands under the shot-time sort read capture times; make sure they
        are cached before paint."""
        st = self.state if st is None else st
        if (settings.grouping(st.recursive) == "date" and settings.date_source == "capture"
                and st.images):
            exif.load_dir(st.full_images or st.images)

    def _restore_session(self, op: Open, listed: set | None = None) -> bool:
        """Put the saved marks back on an open folder. For the photos a folder
        sharing its marks lists too, that folder's flags stand; what was saved
        only here and lost that way leaves the record at once, and the flash
        names it. After a relist of them all, only the photos `listed` before
        it have flags that stand."""
        st = op.state
        if not settings.persist_marks:
            op.sig = session.signature(st)
            return False
        op.seen = session._fingerprint()
        op.record = session.saved(st.directory, st.recursive)
        partners = self._opens.partners(op)
        standing = None
        if partners:
            shown = {p for o in partners for p in self._full_list(o.state)}
            if listed is not None:
                shown &= listed   # one just shown again holds no live flags yet
            standing = shown.intersection(self._full_list(st))
        marks, sels, carried, overridden = session.restore(st, standing)
        live = {st.rel(p) for p in (st.full_images or st.images)}
        op.carried = {n: r for n, r in {**op.carried, **carried}.items() if n not in live}
        op.sig = None if partners else session.signature(st)   # partners' flags go in its record
        note = ""
        if overridden:
            self._save_open(op, dropped=overridden)
            n = len(overridden)
            note = f"{op.name}/: {n} mark{'s' if n != 1 else ''} saved only there, not restored"
        if partners:
            self._touch_session()
        if not (marks or sels):
            if note:
                self._flash(note, 5000)
            return False
        self._refresh_file_selection()
        self._refresh_all()
        self._update_status()
        if self._flash_notes is not None:
            if note:
                self._flash(note)
            return True   # a layout put back flashes once for every panel; the status bar counts marks
        bits = []
        if marks:
            bits.append(f"{marks} marked")
        if sels:
            bits.append(f"{sels} selected")
        msg = "Restored " + " and ".join(bits) + " from last time"
        self._flash(f"{msg}  ·  {note}" if note else msg, 5000)
        return True

    def _touch_session(self) -> None:
        if settings.persist_marks:
            self._session_timer.start()

    def _save_session(self) -> None:
        """Save the marks of every open folder that changed since its last
        save, and the photo each folder was left on."""
        for op in self._held():
            self._save_open(op)
        self._remember_shown()
        self._jumps.save()

    def _save_open(self, op: Open, dropped: set | None = None) -> None:
        if not settings.persist_marks:
            return
        sig = session.signature(op.state)
        if sig == op.sig and not dropped:
            return
        st = op.state
        before = session._fingerprint()
        merged = session.save(st, op.carried, dropped, op.seen, op.record)
        self._wrote_sessions(before)
        op.seen = session._fingerprint()
        op.record = session.saved(st.directory, st.recursive)
        if merged:
            # The other window's records for files not listed here are carried,
            # or the next save, no merge then, would drop them.
            live = {st.rel(p) for p in self._full_list(st)}
            op.carried.update({name: rec for name, rec in op.record.items() if name not in live})
            self._flash("Another window also changed this folder's marks — merged.", 4000)
        for name in (dropped or ()):
            op.carried.pop(name, None)
        op.sig = sig

    def _wrote_sessions(self, before: tuple) -> None:
        """This window wrote the sessions file. An open folder that had seen it
        as it was before has seen it now, so its next save is no merge."""
        now = session._fingerprint()
        for op in self._opens:
            if op.seen == before:
                op.seen = now

    def _yank(self, slot: int) -> None:
        path = self._current_path(slot)
        active = self.state.active_selections()
        if not active:
            if path is None:
                return
            self._flash(to_clipboard([path]), 3000)
            return
        self._pending_yank = path
        self._pending_op = "yank"
        self._pending_sel = None
        label = f"This {_noun(path)}   {self.state.rel(path)}" if path else None
        self._pause_clip()
        self._sel_picker.show_for("yank", active, self.state, focus_label=label)

    def _yank_text(self, slot: int, full_path: bool) -> None:
        path = self._current_path(slot)
        if path is None:
            return
        text = str(path) if full_path else path.name
        QApplication.clipboard().setText(text)
        self._flash(f"Copied {text}", 3000)

    def _on_yank_focus(self) -> None:
        self._pending_op = None
        self._pending_sel = None
        target, self._pending_yank = self._pending_yank, None
        if target is None or target not in self.state.images:
            self._flash(f"That {_noun(target) if target else 'photo'} is no longer listed.", 3000)
            return
        self._flash(to_clipboard([target]), 3000)

    def _find_duplicates(self) -> None:
        st = self.state   # the scan lets events through, a panel switch among them
        images = st.images
        if not images:
            return
        self._flash("Scanning for duplicates…", 30000)
        QApplication.processEvents()
        marked = {p for p in images if st.is_delete(p)}
        sets = dupes.find(images, marked)
        paired = {p for group in sets for p in group}
        unscanned = sum(1 for p in images
                        if p not in paired and not media.is_video_name(p.name)
                        and similar.hash_of(p) is None)
        if not sets:
            extra = f" ({unscanned} not fingerprinted yet)" if unscanned else ""
            self._flash(f"No duplicates found{extra}.", 4000)
            return

        extras = [p for group in sets for p in group[1:] if not st.is_delete(p)]
        condemned = [g[0] for g in sets if st.is_delete(g[0])]
        detail = "One copy of each is kept, the rest get a delete mark."
        if condemned:
            detail += (f" {len(condemned)} survivor(s) you had already marked will be "
                       "unmarked, so no set is left without a copy.")
        if unscanned:
            detail += (f" {unscanned} photos are not fingerprinted yet and were only "
                       "compared byte for byte.")
        if not self._ask(
            "Duplicates",
            f"Found {len(sets)} duplicate set{'s' if len(sets) != 1 else ''}, "
            f"{len(extras)} extra cop{'ies' if len(extras) != 1 else 'y'}.\n\nMark the extras?",
            detail,
        ):
            self._flash(f"{len(sets)} duplicate sets, nothing marked.", 4000)
            return

        for group in sets:
            st.marks.pop(group[0], None)   # the survivor never stays condemned
        for path in extras:
            st.marks[path] = Mark.DELETE
        first = sets[0][1] if len(sets[0]) > 1 else sets[0][0]
        slots = [s for s in self.slots_of(st) if s < self.mode]
        if first in st.images and slots:
            slot = self.active_panel if self.active_panel in slots else slots[0]
            self._jump_panel(slot, st.images.index(first))
        self._repaint_mark_views()
        self.thumb_bar.refresh_marks()
        self._refresh_file_selection()
        self._flash(f"Marked {len(extras)} duplicate cop{'ies' if len(extras) != 1 else 'y'} "
                    f"across {len(sets)} set{'s' if len(sets) != 1 else ''}", 5000)

    def _toggle_group_similar(self) -> None:
        on = settings.toggle_group_similar()
        for gp in self._grid_panels:
            gp.refresh_groups()
            gp.update()
        self._update_status()
        self._flash(f"Lookalike grouping: {'on' if on else 'off'}", 2500)

    def _toggle_link_names(self) -> None:
        on = settings.toggle_link_names()
        self._follow_names(self.active_panel)
        self._update_status()
        self._flash(f"Linked panels: {'on, by file name' if on else 'off'}", 2500)

    @staticmethod
    def _namesake(st: AppState, rel: str, path: Path) -> int | None:
        """Where `st` lists the photo matching `path`: the photo itself, in a
        tree beside its subfolder, else the same path below the root, else
        the same name, else the same name up to its extension."""
        below = st.directory / rel   # a path compare, as rel() on every photo is slow
        for same in (lambda p: p == path, lambda p: p == below, lambda p: p.name == path.name,
                     lambda p: p.stem == path.stem):
            for i, p in enumerate(st.images):
                if same(p):
                    return i
        return None

    def _follow_names(self, slot: int) -> None:
        """Linked panels: the panels on other folders go to the namesake of the
        photo the active one moved to, and stay where they are without one."""
        if not settings.link_names or slot != self.active_panel or not self._split():
            return
        path = self._current_path(slot)
        if path is None:
            return
        lead = self.state_for(slot)
        rel = lead.rel(path)
        found: dict[int, int | None] = {}   # per folder, by id: one in two panels moves both
        for other in range(self.mode):
            st = self.state_for(other)
            if st is lead:
                continue
            if id(st) not in found:
                found[id(st)] = self._namesake(st, rel, path)
            idx = found[id(st)]
            if idx is None:
                continue
            if self._slot_mode[other] == "grid":
                self._grid_panels[other].set_selection(idx)
            else:
                self.panel_imgs[other] = idx
                self._refresh_panel(other)
                self._update_info_overlay(other)
        self._sync_thumb_selection()

    def _jump_group(self, slot: int, forward: bool) -> None:
        if self._slot_mode[slot] != "grid":
            self._flash("Lookalike jumps work in grid view.", 2000)
            return
        gp = self._grid_panels[slot]
        gp.refresh_groups()
        target = gp.jump_group(forward)
        if target is None:
            self._flash("No more lookalike runs that way.", 2000)
            return
        gp.set_selection(target)
        bounds = gp.group_bounds(target)
        if bounds:
            self._flash(f"{bounds[1] - bounds[0] + 1} similar shots", 2000)

    def _cycle_grouping(self) -> None:
        recursive = self.state.recursive
        mode = settings.cycle_grouping(recursive)   # one setting for flat opens, one for trees
        for op in self._held():
            st = op.state
            if st.recursive != recursive:
                continue
            if mode == "date":
                self._ensure_exif(st)
            if recursive:
                self._resort(st.sort_key, st)   # folder bands keep each folder together
        if not recursive:
            for gp in self._grid_panels:
                gp.invalidate_layout()
            self._update_status()
        self._flash(f"Grid grouping: {_BANDS[mode]}", 2500)

    def _jump_section(self, slot: int, forward: bool) -> None:
        """n / N: the next or previous band, a folder or a day as the grid has it."""
        st = self.state_for(slot)
        what = "folders" if settings.grouping(st.recursive) == "folder" else "days"
        if self._slot_mode[slot] == "grid":
            gp = self._grid_panels[slot]
            target = gp.jump_section(forward)
            if target is None:
                self._flash(f"No more {what} that way.", 2000)
                return
            gp.set_selection(target)
        else:
            idx = self.panel_imgs[slot]
            if idx is None or not st.images:
                return
            target = next_section(st, idx, forward)
            if target is None:
                self._flash(f"No more {what} that way.", 2000)
                return
            self._jump_panel(slot, target)
        path = self._current_path(slot)
        if path is not None:
            self._flash(section_title(st, section_of(st, path)), 2000)

    def _mark_row(self, slot: int, mark: Mark | None) -> None:
        """Apply a mark to the whole grid row under the cursor, or clear it if
        the row already carries it."""
        gp = self._grid_panels[slot]
        st = gp.state
        start, end = gp.row_bounds()
        paths = st.images[start:end + 1]
        if not paths:
            return
        if mark is None:
            clear = all(st.is_delete(p) for p in paths)
            for path in paths:
                if clear:
                    st.marks.pop(path, None)
                else:
                    st.marks[path] = Mark.DELETE
            label = "delete mark"
        else:
            clear = all(st.selections.get(p) is mark for p in paths)
            for path in paths:
                if clear:
                    st.selections.pop(path, None)
                else:
                    st.selections[path] = mark
            label = {Mark.SELECT_A: "A", Mark.SELECT_B: "B", Mark.SELECT_C: "C"}[mark]
        self._repaint_mark_views()
        self.thumb_bar.refresh_marks()
        self._refresh_file_selection()
        verb = "Cleared" if clear else "Marked"
        self._flash(f"{verb} {len(paths)} in row — {label}", 2000)

    def _toggle_persist_marks(self) -> None:
        on = settings.toggle_persist_marks()
        if on:
            for op in self._held():
                op.sig = None
            self._save_session()
        else:
            self._session_timer.stop()
            for op in self._held():
                session.forget(op.state.directory, op.state.recursive)
                op.carried, op.record = {}, {}
        self._update_status()
        self._flash(f"Mark persistence: {'on' if on else 'off'}", 2500)

    # ── rename ────────────────────────────────────────────────────────────────

    def _start_rename(self, path: Path | None, back: QWidget | None = None) -> None:
        """Shift+A / F2: the prompt for the photo in view, under the grid cursor
        or under a browser's cursor. `back` gets the focus back after it."""
        if path is None:
            return
        if path.is_dir():
            self._flash("Only files are renamed here, not folders.", 2500)
            return
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        self._pause_clip()
        self._rename_prompt.show_for(path, back if back is not None else self)

    def _rename_refusal(self, path: Path, name: str) -> str | None:
        """Why `path` can't take `name`, or None when it can. A name this
        folder would no longer list is refused too, so the file never drops
        out of view, and so is a photo's name for a video or the reverse."""
        if self._ops_busy:
            return "a file operation is still running"
        if not path.exists():
            return "the file is gone"
        if not name.strip():
            return "the name is empty"
        if "/" in name or "\0" in name:
            return "no / in a name"
        if name in (".", ".."):
            return "not a file name"
        if media.is_video_name(path.name):
            if not media.is_video_name(name):
                return "not a video extension"
        elif not media.is_photo_name(name):
            return "not a photo extension"
        if not settings.visible(Path(name)):
            return "a leading dot hides it, hidden files are off"
        if name_taken(path, path.with_name(name)):
            return "that name is taken"
        return None

    def _rename_photo(self, path: Path, name: str) -> None:
        """Enter in the prompt: rename on disk, or say why not and stay up."""
        prompt = self._rename_prompt
        if name == path.name:
            prompt.close_prompt()
            return
        reason = self._rename_refusal(path, name)
        if reason is not None:
            prompt.refuse(reason)
            return
        target = path.with_name(name)
        try:
            os.rename(path, target)
        except OSError as exc:
            prompt.refuse(exc.strerror or "rename failed")
            return
        prompt.close_prompt()   # the focus back first: a sidebar that had it stays put
        self._history.push(OpRecord(kind="rename", items=[Item(src=path, dst=target)]))
        self._renamed(path, target)
        self._flash(f"Renamed to {name}  ·  Ctrl+U undoes it", 3000)

    def _renamed(self, old: Path, new: Path) -> None:
        """`old` is called `new` on disk now. Caches move to the new name and
        the browsers follow it, from a rename or its undo or redo alike. Its
        saved flags move in every record holding it, its folder open or not."""
        self.loader.rename(old, new)   # first: a fingerprint is read off the thumbnail at the new key
        exif.rename(old, new)
        similar.rename(old, new)
        self._history.moved(old, new)
        if old in self._ranges:
            self._ranges[new] = self._ranges.pop(old)
        if self._snap is not None and self._snap.path == old:
            self._drop_snap()
        for browser in (self._sidebar, self._embedded_browser):
            browser.renamed(old, new)   # before the view moves: the sidebar follows by path
        # On disk first: the saves below then write each open folder's record
        # over it from what it shows, and a stale record at the new name is gone.
        before = session._fingerprint()
        session.rename(old, new)
        self._wrote_sessions(before)
        listing = [op for op in self._held() if old in self._full_list(op.state)]
        if listing:
            self._swap_keys(old, new, listing)
        for op in listing:
            self._swap_path(old, new, op.state)
        for held in self._held():
            # A record an open folder carries goes back to disk at its next save.
            was = session.record_name(held.state, old)
            if was in held.carried:
                held.carried[session.record_name(held.state, new)] = held.carried.pop(was)

    def _swap_keys(self, old: Path, new: Path, opens: list[Open]) -> None:
        """`old` is `new` now in the lists of `opens` and every dict the window
        keeps it in: their marks and selections, each dict once since a tree
        and its subfolder share theirs, the stats seen and the split a focus
        goes back to."""
        for op in opens:
            for listed in (op.state.images, op.state.full_images):
                if listed is not None and old in listed:
                    listed[listed.index(old)] = new
        flags = {id(d): d for op in opens for d in (op.state.marks, op.state.selections)}
        # The stat goes over as it was, not read again: a rename keeps size and
        # mtime, so the watcher finds nothing to do, and a rewrite held back
        # while the prompt was up still shows as one.
        for held in (*flags.values(), self._sigs, self._arriving):
            held.pop(new, None)
            if old in held:
                held[new] = held.pop(old)
        for panel in self._img_panels:
            if panel.current_path == old:   # a video goes on under its new name
                panel._path = new
        if self._clip_at is not None and self._clip_at[1] == old:
            self._clip_at = self._clip_at[0], new
        self._clip_look.start()   # its sound is kept by name
        split = self._split_return
        if split is not None:
            split.panels = [(o, i, new if p == old else p, view, sel, new if g == old else g)
                            for o, i, p, view, sel, g in split.panels]

    def _swap_path(self, old: Path, new: Path, st: AppState | None = None) -> None:
        """A photo `st` lists, already called `new` there (`_swap_keys`), keeps
        its focus and its place in every panel showing it, and its record
        moves to the new name. Under name sort it moves to its new place and
        the view goes with it."""
        st = self.state if st is None else st
        op = self._open_of(st)
        back, full = op.focus_return, st.full_images
        run_from = (full[back.run_start] if back and back.run_start is not None
                    and full and back.run_start < len(full) else None)
        if back is not None:
            back.paths = [new if p == old else p for p in back.paths]
            back.grids = {slot: new if p == old else p for slot, p in back.grids.items()}
        op.carried.pop(st.rel(new), None)   # a record left by a file gone from that name
        self._resort(st.sort_key, st)
        if run_from is not None:
            back.run_start = full.index(run_from)
        for slot in range(self.mode):
            if self._slot_mode[slot] == "grid" and self.state_for(slot) is st:
                self._grid_panels[slot].set_selection(self._grid_panels[slot].selection)
            self._update_info_overlay(slot)
        self._watch_folder(listed=False)   # the file watch moves to the new name
        self._save_open(op, dropped={st.rel(old)})
        op.sig = None
        self._touch_session()

    # ── undo / redo ───────────────────────────────────────────────────────────

    def _history_prompt(self, rec, forward: bool) -> tuple[str, str, str]:
        files = media.counted(it.src for it in rec.items)
        if rec.kind == "rename":
            it = rec.items[0]
            if forward:
                return ("Redo rename", f"Rename {it.src.name} to {it.dst.name} again?", "")
            return ("Undo rename", f"Rename {it.dst.name} back to {it.src.name}?",
                    "It keeps the new name if the old one is taken again.")
        if rec.kind == "rotate":
            name = rec.items[0].src.name
            if forward:
                return ("Redo rotate", f"Rotate {name} 90 CW again?", "")
            return ("Undo rotate", f"Rotate {name} back 270 CW?",
                    "The picture itself is not re-encoded." if media.is_video_name(name) else
                    "Rewritten in place; lossless for JPEG where jpegtran is available.")
        if rec.kind == "trim":
            it = rec.items[0]
            if forward:
                return ("Redo trim", f"Trim {it.src.name} to a new clip again?",
                        "It is marked for deletion again." if rec.marked else "")
            mark = "" if rec.before is None else f", its delete mark comes {'off' if rec.marked else 'back'}"
            return ("Undo trim", f"Trash {it.dst.name}?", f"The original is untouched{mark}.")
        if rec.kind == "move":
            if forward:
                return ("Redo move", f"Move {files} to\n{rec.dest} again?", "")
            backs = {it.src.parent for it in rec.items}
            back = next(iter(backs)) if len(backs) == 1 else f"their {len(backs)} folders"
            return ("Undo move", f"Move {files} back to\n{back}?",
                    "Files whose old name is taken again stay where they are.")
        if forward:
            return ("Redo copy", f"Copy {files} to\n{rec.dest} again?", "")
        return ("Undo copy", f"Trash {len(rec.items)} copie{'s' if len(rec.items) != 1 else ''} in\n{rec.dest}?",
                "The originals are untouched.")

    def _undo(self) -> None:
        self._run_history(forward=False)

    def _redo(self) -> None:
        self._run_history(forward=True)

    def _run_history(self, forward: bool) -> None:
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        rec = self._history.peek_redo() if forward else self._history.peek_undo()
        if rec is None:
            self._flash("Nothing to redo." if forward else "Nothing to undo.", 2000)
            return
        title, text, detail = self._history_prompt(rec, forward)
        if not self._ask(title, text, detail):
            return
        # _ask spins a nested event loop; a file op finishing under it can push
        # a new record, so make sure the one confirmed is still the one on top.
        current = self._history.peek_redo() if forward else self._history.peek_undo()
        if current is not rec:
            self._flash("History changed — nothing done.", 3000)
            return
        self._history.pop_redo() if forward else self._history.pop_undo()

        if rec.kind == "rotate":
            self._replay_rotate(rec, forward)
            return
        if rec.kind == "trim" and forward:
            self._cut(rec, redo=True)
            return

        if rec.kind in ("move", "rename"):
            pairs = [(it, it.dst, it.src) if not forward else (it, it.src, it.dst)
                     for it in rec.items]
            op = "move"
        else:  # copy, or a trim to undo
            pairs = ([(it, it.dst, it.src) for it in rec.items] if not forward
                     else [(it, it.src, it.dst) for it in rec.items])
            op = "trash" if not forward else "copy"

        self._ops_busy = True
        if rec.kind != "rename":   # a renamed video goes on
            self._free_clip({p for it in rec.items for p in (it.src, it.dst)}
                            - ({rec.items[0].src} if rec.kind == "trim" else set()))
        st = self.state   # only to tell when nothing open is left to update
        worker = HistoryWorker(pairs, op)
        worker.signals.done.connect(
            lambda ok, failed: self._on_history_done(rec, forward, ok, failed, st))
        history_pool().start(worker)

    def _replay_rotate(self, rec, forward: bool) -> None:
        item = rec.items[0]
        degrees = rec.degrees if forward else (360 - rec.degrees) % 360
        if media.is_video_name(item.src.name):
            self._turn_clip(item.src, degrees,
                            lambda reason: self._rotate_replayed(rec, forward, reason))
            return
        similar.invalidate(item.src)
        self.loader.invalidate(item.src)
        try:
            rotate_file(item.src, degrees)
        except (RotateError, OSError) as exc:
            self._rotate_replayed(rec, forward, str(exc))
            return
        self._restamp(item.src)
        self.loader.request_thumbnail(item.src)
        self.loader.request_full(item.src)
        self._refresh_all()
        self.thumb_bar.refresh_marks()
        self._rewrote(item.src)
        self._rotate_replayed(rec, forward)

    def _rotate_replayed(self, rec, forward: bool, reason: str = "") -> None:
        if reason:
            (self._history.push_redo if forward else self._history.push_undo)(rec)
            self._flash(f"Rotate failed: {reason}", 4000)
            return
        (self._history.push_undo if forward else self._history.push_redo)(rec)
        self._flash(f"{'Redid' if forward else 'Undid'} rotate of {rec.items[0].src.name}", 2500)

    def _on_history_done(self, rec, forward: bool, ok: list, failed: list, st=None) -> None:
        """A replayed move or copy is done. Every open folder a file left or
        landed in is updated by path, whichever panel is active by now."""
        self._ops_busy = False
        if rec.kind == "rename":   # ahead of the folder check: _renamed covers a folder left
            self._rename_replayed(rec, forward, ok, failed)
            return
        if rec.kind == "trim":
            self._trim_undone(rec, failed)
            return
        for it in ok:
            self.loader.invalidate(it.src)
            self.loader.invalidate(it.dst)
        landed = [(it.dst if forward else it.src) for it in ok]
        gone = {(it.src if forward else it.dst) for it in ok}
        removes = rec.kind == "move" or (rec.kind == "copy" and not forward)
        if removes:
            self._drop_ranges(gone)
        if rec.kind == "move":
            for it in ok:
                self._history.moved(*((it.src, it.dst) if forward else (it.dst, it.src)))
        touched = [op for op in self._held()
                   if not gone.isdisjoint(self._full_list(op.state))
                   or any(op.state.lists(p) for p in landed)]
        if not touched and st is not None and self._live(st) is None:
            self._flash(f"Finished {rec.kind} of {_counted([it.src for it in ok])} in the previous folder.", 5000)
            return

        if self.state.focused:
            self._exit_focus()   # first: leaving a focus can put other folders back in panels

        for op in touched:
            st = op.state
            left = gone.intersection(self._full_list(st)) if removes else set()
            saved = self._save_panel_paths(st)
            grids = {slot: self._current_grid_path(slot) for slot in self.slots_of(st)}
            if left:
                st.remove_images(left)
            listed = set(st.images)
            here = [p for p in landed if p not in listed and st.lists(p) and _shown(p)]
            if here:
                st.images.extend(here)
                if st.full_images is not None:
                    st.full_images.extend(here)
                st.sort(st.sort_key)
            self._restore_panel_positions(saved, st=st)
            self._fill_empty_panels(st)
            self._restore_grid_cursors(grids, st)
            for path in landed:
                if st.lists(path):
                    op.carried.pop(st.rel(path), None)
            if left:
                self._save_open(op, dropped={st.rel(p) for p in left})
            if self.thumb_bar.state is st:
                self.thumb_bar.rebuild()
        self._refresh_all()

        if ok:
            (self._history.push_undo if forward else self._history.push_redo)(
                dataclasses.replace(rec, items=list(ok)))
        if failed:
            # Keep what did not move where it was, so the user can retry it.
            (self._history.push_redo if forward else self._history.push_undo)(
                dataclasses.replace(rec, items=[it for it, _ in failed]))
        if ok and not forward:
            for op in touched:
                st = op.state
                listed = set(st.images)
                restored = [it.src for it in ok if it.src in listed]
                for p in restored:
                    if p in (rec.marked or set()):
                        st.marks[p] = Mark.DELETE
                pick = rec.mark if rec.mark and st.selection_count(rec.mark) == 0 else None
                if pick:
                    for p in restored:
                        st.selections[p] = pick
                for p in (it.src for it in ok if st.lists(it.src) and not _shown(it.src)):
                    kept = session.record_for(p, Mark.DELETE if p in (rec.marked or ()) else None, pick)
                    if kept:
                        op.carried[st.rel(p)] = kept   # for when zv or zh lists it again
                        op.sig = None
                        self._touch_session()
            self._refresh_file_selection()

        self._update_status()
        word = "Redid" if forward else "Undid"
        msg = f"{word} {rec.kind}: {media.counted(it.src for it in ok)}."
        if failed:
            reasons = ", ".join(sorted({r for _, r in failed}))
            msg += f" {len(failed)} skipped — {reasons}."
        self._flash(msg, 5000)

    @staticmethod
    def _full_list(st: AppState) -> list:
        """Every photo the folder lists, the ones a focus leaves out too."""
        return st.full_images if st.full_images is not None else st.images

    def _current_grid_path(self, slot: int) -> Path | None:
        images = self.state_for(slot).images
        sel = self._grid_panels[slot].selection
        return images[sel] if 0 <= sel < len(images) else None

    def _restore_grid_cursors(self, saved: dict, st: AppState) -> None:
        """Put each grid cursor of `st` back on the photo in `saved`, or as near
        its place as the list now allows."""
        at = {p: i for i, p in enumerate(st.images)}
        n = len(st.images)
        for slot in self.slots_of(st):
            gp = self._grid_panels[slot]
            path = saved.get(slot)
            gp._sel = at[path] if path in at else min(gp.selection, max(n - 1, 0))
            if slot < self.mode and self._slot_mode[slot] == "grid":
                gp._ensure_visible()
                gp.update()

    def _rename_replayed(self, rec, forward: bool, ok: list, failed: list) -> None:
        """An undone or redone rename swaps the path in place as the rename
        did, so marks and the place in view come along both ways."""
        if ok:
            it = ok[0]
            old, new = (it.src, it.dst) if forward else (it.dst, it.src)
            self._renamed(old, new)
            (self._history.push_undo if forward else self._history.push_redo)(rec)
            self._flash(f"{'Redid' if forward else 'Undid'} rename: {new.name}", 4000)
            return
        # Left where it was, so it can be tried again.
        (self._history.push_redo if forward else self._history.push_undo)(rec)
        self._flash(f"Rename not {'redone' if forward else 'undone'} — {failed[0][1]}.", 5000)

    # ── preview mode ──────────────────────────────────────────────────────────

    def _toggle_preview_mode(self) -> None:
        if self._preview_mode:
            self._exit_preview_mode()
        else:
            if self._split():
                self._park()
            self._enter_preview_mode()

    def _enter_preview_mode(self) -> None:
        self._preview_fullscreen = False
        base = self.panel_imgs[self.active_panel] or 0
        # Ensure we are in 2-up layout
        if self.mode != 2:
            self.panel_imgs[0] = base
            self.panel_imgs[1] = base
            self.panel_imgs[2] = None
            self.panel_imgs[3] = None
            if self._split_return is None:
                self._carry_jumps(2)   # a split it hides gives its own back
            self.mode = 2
            self._apply_mode()
        else:
            self.panel_imgs[0] = base
            self.panel_imgs[1] = base
        self._preview_mode = True
        # Left panel (slot 0) = grid navigator
        self._slot_mode[0] = "grid"
        self._grid_panels[0].set_selection(base)
        self._stacks[0].setCurrentIndex(1)
        # Right panel (slot 1) = image preview, follows grid
        self._slot_mode[1] = "image"
        self._stacks[1].setCurrentIndex(0)
        self._refresh_panel(1)
        self.active_panel = 0
        self._update_highlights()
        self._update_status()

    def _exit_preview_mode(self, resplit: bool = True) -> None:
        """Back to the panels. A preview that took the window from other
        folders gives the split back, unless a focus takes over from it."""
        self._preview_mode = False
        self._preview_fullscreen = False
        # Restore left panel to image view showing whatever was selected
        confirmed_idx = self._grid_panels[0].selection
        self.panel_imgs[0] = confirmed_idx
        self._slot_mode[0] = "image"
        self._stacks[0].setCurrentIndex(0)
        # Rebuild layout so stack[0] is visible again (may have been hidden in fullscreen)
        self._apply_mode()
        self._refresh_panel(0)
        self._sync_thumb_selection()
        self._update_highlights()
        self._update_status()
        if resplit and self._split_return and not self.state.focused:
            self._resplit(self._current_path(0))

    def _toggle_preview_fullscreen(self) -> None:
        self._preview_fullscreen = not self._preview_fullscreen
        self._rebuild_preview_layout()
        self._update_status()

    def _rebuild_preview_layout(self) -> None:
        """Rebuild the preview 2-up layout, optionally hiding the grid panel."""
        while self._comp_holder.count():
            item = self._comp_holder.takeAt(0)
            w = item.widget()
            if w:
                w.hide()
                w.setParent(None)  # type: ignore[call-overload]
        for stack in self._stacks:
            stack.hide()
            stack.setParent(None)  # type: ignore[call-overload]

        inner = QWidget()
        lay = QHBoxLayout(inner)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        if not self._preview_fullscreen:
            lay.addWidget(self._stacks[0])
            self._stacks[0].show()
        lay.addWidget(self._stacks[1])
        self._stacks[1].show()
        self._comp_holder.addWidget(inner)

    def _on_grid_selection_changed(self, slot: int, idx: int) -> None:
        """Live-update the preview panel when navigating the grid in preview mode."""
        self._update_info_overlay(slot)
        self._update_status()
        self._follow_names(slot)
        if not self._preview_mode or slot != 0:
            return
        self.panel_imgs[1] = idx
        self._refresh_panel(1)
        self.thumb_bar.scroll_to(idx)
        self._sync_thumb_selection()
        self._update_status()
        self._update_info_overlay(0)   # the visible overlay belongs to the grid slot

    # ── status ────────────────────────────────────────────────────────────────

    def _update_info_overlay(self, slot: int) -> None:
        overlay = self._info_overlays[slot]
        if not overlay.isVisible():
            return
        path = self._current_path(slot)
        if path is not None:
            self._fill_info_overlay(slot, path)

    def _fill_info_overlay(self, slot: int, path: Path) -> None:
        rows = self._rows_of(path) if media.is_video_name(path.name) else ()
        self._info_overlays[slot].show_for(path, self._info_folder(path, self.state_for(slot)), rows)

    def _rows_of(self, path: Path) -> list | tuple:
        """A video's info rows, or none until they are read. One is read at a
        time, so holding j past videos doesn't queue them all."""
        # With the shot time in the key, as a date sort works out its zone later.
        key = _file_sig(path), exif.stamp(path)
        known = self._clip_rows.get(path)
        if known is not None and known[0] == key:
            return known[1]
        if not self._reading_rows:
            self._reading_rows = True
            worker = _ClipRowsWorker(path, key)
            worker.signals.done.connect(self._on_clip_rows)
            QThreadPool.globalInstance().start(worker)
        return ()

    def _on_clip_rows(self, path: Path, key: tuple, rows: list) -> None:
        self._reading_rows = False
        self._clip_rows[path] = key, rows
        for slot in range(self.mode):   # another one in view asks for its own now
            self._update_info_overlay(slot)

    def _info_folder(self, path: Path, st: AppState) -> str:
        """The info panel's Folder row: below the root in a tree open, else
        the folder's own name."""
        if st.recursive and path.parent != st.directory:
            return st.rel(path.parent)
        return path.parent.name

    def _show_image_info(self) -> None:
        slot = self.active_panel
        overlay = self._info_overlays[slot]
        if overlay.isVisible():
            overlay.hide()
            return
        path = self._current_path(slot)
        if path is not None:
            self._fill_info_overlay(slot, path)

    def _flash(self, message: str, msecs: int = 2500) -> None:
        """Timed message. _update_status backs off until it expires — loader
        signals fire constantly and would otherwise wipe it instantly."""
        if self._flash_notes is not None:
            self._flash_notes.append(message)
            return
        self._flash_until = QTime.currentTime().addMSecs(msecs)
        self._status.showMessage(message, msecs)
        QTimer.singleShot(msecs + 50, self._update_status)   # else the bar stays blank

    def _update_status(self) -> None:
        self._follow_photo()   # every change of photo lands here, a message up or not
        if self._flash_until is not None:
            if QTime.currentTime() < self._flash_until:
                return
            self._flash_until = None
        n = len(self.state.images)
        if self._slot_mode[self.active_panel] == "grid":
            active_idx = self._grid_panels[self.active_panel].selection if n else None
        else:
            active_idx = self.panel_imgs[self.active_panel]
        pos = f"{active_idx + 1}/{n}" if active_idx is not None else f"—/{n}"
        d = self.state.delete_count()
        slot_mode = self._slot_mode[self.active_panel]
        parts = [tilde(self.state.directory), pos, f"sort:{self.state.sort_key.label()}"]
        if self.state.recursive:
            parts[0] += "  (+ subfolders)"
            if active_idx is not None and active_idx < n:
                sub = self.state.rel(self.state.images[active_idx].parent)
                if sub != ".":
                    parts.insert(1, sub + "/")
        if self._preview_mode:
            if self._preview_fullscreen:
                parts.append("PREVIEW FULLSCREEN  hjkl navigate · x mark · d trash selection · f split · p exit")
            else:
                parts.append("PREVIEW  hjkl navigate · x mark · d trash selection · f fullscreen · p exit")
        elif slot_mode == "grid":
            parts.append("GRID")
        active_sels = self.state.active_selections()
        _sel_labels = {Mark.SELECT_A: "A", Mark.SELECT_B: "B", Mark.SELECT_C: "C"}
        if self.state.focus_mark is not None:
            parts.append(f"FOCUS {_sel_labels[self.state.focus_mark]}  v exit")
        elif self.state.focus_run:
            parts.append(f"RUN {len(self.state.images)} shots  ⇧V exit")
        if settings.dynamic_select:
            parts.append("dyn")
        if not settings.persist_marks:
            parts.append("no-save")
        if settings.grouping(self.state.recursive) == "off":
            parts.append("ungrouped")
        if not settings.group_similar:
            parts.append("no-lookalike")
        if settings.link_names and self._split():
            parts.append("linked")
        if self._pending_op and self._pending_sel:
            parts.append(f"picking {self._pending_op} dest for {_sel_labels[self._pending_sel]}")
        elif active_sels:
            sel_strs = [f"{_sel_labels[m]}:{self.state.selection_count(m)}" for m in active_sels]
            parts.append(f"sel {' '.join(sel_strs)}  m move · c copy · d trash · Esc clear")
        if d:
            parts.append(f"{d} marked x — Ctrl+D confirms")
        elsewhere = self._marks_per_folder(self.state)
        if elsewhere:
            parts.append(f"also marked {elsewhere}")
        parts.append("? help")
        self._status.showMessage(self._fit_status(parts))

    def _fit_status(self, parts: list) -> str:
        """The parts joined. Past the bar's width the folder gives way, elided
        from the left, so what follows it stays in view."""
        msg = "   |   ".join(parts)
        fm = self._status.fontMetrics()
        over = fm.horizontalAdvance(msg) - (self.width() - 24)   # size grip, margins
        if over > 0:
            room = max(fm.horizontalAdvance(parts[0]) - over, fm.horizontalAdvance("…"))
            head = fm.elidedText(parts[0], Qt.TextElideMode.ElideLeft, room)
            msg = "   |   ".join([head, *parts[1:]])
        return msg

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_status()   # the folder gets more room, or less

    # ── navigation (image mode) ───────────────────────────────────────────────

    def _move_panel(self, slot: int, delta: int) -> None:
        n = len(self.state_for(slot).images)
        if not n:
            return
        cur = self.panel_imgs[slot] or 0
        new_idx = max(0, min(n - 1, cur + delta))
        if new_idx == cur:
            return
        self.panel_imgs[slot] = new_idx
        self._refresh_panel(slot)
        self._sync_thumb_selection()
        self._scroll_strip(slot, new_idx)
        self._follow_names(slot)
        self._prefetch_visible()
        self._update_status()
        self._update_info_overlay(slot)

    def _jump_panel(self, slot: int, idx: int) -> None:
        n = len(self.state_for(slot).images)
        if not n:
            return
        idx = max(0, min(n - 1, idx))
        self.panel_imgs[slot] = idx
        self._refresh_panel(slot)
        self._sync_thumb_selection()
        self._scroll_strip(slot, idx)
        self._follow_names(slot)
        self._update_status()
        self._update_info_overlay(slot)

    def _set_active(self, slot: int) -> None:
        if slot < self.mode:
            if self._browser_slot is not None and slot != self._browser_slot:
                self._on_embedded_dismissed()   # a click on another panel leaves it, as Esc does
            if self._sel_picker.isVisible() and self.state_for(slot) is not self.state:
                self._sel_picker._dismiss()   # its letters count the folder left behind
            self.active_panel = slot
            self._update_highlights()
            self._update_status()

    def _on_thumb_clicked(self, idx: int) -> None:
        if self._browser_slot is not None:
            self._on_embedded_dismissed()
        slot = self.active_panel
        self.panel_imgs[slot] = idx
        self._refresh_panel(slot)
        self._follow_names(slot)
        self._sync_thumb_selection()
        self._update_status()
        self._follow_photo(clicked=True)
        self._update_info_overlay(slot)

    # ── grid mode ─────────────────────────────────────────────────────────────

    def _enter_grid(self, slot: int) -> None:
        self._slot_mode[slot] = "grid"
        idx = self.panel_imgs[slot] or 0
        self._grid_panels[slot].set_selection(idx)
        self._stacks[slot].setCurrentIndex(1)
        self._update_highlights()
        self._update_status()

    def _confirm_grid(self, slot: int, idx: int | None = None) -> None:
        if self._preview_mode and slot == 0:
            self._exit_preview_mode()   # onto the photo under the grid's cursor
            return
        if idx is None:
            n = len(self.state_for(slot).images)
            idx = min(self._grid_panels[slot].selection, max(n - 1, 0))
        self.panel_imgs[slot] = idx
        self._slot_mode[slot] = "image"
        self._stacks[slot].setCurrentIndex(0)
        self._refresh_panel(slot)
        self._sync_thumb_selection()
        self._scroll_strip(slot, idx)
        self._follow_names(slot)
        self._update_highlights()
        self._update_status()
        self._update_info_overlay(slot)

    def _exit_grid(self, slot: int) -> None:
        if self._preview_mode and slot == 0:
            self._exit_preview_mode()
            return
        self._slot_mode[slot] = "image"
        self._stacks[slot].setCurrentIndex(0)
        self._update_highlights()
        self._update_status()

    # ── mode switching ────────────────────────────────────────────────────────

    def _set_mode(self, mode: int, keep: str | None = None) -> None:
        if self._preview_mode:
            self._exit_preview_mode()
        if mode == self.mode:
            return
        if self._split():
            self._set_split_mode(mode, keep)
            return
        base = self.panel_imgs[self.active_panel] or 0
        if self._split_return is None and not self.state.focused:
            self._carry_jumps(mode)   # a focus gives its layout back as it was

        if mode == 1:
            self.panel_imgs = [base, None, None, None]
            self.active_panel = 0
        elif mode == 2:
            self.panel_imgs[0] = base
            self.panel_imgs[1] = base
            self.panel_imgs[2] = None
            self.panel_imgs[3] = None
            self.active_panel = 1  # focus right so left stays pinned
        elif mode == 3:
            self.panel_imgs[0] = base
            self.panel_imgs[1] = base
            self.panel_imgs[2] = base
            self.panel_imgs[3] = None
            self.active_panel = 1  # focus the middle so left stays pinned
        else:  # 4
            self.panel_imgs[0] = base
            self.panel_imgs[1] = base
            self.panel_imgs[2] = base
            self.panel_imgs[3] = base
            self.active_panel = 1  # focus top-right by default

        self.mode = mode
        self._apply_mode()
        self._refresh_all()
        self._update_status()

    def _carry_jumps(self, mode: int) -> None:
        """Going to `mode` panels with no folder hidden: a new panel's '' goes
        where the active one's does, a panel dropped takes its '' along."""
        grown = [self.active_panel] * (mode - self.mode)
        self._jumps.rebind([*range(min(mode, self.mode)), *grown])

    def _hidden_by(self, mode: int) -> bool:
        """Whether going to `mode` panels would hide a folder shown now."""
        kept = {id(self.state_for(s)) for s in range(mode)}
        return any(id(self.state_for(s)) not in kept for s in range(mode, self.mode))

    def _layout_sources(self, mode: int, keep: str) -> list[int]:
        """The panel each of the first `mode` panels takes its folder and photo
        from when going down to `mode` keeps `keep`. "side" keeps the panels on
        the left and puts the active panel's folder, or else the lowest one
        about to be hidden, in the last; "this" fills them all from the active
        panel and "main" from the left one."""
        act = self.active_panel
        if keep == "side" and mode > 1:
            last = mode - 1
            kept = {id(self.state_for(s)) for s in range(last)}
            lost = [s for s in range(last, self.mode) if id(self.state_for(s)) not in kept]
            return [*range(last), act if act in lost else lost[0]]
        return [0 if keep == "main" else act] * mode

    def _ask_layout(self, mode: int) -> None:
        """Ask what going down to `mode` panels keeps, since it would hide a
        folder. With marks not saved, a choice that closes marked photos'
        folders says how many it forgets."""
        both = "both" if mode == 2 else "all three"
        labels = ({"this": "This folder", "main": "Main folder"} if mode == 1 else
                  {"side": "Side by side", "this": f"This folder in {both}",
                   "main": f"Main folder in {both}"})
        rows = []
        for keep, label in labels.items():
            kept = {id(st): st for st in map(self.state_for, self._layout_sources(mode, keep))}
            text = f"{label}   " + " · ".join(f"{self._open_of(st).name}/" for st in kept.values())
            if not settings.persist_marks:
                shown = {p for st in kept.values() for p in self._full_list(st)}
                n = len({p for op in self._held() if id(op.state) not in kept
                         for p in op.state.marked()} - shown)
                if n:
                    text += f"  ·  forgets {n} marked"
            rows.append((keep[0], keep, text))
        self._layout_to = mode
        self._layout_from = self.active_panel
        title ="PICK FOLDER  →  1 PANEL" if mode == 1 else f"PICK FOLDERS  →  {mode} PANELS"
        default = next(iter(labels.values())).lower()
        self._pause_clip()
        self._layout_prompt.show_for(title, rows, f"Enter  {default}    Esc  cancel")

    def _on_layout_chosen(self, keep: str) -> None:
        self.active_panel = self._layout_from   # a click since must not change what the row named
        self._set_mode(self._layout_to, keep)

    def _set_split_mode(self, mode: int, keep: str | None) -> None:
        """A change of panel count while the panels show more than one folder.
        Going up, every panel keeps its folder and photo and the new ones
        copy the active panel. Going down to fewer panels that would hide a
        folder asks what stays, unless `keep` says it (_layout_sources)."""
        act = self.active_panel
        main = self.state_for(0)
        if mode > self.mode:
            self._carry_jumps(mode)
            st, idx = self.state, self.panel_imgs[act]
            for slot in range(self.mode, mode):
                self._rebind(slot, st, idx)
                self._slot_mode[slot] = "image"
                self._stacks[slot].setCurrentIndex(0)
                self._grid_panels[slot]._sel = self._grid_panels[act].selection
        elif not self._hidden_by(mode):
            self._carry_jumps(mode)
            self.active_panel = min(act, mode - 1)
        elif self._ops_busy:
            # It may be on a folder this closes, whose saved marks it then misses
            self._flash("A file operation is still running.", 2500)
            return
        elif keep is None:
            self._ask_layout(mode)
            return
        else:
            self._remember_shown()   # a panel this closes comes back on its photo
            sources = self._layout_sources(mode, keep)
            picks = [(self.state_for(s), self.panel_imgs[s]) for s in sources]
            for slot, (src, (st, idx)) in enumerate(zip(sources, picks)):
                if src != slot:
                    self._rebind(slot, st, idx)
                    self._slot_mode[slot] = "image"
                    self._stacks[slot].setCurrentIndex(0)
            self._jumps.rebind(sources)   # each panel's '' goes with its folder
            if self.state_for(0) is not main:
                settings.set_last_dir(self.state_for(0).directory, self.state_for(0).recursive)
                self._jumps.left(0, (main.directory, main.recursive), record=False)   # no visit
            if keep == "side" and mode > 1:
                self.active_panel = min(act, mode - 1)
            else:
                self.active_panel = 0 if mode == 1 else 1
        self.mode = mode
        self._hide_rest()
        closed = self._release()
        self._apply_mode()
        self._refresh_all()
        self._prefetch_visible()
        self._update_status()
        if closed:
            self._watch_folder(listed=False)
            self._flash_closed(closed)

    def _layout_now(self) -> dict | None:
        """The panels for a restart to put back: each one's folder, photo and
        view, or the split a focus or preview goes back to. None while they
        show a single folder."""
        back = self._split_return
        if back is not None:
            mode, active = back.mode, back.active
            shown = [(op.state, grid_photo if view == "grid" else photo, view)
                     for op, _, photo, view, _, grid_photo in back.panels]
            # Leaving puts the active panel on the photo in view (_resplit).
            viewed = (self._current_path(0) if self._preview_mode
                      else self._save_panel_paths()[self.active_panel])
            if viewed is not None:
                st, _, view = shown[active]
                shown[active] = (st, viewed, view)
        else:
            mode, active = self.mode, self.active_panel
            shown = [(self.state_for(s), self._current_path(s), self._slot_mode[s])
                     for s in range(mode)]
        if len({id(st) for st, _, _ in shown}) < 2:
            return None
        return {"mode": mode, "active": active, "panels": [
            {"dir": str(st.directory), "tree": st.recursive,
             "photo": None if photo is None else str(photo), "view": view}
            for st, photo, view in shown]}

    def restore_layout(self, plan: list, active: int, gone: list[str]) -> None:
        """Put back the panels of the last close, each on its folder, photo
        and view, at startup. A panel whose folder is gone (None) or would
        not open shows the left folder on the left panel's photo."""
        notes: list[str] = []
        self._flash_notes = notes
        try:
            self._set_mode(len(plan))
            for slot, entry in enumerate(plan[1:], 1):
                if entry is not None:
                    self._load_into(slot, Path(entry["dir"]), entry["tree"])
        finally:
            self._flash_notes = None
        self._jumps.clear()   # the panels put back have left no folder yet
        for slot, entry in enumerate(plan):
            st = self.state_for(slot)
            op = self._opens.get(Path(entry["dir"]), entry["tree"]) if entry else None
            if op is None or op.state is not st:
                self.panel_imgs[slot] = self.panel_imgs[0]
                continue
            photo = entry["photo"]
            idx = _spot(st.images, Path(photo) if photo else None, 0)
            self.panel_imgs[slot] = idx
            if entry["view"] == "grid":
                # Set as _resplit does: a moved grid cursor would move linked panels.
                self._slot_mode[slot] = "grid"
                self._stacks[slot].setCurrentIndex(1)
                self._grid_panels[slot]._sel = idx or 0
        self.active_panel = min(active, self.mode - 1)
        self._apply_mode()
        for slot in range(self.mode):
            if self._slot_mode[slot] == "grid":
                self._grid_panels[slot]._ensure_visible()
        self._refresh_all()
        QTimer.singleShot(0, self._scroll_strip_to_active)   # once shown: the strip has no width yet
        self._prefetch_visible()
        self._update_status()
        if gone:
            notes.insert(0, "gone: " + ", ".join(f"{name}/" for name in dict.fromkeys(gone)))
        self._flash("  ·  ".join([f"Restored {self.mode} panels", *notes]), 6000)

    def _scroll_strip_to_active(self) -> None:
        idx = self.panel_imgs[self.active_panel]
        if idx is not None:
            self._scroll_strip(self.active_panel, idx)

    # ── sort ─────────────────────────────────────────────────────────────────

    def _cycle_sort(self) -> None:
        self._resort(self.state.sort_key.next(), self.state)

    def _toggle_date_source(self) -> None:
        src = settings.toggle_date_source()
        dated = (SortKey.DATE_OLDEST, SortKey.DATE_NEWEST)
        for op in self._held():
            st = op.state
            if st is self.state and st.sort_key not in dated:
                self._resort(DEFAULT_SORT, st)   # otherwise the chord looks like a dead key
            elif st.sort_key in dated:
                self._resort(st.sort_key, st)
        label = "EXIF capture time" if src == "capture" else "file mtime"
        self._flash(f"Date sort: {label}", 2500)

    def _resort(self, key: SortKey, st: AppState | None = None) -> None:
        """Sort the folder of `st`, the active panel's by default, keeping
        each of its panels and grid cursors on the photo it shows."""
        st = self.state if st is None else st
        slots = self.slots_of(st)
        imgs = st.images
        # Save what each panel is currently showing
        saved_panel = {
            i: imgs[self.panel_imgs[i]]
            if (self.panel_imgs[i] is not None and self.panel_imgs[i] < len(imgs))
            else None
            for i in slots
        }
        saved_grid = {
            i: imgs[self._grid_panels[i].selection]
            if self._grid_panels[i].selection < len(imgs) else None
            for i in slots
        }

        st.sort(key)

        path_to_idx = {p: i for i, p in enumerate(st.images)}
        n = len(st.images)

        for i in slots:
            sp = saved_panel[i]
            self.panel_imgs[i] = path_to_idx.get(sp, 0) if sp is not None else (0 if n else None)
            sg = saved_grid[i]
            self._grid_panels[i]._sel = path_to_idx.get(sg, 0) if sg is not None else 0
            self._grid_panels[i].invalidate_layout()

        if self.thumb_bar.state is st:
            self.thumb_bar.rebuild()
        self._refresh_all()
        self._update_status()
        if self.thumb_bar.state is st:
            self.thumb_bar.scroll_to(self.panel_imgs[self.active_panel] or 0)

    # ── marks ─────────────────────────────────────────────────────────────────

    def _current_path(self, slot: int) -> Path | None:
        if self._slot_mode[slot] == "grid":
            idx = self._grid_panels[slot].selection
        else:
            idx = self.panel_imgs[slot]
        images = self.state_for(slot).images
        if idx is None or not 0 <= idx < len(images):
            return None
        return images[idx]

    def _rotate_current(self, slot: int, degrees: int = 90) -> None:
        path = self._current_path(slot)
        if path is None:
            return
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        if media.is_video_name(path.name):
            self._turn_clip(path, degrees, lambda reason: self._on_rotated(path, degrees, reason))
            return
        similar.invalidate(path)
        self.loader.invalidate(path)
        try:
            rotate_file(path, degrees)
        except (RotateError, OSError) as exc:
            self._flash(f"Rotate failed: {exc}", 4000)
            return
        self._restamp(path)
        self.loader.request_thumbnail(path)
        self.loader.request_full(path)
        for i in range(self.mode):
            if self._current_path(i) == path:
                self._refresh_panel(i)
        self.thumb_bar.refresh_marks()
        self._rewrote(path)
        self._on_rotated(path, degrees)

    def _on_rotated(self, path: Path, degrees: int, reason: str = "") -> None:
        if reason:
            self._flash(f"Rotate failed: {reason}", 4000)
            return
        self._history.push(OpRecord(kind="rotate", items=[Item(src=path, dst=path)],
                                    degrees=degrees))
        self._flash(f"Rotated {path.name} 90 CW  ·  Ctrl+U undoes it", 2500)

    def _turn_clip(self, path: Path, degrees: int, done) -> None:
        """Turn a video on a worker, as a plain copy of a big one takes
        seconds. `done` gets why it failed."""
        self._free_clip([path])
        was, saved, made = _file_sig(path), session._stat(path), identity(path)

        def finish(_, reason: str) -> None:
            if not reason:
                self._history.rewrote(path, made)
                self._clip_turned(path, degrees, was, saved)
            done(reason)

        self._flash(f"Rotating {path.name}…", 60000)
        self._run_edit(lambda stop: rotate_file(path, degrees, cancel=stop), finish)

    def _clip_turned(self, path: Path, degrees: int, was: tuple | None, saved: tuple | None) -> None:
        """Every view follows. A panel on it keeps its place in the video, its
        picture turned until the new ones come."""
        self.loader.invalidate(path, was)
        similar.invalidate(path)
        self._restamp(path)
        sig, now = _file_sig(path), session._stat(path)
        bounds = self._ranges.get(path)
        if bounds is not None and bounds.sig == was:
            self._ranges[path] = bounds._replace(sig=sig)
        self.loader.request_thumbnail(path)
        for slot, panel in enumerate(self._img_panels):
            if panel.is_clip and panel.current_path == path:
                self._clip_sigs[slot] = sig
                panel.turn_clip(degrees)
        for slot in range(self.mode):
            if self._img_panels[slot].current_path == path:
                self._refresh_panel(slot)
            self._update_info_overlay(slot)
        self.thumb_bar.refresh_marks()
        # The folder may have been left meanwhile, its marks saved with the old stat.
        self._amend_records(path, lambda rec: [rec[0], *now] if now and rec[1:] == list(saved or ()) else rec)
        self._rewrote(path)

    def _toggle_delete(self) -> None:
        slot = self.active_panel
        idx = self.panel_imgs[slot]
        if idx is None or idx >= len(self.state.images):
            return
        self.state.toggle_delete(self.state.images[idx])
        self._repaint_mark_views()
        self.thumb_bar.refresh_marks()
        self._touch_session()
        self._update_status()
        self._advance_if_dynamic(slot)

    def _repaint_mark_views(self) -> None:
        """A mark can be visible in more than one panel at once — repaint the lot
        so a 2-up, 3-up or 4-up layout never shows a stale DELETE tint."""
        for i in range(self.mode):
            self._img_panels[i].update()
            self._grid_panels[i].update()

    def _unmark(self) -> None:
        idx = self.panel_imgs[self.active_panel]
        if idx is None:
            return
        self.state.unmark(self.state.images[idx])
        self._refresh_panel(self.active_panel)
        self.thumb_bar.refresh_marks()
        self._update_status()

    def _grid_toggle_delete(self, slot: int) -> None:
        gp = self._grid_panels[slot]
        n = len(gp.state.images)
        if gp.selection >= n:
            return
        gp.state.toggle_delete(gp.state.images[gp.selection])
        self._repaint_mark_views()
        self.thumb_bar.refresh_marks()
        self._touch_session()
        self._update_status()
        self._advance_if_dynamic(slot)

    # ── deletion ─────────────────────────────────────────────────────────────

    def _confirm_delete(self) -> None:
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        st = self.state
        marked = st.marked()
        name = self._open_of(st).name
        elsewhere = self._marks_per_folder(st)
        if not marked:
            self._flash(f"No {'files' if _any_video(st.images) else 'images'} marked for deletion"
                        + (f" in {name}/." if elsewhere else "."), 3000)
            return
        if not self._multi():
            asked = self._ask("Confirm deletion", f"Move {_counted(marked)} to trash?")
        else:
            # Only this panel's folder: the others' marks wait for their own Ctrl+D.
            asked = self._ask("Confirm deletion", f"Move {_counted(marked)} in {name}/ to trash?",
                              f"The other folders keep their marks: {elsewhere}."
                              if elsewhere else "")
        if asked:
            marked = st.marked()
            self._start_trash(marked,
                              lambda failed, st: self._finish_marked_trash(marked, failed, st))

    def _finish_marked_trash(self, marked: list, failed: list, st: AppState) -> None:
        gone = [p for p in marked if p not in failed]
        self._files_left(gone, st=st)   # what failed stays marked
        msg = f"Deleted {_counted(gone)}."
        if failed:
            msg += f" {len(failed)} could not be trashed — still marked."
        self._flash(msg, 6000)

    def _ask(self, title: str, text: str, detail: str = "") -> bool:
        """Yes/no confirm answered with y or n. Defaults to no, so a stray
        Enter or Esc never destroys anything."""
        self._pause_clip()
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(text)
        if detail:
            box.setInformativeText(detail)
        yes = box.addButton(QMessageBox.StandardButton.Yes)
        no  = box.addButton(QMessageBox.StandardButton.No)
        yes.setShortcut("y")
        no.setShortcut("n")
        box.setDefaultButton(no)
        box.setEscapeButton(no)
        box.exec()
        answer = box.clickedButton() is yes
        pending = self._ipc_pending
        if pending is not None:
            path, recursive, *panel = pending
            slot = panel[0] if panel else None
            target = self.state if slot is None else self.state_for(min(slot, self.mode - 1))
            directory, _, recursive = self._open_target(path, recursive, target)
            self._load_pending()
            if target is self.state and not self._is_open(directory, recursive):
                return False   # the folder is changing under this answer — drop it
        return answer

    def _confirm_quit(self) -> None:
        if self._ops_busy:
            self._flash("A file operation is still running.", 2500)
            return
        marked = self._marked_all()
        detail = ""
        if marked:
            where = f": {self._marks_per_folder()}" if self._multi() else ""
            detail = f"{_counted(marked)} still marked for deletion{where}."
        if self._ask("Quit", "Quit photocull?", detail):
            self.close()

    def _save_panel_paths(self, st: AppState | None = None) -> list:
        """What each panel of `st`, the active panel's by default, shows; None
        for the panels on other folders."""
        st = self.state if st is None else st
        images = st.images
        return [
            images[self.panel_imgs[s]]
            if (self.state_for(s) is st and self.panel_imgs[s] is not None
                and self.panel_imgs[s] < len(images))
            else None
            for s in range(4)
        ]

    def _restore_panel_positions(self, saved: list, before: list | None = None,
                                 st: AppState | None = None) -> None:
        """Re-resolve the indices of `st`'s panels by saved path after its
        images change. With the list as it was before a removal, a panel
        whose photo went moves to the next one left."""
        st = self.state if st is None else st
        path_to_idx = {p: i for i, p in enumerate(st.images)}
        n = len(st.images)
        for slot in self.slots_of(st):
            sp = saved[slot]
            if sp is None:
                pass  # slot was empty; leave unchanged
            elif sp in path_to_idx:
                self.panel_imgs[slot] = path_to_idx[sp]
            elif n > 0:
                old = self.panel_imgs[slot] or 0
                self.panel_imgs[slot] = (_landing(before, path_to_idx.keys(), old)
                                         if before is not None else min(old, n - 1))
            else:
                self.panel_imgs[slot] = None

    def _rebuild_after_removal(self, saved: list, before: list,
                               st: AppState | None = None) -> None:
        """Refresh every view after photos left the list of `st`. Open grids stay open."""
        st = self.state if st is None else st
        self._restore_panel_positions(saved, before, st)
        if self.thumb_bar.state is st:
            self.thumb_bar.rebuild()
        self._keep_grid_cursors(before, st)
        self._refresh_all()
        self._exit_focus_if_empty(st)
        self._update_status()

    def _keep_grid_cursors(self, before: list, st: AppState) -> None:
        """Keep each grid cursor of `st` on its photo, or on the next one still
        there when its own photo went."""
        now = set(st.images)
        for slot in self.slots_of(st):
            gp = self._grid_panels[slot]
            gp._sel = _landing(before, now, gp.selection)
            if slot < self.mode and self._slot_mode[slot] == "grid":
                gp.set_selection(gp.selection)   # scrolls it into view; preview follows

    # ── keyboard ──────────────────────────────────────────────────────────────

    def focusNextPrevChild(self, next: bool) -> bool:
        return False   # Tab cycles the panels; Qt would hand the focus to the sidebar

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        slot = self.active_panel

        if key not in MODIFIER_KEYS:
            escape = key == Qt.Key.Key_Escape
            if self._settle_grabs(keep=not escape) and escape:
                return   # it only took the handle back

        # While a name is typed every key is the prompt's, Ctrl+D, U and R too.
        if self._rename_prompt.is_up():
            self._rename_prompt.keyPressEvent(event)
            return

        if self._layout_prompt.is_up():
            self._layout_prompt.keyPressEvent(event)
            return

        if self._trim_prompt.is_up():
            self._trim_prompt.keyPressEvent(event)
            return

        # Ctrl chords are global: they must not be swallowed by an overlay or the
        # browser, and must never be read as a bare letter by the picker.
        if ctrl and key == Qt.Key.Key_D:
            self._confirm_delete()
            return

        if ctrl and key == Qt.Key.Key_U:
            self._undo()
            return

        if ctrl and key == Qt.Key.Key_R:
            self._redo()
            return

        if self._help_overlay.isVisible():
            self._help_overlay.keyPressEvent(event)
            return

        if self._sel_picker.isVisible():
            self._sel_picker.keyPressEvent(event)
            if not self._sel_picker.isVisible() and self._pending_sel is None:
                self._pending_op = None  # dismissed without picking
            return

        # The overlay hands an armed chord's key back here, so it is resolved
        # before the forward below: only zh and zv, and nothing on any other key.
        if self._browser_active and self._chord_prefix:
            self._chord_timer.stop()
            prefix, self._chord_prefix = self._chord_prefix, None
            self._chord_menu.hide()
            if prefix == "z" and key == Qt.Key.Key_H and not ctrl and not shift:
                self._toggle_hidden()
            elif prefix == "z" and key == Qt.Key.Key_V and not ctrl and not shift:
                self._toggle_videos()
            return

        # ' chords, ahead of z so 'z reaches mark z
        if self._chord_prefix == "'":
            if key in MODIFIER_KEYS:
                return   # Shift on its way to a capital mark
            self._chord_timer.stop()
            self._chord_prefix = None
            self._chord_menu.hide()
            text = event.text()
            if key == Qt.Key.Key_Escape:
                return
            if key == Qt.Key.Key_Apostrophe and not ctrl:
                self._jump_previous()
            elif not ctrl and len(text) == 1 and (text.isalpha() or text.isdigit()):
                self._jump_mark(text)
            else:
                self._flash("chord canceled", 1500)
                self._redispatch(event)
            return

        if key == Qt.Key.Key_H and ctrl and not shift and (
                self._browser_active or self._sidebar_has_focus()):
            self._toggle_hidden()   # over the panels Ctrl+H moves focus left
            return

        if key == Qt.Key.Key_Z and not ctrl and not shift and not (
                self._browser_active and self._embedded_browser.owns_next_key()):
            self._chord_prefix = "z"
            self._chord_timer.start()
            self._show_chord_menu()
            return

        if self._browser_active:
            self._embedded_browser.keyPressEvent(event)
            return

        if ctrl and self._slot_mode[slot] == "grid" and key in (
                Qt.Key.Key_X, Qt.Key.Key_E, Qt.Key.Key_Space):
            self._mark_row(slot, {Qt.Key.Key_X: None,
                                  Qt.Key.Key_E: Mark.SELECT_B,
                                  Qt.Key.Key_Space: Mark.SELECT_A}[key])
            return

        # z chords
        if self._chord_prefix == "z":
            self._chord_timer.stop()
            self._chord_prefix = None
            self._chord_menu.hide()
            if key == Qt.Key.Key_Escape:
                return
            if key == Qt.Key.Key_H and not ctrl and not shift:
                self._toggle_hidden()
            elif key == Qt.Key.Key_V and not ctrl and not shift:
                self._toggle_videos()
            elif key == Qt.Key.Key_D and not ctrl and not shift:
                self._toggle_dynamic_select()
            elif key == Qt.Key.Key_S and not ctrl and not shift:
                self._toggle_date_source()
            elif key == Qt.Key.Key_M and not ctrl and not shift:
                self._toggle_persist_marks()
            elif key == Qt.Key.Key_G and not ctrl and not shift:
                self._cycle_grouping()
            elif key == Qt.Key.Key_B and not ctrl and not shift:
                self._toggle_group_similar()
            elif key == Qt.Key.Key_F and not ctrl and not shift:
                self._find_duplicates()
            elif key == Qt.Key.Key_L and not ctrl and not shift:
                self._toggle_link_names()
            else:
                self._flash("chord canceled", 1500)
                self._redispatch(event)
            return

        # y chords
        if self._chord_prefix == "y":
            self._chord_timer.stop()
            self._chord_prefix = None
            self._chord_menu.hide()
            if key == Qt.Key.Key_Escape:
                return
            if key == Qt.Key.Key_Y and not ctrl and not shift:
                self._yank(slot)
            elif key == Qt.Key.Key_N and not ctrl and not shift:
                self._yank_text(slot, full_path=False)
            elif key == Qt.Key.Key_P and not ctrl and not shift:
                self._yank_text(slot, full_path=True)
            else:
                self._flash("chord canceled", 1500)
                self._redispatch(event)
            return

        if key == Qt.Key.Key_T and not ctrl and not shift:
            self._cycle_theme()
            return

        if key == Qt.Key.Key_Z and not ctrl and not shift:
            self._chord_prefix = "z"
            self._chord_timer.start()
            self._show_chord_menu()
            return

        # Past the browser forward, so the browsers keep their own '
        if key == Qt.Key.Key_Apostrophe and not ctrl:
            self._last_grid_key = None   # g ' Esc j is no gj
            self._last_image_key = None
            self._chord_prefix = "'"
            self._chord_timer.start()
            self._show_jump_menu()
            return

        # Ahead of the views' o and i; Ctrl+I in a focused sidebar stays the info
        if ctrl and not shift and key in (Qt.Key.Key_O, Qt.Key.Key_I) and (
                not self._sidebar_has_focus()):
            self._last_grid_key = None
            self._last_image_key = None
            self._step_jumps(-1 if key == Qt.Key.Key_O else 1)
            return

        if ctrl and not shift and key in (Qt.Key.Key_H, Qt.Key.Key_J,
                                          Qt.Key.Key_K, Qt.Key.Key_L):
            self._focus_toward(key)
            return

        if ctrl and key == Qt.Key.Key_S:
            self._last_grid_key = None
            self._last_image_key = None
            self._ask_trim()
            return

        if not ctrl and self._handle_clip_key(event, shift):
            return

        if key == Qt.Key.Key_R and shift and event.isAutoRepeat():
            path = self._current_path(slot)
            if path is not None and media.is_video_name(path.name):
                return   # held, it would turn the video again as each turn ends

        if self._slot_mode[slot] == "grid":
            self._handle_grid_key(slot, key, shift)
        else:
            self._handle_image_key(slot, key, shift)

    def _redispatch(self, event: QKeyEvent) -> None:
        """A key that canceled a chord runs as if none was armed: the focused
        sidebar's first, the window's if the sidebar passes it up. Accepted
        after, or Qt would hand it from the sidebar to the window again."""
        if self._sidebar_has_focus():
            event.accept()
            self._sidebar.keyPressEvent(event)
            if event.isAccepted():
                return
        self.keyPressEvent(event)
        event.accept()

    def _focus_toward(self, key: int) -> None:
        """Move panel focus with Ctrl+hjkl or Shift+hjkl. An open sidebar is
        one more pane, left of the panels."""
        if self._sidebar_has_focus():
            if key == Qt.Key.Key_L and not self._sidebar_pick_mode:
                self.setFocus()
            return
        col = self.active_panel % 2 if self.mode == 4 else self.active_panel
        if key == Qt.Key.Key_H and self._sidebar.isVisible() and col == 0:
            self._sidebar.setFocus()
            return
        if self.mode == 1 or self._preview_fullscreen:
            return
        if self.mode in (2, 3):   # one row
            if key == Qt.Key.Key_H:
                self._set_active(max(0, col - 1))
            elif key == Qt.Key.Key_L:
                self._set_active(min(self.mode - 1, col + 1))
        else:  # 4-up: 2×2, panel index = row*2 + col
            row, col = divmod(self.active_panel, 2)
            if key == Qt.Key.Key_H:
                col = max(0, col - 1)
            elif key == Qt.Key.Key_L:
                col = min(1, col + 1)
            elif key == Qt.Key.Key_J:
                row = min(1, row + 1)
            elif key == Qt.Key.Key_K:
                row = max(0, row - 1)
            self._set_active(row * 2 + col)

    def _handle_grid_key(self, slot: int, key: int, shift: bool) -> None:
        gp = self._grid_panels[slot]
        n = len(self.state.images)

        # gg / G — tracked via _last_grid_key
        prev = self._last_grid_key
        self._last_grid_key = (key, shift)

        if key == Qt.Key.Key_G:
            if shift:  # G → last
                gp.set_selection(n - 1)
                self._last_grid_key = None
            elif prev == (Qt.Key.Key_G, False):  # gg → first
                gp.set_selection(0)
                self._last_grid_key = None
            # else: first g pressed, wait for second
            return

        self._last_grid_key = (key, shift)  # non-g key resets gg chain

        if prev == (Qt.Key.Key_G, False) and not shift and key in (Qt.Key.Key_J, Qt.Key.Key_K):
            self._open_sibling(1 if key == Qt.Key.Key_J else -1)
            return

        if key == Qt.Key.Key_H:
            if shift:
                gp.move_row_edge(False)
            else:
                gp.move(-1, 0)
        elif key == Qt.Key.Key_L:
            if shift:
                gp.move_row_edge(True)
            else:
                gp.move(1, 0)
        elif key == Qt.Key.Key_J:
            if shift and not self._preview_mode:
                self._focus_toward(key)
            else:
                gp.move(0, 1)
        elif key == Qt.Key.Key_K:
            if shift and not self._preview_mode:
                self._focus_toward(key)
            else:
                gp.move(0, -1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._confirm_grid(slot)
        elif key == Qt.Key.Key_Escape:
            self._exit_grid(slot)
        elif key == Qt.Key.Key_X:
            self._grid_toggle_delete(slot)
        elif key == Qt.Key.Key_D:
            self._start_op("delete")
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self._last_grid_key = None
            delta = -1 if key == Qt.Key.Key_Backtab else 1
            self.active_panel = (self.active_panel + delta) % self.mode
            self._update_highlights()
            self._update_status()
        elif key == Qt.Key.Key_1:
            self._set_mode(1)
        elif key == Qt.Key.Key_2:
            self._set_mode(2)
        elif key == Qt.Key.Key_3:
            self._set_mode(3)
        elif key == Qt.Key.Key_4:
            self._set_mode(4)
        elif key == Qt.Key.Key_P:
            if self._preview_mode:
                self._toggle_preview_mode()
        elif key == Qt.Key.Key_F:
            if self._preview_mode:
                self._toggle_preview_fullscreen()
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            if self._preview_mode:
                self._img_panels[1].zoom_in()
        elif key == Qt.Key.Key_Minus:
            if self._preview_mode:
                self._img_panels[1].zoom_out()
        elif key == Qt.Key.Key_0:
            if self._preview_mode:
                self._img_panels[1].reset_zoom()
        elif key == Qt.Key.Key_Space:
            self._toggle_selection(Mark.SELECT_A)
        elif key == Qt.Key.Key_A:
            if shift:
                self._start_rename(self._current_path(slot))
            else:
                self._toggle_select_all()
        elif key == Qt.Key.Key_F2:
            self._start_rename(self._current_path(slot))
        elif key == Qt.Key.Key_E:
            self._toggle_selection(Mark.SELECT_B)
        elif key == Qt.Key.Key_R:
            if shift:
                self._rotate_current(slot)
            else:
                self._toggle_selection(Mark.SELECT_C)
        elif key == Qt.Key.Key_V:
            if shift:
                self._toggle_run_focus(slot)
            else:
                self._toggle_focus()
        elif key == Qt.Key.Key_U:
            if shift:
                self._confirm_clear_selection()
            else:
                self._start_op("clear")
        elif key == Qt.Key.Key_S:
            self._cycle_sort()
        elif key == Qt.Key.Key_M:
            self._start_op("move")
        elif key == Qt.Key.Key_C:
            self._start_op("copy")
        elif key == Qt.Key.Key_O:
            if shift:
                self._open_in_panel(slot)
            else:
                self._open_overlay("open")
        elif key == Qt.Key.Key_B:
            self._toggle_sidebar()
        elif key == Qt.Key.Key_I:
            self._show_image_info()
        elif key == Qt.Key.Key_Question:
            self._help_overlay.show_centered()
        elif key == Qt.Key.Key_Slash:
            self._help_overlay.show_centered(search=True)
        elif key == Qt.Key.Key_W:
            self._jump_group(slot, not shift)
        elif key == Qt.Key.Key_Y:
            self._start_yank_chord()
        elif key == Qt.Key.Key_N:
            self._jump_section(slot, not shift)
        elif key == Qt.Key.Key_Q:
            self._confirm_quit()

    def _handle_image_key(self, slot: int, key: int, shift: bool) -> None:
        # gg / G — same pattern as grid mode
        prev_img = self._last_image_key
        self._last_image_key = (key, shift)

        if key == Qt.Key.Key_G:
            if shift:  # G → last
                self._jump_panel(slot, len(self.state.images) - 1)
                self._last_image_key = None
            elif prev_img == (Qt.Key.Key_G, False):  # gg → first
                self._jump_panel(slot, 0)
                self._last_image_key = None
            # else: first g, wait for second
            return

        self._last_image_key = (key, shift)

        if prev_img == (Qt.Key.Key_G, False) and not shift and key in (Qt.Key.Key_J, Qt.Key.Key_K):
            self._open_sibling(1 if key == Qt.Key.Key_J else -1)
            return

        if key == Qt.Key.Key_J:
            if shift:
                self._focus_toward(key)
            else:
                self._move_panel(slot, -1)
        elif key == Qt.Key.Key_K:
            if shift:
                self._focus_toward(key)
            else:
                self._move_panel(slot, 1)
        elif key == Qt.Key.Key_L:
            if shift:
                self._focus_toward(key)
            else:
                self._move_panel(slot, 1)
        elif key == Qt.Key.Key_Right:
            self._img_panels[slot].pan(-80, 0)
        elif key == Qt.Key.Key_H:
            if shift:
                self._focus_toward(key)
            else:
                self._move_panel(slot, -1)
        elif key == Qt.Key.Key_Left:
            self._img_panels[slot].pan(80, 0)
        elif key == Qt.Key.Key_Up:
            self._img_panels[slot].pan(0, 80)
        elif key == Qt.Key.Key_Down:
            self._img_panels[slot].pan(0, -80)
        elif key == Qt.Key.Key_X:
            self._toggle_delete()
        elif key == Qt.Key.Key_D:
            self._start_op("delete")
        elif key == Qt.Key.Key_U:
            if shift:
                self._confirm_clear_selection()
            else:
                self._start_op("clear")
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._enter_grid(slot)
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            delta = -1 if key == Qt.Key.Key_Backtab else 1
            self.active_panel = (self.active_panel + delta) % self.mode
            self._update_highlights()
            self._update_status()
        elif key == Qt.Key.Key_P:
            self._toggle_preview_mode()
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self._img_panels[slot].zoom_in()
        elif key == Qt.Key.Key_Minus:
            self._img_panels[slot].zoom_out()
        elif key == Qt.Key.Key_0:
            self._img_panels[slot].reset_zoom()
        elif key == Qt.Key.Key_S:
            self._cycle_sort()
        elif key == Qt.Key.Key_1:
            self._set_mode(1)
        elif key == Qt.Key.Key_2:
            self._set_mode(2)
        elif key == Qt.Key.Key_3:
            self._set_mode(3)
        elif key == Qt.Key.Key_4:
            self._set_mode(4)
        elif key == Qt.Key.Key_Space:
            self._toggle_selection(Mark.SELECT_A)
        elif key == Qt.Key.Key_A:
            if shift:
                self._start_rename(self._current_path(slot))
            else:
                self._toggle_select_all()
        elif key == Qt.Key.Key_F2:
            self._start_rename(self._current_path(slot))
        elif key == Qt.Key.Key_E:
            self._toggle_selection(Mark.SELECT_B)
        elif key == Qt.Key.Key_R:
            if shift:
                self._rotate_current(slot)
            else:
                self._toggle_selection(Mark.SELECT_C)
        elif key == Qt.Key.Key_V:
            if shift:
                self._toggle_run_focus(slot)
            else:
                self._toggle_focus()
        elif key == Qt.Key.Key_M:
            self._start_op("move")
        elif key == Qt.Key.Key_C:
            self._start_op("copy")
        elif key == Qt.Key.Key_O:
            if shift:
                self._open_in_panel(slot)
            else:
                self._open_overlay("open")
        elif key == Qt.Key.Key_B:
            self._toggle_sidebar()
        elif key == Qt.Key.Key_I:
            self._show_image_info()
        elif key == Qt.Key.Key_Escape:
            if self.state.focused:
                self._exit_focus()
            elif self.state.active_selections():
                self._confirm_clear_selection()
        elif key == Qt.Key.Key_Question:
            self._help_overlay.show_centered()
        elif key == Qt.Key.Key_Slash:
            self._help_overlay.show_centered(search=True)
        elif key == Qt.Key.Key_W:
            self._jump_group(slot, not shift)
        elif key == Qt.Key.Key_Y:
            self._start_yank_chord()
        elif key == Qt.Key.Key_N:
            self._jump_section(slot, not shift)
        elif key == Qt.Key.Key_Q:
            self._confirm_quit()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and not self.isActiveWindow():
            self._settle_grabs(keep=True)   # the button's release may go to another window

    # ── close ─────────────────────────────────────────────────────────────────

    def closeEvent(self, event) -> None:
        self._pause_clip()
        if self._ops_busy:
            self._cancel_edits()
            QThreadPool.globalInstance().waitForDone()   # a move, copy or trash runs to its end
            self._sound_pool.waitForDone()
            history_pool().waitForDone()
            # What it reported counts now: it changes the lists and marks read below.
            QApplication.sendPostedEvents(None, QEvent.Type.MetaCall.value)
        self._save_session()
        back = self._split_return
        main = self.state_for(0) if back is None else back.panels[0][0].state
        if main.images:
            # Last window closed wins. A browser-only window leaves it alone,
            # so an unmounted card's folder still reopens once it is back.
            # The left panel's folder is the one that reopens, under a focus too.
            settings.set_last_dir(main.directory, main.recursive)
        # Read before the trash shifts the lists under the panels, written only on
        # an accepted close: a canceled quit would leave it for a later crash.
        layout = self._layout_now()
        marked = self._marked_all()
        if not marked:
            self._stop_work()
            if main.images:
                settings.set_layout(layout)
            event.accept()
            return
        box = QMessageBox(self)
        box.setWindowTitle("Quit")
        box.setText(f"{_counted(marked)} marked for deletion.")
        where = self._marks_per_folder() + "\n" if self._multi() else ""
        box.setInformativeText(where + "Move them to trash before quitting?")
        yes = box.addButton(QMessageBox.StandardButton.Yes)
        no = box.addButton(QMessageBox.StandardButton.No)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        yes.setShortcut("y")
        no.setShortcut("n")
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        marked &= self._marked_all()   # less those that lost their mark under the question
        self._save_session()
        self._load_pending()
        if clicked is cancel:
            event.ignore()
            self._follow_sounds()   # one cut short
            return
        if clicked is yes:
            # Once, then out of every folder listing them: a tree and its
            # subfolder hold some of the same photos.
            self._free_clip(marked)
            failed = set(trash(marked))
            trashed = marked - failed
            for path in trashed:
                self.loader.invalidate(path)
            for op in self._held():
                st = op.state
                listed = set(self._full_list(st))
                mine = trashed & listed
                if not mine and failed.isdisjoint(listed):
                    continue
                saved, before = self._save_panel_paths(st), list(st.images)
                st.remove_images(mine)
                self._save_open(op, dropped={st.rel(p) for p in mine})
                self._remember_past(st, before, mine)
                if not failed.isdisjoint(listed):
                    # Staying open means the view has to match the disk again.
                    self._rebuild_after_removal(saved, before, st)
            self._jumps.save()
            if failed:
                self._flash(f"{len(failed)} could not be trashed — still marked.", 6000)
                event.ignore()
                return
        self._stop_work()
        if main.images:
            settings.set_layout(layout)
        event.accept()

    def _cancel_edits(self) -> None:
        """End a cut, a turn, a look for a keyframe or a read of the sound, so
        nothing waits for it."""
        self._drop_snap()
        while self._sound_reads:
            self._sound_reads.popitem()[1].set()
        if self._edit_stop is not None:
            self._edit_stop.set()

    def _stop_work(self) -> None:
        # Only on an accepted close: a canceled quit keeps the find and the video.
        self._clip_look.stop()
        self._clip_rest.stop()
        self._release_clip()
        self._cancel_edits()
        self.loader.shutdown()
        for pool in (QThreadPool.globalInstance(), self._sound_pool):
            pool.waitForDone()   # a worker outliving the interpreter aborts the process
        for browser in (self._sidebar, self._embedded_browser):
            browser.stop_walk()
