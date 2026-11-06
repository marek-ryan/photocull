import bisect
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path

from send2trash import send2trash

from . import exif, settings


def trash(paths) -> list[Path]:
    """Send files to the trash and return the ones that could not be trashed.
    A file already gone is not a failure; a whole directory that disappeared
    (card pulled, unmounted) very much is."""
    failed = []
    for path in paths:
        try:
            send2trash(str(path))
        except Exception:
            if path.exists() or not path.parent.is_dir():
                failed.append(path)
    return failed


SUPPORTED_EXTS = {
    ".jpg", ".jpeg", ".png", ".tiff", ".tif",
    ".webp", ".bmp", ".heic", ".heif",
}


class Mark(Enum):
    DELETE   = auto()
    SELECT_A = auto()
    SELECT_B = auto()
    SELECT_C = auto()


_SELECT_MARKS = frozenset({Mark.SELECT_A, Mark.SELECT_B, Mark.SELECT_C})


class SortKey(Enum):
    NAME = "name"
    DATE_NEWEST = "date_newest"
    DATE_OLDEST = "date_oldest"
    SIZE = "size"

    def label(self) -> str:
        src = "shot" if settings.date_source == "capture" else "file"
        return {
            SortKey.NAME: "name",
            SortKey.DATE_NEWEST: f"{src} new→old",
            SortKey.DATE_OLDEST: f"{src} old→new",
            SortKey.SIZE: "size↓",
        }[self]

    def next(self) -> "SortKey":
        keys = list(SortKey)
        return keys[(keys.index(self) + 1) % len(keys)]


DEFAULT_SORT = SortKey.DATE_NEWEST


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _key_fn(key: SortKey):
    """Sort keys carry their own direction — no reverse= anywhere, so the
    status label and the actual order cannot drift apart."""
    if key is SortKey.NAME:
        return lambda p: p.name.lower()
    if key is SortKey.SIZE:
        return lambda p: (-_size(p), p.name.lower())
    sign = 1 if key is SortKey.DATE_OLDEST else -1
    if settings.date_source != "capture":
        return lambda p: (0, sign * _mtime(p), p.name.lower())

    # Files with a capture time always precede files without, either direction —
    # after a card copy every mtime is the copy time, so interleaving is noise.
    def key_fn(p: Path):
        s = exif.stamp(p)
        if s is None:
            return (1, sign * _mtime(p), p.name.lower())
        return (0, sign * s, p.name.lower())

    return key_fn


