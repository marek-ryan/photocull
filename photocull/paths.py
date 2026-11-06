"""Where photocull keeps its files, per the XDG base directory spec."""

import os
from pathlib import Path


def _base(var: str, fallback: str) -> Path:
    # The spec says a relative value is invalid and must be ignored.
    value = os.environ.get(var, "")
    return Path(value) if os.path.isabs(value) else Path.home() / fallback


def tilde(path: Path) -> str:
    """`path` with the home folder written as ~."""
    home = Path.home()
    if path == home:
        return "~"
    try:
        return "~/" + path.relative_to(home).as_posix()
    except ValueError:
        return str(path)


CACHE = _base("XDG_CACHE_HOME", ".cache") / "photocull"
DATA = _base("XDG_DATA_HOME", ".local/share") / "photocull"

# The runtime dir is short, private to the user and wiped at logout, which
# suits a socket. Without one the socket falls back to the cache dir.
_runtime = os.environ.get("XDG_RUNTIME_DIR", "")
SOCKET = (Path(_runtime) if os.path.isabs(_runtime) else CACHE) / "photocull.sock"
