"""
File browser for directory navigation and move/copy destination picking.
"""
import json
import shutil
from pathlib import Path

from PyQt6.QtCore import Qt, QObject, QRunnable, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from .state import SUPPORTED_EXTS, trash
from . import paths, settings, theme


# ── Shared browser state ──────────────────────────────────────────────────────

_MARKS: dict[str, Path] = {}   # char → absolute directory path
_PREV_DIR: Path | None = None  # last directory before most recent navigation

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


# ── Single-pane file browser (sidebar) ───────────────────────────────────────

class FileBrowserWidget(QWidget):
    """
    Keyboard-navigable single-pane directory browser. Used in the sidebar.

    Key bindings:
      j / k    move cursor down / up
      h        go to parent directory
      l        enter directory
      Enter    select: load dir (open mode) or pick as destination (pick mode)
      /        start name filter
      Esc      emit dismissed
    """

    directory_selected = pyqtSignal(Path)
    destination_picked = pyqtSignal(Path)
    dismissed = pyqtSignal()

    _BG   = theme.bg_browser
    _HDR  = theme.bg_header
    _BORD = theme.border_hex
    _PICK = theme.pick_color_hex
    _DIR  = theme.fg_dir_hex
    _DIM  = theme.fg_dim_hex

    def __init__(self, mode: str = "open", parent=None):
        super().__init__(parent)
        self._mode = mode
        self._current = Path.home()
        self._entries: list[tuple[Path, int]] = []
        self._filtered: list[int] = []
        self._cursor = 0
        self._filter_text = ""
        self._filtering = False
        self._rows: list[QWidget] = []
        self._pending_key: str | None = None
        self._naming = False
        self._new_name = ""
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
        self._rebuild_list()

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr = QWidget()
        hdr.setFixedHeight(36)
        hdr.setStyleSheet(f"background:{self._HDR};border-bottom:1px solid {self._BORD};")
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(10, 0, 10, 0)
        hl.setSpacing(8)
        self._mode_lbl = QLabel()
        self._path_lbl = QLabel()
        self._path_lbl.setStyleSheet(f"color:{self._DIM};font:13px 'JetBrains Mono';")
        self._path_lbl.setMinimumWidth(0)
        hl.addWidget(self._mode_lbl)
        hl.addWidget(self._path_lbl, 1)

        self._fbar = QWidget()
        self._fbar.setFixedHeight(26)
        self._fbar.setStyleSheet(
            f"background:{theme.bg_overlay};border-bottom:1px solid {self._BORD};"
        )
        self._fbar.hide()
        fl = QHBoxLayout(self._fbar)
        fl.setContentsMargins(10, 0, 10, 0)
        fl.setSpacing(4)
        sl = QLabel("/")
        sl.setStyleSheet(f"color:{theme.accent_hex};font:bold 14px 'JetBrains Mono';")
        self._ftxt = QLabel("")
        self._ftxt.setStyleSheet("color:#e0e0e0;font:14px 'JetBrains Mono';")
        self._ftxt.setMinimumWidth(0)
        fl.addWidget(sl)
        fl.addWidget(self._ftxt, 1)

        # New-directory prompt bar
        self._nbar = QWidget()
        self._nbar.setFixedHeight(26)
        self._nbar.setStyleSheet(
            f"background:{theme.bg_overlay};border-bottom:1px solid {self._BORD};"
        )
        self._nbar.hide()
        nl = QHBoxLayout(self._nbar)
        nl.setContentsMargins(10, 0, 10, 0)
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

        self._pbar = QWidget()
        self._pbar.setFixedHeight(24)
        self._pbar.setStyleSheet(f"background:#0e0e18;border-bottom:1px solid {self._BORD};")
        self._pbar.hide()
        pl = QHBoxLayout(self._pbar)
        pl.setContentsMargins(10, 0, 10, 0)
        self._plbl = QLabel("")
        self._plbl.setStyleSheet(f"color:{theme.accent_hex};font:bold 11px 'JetBrains Mono';")
        pl.addWidget(self._plbl)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(f"""
            QScrollArea{{border:none;background:{self._BG};}}
            QScrollBar:vertical{{background:#181818;width:6px;border:none;}}
            QScrollBar::handle:vertical{{background:#333;border-radius:3px;min-height:20px;}}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0;}}
        """)
        self._list = QWidget()
        self._list.setStyleSheet(f"background:{self._BG};")
        self._vbox = QVBoxLayout(self._list)
        self._vbox.setContentsMargins(0, 2, 0, 2)
        self._vbox.setSpacing(0)
        self._scroll.setWidget(self._list)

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
            f"padding:0 10px;background:{theme.bg_marks_header};border-bottom:1px solid {self._BORD};"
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

        hints = QLabel("h/l parent/child  j/k move  ↵ open here  e child  m{c} mark  '{c} jump  '' back  gh home  / filter  Esc close")
        hints.setFixedHeight(20)
        hints.setStyleSheet(
            f"color:#303040;font:10px 'JetBrains Mono';padding:0 10px;"
            f"background:{self._HDR};border-top:1px solid {self._BORD};"
        )

        root.addWidget(hdr)
        root.addWidget(self._fbar)
        root.addWidget(self._pbar)
        root.addWidget(self._nbar)
        root.addWidget(self._scroll, 1)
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

    # ── directory scanning ────────────────────────────────────────────────────

    def _navigate(self, path: Path) -> None:
        global _PREV_DIR
        if path != self._current:
            _PREV_DIR = self._current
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
            for di, ei in enumerate(self._filtered):
                if self._entries[ei][0] == came_from:
                    self._cursor = di
                    self._rebuild_list()
                    break

    def _scan(self) -> None:
        entries: list[tuple[Path, int]] = []
        if self._current.parent != self._current:
            entries.append((self._current.parent, -1))
        try:
            dirs = sorted(
                (p for p in self._current.iterdir()
                 if p.is_dir() and (settings.show_hidden or not settings.is_hidden(p))),
                key=lambda p: p.name.lower(),
            )
            for d in dirs:
                try:
                    cnt = sum(
                        1 for f in d.iterdir()
                        if f.is_file()
                        and f.suffix.lower() in SUPPORTED_EXTS
                        and (settings.show_hidden or not settings.is_hidden(f))
                    )
                except OSError:
                    cnt = 0
                entries.append((d, cnt))
        except OSError:
            pass
        self._entries = entries
        self._apply_filter()

    def _apply_filter(self) -> None:
        ft = self._filter_text.lower()
        if ft:
            self._filtered = [
                i for i, (p, cnt) in enumerate(self._entries)
                if cnt == -1 or ft in p.name.lower()
            ]
        else:
            self._filtered = list(range(len(self._entries)))
        self._cursor = max(0, min(self._cursor, len(self._filtered) - 1))
        self._rebuild_list()

    def _rebuild_list(self) -> None:
        while self._vbox.count():
            item = self._vbox.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._rows = []

        for disp_i, entry_i in enumerate(self._filtered):
            path, cnt = self._entries[entry_i]
            is_parent = cnt == -1
            sel = disp_i == self._cursor

            row = QWidget()
            row.setFixedHeight(28)
            row.setStyleSheet(
                f"background:{theme.bg_cursor if sel else self._BG};"
                "border-bottom:1px solid #1e1e1e;"
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(6 if is_parent else 10, 0, 8, 0)
            rl.setSpacing(5)

            if is_parent:
                il = QLabel("↑")
                il.setStyleSheet(
                    f"color:{self._DIM};font:10px 'JetBrains Mono';background:transparent;"
                )
                nl = QLabel("../")
                nl.setStyleSheet(
                    f"color:{self._DIM};font:14px 'JetBrains Mono';background:transparent;"
                )
                nl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                rl.addWidget(il)
                rl.addWidget(nl, 1)
            else:
                has_imgs = cnt > 0
                acc = theme.accent_hex if has_imgs else self._DIM
                fg = self._DIR if has_imgs else self._DIM
                il = QLabel("▶")
                il.setStyleSheet(
                    f"color:{acc};font:10px 'JetBrains Mono';background:transparent;"
                )
                nl = QLabel(path.name + "/")
                nl.setStyleSheet(
                    f"color:{fg};font:14px 'JetBrains Mono';background:transparent;"
                )
                nl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                rl.addWidget(il)
                rl.addWidget(nl, 1)
                if has_imgs:
                    bl = QLabel(str(cnt))
                    bl.setStyleSheet(
                        f"color:{theme.accent_hex};background:{theme.cnt_bg};"
                        f"border:1px solid {theme.cnt_border};border-radius:3px;"
                        "font:10px 'JetBrains Mono';padding:1px 4px;"
                    )
                    rl.addWidget(bl)

            self._rows.append(row)
            self._vbox.addWidget(row)

        self._vbox.addStretch()
        self._scroll_to_cursor()

    def _update_row_sel(self, disp_i: int, selected: bool) -> None:
        if 0 <= disp_i < len(self._rows):
            bg = theme.bg_cursor if selected else self._BG
            self._rows[disp_i].setStyleSheet(
                f"background:{bg};border-bottom:1px solid #1e1e1e;"
            )

    def _scroll_to_cursor(self) -> None:
        if self._filtered and self._cursor < len(self._rows):
            self._scroll.ensureWidgetVisible(self._rows[self._cursor])

    # ── key handling ──────────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()

        # A z chord armed in the main window owns the next key — otherwise zm
        # would be eaten here as "set mark" and leave the browser waiting.
        win = self.window()
        if getattr(win, "_chord_prefix", None) and not self._filtering and not self._naming:
            win.keyPressEvent(event)
            return

        # Resolve two-key sequences before anything else
        if self._pending_key is not None:
            self._resolve_pending(key, event.text())
            return

        if self._naming:
            if key == Qt.Key.Key_Escape:
                self._cancel_new_dir()
            elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._create_dir()
            elif key == Qt.Key.Key_Backspace:
                self._new_name = self._new_name[:-1]
                self._ntxt.setText(self._new_name)
                self._nerr.setText("")
            else:
                ch = event.text()
                if ch and ch.isprintable():
                    self._new_name += ch
                    self._ntxt.setText(self._new_name)
                    self._nerr.setText("")
            return

        if self._filtering:
            if key == Qt.Key.Key_Escape:
                self._filter_text = ""
                self._filtering = False
                self._fbar.hide()
                self._apply_filter()
            elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._filtering = False
                self._fbar.hide()
            elif key == Qt.Key.Key_Backspace:
                self._filter_text = self._filter_text[:-1]
                self._ftxt.setText(self._filter_text)
                self._apply_filter()
            else:
                ch = event.text()
                if ch and ch.isprintable():
                    self._filter_text += ch
                    self._ftxt.setText(self._filter_text)
                    self._apply_filter()
            return

        if event.modifiers() & Qt.KeyboardModifier.ControlModifier and key in (
                Qt.Key.Key_H, Qt.Key.Key_J, Qt.Key.Key_K, Qt.Key.Key_L):
            event.ignore()   # the window's: hidden files on h, pane focus on the rest
            return

        if key in (Qt.Key.Key_J, Qt.Key.Key_Down):
            if self._filtered:
                old = self._cursor
                self._cursor = min(self._cursor + 1, len(self._filtered) - 1)
                if self._cursor != old:
                    self._update_row_sel(old, False)
                    self._update_row_sel(self._cursor, True)
                    self._scroll_to_cursor()
        elif key in (Qt.Key.Key_K, Qt.Key.Key_Up):
            if self._filtered:
                old = self._cursor
                self._cursor = max(self._cursor - 1, 0)
                if self._cursor != old:
                    self._update_row_sel(old, False)
                    self._update_row_sel(self._cursor, True)
                    self._scroll_to_cursor()
        elif key == Qt.Key.Key_L:
            self._enter_dir()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._select_current()
        elif key == Qt.Key.Key_E:
            self._select()
        elif key == Qt.Key.Key_O:
            self.dismissed.emit()
        elif key == Qt.Key.Key_H:
            if self._current.parent != self._current:
                self._navigate(self._current.parent)
        elif key == Qt.Key.Key_G:
            self._set_pending('g')
        elif key == Qt.Key.Key_M:
            self._set_pending('m')
        elif key == Qt.Key.Key_Apostrophe:
            self._set_pending("'")
        elif key == Qt.Key.Key_N:
            self._start_new_dir()
        elif key == Qt.Key.Key_Slash:
            self._filtering = True
            self._filter_text = ""
            self._ftxt.setText("")
            self._fbar.show()
        elif key == Qt.Key.Key_Escape:
            self.dismissed.emit()
        else:
            super().keyPressEvent(event)

    def _set_pending(self, pk: str) -> None:
        self._pending_key = pk
        if pk == 'g':
            self._plbl.setText("g →  h = home")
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
                rl.setContentsMargins(10, 0, 8, 0)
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

    # ── new directory ─────────────────────────────────────────────────────────

    def _start_new_dir(self) -> None:
        self._naming = True
        self._new_name = ""
        self._ntxt.setText("")
        self._nerr.setText("")
        self._nbar.show()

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
        created = self._current / rel.parts[0]
        for disp_i, entry_i in enumerate(self._filtered):
            if self._entries[entry_i][0] == created:
                self._cursor = disp_i
                break
        self._rebuild_list()


    def _enter_dir(self) -> None:
        if not self._filtered:
            return
        path, cnt = self._entries[self._filtered[self._cursor]]
        self._navigate(self._current.parent if cnt == -1 else path)

    def _select(self) -> None:
        if not self._filtered:
            return
        path, cnt = self._entries[self._filtered[self._cursor]]
        if cnt == -1:
            self._navigate(self._current.parent)
            return
        if self._mode == "open":
            if cnt == 0:
                self._navigate(path)  # nothing to open here — drill in instead
                return
            self.directory_selected.emit(path)
        else:
            self.destination_picked.emit(path)

    def _select_current(self) -> None:
        if self._mode == "open":
            self.directory_selected.emit(self._current)
        else:
            self.destination_picked.emit(self._current)


# ── 3-pane file browser (overlay) ────────────────────────────────────────────

class ThreePaneBrowser(QWidget):
    """
    Ranger-style 3-pane directory browser for the main overlay.

    Left pane:   parent directory, current dir highlighted.
    Center pane: current directory, fully interactive (cursor, filter).
    Right pane:  preview of the hovered entry (image count + subdirs).

    Key bindings:
      j / k    move cursor
      h        go to parent
      l        enter hovered directory
      Enter    select (load dir or pick destination)
      /        filter center pane
      Esc      emit dismissed
    """

    directory_selected = pyqtSignal(Path)
    destination_picked = pyqtSignal(Path)
    dismissed = pyqtSignal()

    _BG   = theme.bg_browser
    _HDR  = theme.bg_header
    _BORD = theme.border_hex
    _SEP  = theme.sep_hex
    _PICK = theme.pick_color_hex
    _DIR  = theme.fg_dir_hex
    _DIM  = theme.fg_dim_hex

    _ROW_H = 28

    def __init__(self, mode: str = "open", parent=None):
        super().__init__(parent)
        self._mode = mode
        self._current = Path.home()
        self._entries: list[tuple[Path, int]] = []
        self._filtered: list[int] = []
        self._cursor = 0
        self._filter_text = ""
        self._filtering = False
        self._center_rows: list[QWidget] = []
        self._pending_key: str | None = None
        self._naming = False
        self._new_name = ""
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
        self._rebuild_center()
        self._rebuild_left()
        self._rebuild_right()

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Header
        hdr = QWidget()
        hdr.setFixedHeight(36)
        hdr.setStyleSheet(f"background:{self._HDR};border-bottom:1px solid {self._BORD};")
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(12, 0, 12, 0)
        hl.setSpacing(10)
        self._mode_lbl = QLabel()
        self._path_lbl = QLabel()
        self._path_lbl.setStyleSheet(f"color:{self._DIM};font:13px 'JetBrains Mono';")
        self._path_lbl.setMinimumWidth(0)
        hl.addWidget(self._mode_lbl)
        hl.addWidget(self._path_lbl, 1)

        # Filter bar
        self._fbar = QWidget()
        self._fbar.setFixedHeight(26)
        self._fbar.setStyleSheet(
            f"background:{theme.bg_overlay};border-bottom:1px solid {self._BORD};"
        )
        self._fbar.hide()
        fl = QHBoxLayout(self._fbar)
        fl.setContentsMargins(12, 0, 12, 0)
        fl.setSpacing(4)
        sl = QLabel("/")
        sl.setStyleSheet(f"color:{theme.accent_hex};font:bold 14px 'JetBrains Mono';")
        self._ftxt = QLabel("")
        self._ftxt.setStyleSheet("color:#e0e0e0;font:14px 'JetBrains Mono';")
        self._ftxt.setMinimumWidth(0)
        fl.addWidget(sl)
        fl.addWidget(self._ftxt, 1)

        # Pending-key prompt bar (used only for 'g' sequence)
        # New-directory prompt bar
        self._nbar = QWidget()
        self._nbar.setFixedHeight(26)
        self._nbar.setStyleSheet(
            f"background:{theme.bg_overlay};border-bottom:1px solid {self._BORD};"
        )
        self._nbar.hide()
        nl = QHBoxLayout(self._nbar)
        nl.setContentsMargins(12, 0, 12, 0)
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

        self._pbar = QWidget()
        self._pbar.setFixedHeight(24)
        self._pbar.setStyleSheet(f"background:#0e0e18;border-bottom:1px solid {self._BORD};")
        self._pbar.hide()
        pl = QHBoxLayout(self._pbar)
        pl.setContentsMargins(12, 0, 12, 0)
        self._plbl = QLabel("")
        self._plbl.setStyleSheet(f"color:{theme.accent_hex};font:bold 11px 'JetBrains Mono';")
        pl.addWidget(self._plbl)

        # 3-column area
        cols = QWidget()
        cols.setStyleSheet(f"background:{self._BG};")
        cols_lay = QHBoxLayout(cols)
        cols_lay.setContentsMargins(0, 0, 0, 0)
        cols_lay.setSpacing(0)

        self._left_scroll,   self._left_vbox   = self._make_pane()
        self._center_scroll, self._center_vbox = self._make_pane()
        self._right_scroll,  self._right_vbox  = self._make_pane()

        cols_lay.addWidget(self._left_scroll,   1)
        cols_lay.addWidget(self._make_sep())
        cols_lay.addWidget(self._center_scroll, 2)
        cols_lay.addWidget(self._make_sep())
        cols_lay.addWidget(self._right_scroll,  1)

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
            f"padding:0 12px;background:{theme.bg_marks_header};border-bottom:1px solid {self._BORD};"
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

        # Hints
        hints = QLabel(
            "h/l parent/child  j/k cursor  ↵ open here  e child  m{c} mark  '{c} jump  '' back  gh home  / filter  Esc close"
        )
        hints.setFixedHeight(20)
        hints.setStyleSheet(
            f"color:#303040;font:10px 'JetBrains Mono';padding:0 12px;"
            f"background:{self._HDR};border-top:1px solid {self._BORD};"
        )

        root.addWidget(hdr)
        root.addWidget(self._fbar)
        root.addWidget(self._pbar)
        root.addWidget(self._nbar)
        root.addWidget(cols, 1)
        root.addWidget(self._marks_panel)
        root.addWidget(hints)
        self._update_header()

    def _make_pane(self) -> tuple[QScrollArea, QVBoxLayout]:
        container = QWidget()
        container.setStyleSheet(f"background:{self._BG};")
        vbox = QVBoxLayout(container)
        vbox.setContentsMargins(0, 2, 0, 2)
        vbox.setSpacing(0)
        sc = QScrollArea()
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        sc.setStyleSheet(f"""
            QScrollArea{{border:none;background:{self._BG};}}
            QScrollBar:vertical{{background:#181818;width:5px;border:none;}}
            QScrollBar::handle:vertical{{background:#333;border-radius:2px;min-height:20px;}}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0;}}
        """)
        sc.setWidget(container)
        return sc, vbox

    def _make_sep(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(1)
        w.setStyleSheet(f"background:{self._SEP};")
        return w

    def _update_header(self) -> None:
        accent = self._PICK if self._mode == "pick" else theme.accent_hex
        text = "PICK DESTINATION" if self._mode == "pick" else "BROWSE"
        self._mode_lbl.setText(text)
        self._mode_lbl.setStyleSheet(
            f"color:{accent};font:900 11px 'JetBrains Mono';letter-spacing:2px;"
        )
        self._path_lbl.setText(str(self._current))

    # ── directory scanning ────────────────────────────────────────────────────

    def _navigate(self, path: Path) -> None:
        global _PREV_DIR
        if path != self._current:
            _PREV_DIR = self._current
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
            for di, ei in enumerate(self._filtered):
                if self._entries[ei][0] == came_from:
                    self._cursor = di
                    break
        self._rebuild_center()
        self._rebuild_left()
        self._rebuild_right()

    def _scan(self) -> None:
        entries: list[tuple[Path, int]] = []
        try:
            dirs = sorted(
                (p for p in self._current.iterdir()
                 if p.is_dir() and (settings.show_hidden or not settings.is_hidden(p))),
                key=lambda p: p.name.lower(),
            )
            for d in dirs:
                try:
                    cnt = sum(
                        1 for f in d.iterdir()
                        if f.is_file()
                        and f.suffix.lower() in SUPPORTED_EXTS
                        and (settings.show_hidden or not settings.is_hidden(f))
                    )
                except OSError:
                    cnt = 0
                entries.append((d, cnt))
        except OSError:
            pass
        self._entries = entries
        self._apply_filter()

    def _apply_filter(self) -> None:
        ft = self._filter_text.lower()
        if ft:
            self._filtered = [
                i for i, (p, _) in enumerate(self._entries)
                if ft in p.name.lower()
            ]
        else:
            self._filtered = list(range(len(self._entries)))
        self._cursor = max(0, min(self._cursor, len(self._filtered) - 1))

    # ── shared row builder ────────────────────────────────────────────────────

    def _make_dir_row(
        self,
        name: str,
        img_cnt: int,
        bg: str,
        bright: bool = False,
        show_count: bool = True,
    ) -> QWidget:
        row = QWidget()
        row.setFixedHeight(self._ROW_H)
        row.setStyleSheet(f"background:{bg};border-bottom:1px solid #1a1a1a;")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(10, 0, 8, 0)
        rl.setSpacing(6)

        if bright:
            icon_c = theme.accent_hex
            name_c = "#ffffff"
        else:
            icon_c = theme.accent_hex if img_cnt > 0 else self._DIM
            name_c = self._DIR if img_cnt > 0 else self._DIM

        il = QLabel("▶")
        il.setStyleSheet(
            f"color:{icon_c};font:10px 'JetBrains Mono';background:transparent;"
        )
        nl = QLabel(name + "/")
        nl.setStyleSheet(
            f"color:{name_c};font:14px 'JetBrains Mono';background:transparent;"
        )
        nl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        rl.addWidget(il)
        rl.addWidget(nl, 1)

        if show_count and img_cnt > 0:
            bl = QLabel(str(img_cnt))
            bl.setStyleSheet(
                f"color:{theme.accent_hex};background:{theme.cnt_bg};"
                f"border:1px solid {theme.cnt_border};border-radius:3px;"
                "font:10px 'JetBrains Mono';padding:1px 4px;"
            )
            rl.addWidget(bl)

        return row

    @staticmethod
    def _clear_vbox(vbox: QVBoxLayout) -> None:
        while vbox.count():
            item = vbox.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()

    # ── pane rebuilding ───────────────────────────────────────────────────────

    def _rebuild_center(self) -> None:
        self._clear_vbox(self._center_vbox)
        self._center_rows = []

        for disp_i, entry_i in enumerate(self._filtered):
            path, cnt = self._entries[entry_i]
            bg = theme.bg_cursor_3p if disp_i == self._cursor else self._BG
            row = self._make_dir_row(path.name, cnt, bg)
            self._center_rows.append(row)
            self._center_vbox.addWidget(row)

        self._center_vbox.addStretch()
        if self._center_rows and self._cursor < len(self._center_rows):
            self._center_scroll.ensureWidgetVisible(self._center_rows[self._cursor])

    def _update_center_row(self, disp_i: int, selected: bool) -> None:
        if 0 <= disp_i < len(self._center_rows):
            bg = theme.bg_cursor_3p if selected else self._BG
            self._center_rows[disp_i].setStyleSheet(
                f"background:{bg};border-bottom:1px solid #1a1a1a;"
            )

    def _rebuild_left(self) -> None:
        self._clear_vbox(self._left_vbox)
        parent = self._current.parent
        if parent == self._current:
            lbl = QLabel("  /")
            lbl.setStyleSheet(
                f"color:{self._DIM};font:13px 'JetBrains Mono';padding:6px 0;"
            )
            self._left_vbox.addWidget(lbl)
            self._left_vbox.addStretch()
            return

        try:
            dirs = sorted(
                (p for p in parent.iterdir()
                 if p.is_dir() and (settings.show_hidden or not settings.is_hidden(p))),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            self._left_vbox.addStretch()
            return

        cur_row = None
        for d in dirs:
            is_cur = d == self._current
            bg = theme.bg_parent_sel if is_cur else self._BG
            row = self._make_dir_row(d.name, 0, bg, bright=is_cur, show_count=False)
            self._left_vbox.addWidget(row)
            if is_cur:
                cur_row = row

        self._left_vbox.addStretch()
        if cur_row:
            self._left_scroll.ensureWidgetVisible(cur_row)

    def _rebuild_right(self) -> None:
        self._clear_vbox(self._right_vbox)

        if not self._filtered:
            lbl = QLabel("  empty")
            lbl.setStyleSheet(
                f"color:{self._DIM};font:14px 'JetBrains Mono';padding:8px 0;"
            )
            self._right_vbox.addWidget(lbl)
            self._right_vbox.addStretch()
            return

        path, img_cnt = self._entries[self._filtered[self._cursor]]

        # Image count summary (data already scanned, no extra I/O)
        if img_cnt > 0:
            lbl = QLabel(f"  {img_cnt} image{'s' if img_cnt != 1 else ''}")
            lbl.setFixedHeight(self._ROW_H)
            lbl.setStyleSheet(
                f"color:{theme.accent_hex};font:13px 'JetBrains Mono';"
                f"background:{self._BG};border-bottom:1px solid #1a1a1a;"
            )
            self._right_vbox.addWidget(lbl)

        # Subdirs with image counts
        try:
            subdirs = sorted(
                (p for p in path.iterdir()
                 if p.is_dir() and (settings.show_hidden or not settings.is_hidden(p))),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            subdirs = []

        for d in subdirs[:30]:
            try:
                sub_cnt = sum(
                    1 for f in d.iterdir()
                    if f.is_file()
                    and f.suffix.lower() in SUPPORTED_EXTS
                    and (settings.show_hidden or not settings.is_hidden(f))
                )
            except OSError:
                sub_cnt = 0
            row = self._make_dir_row(d.name, sub_cnt, self._BG)
            self._right_vbox.addWidget(row)

        if not subdirs and img_cnt == 0:
            lbl = QLabel("  empty")
            lbl.setStyleSheet(
                f"color:{self._DIM};font:14px 'JetBrains Mono';padding:8px 0;"
            )
            self._right_vbox.addWidget(lbl)

        self._right_vbox.addStretch()

    # ── key handling ──────────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()

        # A z chord armed in the main window owns the next key — otherwise zm
        # would be eaten here as "set mark" and leave the browser waiting.
        win = self.window()
        if getattr(win, "_chord_prefix", None) and not self._filtering and not self._naming:
            win.keyPressEvent(event)
            return

        # Resolve two-key sequences before anything else
        if self._pending_key is not None:
            self._resolve_pending(key, event.text())
            return

        if self._naming:
            if key == Qt.Key.Key_Escape:
                self._cancel_new_dir()
            elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._create_dir()
            elif key == Qt.Key.Key_Backspace:
                self._new_name = self._new_name[:-1]
                self._ntxt.setText(self._new_name)
                self._nerr.setText("")
            else:
                ch = event.text()
                if ch and ch.isprintable():
                    self._new_name += ch
                    self._ntxt.setText(self._new_name)
                    self._nerr.setText("")
            return

        if self._filtering:
            if key == Qt.Key.Key_Escape:
                self._filter_text = ""
                self._filtering = False
                self._fbar.hide()
                self._apply_filter()
                self._rebuild_center()
            elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._filtering = False
                self._fbar.hide()
            elif key == Qt.Key.Key_Backspace:
                self._filter_text = self._filter_text[:-1]
                self._ftxt.setText(self._filter_text)
                self._apply_filter()
                self._rebuild_center()
            else:
                ch = event.text()
                if ch and ch.isprintable():
                    self._filter_text += ch
                    self._ftxt.setText(self._filter_text)
                    self._apply_filter()
                    self._rebuild_center()
            return

        if key == Qt.Key.Key_H and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            event.ignore()   # the window toggles hidden files
            return

        if key in (Qt.Key.Key_J, Qt.Key.Key_Down):
            if self._filtered:
                old = self._cursor
                self._cursor = min(self._cursor + 1, len(self._filtered) - 1)
                if self._cursor != old:
                    self._update_center_row(old, False)
                    self._update_center_row(self._cursor, True)
                    if self._cursor < len(self._center_rows):
                        self._center_scroll.ensureWidgetVisible(
                            self._center_rows[self._cursor]
                        )
                    self._rebuild_right()
        elif key in (Qt.Key.Key_K, Qt.Key.Key_Up):
            if self._filtered:
                old = self._cursor
                self._cursor = max(self._cursor - 1, 0)
                if self._cursor != old:
                    self._update_center_row(old, False)
                    self._update_center_row(self._cursor, True)
                    if self._cursor < len(self._center_rows):
                        self._center_scroll.ensureWidgetVisible(
                            self._center_rows[self._cursor]
                        )
                    self._rebuild_right()
        elif key == Qt.Key.Key_L:
            if self._filtered:
                path, _ = self._entries[self._filtered[self._cursor]]
                self._navigate(path)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._select_current()
        elif key == Qt.Key.Key_E:
            self._select()
        elif key == Qt.Key.Key_O:
            self.dismissed.emit()
        elif key == Qt.Key.Key_H:
            if self._current.parent != self._current:
                self._navigate(self._current.parent)
        elif key == Qt.Key.Key_G:
            self._set_pending('g')
        elif key == Qt.Key.Key_M:
            self._set_pending('m')
        elif key == Qt.Key.Key_Apostrophe:
            self._set_pending("'")
        elif key == Qt.Key.Key_N:
            self._start_new_dir()
        elif key == Qt.Key.Key_Slash:
            self._filtering = True
            self._filter_text = ""
            self._ftxt.setText("")
            self._fbar.show()
        elif key == Qt.Key.Key_Escape:
            self.dismissed.emit()
        else:
            super().keyPressEvent(event)

    def _set_pending(self, pk: str) -> None:
        self._pending_key = pk
        if pk == 'g':
            self._plbl.setText("g →  h = home")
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
                rl.setContentsMargins(12, 0, 8, 0)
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

    # ── new directory ─────────────────────────────────────────────────────────

    def _start_new_dir(self) -> None:
        self._naming = True
        self._new_name = ""
        self._ntxt.setText("")
        self._nerr.setText("")
        self._nbar.show()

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
        created = self._current / rel.parts[0]
        for disp_i, entry_i in enumerate(self._filtered):
            if self._entries[entry_i][0] == created:
                self._cursor = disp_i
                break
        self._rebuild_center()
        self._rebuild_left()
        self._rebuild_right()


    def _select(self) -> None:
        if not self._filtered:
            self._select_current()
            return
        path, cnt = self._entries[self._filtered[self._cursor]]
        if self._mode == "open":
            if cnt == 0:
                self._navigate(path)  # nothing to open here — drill in instead
                return
            self.directory_selected.emit(path)
        else:
            self.destination_picked.emit(path)

    def _select_current(self) -> None:
        if self._mode == "open":
            self.directory_selected.emit(self._current)
        else:
            self.destination_picked.emit(self._current)
