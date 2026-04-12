#!/usr/bin/env python3
import argparse
import sys
from pathlib import Path

from PyQt6.QtWidgets import QApplication

from photocull.loader import ImageLoader
from photocull.state import AppState
from photocull.window import MainWindow


def main():
    parser = argparse.ArgumentParser(
        prog="photocull",
        description="Keyboard-centric photo culling tool",
    )
    parser.add_argument(
        "paths",
        nargs="+",
        metavar="PATH",
        help="directory of images, or individual image files",
    )
    args = parser.parse_args()

    paths = [Path(p).expanduser().resolve() for p in args.paths]

    if len(paths) == 1 and paths[0].is_dir():
        state = AppState.from_directory(paths[0])
    else:
        state = AppState.from_files(paths)

    if not state.images:
        print("No supported images found.")
        sys.exit(1)

    app = QApplication(sys.argv)
    app.setApplicationName("photocull")

    loader = ImageLoader()
    window = MainWindow(state, loader)
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
