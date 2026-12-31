import bisect
import os
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path

from send2trash import send2trash

from . import exif, media, settings
from .paths import per_folder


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


SUPPORTED_EXTS = media.PHOTO_EXTS | media.VIDEO_EXTS


def listed_name(name: str) -> bool:
    """Whether the app lists a file of this name: a photo, or a video unless
    videos are hidden."""
    return media.is_photo_name(name) or (settings.show_videos and media.is_video_name(name))


def name_taken(path: Path, target: Path) -> bool:
    """Whether another file holds `target`. A name that differs from the
    file's own only in case is the file itself on a case-blind card (exFAT,
    FAT), so taking it writes over nothing."""
    if not os.path.lexists(target):
        return False
    try:
        return not (path.parent == target.parent
                    and path.name.casefold() == target.name.casefold()
                    and os.path.samefile(path, target))
    except OSError:
        return True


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


def _rel_parts(path: Path, root: Path) -> tuple[tuple[str, ...], str]:
    """(folder below root, name). A folder's own photos sort before its
    subfolders', so none of them splits around a subfolder's name."""
    try:
        folder = path.parent.relative_to(root).parts
    except ValueError:
        folder = ()
    return tuple(part.lower() for part in folder), path.name.lower()


def _key_fn(key: SortKey, root: Path):
    """Sort keys carry their own direction — no reverse= anywhere, so the
    status label and the actual order cannot drift apart. Names compare by
    the path below the root, so each folder of a tree stays together."""
    if key is SortKey.NAME:
        return lambda p: _rel_parts(p, root)
    if key is SortKey.SIZE:
        return lambda p: (-_size(p), _rel_parts(p, root))
    sign = 1 if key is SortKey.DATE_OLDEST else -1
    if settings.date_source != "capture":
        return lambda p: (0, sign * _mtime(p), _rel_parts(p, root))

    # Files with a capture time always precede files without, either direction —
    # after a card copy every mtime is the copy time, so interleaving is noise.
    def key_fn(p: Path):
        s = exif.stamp(p)
        if s is None:
            return (1, sign * _mtime(p), _rel_parts(p, root))
        return (0, sign * s, _rel_parts(p, root))

    return key_fn


def _by_folder(key_fn, paths: list[Path]):
    """`key_fn` with each folder's photos kept together, the folders in the
    order their first photo would come."""
    keys = {p: key_fn(p) for p in paths}
    first = {}
    for path, k in keys.items():
        if path.parent not in first or k < first[path.parent]:
            first[path.parent] = k
    return lambda p: (first[p.parent], keys[p])


def _insert_banded(target: list[Path], paths, key_fn) -> None:
    """Put `paths` into `target`, which is kept in folder bands. A photo joins
    its folder's band at its sort place; a new folder's photos come as a band
    of their own, before the first band whose top photo sorts after theirs.
    Bands already listed stay where they are."""
    for folder, group in per_folder(paths).items():
        at = [i for i, p in enumerate(target) if p.parent == folder]
        if at:
            hi = at[-1] + 1
            for path in group:
                bisect.insort(target, path, at[0], hi, key=key_fn)
                hi += 1
            continue
        group.sort(key=key_fn)
        top = key_fn(group[0])
        starts = (i for i, p in enumerate(target) if i == 0 or target[i - 1].parent != p.parent)
        i = next((i for i in starts if key_fn(target[i]) > top), len(target))
        target[i:i] = group


def _walk(directory: Path, recursive: bool):
    """(folder, file names) for `directory`, and with `recursive` for every
    folder below it. Symlinked folders are not followed, so a link back up
    the tree can't loop. An unreadable folder is skipped, not a failure."""
    for root, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if settings.visible(Path(d))]
        yield Path(root), files
        if not recursive:
            break


def _images(directory: Path, recursive: bool):
    for root, files in _walk(directory, recursive):
        for name in files:
            path = root / name
            if listed_name(name) and settings.visible(path) and path.is_file():
                yield path


def list_images(directory: Path, recursive: bool = False) -> list[Path]:
    """Photos and videos in `directory`, and with `recursive` in every folder
    below it."""
    return list(_images(directory, recursive))


def has_images(directory: Path, recursive: bool = False) -> bool:
    """Whether `list_images` finds any, stopping at the first one."""
    return next(_images(directory, recursive), None) is not None


def list_folders(directory: Path, recursive: bool = False) -> list[Path]:
    """The folders `list_images` looks in, the ones with no photos too."""
    return [root for root, _ in _walk(directory, recursive)]


def in_tree(path: Path, root: Path) -> bool:
    """Whether a recursive walk of `root` looks in the folder `path` sits in:
    one below it through no hidden or symlinked folder."""
    folder = path.parent
    if not folder.is_relative_to(root):
        return False
    while folder != root:
        if folder.is_symlink() or not settings.visible(folder):
            return False
        folder = folder.parent
    return True


