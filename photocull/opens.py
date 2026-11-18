"""The folders open in the window's panels. Each has one record, shared by
every panel that shows it, so its marks have a single owner."""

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
