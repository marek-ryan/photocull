from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path

from send2trash import send2trash

SUPPORTED_EXTS = {
    ".jpg", ".jpeg", ".png", ".tiff", ".tif",
    ".webp", ".bmp", ".heic", ".heif",
}


class Mark(Enum):
    DELETE = auto()


class SortKey(Enum):
    NAME = "name"
    DATE_NEWEST = "date_newest"
    DATE_OLDEST = "date_oldest"
    SIZE = "size"

    def label(self) -> str:
        return {
            SortKey.NAME: "name",
            SortKey.DATE_NEWEST: "new→old",
            SortKey.DATE_OLDEST: "old→new",
            SortKey.SIZE: "size↓",
        }[self]

    def next(self) -> "SortKey":
        keys = list(SortKey)
        return keys[(keys.index(self) + 1) % len(keys)]


@dataclass
class AppState:
    directory: Path
    images: list[Path]
    marks: dict[Path, Mark] = field(default_factory=dict)
    sort_key: SortKey = field(default_factory=lambda: SortKey.DATE_OLDEST)

    @classmethod
    def from_directory(cls, path: Path) -> "AppState":
        images = sorted(
            (p for p in path.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        return cls(directory=path, images=images, sort_key=SortKey.DATE_OLDEST)

    @classmethod
    def from_files(cls, files: list[Path]) -> "AppState":
        valid = sorted(
            (f for f in files if f.suffix.lower() in SUPPORTED_EXTS),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        directory = valid[0].parent if valid else Path.cwd()
        return cls(directory=directory, images=valid, sort_key=SortKey.DATE_OLDEST)

    def sort(self, key: SortKey) -> None:
        self.sort_key = key
        if key == SortKey.NAME:
            self.images.sort(key=lambda p: p.name.lower())
        elif key == SortKey.DATE_NEWEST:
            self.images.sort(key=lambda p: p.stat().st_mtime)
        elif key == SortKey.DATE_OLDEST:
            self.images.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        elif key == SortKey.SIZE:
            self.images.sort(key=lambda p: p.stat().st_size, reverse=True)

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

    def execute_delete(self) -> int:
        to_delete = {p for p, m in self.marks.items() if m == Mark.DELETE}
        deleted = 0
        for path in to_delete:
            try:
                send2trash(str(path))
                deleted += 1
            except Exception:
                pass
        self.images = [p for p in self.images if p not in to_delete]
        self.marks = {}
        return deleted
