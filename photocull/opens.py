"""The folders open in the window's panels. Each has one record, shared by
every panel that shows it. A tree and a folder inside it share their marks,
so a photo both list has one set of flags."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from . import session
from .state import AppState


@dataclass(eq=False)
class Open:
    """One folder open in the window: its list and marks, and what the
    session save and the live refresh keep about it."""
    state: AppState
    key: str                                       # its session key
    dir_time: float | None = None                  # its place for gj / gk while culled
    carried: dict = field(default_factory=dict)    # saved records of files not listed now
    seen: tuple = (0, 0)                           # sessions.json as last read or written
    record: dict | None = None                     # its saved records as last read or written
    sig: frozenset | None = None                   # its marks as last saved
    listed_id: tuple | None = None                 # the folder's directory when last listed
    walked: set[str] = field(default_factory=set)  # the folders that listing looked in
    focus_return: object = None                    # the layout a focus goes back to
    dirty: bool = False                            # a change seen in it waits for a relist

    @property
    def name(self) -> str:
        return self.state.directory.name or str(self.state.directory)


class Opens:
    """The open folders by session key."""

    def __init__(self) -> None:
        self._by_key: dict[str, Open] = {}

    def __iter__(self):
        return iter(list(self._by_key.values()))

    def __len__(self) -> int:
        return len(self._by_key)

    def get(self, directory: Path, recursive: bool) -> Open | None:
        return self._by_key.get(session._key(directory, recursive))

    def of(self, state: AppState) -> Open | None:
        return next((op for op in self._by_key.values() if op.state is state), None)

    def add(self, state: AppState, dir_time: float | None = None) -> Open:
        """The record for `state`'s folder. One already kept for that folder
        takes the new state and keeps its carried records."""
        key = session._key(state.directory, state.recursive)
        op = self._by_key.get(key)
        if op is None:
            op = self._by_key[key] = Open(state, key)
        op.state = state
        op.dir_time = dir_time
        op.focus_return = None
        return op

    def drop(self, op: Open) -> None:
        if self._by_key.get(op.key) is op:
            del self._by_key[op.key]

    def partners(self, op: Open) -> list[Open]:
        """The other open folders `op` shares its marks with."""
        return [o for o in self._by_key.values()
                if o is not op and o.state.marks is op.state.marks]

    def regroup(self, held: list[Open]) -> None:
        """Give the held folders that list photos alike (`sharing`) one pair
        of mark dicts, holding what each of them had for the photos the group
        lists, and a folder left on its own dicts of its own again. A group
        keeps its first folder's dicts, so widgets holding them stay current;
        what the others had fills in."""
        order = {op: i for i, op in enumerate(held)}
        groups: list[list[Open]] = []
        for op in held:
            near = [g for g in groups if any(_shares(op, o) for o in g)]
            groups = [g for g in groups if g not in near] + [[o for g in near for o in g] + [op]]
        groups = sorted((sorted(g, key=order.get) for g in groups), key=lambda g: order[g[0]])
        before = {op: (dict(op.state.marks), dict(op.state.selections)) for op in held}
        claimed: set[int] = set()
        for group in groups:
            first = group[0].state
            marks, selections = first.marks, first.selections
            if id(marks) in claimed:
                marks, selections = {}, {}   # a group split off the one keeping them
            claimed.add(id(marks))
            together = len(group) > 1
            if not together and not first.shared and marks is first.marks:
                continue   # on its own all along
            listed = set().union(*(_full(op.state) for op in group))
            kept_marks, kept_selections = {}, {}
            for op in group:
                had_marks, had_selections = before[op]
                for path, mark in had_marks.items():
                    if path in listed:
                        kept_marks.setdefault(path, mark)
                for path, mark in had_selections.items():
                    if path in listed:
                        kept_selections.setdefault(path, mark)
            marks.clear()
            marks.update(kept_marks)
            selections.clear()
            selections.update(kept_selections)
            for op in group:
                op.state.marks, op.state.selections, op.state.shared = marks, selections, together


def _full(st: AppState) -> list[Path]:
    return st.full_images if st.full_images is not None else st.images


def _shares(a: Open, b: Open) -> bool:
    return sharing(a.state.directory, a.state.recursive, b.state) == "share"


def _along(inner: Path, outer: Path) -> bool:
    """Whether `inner` sits below `outer` on disk by the path it is named by."""
    real_inner, real_outer = Path(os.path.realpath(inner)), Path(os.path.realpath(outer))
    return (real_inner.is_relative_to(real_outer)
            and real_inner.relative_to(real_outer) == inner.relative_to(outer))


def sharing(directory: Path, recursive: bool, other: AppState) -> str | None:
    """Whether an open of `directory` lists photos alike with `other`, and
    how it sits beside it: "share" when one is a tree holding the other by
    the path it is named by, so each photo has one path in both and the two
    share its marks; "refuse" when they meet only by another spelling, a
    symlink above the folder or inside the tree, which would give one photo
    two paths; None when they list none alike. A hidden folder shares too,
    so showing hidden files needs no regroup."""
    if session._key(directory, recursive) == session._key(other.directory, other.recursive):
        return None
    for inner, outer, tree in ((directory, other.directory, other.recursive),
                               (other.directory, directory, recursive)):
        if tree and inner.is_relative_to(outer) and _along(inner, outer):
            return "share"
    return "refuse" if overlap(directory, recursive, other) else None


def overlap(directory: Path, recursive: bool, other: AppState) -> str | None:
    """How an open of `directory` would share photos with `other`, which
    gives one photo two records: "inside" its tree, "around" it as a tree
    holding it, or None. The same open is shared, not an overlap."""
    mine = Path(os.path.realpath(directory))
    theirs = Path(os.path.realpath(other.directory))
    if (mine, recursive) == (theirs, other.recursive):
        return None
    if other.recursive and mine.is_relative_to(theirs):
        return "inside"
    if recursive and theirs.is_relative_to(mine):
        return "around"
    return None
