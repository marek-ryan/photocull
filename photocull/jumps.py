"""Where each folder was left: the photo last viewed in it and whether it
was opened with its subfolders, kept across runs in places.json, apart from
sessions.json, which only holds marks and only while `zm` keeps them. And,
for this run only, per panel the folder it left last, where '' goes back
to, and the window's jump list Ctrl+O / Ctrl+I walk."""

import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from . import paths

_FILE = paths.DATA / "places.json"

Spot = tuple[Path, bool]   # a folder, and whether it opens with its subfolders


class Jumps:
    CAP = 100      # same as the browsers' H / L history
    PHOTOS = 500   # folders whose last photo is kept

    def __init__(self) -> None:
        self._photos: dict[Path, tuple[bool, Path | None]] = {}   # oldest first
        self._saved: list = []   # the rows places.json holds
        self._previous: dict[int, Spot] = {}   # panel -> the folder it left last
        self.spots: list[Spot] = []   # the folders left, oldest first
        self.pos = 0                  # len(spots): at the end, past the newest
        self._refused: tuple[Spot, int] | None = None   # a step that did not open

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

    def left(self, slot: int, spot: Spot, record: bool) -> None:
        """Panel `slot` left `spot`: '' there goes back to it, and with
        `record` it goes on the jump list."""
        self._previous[slot] = spot
        if record:
            self._push(spot)

    def _push(self, spot: Spot) -> None:
        del self.spots[self.pos:]   # a visit after going back ends the way forward
        if spot in self.spots:
            self.spots.remove(spot)
        self.spots.append(spot)
        del self.spots[:-self.CAP]
        self.pos = len(self.spots)
        self._refused = None

    def step(self, here: Spot, step: int) -> Spot | None:
        """The nearest folder still there and readable before (-1) or after
        (1) `here`, None at the end. Mid-list it steps from here's own place
        in the list: another panel may have moved the position on. At the
        end a listed `here` is an older visit, so nothing is newer. Back
        from the end puts `here` on the list first, so forward comes back."""
        if step < 0 and self.pos == len(self.spots):
            self._push(here)
        refused, self._refused = self._refused, None
        if (refused == (here, self.pos) or here not in self.spots
                or self.pos == len(self.spots)):
            i = self.pos + step
        else:
            i = self.spots.index(here) + step
        while 0 <= i < len(self.spots):
            spot = self.spots[i]
            if spot != here and spot[0].is_dir() and os.access(spot[0], os.R_OK | os.X_OK):
                self.pos = i
                return spot
            i += step
        return None

    def refused(self, here: Spot) -> None:
        """The folder just stepped to would not open from `here`: the next
        step from here goes on past it."""
        self._refused = (here, self.pos)

    def previous(self, slot: int) -> Spot | None:
        """The folder panel `slot` left last, None when it left none."""
        return self._previous.get(slot)

    def rebind(self, sources: Iterable[int]) -> None:
        """Panel i now shows what panel sources[i] did, and goes back where
        that one went back to. Panels past the list have left no folder."""
        old = self._previous
        self._previous = {slot: old[src] for slot, src in enumerate(sources) if src in old}

    def clear(self) -> None:
        """Forget every way back, '' and the jump list. The photos stay."""
        self._previous.clear()
        self.spots.clear()
        self.pos = 0
        self._refused = None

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
