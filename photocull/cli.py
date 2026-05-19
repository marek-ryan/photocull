#!/usr/bin/env python3
import sys
from pathlib import Path

from PyQt6.QtWidgets import QApplication

from photocull import settings as _settings
from photocull import theme as _theme
from photocull.ipc import IPCServer, try_send
from photocull.loader import ImageLoader
from photocull.state import AppState, SUPPORTED_EXTS
from photocull.window import MainWindow


def _resolve(args: list[str]) -> tuple[Path, Path | None]:
    """Return (directory, focus_file_or_None) from raw CLI args."""
    paths = [Path(p).expanduser().resolve() for p in args]

    if len(paths) == 1 and paths[0].is_dir():
        return paths[0], None

    if len(paths) == 1 and paths[0].is_file():
        return paths[0].parent, paths[0]

    # Multiple paths — use parent of the first file as the directory
    files = [p for p in paths if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS]
    if files:
        return files[0].parent, files[0]

    return Path.cwd(), None


def main():
    if len(sys.argv) >= 2:
        directory, focus_file = _resolve(sys.argv[1:])

        # ── try to hand off to a running instance ────────────────────────────
        target = focus_file or directory
        if try_send(target):
            sys.exit(0)
    else:
        directory, focus_file = None, None

    app = QApplication(sys.argv)
    app.setOrganizationName("photocull")
    app.setApplicationName("photocull")
    _theme.load_persisted()
    _settings.load_persisted()

    if directory is not None:
        state = AppState.from_directory(directory)
        if not state.images:
            print("No supported images found.")
            sys.exit(1)

        initial_idx = 0
        if focus_file and focus_file in state.images:
            initial_idx = state.images.index(focus_file)
    else:
        # No args — open with browser overlay
        state = AppState(directory=Path.home(), images=[], marks={})
        initial_idx = 0

    loader = ImageLoader()
    window = MainWindow(state, loader, initial_idx=initial_idx)

    ipc = IPCServer()
    ipc.start()
    ipc.open_path.connect(window.load_path_str)
    app.aboutToQuit.connect(ipc.stop)

    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