@dataclass
class AppState:
    directory: Path
    images: list[Path]
    marks: dict[Path, Mark] = field(default_factory=dict)       # DELETE only
    selections: dict[Path, Mark] = field(default_factory=dict)  # SELECT_A/B/C only
    sort_key: SortKey = DEFAULT_SORT
    focus_mark: Mark | None = None                # selection currently isolated
    focus_run: bool = False                       # or a run of lookalikes
    full_images: list[Path] | None = None         # whole list, stashed while focused

    @classmethod
    def from_directory(cls, path: Path) -> "AppState":
        try:
            entries = list(path.iterdir())
        except OSError:
            entries = []   # unreadable or vanished — an empty list, never a crash
        images = [
            p for p in entries
            if p.is_file()
            and p.suffix.lower() in SUPPORTED_EXTS
            and (settings.show_hidden or not settings.is_hidden(p))
        ]
        state = cls(directory=path, images=images)
        state.sort(DEFAULT_SORT)
        return state

    @classmethod
    def from_files(cls, files: list[Path]) -> "AppState":
        valid = [
            f for f in files
            if f.suffix.lower() in SUPPORTED_EXTS
            and (settings.show_hidden or not settings.is_hidden(f))
        ]
        directory = valid[0].parent if valid else Path.cwd()
        state = cls(directory=directory, images=valid)
        state.sort(DEFAULT_SORT)
        return state

    def sort(self, key: SortKey) -> None:
        self.sort_key = key
        if key in (SortKey.DATE_OLDEST, SortKey.DATE_NEWEST) and settings.date_source == "capture":
            exif.load_dir(self.directory, self.full_images or self.images)
        key_fn = _key_fn(key)
        self.images.sort(key=key_fn)
        if self.full_images is not None:
            self.full_images.sort(key=key_fn)

    def add_images(self, paths) -> None:
        """Slot new paths in at their sort place, leaving the rest where they
        are. While focused they wait in the full list."""
        target = self.full_images if self.full_images is not None else self.images
        if (self.sort_key in (SortKey.DATE_OLDEST, SortKey.DATE_NEWEST)
                and settings.date_source == "capture"):
            exif.load_dir(self.directory, target + list(paths))
        key_fn = _key_fn(self.sort_key)
        for path in paths:
            bisect.insort(target, path, key=key_fn)

    def remove_images(self, paths) -> None:
        """Drop paths from the visible list and the stashed full list."""
        gone = set(paths)
        self.images = [p for p in self.images if p not in gone]
        if self.full_images is not None:
            self.full_images = [p for p in self.full_images if p not in gone]
        for path in gone:
            self.marks.pop(path, None)
            self.selections.pop(path, None)

    def toggle_delete(self, path: Path) -> None:
        if self.marks.get(path) == Mark.DELETE:
            self.marks.pop(path)
        else:
            self.marks[path] = Mark.DELETE

    def unmark(self, path: Path) -> None:
        self.marks.pop(path, None)

    def is_delete(self, path: Path) -> bool:
        return self.marks.get(path) == Mark.DELETE

    def delete_count(self) -> int:
        return sum(1 for m in self.marks.values() if m == Mark.DELETE)

    def toggle_select(self, path: Path, mark: Mark) -> None:
        """Toggle a selection mark. One image can only be in one selection."""
        if self.selections.get(path) == mark:
            self.selections.pop(path)
        else:
            self.selections[path] = mark

    def get_selection(self, mark: Mark) -> list[Path]:
        return [p for p, m in self.selections.items() if m == mark]

    def drag_set(self, path: Path, alone: bool = False) -> list[Path]:
        """What a drag from this photo carries: the whole selection it is in,
        in display order, or the photo by itself."""
        mark = None if alone else self.selections.get(path)
        if mark is None:
            return [path]
        shown = self.full_images if self.full_images is not None else self.images
        return [p for p in shown if self.selections.get(p) is mark]

    def active_selections(self) -> list[Mark]:
        seen = set(self.selections.values())
        return [m for m in (Mark.SELECT_A, Mark.SELECT_B, Mark.SELECT_C) if m in seen]

    def selection_count(self, mark: Mark) -> int:
        return sum(1 for m in self.selections.values() if m == mark)

    def select_all(self, mark: Mark) -> None:
        for path in self.images:
            self.selections[path] = mark

    def all_selected(self, mark: Mark) -> bool:
        return bool(self.images) and all(
            self.selections.get(p) == mark for p in self.images
        )

    def clear_selection(self, mark: Mark) -> None:
        self.selections = {p: m for p, m in self.selections.items() if m != mark}

    def clear_all_selections(self) -> None:
        self.selections.clear()

    @property
    def focused(self) -> bool:
        return self.focus_mark is not None or self.focus_run

    def enter_focus(self, mark: Mark) -> None:
        """Restrict images to one selection, stashing the full list."""
        if self.full_images is None:
            self.full_images = list(self.images)
        self.focus_mark = mark
        self.focus_run = False
        self.images = [p for p in self.full_images if self.selections.get(p) == mark]

    def enter_run(self, run: list[Path]) -> None:
        """Restrict images to one run of lookalikes, stashing the full list."""
        if self.full_images is None:
            self.full_images = list(self.images)
        self.focus_mark = None
        self.focus_run = True
        keep = set(run)
        self.images = [p for p in self.full_images if p in keep]

    def exit_focus(self) -> None:
        if self.full_images is not None:
            self.images = self.full_images
            self.full_images = None
        self.focus_mark = None
        self.focus_run = False

    def execute_delete(self) -> tuple[int, list]:
        """Returns (trashed, failed). Files that could not be trashed keep both
        their mark and their place in the list — a read-only card or a mount
        with no trash must not look like a successful cull."""
        to_delete = {p for p, m in self.marks.items() if m == Mark.DELETE}
        failed = trash(to_delete)
        ok = to_delete - set(failed)
        self.remove_images(ok)
        self.marks = {p: Mark.DELETE for p in failed}
        return len(ok), failed
