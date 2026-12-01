"""Where each folder was left: the photo last viewed in it and whether it
was opened with its subfolders, kept across runs in places.json, apart from
sessions.json, which only holds marks and only while `zm` keeps them. And
per panel, the folder it left last, where '' goes back to."""

import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from . import paths

_FILE = paths.DATA / "places.json"

Spot = tuple[Path, bool]   # a folder, and whether it opens with its subfolders


class Jumps:
    PHOTOS = 500   # folders whose last photo is kept

    def __init__(self) -> None:
        self._photos: dict[Path, tuple[bool, Path | None]] = {}   # oldest first
        self._saved: list = []   # the rows places.json holds
        self._previous: dict[int, Spot] = {}   # panel -> the folder it left last

    def remember(self, spot: Spot, photo: Path | None) -> None:
        directory, tree = spot
        self._photos.pop(directory, None)
        self._photos[directory] = (tree, photo)
        while len(self._photos) > self.PHOTOS:
            del self._photos[next(iter(self._photos))]

    def photo(self, directory: Path) -> Path | None:
        return self._photos.get(directory, (None, None))[1]

    def tree(self, directory: Path) -> bool | None:
        """How the folder was last opened, None when it never was."""
        return self._photos.get(directory, (None, None))[0]

    def left(self, slot: int, spot: Spot) -> None:
        self._previous[slot] = spot

    def previous(self, slot: int) -> Spot | None:
        """The folder panel `slot` left last, None when it left none."""
        return self._previous.get(slot)

    def rebind(self, sources: Iterable[int]) -> None:
        """Panel i now shows what panel sources[i] did, and goes back where
        that one went back to. Panels past the list have left no folder."""
        old = self._previous
        self._previous = {slot: old[src] for slot, src in enumerate(sources) if src in old}

    def _rows(self) -> list:
        return [(str(directory), [tree, photo and str(photo)])
                for directory, (tree, photo) in self._photos.items()]

    @classmethod
    def load(cls) -> "Jumps":
        """The memory of the last run, less the folders gone since."""
        jumps = cls()
        try:
            data = json.loads(_FILE.read_text())
            folders = data["folders"] if data.get("version") == 1 else {}
            rows = list(folders.items())
        except Exception:
            rows = []
        for directory, row in rows:
            try:
                tree, photo = row
                path = Path(directory)
                if path.is_absolute() and path.is_dir():
                    jumps.remember((path, bool(tree)), Path(photo) if photo else None)
            except (TypeError, ValueError):
                continue   # one bad row costs only itself
        jumps._saved = jumps._rows()
        return jumps

    def save(self) -> None:
        """Write the memory, unless places.json already holds it."""
        rows = self._rows()
        if rows == self._saved:
            return
        try:
            _FILE.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=str(_FILE.parent))
            with os.fdopen(fd, "w") as fh:
                json.dump({"version": 1, "folders": dict(rows)}, fh)
            os.replace(tmp, _FILE)
        except Exception:
            return
        self._saved = rows
