"""Undo/redo for file operations.

Move, copy, rotate and rename are reversible and go on the stack. Trash is not —
send2trash offers no restore — so trashing clears the history instead of
pretending it can be undone.
"""

import shutil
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


@dataclass
class OpRecord:
    kind: str                       # "move" | "copy" | "rotate" | "rename"
    items: list[Item] = field(default_factory=list)
    dest: Path | None = None
    mark: Mark | None = None
    marked: set = field(default_factory=set)   # paths that carried a delete mark
    degrees: int = 0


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