@dataclass
class AppState:
    directory: Path
    images: list[Path]
    marks: dict[Path, Mark] = field(default_factory=dict)       # DELETE only
    selections: dict[Path, Mark] = field(default_factory=dict)  # SELECT_A/B/C only
    sort_key: SortKey = DEFAULT_SORT
    recursive: bool = False                       # subfolders listed too
    focus_mark: Mark | None = None                # selection currently isolated
    focus_run: bool = False                       # or a run of lookalikes
    full_images: list[Path] | None = None         # whole list, stashed while focused
    shared: bool = False                          # marks shared with a tree or subfolder beside it

    @classmethod
    def from_directory(cls, path: Path, recursive: bool = False) -> "AppState":
        state = cls(directory=path, images=list_images(path, recursive), recursive=recursive)
        state.sort(DEFAULT_SORT)
        return state

    @classmethod
    def from_files(cls, files: list[Path]) -> "AppState":
        valid = [
            f for f in files if listed_name(f.name) and settings.visible(f)
        ]
        directory = valid[0].parent if valid else Path.cwd()
        state = cls(directory=directory, images=valid)
        state.sort(DEFAULT_SORT)
        return state

    def sort(self, key: SortKey) -> None:
        self.sort_key = key
        if key in (SortKey.DATE_OLDEST, SortKey.DATE_NEWEST) and settings.date_source == "capture":
            exif.load_dir(self.full_images or self.images)
        key_fn = _key_fn(key, self.directory)
        if self.recursive and settings.grouping(True) == "folder":
            key_fn = _by_folder(key_fn, self.full_images or self.images)
        self.images.sort(key=key_fn)
        if self.full_images is not None:
            self.full_images.sort(key=key_fn)

    def rel(self, path: Path) -> str:
        """`path` below the open folder, posix style. A top-level photo is its
        bare name, so flat and tree records of one file line up."""
        try:
            return path.relative_to(self.directory).as_posix()
        except ValueError:
            return path.name

    def owned(self, flags: dict) -> list:
        """The (path, mark) entries of `flags` for photos this open lists.
        Marks shared with another open hold its photos too."""
        if not self.shared:
            return list(flags.items())
        mine = set(self.full_images if self.full_images is not None else self.images)
        return [(p, m) for p, m in flags.items() if p in mine]

    def marked(self) -> list[Path]:
        return [p for p, m in self.owned(self.marks) if m == Mark.DELETE]

    def lists(self, path: Path) -> bool:
        """Whether a fresh listing of this open would hold `path`."""
        root = self.directory
        return in_tree(path, root) if self.recursive else path.parent == root

    def add_images(self, paths) -> list[Path]:
        """Slot new paths in at their sort place, leaving the rest where they
        are. While focused they wait in the full list. Returns the files whose
        shot time the new ones changed, after sorting all again for them."""
        target = self.full_images if self.full_images is not None else self.images
        if (self.sort_key in (SortKey.DATE_OLDEST, SortKey.DATE_NEWEST)
                and settings.date_source == "capture"):
            moved = exif.load_dir(target + list(paths))
            if moved:
                target.extend(paths)
                self.sort(self.sort_key)
                return moved
        key_fn = _key_fn(self.sort_key, self.directory)
        if self.recursive and settings.grouping(True) == "folder":
            _insert_banded(target, paths, key_fn)
            return []
        for path in paths:
            bisect.insort(target, path, key=key_fn)
        return []

    def remove_images(self, paths, keep=()) -> None:
        """Drop paths from the visible list and the stashed full list, and
        their flags but for those in `keep`, which an open sharing them lists."""
        gone = set(paths)
        self.images = [p for p in self.images if p not in gone]
        if self.full_images is not None:
            self.full_images = [p for p in self.full_images if p not in gone]
        for path in gone.difference(keep):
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
        return len(self.marked())

    def toggle_select(self, path: Path, mark: Mark) -> None:
        """Toggle a selection mark. One image can only be in one selection."""
        if self.selections.get(path) == mark:
            self.selections.pop(path)
        else:
            self.selections[path] = mark

    def get_selection(self, mark: Mark) -> list[Path]:
        return [p for p, m in self.owned(self.selections) if m == mark]

    def drag_set(self, path: Path, alone: bool = False) -> list[Path]:
        """What a drag from this photo carries: the whole selection it is in,
        in display order, or the photo by itself."""
        mark = None if alone else self.selections.get(path)
        if mark is None:
            return [path]
        shown = self.full_images if self.full_images is not None else self.images
        return [p for p in shown if self.selections.get(p) is mark]

    def active_selections(self) -> list[Mark]:
        seen = {m for _, m in self.owned(self.selections)}
        return [m for m in (Mark.SELECT_A, Mark.SELECT_B, Mark.SELECT_C) if m in seen]

    def selection_count(self, mark: Mark) -> int:
        return len(self.get_selection(mark))

    def select_all(self, mark: Mark) -> None:
        for path in self.images:
            self.selections[path] = mark

    def all_selected(self, mark: Mark) -> bool:
        return bool(self.images) and all(
            self.selections.get(p) == mark for p in self.images
        )

    def clear_selection(self, mark: Mark) -> None:
        for path in self.get_selection(mark):
            del self.selections[path]

    def clear_all_selections(self) -> None:
        for path, _ in self.owned(self.selections):
            del self.selections[path]

    def unshare(self) -> None:
        """Keep only this open's own entries, in dicts of its own."""
        if self.shared:
            self.marks = dict(self.owned(self.marks))
            self.selections = dict(self.owned(self.selections))
            self.shared = False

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
        to_delete = set(self.marked())
        failed = trash(to_delete)
        ok = to_delete - set(failed)
        self.remove_images(ok)
        return len(ok), failed
