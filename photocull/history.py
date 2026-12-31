"""Undo/redo for file operations.

Move, copy, rotate, rename and trim are reversible and go on the stack. Trash is not —
send2trash offers no restore — so trashing clears the history instead of
pretending it can be undone.
"""

import os
import shutil
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal
from send2trash import send2trash

from .state import Mark, name_taken


@dataclass
class Item:
    src: Path
    dst: Path
    created: bool = True   # False when dst already existed and was overwritten
    made: tuple | None = None   # a trim: the clip's `identity`, kept up with the app's own edits


@dataclass
class OpRecord:
    kind: str                       # "move" | "copy" | "rotate" | "rename" | "trim"
    items: list[Item] = field(default_factory=list)
    dest: Path | None = None
    mark: Mark | None = None
    marked: set = field(default_factory=set)   # paths that carried a delete mark
    degrees: int = 0
    start_ms: int = 0   # a trim: item.src is the video, item.dst the clip cut from it
    end_ms: int = 0
    before: set | None = None   # a trim that changed its video's delete mark: the
                                # session keys of the folders that had it marked


_END = 1 << 16   # bytes


def identity(path: Path) -> tuple | None:
    """Tells a file from another that took its name: size, mtime and a hash of
    both ends. No inode, exFAT hands out new ones."""
    try:
        with open(path, "rb") as fh:
            st = os.fstat(fh.fileno())
            ends = zlib.crc32(fh.read(_END))
            fh.seek(max(0, st.st_size - _END))
            return st.st_size, st.st_mtime_ns, zlib.crc32(fh.read(_END), ends)
    except OSError:
        return None


class History:
    MAX = 5

    def __init__(self):
        self._undo: list[OpRecord] = []
        self._redo: list[OpRecord] = []

    def push(self, record: OpRecord) -> None:
        self._undo.append(record)
        del self._undo[:-self.MAX]
        self._redo.clear()

    def push_redo(self, record: OpRecord) -> None:
        self._redo.append(record)
        del self._redo[:-self.MAX]

    def push_undo(self, record: OpRecord) -> None:
        self._undo.append(record)
        del self._undo[:-self.MAX]

    def peek_undo(self) -> OpRecord | None:
        return self._undo[-1] if self._undo else None

    def peek_redo(self) -> OpRecord | None:
        return self._redo[-1] if self._redo else None

    def pop_undo(self) -> OpRecord | None:
        return self._undo.pop() if self._undo else None

    def pop_redo(self) -> OpRecord | None:
        return self._redo.pop() if self._redo else None

    def _clips(self, path: Path) -> list[Item]:
        return [it for rec in self._undo if rec.kind == "trim" for it in rec.items if it.dst == path]

    def moved(self, old: Path, new: Path) -> None:
        """The app renamed or moved `old`. A trim to undo goes along with its
        clip, whose mtime another drive may have rounded."""
        for it in self._clips(old):
            now = identity(new)
            if now and it.made and now[::2] == it.made[::2]:
                it.dst, it.made = new, now

    def rewrote(self, path: Path, was: tuple | None) -> None:
        """The app turned `path`, whose `identity` was `was`."""
        for it in self._clips(path):
            if was and it.made == was:
                it.made = identity(path)

    def recut(self, old: Path, new: Path) -> None:
        """A redone trim got the name `new`, not `old`. What is to redo after it
        follows, and a later clip that was called `new` trades names with it."""
        names = {old: new, new: old}
        for rec in self._redo:
            for it in rec.items:
                it.src, it.dst = names.get(it.src, it.src), names.get(it.dst, it.dst)
            rec.marked = {names.get(p, p) for p in rec.marked}

    def clear_redo(self) -> None:
        self._redo.clear()

    def clear(self) -> None:
        self._undo.clear()
        self._redo.clear()


class _HistorySignals(QObject):
    done = pyqtSignal(list, list)   # ok items, [(item, reason)]


_POOL: QThreadPool | None = None


def pool() -> QThreadPool:
    """Own pool — a queued undo behind a large move would otherwise look dead."""
    global _POOL
    if _POOL is None:
        _POOL = QThreadPool()
        _POOL.setMaxThreadCount(1)
    return _POOL


class HistoryWorker(QRunnable):
    """Replays file moves. Never overwrites: a taken name is skipped, reported
    and left for the user rather than silently clobbered. A folder that took
    the file's name since is never moved or trashed in its place."""

    def __init__(self, pairs: list[tuple[Item, Path, Path]], op: str):
        super().__init__()
        self.signals = _HistorySignals()
        self._pairs = pairs
        self._op = op   # "move" | "copy" | "trash"

    def run(self) -> None:
        ok, failed = [], []
        for item, frm, to in self._pairs:
            try:
                if self._op == "trash":
                    if not item.created:
                        failed.append((item, "already existed here"))
                        continue
                    if not frm.is_file():
                        failed.append((item, "source is gone"))
                        continue
                    if item.made is not None and identity(frm) != item.made:
                        failed.append((item, "another file has that name now"))
                        continue
                    send2trash(str(frm))
                    ok.append(item)
                    continue
                if not frm.is_file():
                    failed.append((item, "source is gone"))
                    continue
                if name_taken(frm, to):
                    failed.append((item, "name already taken"))
                    continue
                to.parent.mkdir(parents=True, exist_ok=True)
                if self._op == "move":
                    shutil.move(str(frm), str(to))
                else:
                    shutil.copy2(str(frm), str(to))
                ok.append(item)
            except Exception as exc:
                failed.append((item, str(exc) or "failed"))
        self.signals.done.emit(ok, failed)
