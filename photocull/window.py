from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QSizePolicy,
    QStackedWidget,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from .grid_panel import GridPanel
from .image_panel import ImagePanel
from .loader import ImageLoader
from .state import AppState, SortKey
from .thumb_bar import ThumbBar

HELP_TEXT = """\
── image mode ──────────────────────────
k / l / →   next image (active panel)
j / h / ←   prev image (active panel)
g / G       first / last image
d           toggle mark for deletion
u           unmark (keep)
Enter       open grid view for this panel
p           preview mode (grid + live preview)

── preview mode ────────────────────────
h / j / k / l   navigate grid
d               mark/unmark selected for deletion
f               fullscreen preview (grid hidden, hjkl still active)
Enter / p       exit preview mode
gg / G          first / last image

── grid mode (per panel) ───────────────
h / j / k / l   navigate grid
gg / G          first / last
Enter           select image, close grid
Esc             close grid (no change)
d               toggle delete for selected
?               show this help

── always ──────────────────────────────
Tab / Shift+Tab      cycle active panel forward / back
Shift+h/j/k/l       jump to panel left/down/up/right
1 / 2 / 4           single / 2-up / quad layout
s           cycle sort  (name → new→old → old→new → size)
Ctrl+D      move marked to trash
?           this help
q           quit"""


