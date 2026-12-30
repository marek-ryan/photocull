#!/usr/bin/env python3
import os
import sys
from pathlib import Path

from PyQt6.QtWidgets import QApplication

from photocull import settings as _settings
from photocull import theme as _theme
from photocull.ipc import IPCServer, try_send
from photocull.loader import ImageLoader
from photocull.media import is_media_name, is_video_name
from photocull.state import AppState, has_images
from photocull.window import MainWindow


def _resolve(args: list[str]) -> tuple[Path, Path | None]:
    """Return (directory, focus_file_or_None) from raw CLI args."""
    paths = [Path(p).expanduser().resolve() for p in args]

    if len(paths) == 1 and paths[0].is_dir():
        return paths[0], None

    if len(paths) == 1 and paths[0].is_file():
        return paths[0].parent, paths[0]

    # Multiple paths — use parent of the first file as the directory
    files = [p for p in paths if p.is_file() and is_media_name(p.name)]
    if files:
        return files[0].parent, files[0]

    return Path.cwd(), None


def _target(argv: list[str]) -> tuple[Path | None, Path | None, bool]:
    """(directory, focus_file, recursive) from raw CLI args. -r / --recursive
    applies to a folder named on its own; a file opens its folder flat, and so
    does the current folder a missing path falls back to."""
    flags = {"-r", "--recursive"}
    args = [a for a in argv if a not in flags]
    recursive = len(args) < len(argv)
    if not args:
        return None, None, recursive
    directory, focus_file = _resolve(args)
    named = len(args) == 1 and Path(args[0]).expanduser().resolve() == directory
    return directory, focus_file, recursive and named


def _reopen_dir(stored: str) -> Path | None:
    """The last folder opened, or its nearest readable parent when it has gone.
    The parent must sit inside home: an unmounted card would otherwise land on
    an empty /run/media."""
    if not os.path.isabs(stored):
        return None
    last = Path(stored)
    for path in (last, *last.parents):
        if path.is_dir() and os.access(path, os.R_OK | os.X_OK):
            return path if path == last or path.is_relative_to(Path.home()) else None
    return None


def _last_state(recursive: bool = False) -> AppState:
    """The last folder opened, with its subfolders again when it was opened
    that way. A parent it falls back to opens flat in the browser, so a stored
    flag never turns into a walk of all of home."""
    last = _reopen_dir(_settings.last_dir)
    if last is not None and last == Path(_settings.last_dir):
        return AppState.from_directory(last, recursive or _settings.last_recursive)
    return AppState(directory=last or Path.home(), images=[], marks={})


def _panel_dir(entry: dict | None) -> Path | None:
    """A saved panel's folder, while it still opens with photos in it."""
    if entry is None:
        return None
    path = Path(entry["dir"])
    if (path.is_absolute() and path.is_dir() and os.access(path, os.R_OK | os.X_OK)
            and has_images(path, entry["tree"])):
        return path
    return None


def _last_layout(recursive: bool = False) -> tuple[AppState, list | None, int, list[str]]:
    """The last folder opened, plus the panels to put back when they showed
    more than one folder at the last close: (state, plan, active panel, the
    folders gone since). A panel whose folder has gone or has no photos left
    is None and shows the left folder; a gone left one hands its place to the
    next panel. A layout whose left panel is not the folder that reopens is
    stale. It is read once."""
    saved = _settings.layout
    _settings.set_layout(None)
    tree = recursive or _settings.last_recursive
    panels = saved["panels"] if saved else []
    if not panels or (panels[0]["dir"], panels[0]["tree"]) != (_settings.last_dir, tree):
        return _last_state(recursive), None, 0, []
    plan = [entry if _panel_dir(entry) else None for entry in panels]
    gone = [Path(e["dir"]).name for e, kept in zip(panels, plan) if kept is None]
    if plan[0] is None:
        first = next((i for i, entry in enumerate(plan) if entry is not None), None)
        if first is None:
            return _last_state(recursive), None, 0, []
        plan[0], plan[first] = plan[first], None
        _settings.set_last_dir(Path(plan[0]["dir"]), plan[0]["tree"])
    left = plan[0]
    return (AppState.from_directory(Path(left["dir"]), left["tree"]), plan,
            saved["active"], gone)


def main():
    directory, focus_file, recursive = _target(sys.argv[1:])

    # ── try to hand off to a running instance ────────────────────────────────
    # Without a path it only raises that window, so two never share a folder
    if try_send(focus_file or directory, recursive):
        sys.exit(0)

    app = QApplication(sys.argv)
    app.setOrganizationName("photocull")
    app.setApplicationName("photocull")
    _theme.load_persisted()
    _settings.load_persisted()
    if focus_file and is_video_name(focus_file.name) and not _settings.show_videos:
        _settings.set_show_videos(True)   # asked for by name

    if directory is not None:
        # A folder with no photos of its own opens in the browser, as a
        # reopen does, so a subfolder or the whole tree can be opened there.
        state = AppState.from_directory(directory, recursive)
        initial_idx = None   # the window lands on the photo last viewed there
        if focus_file:
            initial_idx = state.images.index(focus_file) if focus_file in state.images else 0
        _settings.set_last_dir(directory, recursive)
        _settings.set_layout(None)
        plan, active, gone = None, 0, []
    else:
        # No args — reopen the last folder. The browser overlay opens instead
        # when it holds no images, at its parent when it has gone, or at home
        # on a first run.
        state, plan, active, gone = _last_layout(recursive)
        initial_idx = None

    loader = ImageLoader()
    window = MainWindow(state, loader, initial_idx=initial_idx)

    ipc = IPCServer()
    ipc.start()
    ipc.open_path.connect(window.load_path_str)
    ipc.raise_window.connect(window.bring_forward)
    app.aboutToQuit.connect(ipc.stop)

    # After the socket is up: a second launch meanwhile hands its path over.
    if plan:
        window.restore_layout(plan, active, gone)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
