"""
Fuzzy finder over the folders and images below a root: a walk on a worker
thread fills an index, and a search ranks it fzf style as the query grows.
"""
import heapq
import os
import re
import shutil
import subprocess
import threading
import time
from collections import OrderedDict, deque
from functools import cache
from pathlib import Path
from typing import NamedTuple

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal

from .state import SUPPORTED_EXTS

SKIP = ("node_modules", "__pycache__")
KERNEL = ("proc", "sys", "dev", "run")   # skipped in a find from /
TOP = 200
_RERANK = 1000      # matches fully scored when there are more than this
_CHUNK = 2000
_CHUNK_SECS = 0.05
_CACHED = 4


# ── walks ─────────────────────────────────────────────────────────────────────

@cache
def _fd() -> str | None:
    """fd 9+ marks folders with a trailing slash; older ones can't tell them from files."""
    exe = shutil.which("fd") or shutil.which("fdfind")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True,
                             timeout=5, check=False).stdout
        return exe if int(out.split()[1].split(".")[0]) >= 9 else None
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def _is_image(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in SUPPORTED_EXTS


def _chunks(items, cancel: threading.Event):
    batch, last = [], time.monotonic()
    for item in items:
        if cancel.is_set():
            return
        batch.append(item)
        if len(batch) >= _CHUNK or time.monotonic() - last > _CHUNK_SECS:
            yield batch
            batch, last = [], time.monotonic()
    if batch and not cancel.is_set():
        yield batch


def fd_command(root: Path, hidden: bool) -> list[str]:
    cmd = [_fd(), "-I", "-a", "-t", "d", "-t", "f"]
    for name in SKIP:
        cmd += ["-E", name]
    if root == Path("/"):
        for name in KERNEL:
            cmd += ["-E", f"/{name}"]   # a leading slash ties the glob to the root
    if hidden:
        cmd.append("-H")
    return cmd + [".", str(root)]


def walk_fd(root: Path, hidden: bool, cancel: threading.Event):
    root = root.resolve()   # fd -a prints real paths, so a symlinked root would match none
    prefix = str(root).rstrip("/") + "/"
    proc = subprocess.Popen(fd_command(root, hidden), stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, errors="surrogateescape")

    def entries():
        for line in proc.stdout:
            if cancel.is_set():
                return
            line = line.rstrip("\n")
            if not line.startswith(prefix):
                continue
            if line.endswith("/"):
                yield line[len(prefix):-1], True
            elif _is_image(line):
                yield line[len(prefix):], False

    try:
        yield from _chunks(entries(), cancel)
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()


def walk_python(root: Path, hidden: bool, cancel: threading.Event):
    """Breadth first, so the shallow hits show up first. Never follows symlinks."""
    def entries():
        todo = deque([(str(root), "")])
        while todo and not cancel.is_set():
            top, rel = todo.popleft()
            try:
                with os.scandir(top) as it:
                    found = list(it)
            except OSError:
                continue
            skip = KERNEL if top == "/" else ()
            for e in found:
                name = e.name
                if (not hidden and name.startswith(".")) or name in skip:
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        if name not in SKIP:
                            yield rel + name, True
                            todo.append((e.path, rel + name + "/"))
                    elif _is_image(name) and e.is_file(follow_symlinks=False):
                        yield rel + name, False
                except OSError:
                    pass

    yield from _chunks(entries(), cancel)


def walk(root: Path, hidden: bool, cancel: threading.Event):
    """Batches of (path relative to root, is_dir), folders and images only."""
    return walk_fd(root, hidden, cancel) if _fd() else walk_python(root, hidden, cancel)


# ── index and search ──────────────────────────────────────────────────────────

class Index:
    """What a walk found so far. Grows until complete."""

    def __init__(self, root: Path, hidden: bool):
        self.root = root
        self.hidden = hidden
        self.complete = False
        self.paths: list[str] = []
        self.lows: list[str] = []
        self.bases: list[int] = []   # where the last segment starts
        self.names: list[str] = []   # last segment, lowercase
        self.lens: list[int] = []
        self.dirs: list[bool] = []

    def __len__(self) -> int:
        return len(self.paths)

    def extend(self, items) -> None:
        for path, is_dir in items:
            low = path.lower()
            if len(low) != len(path):   # a few letters lowercase to two
                low = "".join(c.lower() if len(c.lower()) == 1 else c for c in path)
            self.paths.append(path)
            self.lows.append(low)
            base = path.rfind("/") + 1
            self.bases.append(base)
            self.names.append(low[base:])
            self.lens.append(len(path))
            self.dirs.append(is_dir)


class Hit(NamedTuple):
    path: str                  # relative to the root
    is_dir: bool
    marks: tuple[int, ...]     # matched character positions


_MATCH, _GAP_START, _GAP_EXT = 16, -3, -1
_SEGMENT, _WORD, _CAMEL, _RUN = 9, 8, 7, 4
_BASENAME = 16


def _bonus(text: str, i: int) -> int:
    if i == 0 or text[i - 1] == "/":
        return _SEGMENT
    prev, c = text[i - 1], text[i]
    if not prev.isalnum():
        return _WORD
    if (prev.islower() and c.isupper()) or (c.isdigit() and not prev.isdigit()):
        return _CAMEL
    return 0


def _score(text: str, marks) -> int:
    """fzf's: a gap costs, segment and word starts pay, a run keeps its start's bonus."""
    score, run, prev = 0, 0, -2
    for k, i in enumerate(marks):
        b = _bonus(text, i)
        if i == prev + 1:
            if b >= _WORD and b > run:
                run = b
            b = max(b, run, _RUN)
        else:
            if k:
                score += _GAP_START + (i - prev - 2) * _GAP_EXT
            run = b
        score += _MATCH + (2 * b if k == 0 else b)
        prev = i
    return score


def _greedy(query: str, find: str, j: int) -> tuple[int, ...] | None:
    marks = []
    for c in query:
        j = find.find(c, j)
        if j < 0:
            return None
        marks.append(j)
        j += 1
    return tuple(marks)


def _tight(query: str, find: str, start: int, end: int) -> tuple[int, ...]:
    """The latest start that still fits before end, then greedy from there."""
    for c in reversed(query):
        end = find.rfind(c, start, end)
    return _greedy(query, find, end)


def _align(query: str, find: str, text: str, base: int) -> tuple[int, tuple[int, ...]]:
    """
    Best of a few placements rather than fzf's full alignment, which costs
    too much in Python: the rightmost tight one, the first one inside the
    basename, and the last unbroken run of the whole query.
    """
    tries = [_tight(query, find, 0, len(find))]
    named = _greedy(query, find, base)
    if named and named[0] != tries[0][0]:
        tries.append(_tight(query, find, base, named[-1] + 1))
    run = find.rfind(query)
    if run >= 0 and all(run != t[0] for t in tries):
        tries.append(tuple(range(run, run + len(query))))
    score, marks = max((_score(text, t) + (_BASENAME if t[0] >= base else 0), t) for t in tries)
    return score, marks


def _pattern(query: str):
    return re.compile("".join(f"[^{e}]*+{e}" for e in map(re.escape, query))).match


class Search:
    """
    A query over an Index that may still be growing. A query that extends
    the last one narrows its matches, and earlier queries are kept so a
    backspace is free.
    """

    def __init__(self, index: Index, dirs_only: bool = False):
        self.index = index
        self.dirs_only = dirs_only
        self.query = ""
        self._matched = self._candidates(0)
        self._seen = len(index)
        self._earlier: dict[str, tuple[list[int], int]] = {}

    @property
    def count(self) -> int:
        return len(self._matched)

    def _candidates(self, start: int) -> list[int]:
        stop = len(self.index)
        if self.dirs_only:
            dirs = self.index.dirs
            return [i for i in range(start, stop) if dirs[i]]
        return list(range(start, stop))

    def _texts(self, query: str) -> list[str]:
        return self.index.paths if query != query.lower() else self.index.lows   # smart case

    def _filter(self, query: str, pool) -> list[int]:
        texts = self._texts(query)
        if len(query) == 1:
            return [i for i in pool if query in texts[i]]
        match = _pattern(query)
        return [i for i in pool if match(texts[i])]

    def set_query(self, query: str) -> None:
        if query == self.query:
            return
        self._earlier[self.query] = (self._matched, self._seen)
        if query in self._earlier:
            self._matched, self._seen = self._earlier[query]
        else:
            base = max((q for q in self._earlier if query.startswith(q)), key=len, default=None)
            pool, self._seen = (self._earlier[base] if base is not None
                                else (self._candidates(0), len(self.index)))
            self._matched = self._filter(query, pool)
        self.query = query
        # Only prefixes of the query can come back through backspace
        self._earlier = {q: v for q, v in self._earlier.items() if query.startswith(q)}
        self.sync()

    def sync(self) -> None:
        """Match what the walk added since the last call."""
        if self._seen == len(self.index):
            return
        fresh = self._candidates(self._seen)
        self._seen = len(self.index)
        # A new list: the old one may be held for a backspace
        self._matched = self._matched + (self._filter(self.query, fresh) if self.query else fresh)

    def top(self, n: int = TOP) -> list[Hit]:
        idx = self.index
        q = self.query
        if not q:
            best = heapq.nsmallest(n, self._matched, key=idx.lens.__getitem__)
            best.sort(key=lambda i: (idx.lens[i], idx.paths[i]))
            return [Hit(idx.paths[i], idx.dirs[i], ()) for i in best]
        texts = self._texts(q)
        pool = self._matched
        if len(pool) > _RERANK:
            pool = self._shortlist(q, texts)
        ranked = []
        for i in pool:
            score, marks = _align(q, texts[i], idx.paths[i], idx.bases[i])
            ranked.append((-score, idx.lens[i], idx.paths[i], i, marks))
        return [Hit(path, idx.dirs[i], marks)
                for _, _, path, i, marks in heapq.nsmallest(n, ranked)]

    def _shortlist(self, q: str, texts: list[str]) -> list[int]:
        """The few worth a full score: unbroken in the basename, then unbroken
        anywhere, then the rest, shortest first in each. Later tiers are only
        looked at when the earlier ones fall short."""
        names, lens, low = self.index.names, self.index.lens, q.lower()
        tiers = (
            lambda: [i for i in self._matched if low in names[i]],
            lambda: [i for i in self._matched if q in texts[i] and low not in names[i]],
            lambda: [i for i in self._matched if q not in texts[i] and low not in names[i]],
        )
        picked: list[int] = []
        for tier in tiers:
            got = tier()
            room = _RERANK - len(picked)
            picked += got if len(got) <= room else heapq.nsmallest(room, got, key=lens.__getitem__)
            if len(picked) >= _RERANK:
                break
        return picked


# ── background indexing ───────────────────────────────────────────────────────

_INDEXES: OrderedDict[tuple[Path, bool], Index] = OrderedDict()   # finished walks


class _Signals(QObject):
    batch = pyqtSignal(int, list)   # generation, [(path, is_dir)]
    done = pyqtSignal(int)


class _Walk(QRunnable):
    def __init__(self, gen: int, root: Path, hidden: bool,
                 cancel: threading.Event, signals: _Signals):
        super().__init__()
        self._gen = gen
        self._root = root
        self._hidden = hidden
        self._cancel = cancel
        self.signals = signals

    def run(self) -> None:
        try:
            for batch in walk(self._root, self._hidden, self._cancel):
                self.signals.batch.emit(self._gen, batch)
        except OSError:
            pass
        finally:
            self.signals.done.emit(self._gen)


class Finder(QObject):
    """
    Keeps one index current. A root walked before is served from its cached
    index at once and walked again behind it, so folders made since show up:
    the fresh index takes over once complete. Batches from a walk that was
    stopped or replaced carry an old generation and are dropped.
    """

    grew = pyqtSignal()
    finished = pyqtSignal()   # the index is complete, or a fresh one replaced it

    def __init__(self, parent=None):
        super().__init__(parent)
        self.index: Index | None = None
        self._fresh: Index | None = None   # the walk again behind a complete index
        self._gen = 0
        self._cancel = threading.Event()
        self._signals = _Signals()
        self._signals.batch.connect(self._on_batch)
        self._signals.done.connect(self._on_done)
        self._pool = QThreadPool()
        self._pool.setMaxThreadCount(1)

    @property
    def searching(self) -> bool:
        return self.index is not None and not self.index.complete

    def open(self, root: Path, hidden: bool) -> Index:
        """The index for root, as complete as it is; a walk of it is started
        unless one is running."""
        key = (root, hidden)
        if self.index is None or (self.index.root, self.index.hidden) != key:
            self.stop()
            if key in _INDEXES:
                _INDEXES.move_to_end(key)
                self.index = _INDEXES[key]
            else:
                self.index = Index(root, hidden)
                self._walk(self.index)
                return self.index
        if self.index.complete and self._fresh is None:
            self._fresh = Index(root, hidden)
            self._walk(self._fresh)
        return self.index

    def _walk(self, index: Index) -> None:
        self._cancel = threading.Event()
        self._pool.start(_Walk(self._gen, index.root, index.hidden, self._cancel, self._signals))

    def stop(self) -> None:
        self._cancel.set()
        self._gen += 1
        self.index = None
        self._fresh = None

    def wait(self, msecs: int = -1) -> bool:
        return self._pool.waitForDone(msecs)

    def _on_batch(self, gen: int, batch: list) -> None:
        if gen != self._gen or self.index is None:
            return
        if self._fresh is not None:
            self._fresh.extend(batch)   # out of sight until complete
        else:
            self.index.extend(batch)
            self.grew.emit()

    def _on_done(self, gen: int) -> None:
        if gen != self._gen or self.index is None:
            return
        if self._fresh is not None:
            self.index, self._fresh = self._fresh, None
        self.index.complete = True
        _INDEXES[(self.index.root, self.index.hidden)] = self.index
        _INDEXES.move_to_end((self.index.root, self.index.hidden))
        while len(_INDEXES) > _CACHED:
            _INDEXES.popitem(last=False)
        self.finished.emit()