class MainWindow(QMainWindow):
    def __init__(self, state: AppState, loader: ImageLoader):
        super().__init__()
        self.state = state
        self.loader = loader

        self.mode = 1
        self.active_panel = 0
        n = len(state.images)
        self.panel_imgs: list[int | None] = [i if i < n else None for i in range(4)]
        self._slot_mode: list[str] = ["image"] * 4  # "image" | "grid"
        self._last_grid_key: tuple[int, bool] | None = None  # for gg detection
        self._preview_mode = False       # grid-left + live-preview-right
        self._preview_fullscreen = False # preview mode with grid hidden

        self.setWindowTitle("photocull")
        self.resize(1400, 900)
        self._dark_style()
        self._setup_ui()
        self._apply_mode()
        self._refresh_all()
        self._update_status()
        self._prefetch_visible()

        loader.full_ready.connect(self._on_full_ready)

    # ── style ─────────────────────────────────────────────────────────────────

    def _dark_style(self):
        self.setStyleSheet("""
            QMainWindow, QWidget { background: #121212; color: #e0e0e0; }
            QStatusBar { background: #181818; color: #909090; font-size: 11px; padding: 2px 8px; }
            QMessageBox { background: #1e1e1e; color: #e0e0e0; }
            QPushButton { background: #2a2a2a; color: #e0e0e0; border: 1px solid #444; padding: 4px 12px; }
            QPushButton:hover { background: #3a3a3a; }
            QScrollBar:horizontal { background: #181818; height: 14px; }
            QScrollBar::handle:horizontal { background: #3a3a3a; min-width: 30px; border-radius: 3px; }
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
        """)

    # ── UI construction ───────────────────────────────────────────────────────

    def _setup_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._comp_wrapper = QWidget()
        self._comp_wrapper.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._comp_holder = QVBoxLayout(self._comp_wrapper)
        self._comp_holder.setContentsMargins(0, 0, 0, 0)
        self._comp_holder.setSpacing(0)
        layout.addWidget(self._comp_wrapper, stretch=1)

        # Per-slot: one ImagePanel + one GridPanel inside a QStackedWidget
        self._img_panels: list[ImagePanel] = [ImagePanel(self.state) for _ in range(4)]
        self._grid_panels: list[GridPanel] = [GridPanel(self.state, self.loader) for _ in range(4)]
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

        self.thumb_bar = ThumbBar(self.state, self.loader)
        self.thumb_bar.image_selected.connect(self._on_thumb_clicked)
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

        elif self.mode == 2:
            lay = QHBoxLayout(inner)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(2)
            for stack in self._stacks[:2]:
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

        if self.active_panel >= self.mode:
            self.active_panel = 0
        self._update_highlights()

    # ── refresh ───────────────────────────────────────────────────────────────

    def _refresh_panel(self, slot: int) -> None:
        idx = self.panel_imgs[slot]
        panel = self._img_panels[slot]
        if idx is None or idx >= len(self.state.images):
            panel.set_image(None, None)
            return
        path = self.state.images[idx]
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

    def _on_full_ready(self, path: Path, pixmap) -> None:
        for slot in range(self.mode):
            idx = self.panel_imgs[slot]
            if idx is not None and idx < len(self.state.images):
                if self.state.images[idx] == path:
                    self._img_panels[slot].set_image(path, pixmap)

    def _update_highlights(self) -> None:
        for i in range(4):
            active = (i == self.active_panel and i < self.mode)
            self._img_panels[i].set_active(active)
            self._grid_panels[i].set_active(active)

    def _sync_thumb_selection(self) -> None:
        selected = {
            self.panel_imgs[i]
            for i in range(self.mode)
            if self.panel_imgs[i] is not None
        }
        self.thumb_bar.set_selected(selected)

    def _prefetch_visible(self) -> None:
        paths: list[Path] = []
        for slot in range(self.mode):
            idx = self.panel_imgs[slot]
            if idx is not None:
                n = len(self.state.images)
                for offset in range(-2, 4):
                    t = idx + offset
                    if 0 <= t < n:
                        paths.append(self.state.images[t])
        self.loader.prefetch(paths)

    # ── preview mode ──────────────────────────────────────────────────────────

    def _toggle_preview_mode(self) -> None:
        if self._preview_mode:
            self._exit_preview_mode()
        else:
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

    def _exit_preview_mode(self) -> None:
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
        if not self._preview_mode or slot != 0:
            return
        preview_slot = 1
        self.panel_imgs[preview_slot] = idx
        # Show thumbnail immediately, full image loads in background
        path = self.state.images[idx]
        full = self.loader.get_full(path)
        if full is not None:
            self._img_panels[preview_slot].set_image(path, full)
        else:
            self._img_panels[preview_slot].set_image(path, self.loader.get_thumbnail(path))
            self.loader.request_full(path)
        self.thumb_bar.scroll_to(idx)
        self._sync_thumb_selection()
        self._update_status()

    # ── status ────────────────────────────────────────────────────────────────

    def _update_status(self) -> None:
        n = len(self.state.images)
        active_idx = self.panel_imgs[self.active_panel]
        pos = f"{active_idx + 1}/{n}" if active_idx is not None else f"—/{n}"
        d = self.state.delete_count()
        slot_mode = self._slot_mode[self.active_panel]
        parts = [str(self.state.directory), pos, f"sort:{self.state.sort_key.label()}"]
        if self._preview_mode:
            if self._preview_fullscreen:
                parts.append("PREVIEW FULLSCREEN  hjkl navigate · d delete · f split · p exit")
            else:
                parts.append("PREVIEW  hjkl navigate · d delete · f fullscreen · p exit")
        elif slot_mode == "grid":
            parts.append("GRID")
        if d:
            parts.append(f"{d} to delete — Ctrl+D")
        parts.append("? help")
        self._status.showMessage("   |   ".join(parts))

    # ── navigation (image mode) ───────────────────────────────────────────────

    def _move_panel(self, slot: int, delta: int) -> None:
        n = len(self.state.images)
        if not n:
            return
        cur = self.panel_imgs[slot] or 0
        new_idx = max(0, min(n - 1, cur + delta))
        if new_idx == cur:
            return
        self.panel_imgs[slot] = new_idx
        self._refresh_panel(slot)
        self._sync_thumb_selection()
        self.thumb_bar.scroll_to(new_idx)
        self._prefetch_visible()
        self._update_status()

    def _jump_panel(self, slot: int, idx: int) -> None:
        n = len(self.state.images)
        if not n:
            return
        idx = max(0, min(n - 1, idx))
        self.panel_imgs[slot] = idx
        self._refresh_panel(slot)
        self._sync_thumb_selection()
        self.thumb_bar.scroll_to(idx)
        self._update_status()

    def _set_active(self, slot: int) -> None:
        if slot < self.mode:
            self.active_panel = slot
            self._update_highlights()
            self._update_status()

    def _on_thumb_clicked(self, idx: int) -> None:
        slot = self.active_panel
        self.panel_imgs[slot] = idx
        self._refresh_panel(slot)
        self._sync_thumb_selection()
        self._update_status()

    # ── grid mode ─────────────────────────────────────────────────────────────

    def _enter_grid(self, slot: int) -> None:
        self._slot_mode[slot] = "grid"
        idx = self.panel_imgs[slot] or 0
        self._grid_panels[slot].set_selection(idx)
        self._stacks[slot].setCurrentIndex(1)
        self._update_highlights()
        self._update_status()

    def _confirm_grid(self, slot: int, idx: int | None = None) -> None:
        if idx is None:
            n = len(self.state.images)
            idx = min(self._grid_panels[slot].selection, max(n - 1, 0))
        self.panel_imgs[slot] = idx
        self._slot_mode[slot] = "image"
        self._stacks[slot].setCurrentIndex(0)
        self._refresh_panel(slot)
        self._sync_thumb_selection()
        self.thumb_bar.scroll_to(idx)
        self._update_highlights()
        self._update_status()

    def _exit_grid(self, slot: int) -> None:
        if self._preview_mode and slot == 0:
            self._exit_preview_mode()
            return
        self._slot_mode[slot] = "image"
        self._stacks[slot].setCurrentIndex(0)
        self._update_highlights()
        self._update_status()

    # ── mode switching ────────────────────────────────────────────────────────

    def _set_mode(self, mode: int) -> None:
        if mode == self.mode:
            return
        base = self.panel_imgs[self.active_panel] or 0

        if mode == 1:
            self.panel_imgs = [base, None, None, None]
            self.active_panel = 0
        elif mode == 2:
            self.panel_imgs[0] = base
            self.panel_imgs[1] = base
            self.panel_imgs[2] = None
            self.panel_imgs[3] = None
            self.active_panel = 1  # focus right so left stays pinned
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

    # ── sort ─────────────────────────────────────────────────────────────────

    def _cycle_sort(self) -> None:
        imgs = self.state.images
        # Save what each panel is currently showing
        saved_panel = [
            imgs[self.panel_imgs[i]]
            if (self.panel_imgs[i] is not None and self.panel_imgs[i] < len(imgs))
            else None
            for i in range(4)
        ]
        saved_grid = [
            imgs[gp.selection] if gp.selection < len(imgs) else None
            for gp in self._grid_panels
        ]

        self.state.sort(self.state.sort_key.next())

        path_to_idx = {p: i for i, p in enumerate(self.state.images)}
        n = len(self.state.images)

        for i in range(4):
            sp = saved_panel[i]
            self.panel_imgs[i] = path_to_idx.get(sp, 0) if sp is not None else (0 if n else None)
            sg = saved_grid[i]
            self._grid_panels[i]._sel = path_to_idx.get(sg, 0) if sg is not None else 0

        self.thumb_bar.rebuild()
        self._refresh_all()
        self._update_status()

    # ── marks ─────────────────────────────────────────────────────────────────

    def _toggle_delete(self) -> None:
        idx = self.panel_imgs[self.active_panel]
        if idx is None:
            return
        self.state.toggle_delete(self.state.images[idx])
        self._refresh_panel(self.active_panel)
        self.thumb_bar.refresh_marks()
        self._update_status()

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
        n = len(self.state.images)
        if gp.selection >= n:
            return
        self.state.toggle_delete(self.state.images[gp.selection])
        gp.update()
        self.thumb_bar.refresh_marks()
        self._update_status()

    # ── deletion ─────────────────────────────────────────────────────────────

    def _confirm_delete(self) -> None:
        count = self.state.delete_count()
        if not count:
            self._status.showMessage("No images marked for deletion.", 3000)
            return
        reply = QMessageBox.question(
            self,
            "Confirm deletion",
            f"Move {count} image(s) to trash?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            deleted = self.state.execute_delete()
            self._rebuild_after_delete()
            self._status.showMessage(f"Deleted {deleted} image(s).", 5000)

    def _rebuild_after_delete(self) -> None:
        n = len(self.state.images)
        for slot in range(4):
            if self.panel_imgs[slot] is not None:
                self.panel_imgs[slot] = min(self.panel_imgs[slot], max(n - 1, 0)) if n else None
            if self._slot_mode[slot] == "grid":
                self._exit_grid(slot)
        self.thumb_bar.rebuild()
        self._refresh_all()
        self._update_status()

    # ── keyboard ──────────────────────────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        slot = self.active_panel

        # Ctrl+D works everywhere
        if ctrl and key == Qt.Key.Key_D:
            self._confirm_delete()
            return

        if self._slot_mode[slot] == "grid":
            self._handle_grid_key(slot, key, shift)
        else:
            self._handle_image_key(slot, key, shift)

    def _shift_move_panel(self, key: int) -> None:
        """Move active panel focus with Shift+hjkl."""
        if self.mode == 1:
            return
        if self.mode == 2:
            if key == Qt.Key.Key_H:
                self._set_active(0)
            elif key == Qt.Key.Key_L:
                self._set_active(1)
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

        if key == Qt.Key.Key_H:
            if shift and not self._preview_mode:
                self._shift_move_panel(key)
            else:
                gp.move(-1, 0)
        elif key == Qt.Key.Key_L:
            if shift and not self._preview_mode:
                self._shift_move_panel(key)
            else:
                gp.move(1, 0)
        elif key == Qt.Key.Key_J:
            if shift and not self._preview_mode:
                self._shift_move_panel(key)
            else:
                gp.move(0, 1)
        elif key == Qt.Key.Key_K:
            if shift and not self._preview_mode:
                self._shift_move_panel(key)
            else:
                gp.move(0, -1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._confirm_grid(slot)
        elif key == Qt.Key.Key_Escape:
            self._exit_grid(slot)
        elif key == Qt.Key.Key_D:
            self._grid_toggle_delete(slot)
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self._last_grid_key = None
            delta = -1 if key == Qt.Key.Key_Backtab else 1
            self.active_panel = (self.active_panel + delta) % self.mode
            self._update_highlights()
            self._update_status()
        elif key == Qt.Key.Key_1:
            if self._preview_mode:
                self._exit_preview_mode()
            self._set_mode(1)
        elif key == Qt.Key.Key_2:
            if self._preview_mode:
                self._exit_preview_mode()
            self._set_mode(2)
        elif key == Qt.Key.Key_4:
            if self._preview_mode:
                self._exit_preview_mode()
            self._set_mode(4)
        elif key == Qt.Key.Key_P:
            if self._preview_mode:
                self._toggle_preview_mode()
        elif key == Qt.Key.Key_F:
            if self._preview_mode:
                self._toggle_preview_fullscreen()
        elif key in (Qt.Key.Key_Question, Qt.Key.Key_Slash):
            QMessageBox.information(self, "photocull — keys", HELP_TEXT)
        elif key == Qt.Key.Key_Q:
            self.close()

    def _handle_image_key(self, slot: int, key: int, shift: bool) -> None:
        if key == Qt.Key.Key_J:
            if shift:
                self._shift_move_panel(key)
            else:
                self._move_panel(slot, -1)
        elif key == Qt.Key.Key_K:
            if shift:
                self._shift_move_panel(key)
            else:
                self._move_panel(slot, 1)
        elif key == Qt.Key.Key_L:
            if shift:
                self._shift_move_panel(key)
            else:
                self._move_panel(slot, 1)
        elif key == Qt.Key.Key_Right:
            self._move_panel(slot, 1)
        elif key == Qt.Key.Key_H:
            if shift:
                self._shift_move_panel(key)
            else:
                self._move_panel(slot, -1)
        elif key == Qt.Key.Key_Left:
            self._move_panel(slot, -1)
        elif key == Qt.Key.Key_G and shift:
            self._jump_panel(slot, len(self.state.images) - 1)
        elif key == Qt.Key.Key_G:
            self._jump_panel(slot, 0)
        elif key == Qt.Key.Key_D:
            self._toggle_delete()
        elif key == Qt.Key.Key_U:
            self._unmark()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._enter_grid(slot)
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            delta = -1 if key == Qt.Key.Key_Backtab else 1
            self.active_panel = (self.active_panel + delta) % self.mode
            self._update_highlights()
            self._update_status()
        elif key == Qt.Key.Key_P:
            self._toggle_preview_mode()
        elif key == Qt.Key.Key_S:
            self._cycle_sort()
        elif key == Qt.Key.Key_1:
            self._set_mode(1)
        elif key == Qt.Key.Key_2:
            self._set_mode(2)
        elif key == Qt.Key.Key_4:
            self._set_mode(4)
        elif key in (Qt.Key.Key_Question, Qt.Key.Key_Slash):
            QMessageBox.information(self, "photocull — keys", HELP_TEXT)
        elif key == Qt.Key.Key_Q:
            self.close()

    # ── close ─────────────────────────────────────────────────────────────────

    def closeEvent(self, event) -> None:
        count = self.state.delete_count()
        if not count:
            event.accept()
            return
        reply = QMessageBox.question(
            self,
            "Quit",
            f"{count} image(s) marked for deletion.\n\nMove them to trash before quitting?",
            QMessageBox.StandardButton.Yes
            | QMessageBox.StandardButton.No
            | QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Cancel:
            event.ignore()
        elif reply == QMessageBox.StandardButton.Yes:
            self.state.execute_delete()
            event.accept()
        else:
            event.accept()
