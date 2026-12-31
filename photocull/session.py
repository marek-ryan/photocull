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
        [(str(p), "x") for p, _ in state.owned(state.marks)]
        + [(str(p), _FLAG[m]) for p, m in state.owned(state.selections) if m in _FLAG]
    )


def record_for(path: Path, mark, selection) -> list | None:
    """The stored form of one file's flags, or None when it carries nothing."""
    stat = _stat(path)
    if stat is None:
        return None
    flags = ("x" if mark is Mark.DELETE else "") + _FLAG.get(selection, "")
    return [flags, stat[0], stat[1]] if flags else None


def apply_record(state, path: Path, rec, mark: bool = True, pick: bool = True) -> str | None:
    """Put one saved record back on `path`, its delete mark only with `mark`
    and its selection only with `pick`. Returns its flags, or None when the
    file changed since and the record no longer holds."""
    stat = _stat(path)
    if not stat or len(rec) != 3 or [stat[0], stat[1]] != rec[1:]:
        return None
    flags = rec[0]
    if mark and "x" in flags:
        state.marks[path] = Mark.DELETE
    sel = _picked(flags)
    if pick and sel is not None:
        state.selections[path] = sel
    return flags


def _picked(flags: str) -> Mark | None:
    return next((_UNFLAG[ch] for ch in flags if ch in _UNFLAG), None)


def saved(directory: Path, recursive: bool = False) -> dict:
    """The records saved for an open of `directory`, by path below it."""
    return _load().get(_key(directory, recursive), {}).get("files", {})


def restore(state, standing: set | None = None) -> tuple[int, int, dict, set]:
    """Apply saved marks to `state`. Returns (n_marks, n_selections, carried,
    overridden), counting only the flags applied. Carried holds records that
    did not match anything listed now. The photos in `standing` show in an
    open folder `state` shares its marks with, whose flags win: a saved
    delete mark is never added to them, a saved selection only where they
    have none. Overridden names the records that lost a flag that way."""
    files = saved(state.directory, state.recursive)
    if not files:
        return 0, 0, {}, set()

    # full_images while focused — otherwise every unfocused file looks missing
    by_rel = {state.rel(p): p for p in (state.full_images or state.images)}
    n_marks = n_sels = 0
    carried, overridden = {}, set()
    for name, rec in files.items():
        path = by_rel.get(name)
        held = standing is not None and path in standing
        had = state.selections.get(path) if held else None
        flags = apply_record(state, path, rec, mark=not held, pick=had is None) if path else None
        if flags is None:
            carried[name] = rec
            continue
        sel = _picked(flags)
        n_marks += "x" in flags and not held
        n_sels += sel is not None and had is None
        if held and (("x" in flags and path not in state.marks)
                     or (had is not None and sel not in (None, had))):
            overridden.add(name)
    return n_marks, n_sels, carried, overridden


def _fingerprint() -> tuple:
    try:
        st = _FILE.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return (0, 0)


def save(state, carried: dict | None = None, dropped: set | None = None,
         seen: tuple | None = None, record: dict | None = None) -> bool:
    """`dropped` names files that genuinely left (trashed, moved), by their
    path below the root — they are removed from the record even when the
    directory is now empty. `seen` is the sessions file as this window last
    read or wrote it, `record` this folder's records then. Returns whether
    another window changed them since."""
    if not state.images and not dropped:
        return False   # an empty listing is never evidence that marks were removed
    files = dict(carried or {})
    for name in (dropped or ()):
        files.pop(name, None)
    for path in {p for p, _ in state.owned(state.marks) + state.owned(state.selections)}:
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
    existing = dirs.get(key, {}).get("files", {})
    conflict = (seen is not None and seen != _fingerprint()
                and (record is None or existing != record))
    if conflict:
        # Another window wrote this folder's records since we last read them.
        # Keep what it changed, except for the files this window names, so two
        # windows on one folder merge instead of the last writer winning. A
        # record still as this window saw it, and not named here, was cleared here.
        mine = set(files) | set(dropped or ())
        before = record or {}
        files = {**{n: r for n, r in existing.items() if n not in mine and before.get(n) != r},
                 **files}
    if files:
        dirs[key] = {"saved": int(time.time()), "files": files}
    else:
        dirs.pop(key, None)
    _save(dirs)
    return conflict


