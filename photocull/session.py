"""Per-directory delete marks and selections, remembered across runs.

A folder opened with its subfolders keeps a record of its own, keyed by each
file's path below the root. A flat record's bare names are the same thing for
top-level files.

Entries are validated against mtime and size, so a file edited outside the app
loses its mark rather than carrying a stale one. Records for files that were
not listed this session are carried forward untouched — a slow mount or a
hidden-file toggle must not wipe a cull.
"""

import json
import os
import tempfile
import time
from pathlib import Path

from . import paths
from .state import Mark

_FILE = paths.DATA / "sessions.json"

MAX_DIRS = 60

_FLAG = {Mark.SELECT_A: "A", Mark.SELECT_B: "B", Mark.SELECT_C: "C"}
_UNFLAG = {v: k for k, v in _FLAG.items()}


def _key(directory: Path, recursive: bool = False) -> str:
    return ("r:" if recursive else "") + os.path.realpath(directory)


def _load() -> dict:
    try:
        data = json.loads(_FILE.read_text())
        if data.get("version") == 1 and isinstance(data.get("dirs"), dict):
            return data["dirs"]
    except Exception:
        pass
    return {}


def _save(dirs: dict) -> None:
    if len(dirs) > MAX_DIRS:
        keep = sorted(dirs.items(), key=lambda kv: kv[1].get("saved", 0), reverse=True)
        dirs = dict(keep[:MAX_DIRS])
    try:
        _FILE.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(_FILE.parent))
        with os.fdopen(fd, "w") as fh:
            json.dump({"version": 1, "dirs": dirs}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, _FILE)
    except Exception:
        pass


def _stat(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return int(st.st_mtime * 1000), st.st_size
    except OSError:
        return None


def signature(state) -> frozenset:
    return frozenset(
        [(str(p), "x") for p in state.marks]
        + [(str(p), _FLAG[m]) for p, m in state.selections.items() if m in _FLAG]
    )


def record_for(path: Path, mark, selection) -> list | None:
    """The stored form of one file's flags, or None when it carries nothing."""
    stat = _stat(path)
    if stat is None:
        return None
    flags = ("x" if mark is Mark.DELETE else "") + _FLAG.get(selection, "")
    return [flags, stat[0], stat[1]] if flags else None


def apply_record(state, path: Path, rec) -> str | None:
    """Put one saved record back on `path`. Returns its flags, or None when
    the file changed since and the record no longer holds."""
    stat = _stat(path)
    if not stat or len(rec) != 3 or [stat[0], stat[1]] != rec[1:]:
        return None
    flags = rec[0]
    if "x" in flags:
        state.marks[path] = Mark.DELETE
    for ch in flags:
        if ch in _UNFLAG:
            state.selections[path] = _UNFLAG[ch]
            break
    return flags


def saved(directory: Path, recursive: bool = False) -> dict:
    """The records saved for an open of `directory`, by path below it."""
    return _load().get(_key(directory, recursive), {}).get("files", {})


def restore(state) -> tuple[int, int, dict]:
    """Apply saved marks to `state`. Returns (n_marks, n_selections, carried),
    where carried holds records that did not match anything listed now."""
    files = saved(state.directory, state.recursive)
    if not files:
        return 0, 0, {}

    # full_images while focused — otherwise every unfocused file looks missing
    by_rel = {state.rel(p): p for p in (state.full_images or state.images)}
    n_marks = n_sels = 0
    carried = {}
    for name, rec in files.items():
        path = by_rel.get(name)
        flags = apply_record(state, path, rec) if path else None
        if flags is None:
            carried[name] = rec
            continue
        n_marks += "x" in flags
        n_sels += any(ch in _UNFLAG for ch in flags)
    return n_marks, n_sels, carried


def _fingerprint() -> tuple:
    try:
        st = _FILE.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


def save(state, carried: dict | None = None, dropped: set | None = None,
         seen: tuple | None = None) -> bool:
    """`dropped` names files that genuinely left (trashed, moved), by their
    path below the root — they are removed from the record even when the
    directory is now empty."""
    if not state.images and not dropped:
        return False   # an empty listing is never evidence that marks were removed
    files = dict(carried or {})
    for name in (dropped or ()):
        files.pop(name, None)
    for path in set(state.marks) | set(state.selections):
        stat = _stat(path)
        if stat is None:
            continue
        flags = ""
        if state.marks.get(path) is Mark.DELETE:
            flags += "x"
        sel = state.selections.get(path)
        if sel in _FLAG:
            flags += _FLAG[sel]
        if flags:
            files[state.rel(path)] = [flags, stat[0], stat[1]]

    dirs = _load()
    key = _key(state.directory, state.recursive)
    conflict = seen is not None and seen != _fingerprint()
    if conflict:
        # Another window wrote since we last read. Keep every record it made
        # except for the files this window actually changed, so two windows on
        # one folder merge instead of the last writer winning.
        existing = dirs.get(key, {}).get("files", {})
        mine = set(files) | set(dropped or ())
        files = {**{n: r for n, r in existing.items() if n not in mine}, **files}
    if files:
        dirs[key] = {"saved": int(time.time()), "files": files}
    else:
        dirs.pop(key, None)
    _save(dirs)
    return conflict


def rename(old: Path, new: Path) -> None:
    """Carry a file's saved flags over to its new name in its own folder's
    record, for a photo renamed while that folder is not the one open."""
    dirs = _load()
    files = dirs.get(_key(old.parent), {}).get("files", {})
    if old.name in files:
        files[new.name] = files.pop(old.name)
        _save(dirs)


def forget(directory: Path, recursive: bool = False) -> None:
    dirs = _load()
    if dirs.pop(_key(directory, recursive), None) is not None:
        _save(dirs)
