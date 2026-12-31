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
import unicodedata
from collections import OrderedDict, deque
from functools import cache
from pathlib import Path
from typing import NamedTuple

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal

from . import settings
from .state import listed_name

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
            elif listed_name(line):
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
                    elif listed_name(name) and e.is_file(follow_symlinks=False):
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
        self.videos = settings.show_videos   # listed_name goes by it as the walk runs
        self.complete = False
        self.paths: list[str] = []
        self.lows: list[str] = []
        self.folds: list[str] = []   # accents dropped, case kept, for a case-sensitive term
        self.bases: list[int] = []   # where the last segment starts
        self.names: list[str] = []   # last segment, lowercase
        self.lens: list[int] = []
        self.dirs: list[bool] = []

    @property
    def key(self) -> tuple[Path, bool, bool]:
        return self.root, self.hidden, self.videos

    def __len__(self) -> int:
        return len(self.paths)

    def extend(self, items) -> None:
        for path, is_dir in items:
            folded = path if path.isascii() else _fold(path)
            low = folded.lower()
            if len(low) != len(path):   # a few letters lowercase to two
                low = "".join(c.lower() if len(c.lower()) == 1 else c for c in folded)
            self.paths.append(path)
            self.folds.append(folded)
            self.lows.append(low)
            base = path.rfind("/") + 1
            self.bases.append(base)
            self.names.append(low[base:])
            self.lens.append(len(path))
            self.dirs.append(is_dir)


@cache
def _plain(c: str) -> str:
    """A letter without its accents, as fzf matches Latin letters: é as e, š as s."""
    parts = unicodedata.normalize("NFD", c)
    return parts[0] if len(parts) > 1 and all(map(unicodedata.combining, parts[1:])) else c


def _fold(text: str) -> str:
    """Letter for letter, so the matched positions hold in the path as written."""
    return "".join(map(_plain, text))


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


class _Term(NamedTuple):
    text: str
    kind: str = "fuzzy"   # or exact, boundary, prefix, suffix, whole
    inv: bool = False

    @property
    def case(self) -> bool:
        """Smart case: an upper-case letter makes the term case-sensitive."""
        return self.text != self.text.lower()


def _term(token: str) -> _Term:
    """fzf's markers: !inverse, 'exact ('word' at word edges; !'x is fuzzy
    again), ^prefix and suffix$. A lone $ is a letter."""
    if not token.isascii():
        token = _fold(token)
    inv = token.startswith("!")
    if inv:
        token = token[1:]
    kind = "exact" if inv else "fuzzy"
    if len(token) > 2 and token[0] == token[-1] == "'" and not inv:
        kind, token = "boundary", token[1:-1]
    elif token.startswith("'"):
        kind, token = ("fuzzy" if inv else "exact"), token[1:]
    elif token.startswith("^"):
        kind, token = "prefix", token[1:]
    if len(token) > 1 and token.endswith("$") and kind != "boundary":
        kind, token = ("whole" if kind == "prefix" else "suffix"), token[:-1]
    return _Term(token, kind, inv)


def _parse(query: str) -> list[list[_Term]]:
    """
    fzf's extended search: terms split on spaces must all match, and a lone
    | joins its neighbors into alternatives. 'exact, ^prefix, suffix$,
    ^whole$ and !inverse; a backslash keeps a space inside a term. A term
    left empty by its markers matches everything.
    """
    groups: list[list[_Term]] = []
    join = False
    for token in query.replace("\\ ", "\0").split(" "):
        if token == "|" and groups and not join:   # a second bar is a letter, as in fzf
            join = True
            continue
        term = _term(token.replace("\0", " "))
        if term.text:
            if join:
                groups[-1].append(term)
            else:
                groups.append([term])
            join = False
    return groups


def _check(term: _Term):
    """A quick check of one text against the term, for the filter."""
    t, kind = term.text, term.kind
    if kind == "fuzzy" and len(t) > 1:
        test = _pattern(t)
    elif kind in ("fuzzy", "exact"):
        test = lambda s: t in s
    elif kind == "boundary":
        test = _edges(t).search
    elif kind == "prefix":
        test = lambda s: s.startswith(t)
    elif kind == "suffix":
        test = lambda s: s.endswith(t)
    else:
        test = t.__eq__
    return (lambda s: not test(s)) if term.inv else test


@cache
def _edges(t: str):
    """t with no letter or digit right before or after it."""
    return re.compile(rf"(?<![^\W_]){re.escape(t)}(?![^\W_])")


def _run(text: str, start: int, size: int, base: int) -> tuple[int, tuple[int, ...]]:
    marks = tuple(range(start, start + size))
    return _score(text, marks) + (_BASENAME if start >= base else 0), marks


def _starts(term: _Term, find: str) -> list[int]:
    """Where the unbroken run of a term other than a fuzzy one sits in find."""
    t = term.text
    if term.kind == "exact":
        found, j = [], find.find(t)
        while j >= 0:
            found.append(j)
            j = find.find(t, j + 1)
        return found
    if term.kind == "boundary":
        return [m.start() for m in _edges(t).finditer(find)]
    if term.kind == "suffix":
        return [len(find) - len(t)] if find.endswith(t) else []
    hit = find == t if term.kind == "whole" else find.startswith(t)
    return [0] if hit else []


