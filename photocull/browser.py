"""
File browser for directory navigation and move/copy destination picking.
"""
import shutil
from pathlib import Path

from PyQt6.QtCore import Qt, QObject, QRunnable, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QHBoxLayout, QLabel, QScrollArea,
    QSizePolicy, QVBoxLayout, QWidget,
)

from .state import SUPPORTED_EXTS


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

    _BG   = "#161616"
    _HDR  = "#111111"
    _SEL  = "#192a3e"
    _BORD = "#2c2c2c"
    _ACC  = "#4191eb"
    _PICK = "#e8834e"
    _DIR  = "#c8c8e0"
    _DIM  = "#505060"
    _CNT  = "#4191eb"
    _CNTB = "#1a3555"
    _CNTG = "#0d1f30"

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
        self._path_lbl.setStyleSheet(f"color:{self._DIM};font:12px monospace;")
        self._path_lbl.setMinimumWidth(0)
        hl.addWidget(self._mode_lbl)
        hl.addWidget(self._path_lbl, 1)

        self._fbar = QWidget()
        self._fbar.setFixedHeight(26)
        self._fbar.setStyleSheet(
            f"background:#0e0e0e;border-bottom:1px solid {self._BORD};"
        )
        self._fbar.hide()
        fl = QHBoxLayout(self._fbar)
        fl.setContentsMargins(10, 0, 10, 0)
        fl.setSpacing(4)
        sl = QLabel("/")
        sl.setStyleSheet(f"color:{self._ACC};font:bold 13px monospace;")
        self._ftxt = QLabel("")
        self._ftxt.setStyleSheet("color:#e0e0e0;font:13px monospace;")
        self._ftxt.setMinimumWidth(0)
        fl.addWidget(sl)
        fl.addWidget(self._ftxt, 1)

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

        hints = QLabel("h parent  j/k move  l enter dir  ↵ select  / filter  Esc close")
        hints.setFixedHeight(20)
        hints.setStyleSheet(
            f"color:#303040;font:10px monospace;padding:0 10px;"
            f"background:{self._HDR};border-top:1px solid {self._BORD};"
        )

        root.addWidget(hdr)
        root.addWidget(self._fbar)
        root.addWidget(self._scroll, 1)
        root.addWidget(hints)
        self._update_header()

    def _update_header(self) -> None:
        accent = self._PICK if self._mode == "pick" else self._ACC
        text = "PICK DESTINATION" if self._mode == "pick" else "BROWSE"
        self._mode_lbl.setText(text)
        self._mode_lbl.setStyleSheet(
            f"color:{accent};font:900 11px monospace;letter-spacing:2px;"
        )
        self._path_lbl.setText(str(self._current))

    # ── directory scanning ────────────────────────────────────────────────────

    def _navigate(self, path: Path) -> None:
        came_from = self._current
        self._current = path
        self._filter_text = ""
        self._filtering = False
        self._fbar.hide()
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
                 if p.is_dir() and not p.name.startswith(".")),
                key=lambda p: p.name.lower(),
            )
            for d in dirs:
                try:
                    cnt = sum(
                        1 for f in d.iterdir()
                        if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS
                    )
                except PermissionError:
                    cnt = 0
                entries.append((d, cnt))
        except PermissionError:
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
                f"background:{self._SEL if sel else self._BG};"
                "border-bottom:1px solid #1e1e1e;"
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(6 if is_parent else 10, 0, 8, 0)
            rl.setSpacing(5)

            if is_parent:
                il = QLabel("↑")
                il.setStyleSheet(
                    f"color:{self._DIM};font:10px monospace;background:transparent;"
                )
                nl = QLabel("../")
                nl.setStyleSheet(
                    f"color:{self._DIM};font:13px monospace;background:transparent;"
                )
                nl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                rl.addWidget(il)
                rl.addWidget(nl, 1)
            else:
                has_imgs = cnt > 0
                acc = self._ACC if has_imgs else self._DIM
                fg = self._DIR if has_imgs else self._DIM
                il = QLabel("▶")
                il.setStyleSheet(
                    f"color:{acc};font:10px monospace;background:transparent;"
                )
                nl = QLabel(path.name + "/")
                nl.setStyleSheet(
                    f"color:{fg};font:13px monospace;background:transparent;"
                )
                nl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                rl.addWidget(il)
                rl.addWidget(nl, 1)
                if has_imgs:
                    bl = QLabel(str(cnt))
                    bl.setStyleSheet(
                        f"color:{self._CNT};background:{self._CNTG};"
                        f"border:1px solid {self._CNTB};border-radius:3px;"
                        "font:10px monospace;padding:1px 4px;"
                    )
                    rl.addWidget(bl)

            self._rows.append(row)
            self._vbox.addWidget(row)

        self._vbox.addStretch()
        self._scroll_to_cursor()

    def _update_row_sel(self, disp_i: int, selected: bool) -> None:
        if 0 <= disp_i < len(self._rows):
            bg = self._SEL if selected else self._BG
            self._rows[disp_i].setStyleSheet(
                f"background:{bg};border-bottom:1px solid #1e1e1e;"
            )

    def _scroll_to_cursor(self) -> None:
        if self._filtered and self._cursor < len(self._rows):
            self._scroll.ensureWidgetVisible(self._rows[self._cursor])

    # ── key handling ──────────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()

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
            self._select()
        elif key == Qt.Key.Key_H:
            if self._current.parent != self._current:
                self._navigate(self._current.parent)
        elif key == Qt.Key.Key_Slash:
            self._filtering = True
            self._filter_text = ""
            self._ftxt.setText("")
            self._fbar.show()
        elif key == Qt.Key.Key_Escape:
            self.dismissed.emit()
        else:
            super().keyPressEvent(event)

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
            self.directory_selected.emit(path)
        else:
            self.destination_picked.emit(path)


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

    _BG   = "#161616"
    _HDR  = "#111111"
    _SEL  = "#1d3250"    # center pane cursor row
    _PSEL = "#1a2535"    # left pane current-dir row
    _BORD = "#2c2c2c"
    _SEP  = "#252535"
    _ACC  = "#4191eb"
    _PICK = "#e8834e"
    _DIR  = "#c8c8e0"
    _DIM  = "#505060"
    _CNT  = "#4191eb"
    _CNTB = "#1a3555"
    _CNTG = "#0d1f30"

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
        self._path_lbl.setStyleSheet(f"color:{self._DIM};font:12px monospace;")
        self._path_lbl.setMinimumWidth(0)
        hl.addWidget(self._mode_lbl)
        hl.addWidget(self._path_lbl, 1)

        # Filter bar
        self._fbar = QWidget()
        self._fbar.setFixedHeight(26)
        self._fbar.setStyleSheet(
            f"background:#0e0e0e;border-bottom:1px solid {self._BORD};"
        )
        self._fbar.hide()
        fl = QHBoxLayout(self._fbar)
        fl.setContentsMargins(12, 0, 12, 0)
        fl.setSpacing(4)
        sl = QLabel("/")
        sl.setStyleSheet(f"color:{self._ACC};font:bold 13px monospace;")
        self._ftxt = QLabel("")
        self._ftxt.setStyleSheet("color:#e0e0e0;font:13px monospace;")
        self._ftxt.setMinimumWidth(0)
        fl.addWidget(sl)
        fl.addWidget(self._ftxt, 1)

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

        # Hints
        hints = QLabel(
            "h parent  j/k cursor  l enter  ↵ select  / filter  Esc close"
        )
        hints.setFixedHeight(20)
        hints.setStyleSheet(
            f"color:#303040;font:10px monospace;padding:0 12px;"
            f"background:{self._HDR};border-top:1px solid {self._BORD};"
        )

        root.addWidget(hdr)
        root.addWidget(self._fbar)
        root.addWidget(cols, 1)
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
        accent = self._PICK if self._mode == "pick" else self._ACC
        text = "PICK DESTINATION" if self._mode == "pick" else "BROWSE"
        self._mode_lbl.setText(text)
        self._mode_lbl.setStyleSheet(
            f"color:{accent};font:900 11px monospace;letter-spacing:2px;"
        )
        self._path_lbl.setText(str(self._current))

    # ── directory scanning ────────────────────────────────────────────────────

    def _navigate(self, path: Path) -> None:
        came_from = self._current
        self._current = path
        self._filter_text = ""
        self._filtering = False
        self._fbar.hide()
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
                 if p.is_dir() and not p.name.startswith(".")),
                key=lambda p: p.name.lower(),
            )
            for d in dirs:
                try:
                    cnt = sum(
                        1 for f in d.iterdir()
                        if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS
                    )
                except PermissionError:
                    cnt = 0
                entries.append((d, cnt))
        except PermissionError:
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
            icon_c = self._ACC
            name_c = "#ffffff"
        else:
            icon_c = self._ACC if img_cnt > 0 else self._DIM
            name_c = self._DIR if img_cnt > 0 else self._DIM

        il = QLabel("▶")
        il.setStyleSheet(
            f"color:{icon_c};font:10px monospace;background:transparent;"
        )
        nl = QLabel(name + "/")
        nl.setStyleSheet(
            f"color:{name_c};font:13px monospace;background:transparent;"
        )
        nl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        rl.addWidget(il)
        rl.addWidget(nl, 1)

        if show_count and img_cnt > 0:
            bl = QLabel(str(img_cnt))
            bl.setStyleSheet(
                f"color:{self._CNT};background:{self._CNTG};"
                f"border:1px solid {self._CNTB};border-radius:3px;"
                "font:10px monospace;padding:1px 4px;"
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
            bg = self._SEL if disp_i == self._cursor else self._BG
            row = self._make_dir_row(path.name, cnt, bg)
            self._center_rows.append(row)
            self._center_vbox.addWidget(row)

        self._center_vbox.addStretch()
        if self._center_rows and self._cursor < len(self._center_rows):
            self._center_scroll.ensureWidgetVisible(self._center_rows[self._cursor])

    def _update_center_row(self, disp_i: int, selected: bool) -> None:
        if 0 <= disp_i < len(self._center_rows):
            bg = self._SEL if selected else self._BG
            self._center_rows[disp_i].setStyleSheet(
                f"background:{bg};border-bottom:1px solid #1a1a1a;"
            )

    def _rebuild_left(self) -> None:
        self._clear_vbox(self._left_vbox)
        parent = self._current.parent
        if parent == self._current:
            lbl = QLabel("  /")
            lbl.setStyleSheet(
                f"color:{self._DIM};font:12px monospace;padding:6px 0;"
            )
            self._left_vbox.addWidget(lbl)
            self._left_vbox.addStretch()
            return

        try:
            dirs = sorted(
                (p for p in parent.iterdir()
                 if p.is_dir() and not p.name.startswith(".")),
                key=lambda p: p.name.lower(),
            )
        except PermissionError:
            self._left_vbox.addStretch()
            return

        cur_row = None
        for d in dirs:
            is_cur = d == self._current
            bg = self._PSEL if is_cur else self._BG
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
                f"color:{self._DIM};font:13px monospace;padding:8px 0;"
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
                f"color:{self._CNT};font:12px monospace;"
                f"background:{self._BG};border-bottom:1px solid #1a1a1a;"
            )
            self._right_vbox.addWidget(lbl)

        # Subdirs with image counts
        try:
            subdirs = sorted(
                (p for p in path.iterdir()
                 if p.is_dir() and not p.name.startswith(".")),
                key=lambda p: p.name.lower(),
            )
        except PermissionError:
            subdirs = []

        for d in subdirs[:30]:
            try:
                sub_cnt = sum(
                    1 for f in d.iterdir()
                    if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS
                )
            except PermissionError:
                sub_cnt = 0
            row = self._make_dir_row(d.name, sub_cnt, self._BG)
            self._right_vbox.addWidget(row)

        if not subdirs and img_cnt == 0:
            lbl = QLabel("  empty")
            lbl.setStyleSheet(
                f"color:{self._DIM};font:13px monospace;padding:8px 0;"
            )
            self._right_vbox.addWidget(lbl)

        self._right_vbox.addStretch()

    # ── key handling ──────────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()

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
            self._select()
        elif key == Qt.Key.Key_H:
            if self._current.parent != self._current:
                self._navigate(self._current.parent)
        elif key == Qt.Key.Key_Slash:
            self._filtering = True
            self._filter_text = ""
            self._ftxt.setText("")
            self._fbar.show()
        elif key == Qt.Key.Key_Escape:
            self.dismissed.emit()
        else:
            super().keyPressEvent(event)

    def _select(self) -> None:
        if not self._filtered:
            return
        path, _ = self._entries[self._filtered[self._cursor]]
        if self._mode == "open":
            self.directory_selected.emit(path)
        else:
            self.destination_picked.emit(path)