def _name_in(root: str, recursive: bool, parent: str, name: str) -> str | None:
    """The name a file `name` in the folder `parent` goes by in the record
    kept for `root`, both real paths, or None when that record can't hold it."""
    if parent == root:
        return name
    if recursive and Path(parent).is_relative_to(root):
        return f"{Path(parent).relative_to(root).as_posix()}/{name}"
    return None


def record_name(state, path: Path) -> str | None:
    """`path`'s name in the record of the open `state`, or None when that
    folder's record can't hold it. Unlike `state.rel`, never a bare-name guess."""
    return _name_in(os.path.realpath(state.directory), state.recursive,
                    os.path.realpath(path.parent), path.name)


def rename(old: Path, new: Path) -> None:
    """Carry a file's saved flags over to its new name in every record that
    holds it: its own folder's, and that of each tree at or above its folder,
    open or not. A stale record under the new name gives way."""
    parent = os.path.realpath(old.parent)
    dirs = _load()
    moved = False
    for key, entry in dirs.items():
        recursive = key.startswith("r:")
        root = key[2:] if recursive else key
        was = _name_in(root, recursive, parent, old.name)
        if was is None:
            continue
        files = entry.get("files", {})
        now = _name_in(root, recursive, parent, new.name)
        if was in files:
            files[now] = files.pop(was)
        elif now in files:
            del files[now]   # left by a file gone from that name, its stat may well match
        else:
            continue
        moved = True
    if moved:
        _save(dirs)


def marking(path: Path) -> set:
    """The keys of the records that have `path` marked for deletion."""
    parent, found = os.path.realpath(path.parent), set()
    for key, entry in _load().items():
        recursive = key.startswith("r:")
        name = _name_in(key[2:] if recursive else key, recursive, parent, path.name)
        if "x" in entry.get("files", {}).get(name, [""])[0]:
            found.add(key)
    return found


def mark(path: Path, keys) -> None:
    """Put the delete mark on `path` in the records under `keys`, folders that
    are closed."""
    stat = _stat(path)
    if stat is None or not keys:
        return
    parent = os.path.realpath(path.parent)
    dirs = _load()
    for key in keys:
        recursive = key.startswith("r:")
        name = _name_in(key[2:] if recursive else key, recursive, parent, path.name)
        if name is None:
            continue
        files = dirs.setdefault(key, {"saved": int(time.time()), "files": {}})["files"]
        flags, *was = files.get(name, [""])
        files[name] = ["x" + (flags.replace("x", "") if was == [*stat] else ""), *stat]
    _save(dirs)


def amend(path: Path, edit, where=lambda key: True) -> None:
    """Pass each record held of `path`, for its folder or a tree above it, open
    or not, through `edit`, those under a key `where` leaves out aside. One left
    without flags goes."""
    parent = os.path.realpath(path.parent)
    dirs = _load()
    changed = False
    for key, entry in dirs.items():
        if not where(key):
            continue
        recursive = key.startswith("r:")
        name = _name_in(key[2:] if recursive else key, recursive, parent, path.name)
        files = entry.get("files", {})
        if name not in files:
            continue
        rec = edit(files[name])
        changed |= rec != files[name]
        files[name] = rec
        if not rec[0]:
            del files[name]
    if changed:
        _save(dirs)


def forget(directory: Path, recursive: bool = False) -> None:
    dirs = _load()
    if dirs.pop(_key(directory, recursive), None) is not None:
        _save(dirs)