def _place(term: _Term, find: str, text: str, base: int):
    """Score and marks of the term's best match in find, None without one."""
    if term.kind == "fuzzy":
        return _align(term.text, find, text, base) if _greedy(term.text, find, 0) else None
    return max((_run(text, j, len(term.text), base) for j in _starts(term, find)), default=None)


def _narrows(old: list[list[_Term]], new: list[list[_Term]]) -> bool:
    """
    Whether every match of new matches old: the same groups, the last one
    perhaps typed on as one plain term, and more after it. A longer inverse
    term or one more alternative widens a query, so neither counts.
    """
    if not old:
        return True
    if len(old) > len(new) or old[:-1] != new[:len(old) - 1]:
        return False
    was, now = old[-1], new[len(old) - 1]
    if was == now:
        return True
    return (len(was) == len(now) == 1 and not was[0].inv and not now[0].inv
            and was[0].kind == now[0].kind in ("fuzzy", "exact", "prefix")
            and now[0].text.startswith(was[0].text))


class Search:
    """
    A query in fzf's extended syntax over an Index that may still be growing.
    A query that extends the last one narrows its matches, unless it has an
    inverse term or a | alternative, and earlier queries are kept so a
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

    def _texts(self, term: _Term) -> list[str]:
        return self.index.folds if term.case else self.index.lows

    def _filter(self, query: str, pool) -> list[int]:
        for group in _parse(query):
            tests = [(self._texts(t), _check(t)) for t in group]
            if len(tests) == 1:
                (texts, test), = tests
                pool = [i for i in pool if test(texts[i])]
            else:
                pool = [i for i in pool if any(test(texts[i]) for texts, test in tests)]
        return pool

    def _base(self, query: str) -> str | None:
        """The longest earlier query whose matches hold all of this one's."""
        groups = _parse(query)
        return max((q for q in self._earlier if _narrows(_parse(q), groups)),
                   key=len, default=None)

    def set_query(self, query: str) -> None:
        if query == self.query:
            return
        self._earlier[self.query] = (self._matched, self._seen)
        if query in self._earlier:
            self._matched, self._seen = self._earlier[query]
        else:
            base = self._base(query)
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
        groups = [g for g in _parse(self.query) if not all(t.inv for t in g)]
        if not groups:
            best = heapq.nsmallest(n, self._matched, key=idx.lens.__getitem__)
            best.sort(key=lambda i: (idx.lens[i], idx.paths[i]))
            return [Hit(idx.paths[i], idx.dirs[i], ()) for i in best]
        pool = self._matched
        if len(pool) > _RERANK:
            pool = self._shortlist(groups)
        ranked = []
        for i in pool:
            score, marks = self._rank(groups, i)
            ranked.append((-score, idx.lens[i], idx.paths[i], i, marks))
        return [Hit(path, idx.dirs[i], marks)
                for _, _, path, i, marks in heapq.nsmallest(n, ranked)]

    def _rank(self, groups: list[list[_Term]], i: int) -> tuple[int, tuple[int, ...]]:
        """The summed score and the joined marks of each group's best alternative."""
        total, marks = 0, set()
        for group in groups:
            score, got = max(self._places(group, i))
            total += score
            marks.update(got)
        return total, tuple(sorted(marks))

    def _places(self, group: list[_Term], i: int):
        """Score and marks of each alternative that holds at i; an inverse one scores nothing."""
        idx = self.index
        for term in group:
            got = _place(term, self._texts(term)[i], idx.paths[i], idx.bases[i])
            if term.inv:
                got = (0, ()) if got is None else None
            if got is not None:
                yield got

    def _shortlist(self, groups: list[list[_Term]]) -> list[int]:
        """The few worth a full score, going by the first group with a fuzzy
        or exact term. Alternatives share the room, so the one typed first
        does not crowd out the rest."""
        lead = next(([t for t in g if not t.inv and t.kind in ("fuzzy", "exact")] for g in groups
                     if any(not t.inv and t.kind in ("fuzzy", "exact") for t in g)), [_Term("")])
        room = _RERANK // len(lead)
        return list(dict.fromkeys(i for term in lead for i in self._tiered(term, room)))

    def _tiered(self, term: _Term, room: int) -> list[int]:
        """Unbroken in the basename, then unbroken anywhere, then the rest,
        shortest first in each. Later tiers are only looked at when the
        earlier ones fall short."""
        q, texts = term.text, self._texts(term)
        names, lens, low = self.index.names, self.index.lens, q.lower()
        tiers = (
            lambda: [i for i in self._matched if low in names[i]],
            lambda: [i for i in self._matched if q in texts[i] and low not in names[i]],
            lambda: [i for i in self._matched if q not in texts[i] and low not in names[i]],
        )
        picked: list[int] = []
        for tier in tiers:
            got = tier()
            left = room - len(picked)
            picked += got if len(got) <= left else heapq.nsmallest(left, got, key=lens.__getitem__)
            if len(picked) >= room:
                break
        return picked


# ── background indexing ───────────────────────────────────────────────────────

_INDEXES: OrderedDict[tuple[Path, bool, bool], Index] = OrderedDict()   # finished walks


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
        key = (root, hidden, settings.show_videos)
        if self.index is None or self.index.key != key:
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
        _INDEXES[self.index.key] = self.index
        _INDEXES.move_to_end(self.index.key)
        while len(_INDEXES) > _CACHED:
            _INDEXES.popitem(last=False)
        self.finished.emit()
