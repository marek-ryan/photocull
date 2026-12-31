import json
import os
from pathlib import Path

from PyQt6.QtCore import QSettings

show_hidden: bool = False
show_videos: bool = True      # list videos among the photos
muted: bool = False           # videos play without sound
dynamic_select: bool = False  # marking an image also advances to the next one
date_source: str = "mtime"    # "mtime" or "capture" (EXIF) for date sorting
persist_marks: bool = True    # remember marks/selections per directory
group_mode: str = "folder"    # grid bands: folder (by date in a flat open), date or off
group_similar: bool = True    # highlight runs of near-identical shots
last_dir: str = ""            # reopened when launched without a path
last_recursive: bool = False  # ...with its subfolders
browser_sort: str = "mtime"   # folder list order in both browsers, one of BROWSER_SORTS
browser_sort_reverse: bool = False
live_refresh: bool = True     # files coming and going in the open folder show up on their own
link_names: bool = False      # panels on other folders follow the active photo by file name
layout: dict | None = None    # the panels at the last close, while they showed more than one folder

BROWSER_SORTS = ("name", "mtime", "size", "ext")
_GROUP_MODES = ("folder", "date", "off")


def is_hidden(path: Path) -> bool:
    return path.name.startswith(".")


def visible(path: Path) -> bool:
    """Listed under the hidden files setting. Takes an os.DirEntry too."""
    return show_hidden or not is_hidden(path)


def _layout(raw) -> dict | None:
    """A saved layout: `mode` panels, the `active` one, and each panel's
    folder, tree flag, photo and view. None for anything else."""
    try:
        value = json.loads(raw)
        mode, active, panels = value["mode"], value["active"], value["panels"]
        if not (type(mode) is int and 2 <= mode <= 4 and type(active) is int
                and 0 <= active < mode and isinstance(panels, list) and len(panels) == mode):
            return None
        kept = []
        for p in panels:
            if not (isinstance(p["dir"], str) and os.path.isabs(p["dir"])
                    and isinstance(p["tree"], bool)
                    and (p["photo"] is None or isinstance(p["photo"], str))
                    and p["view"] in ("image", "grid")):
                return None
            kept.append({k: p[k] for k in ("dir", "tree", "photo", "view")})
        return {"mode": mode, "active": active, "panels": kept}
    except Exception:
        return None


def load_persisted() -> None:
    global show_hidden, dynamic_select, date_source, persist_marks, group_mode
    global group_similar, last_dir, last_recursive, browser_sort, browser_sort_reverse
    global live_refresh, link_names, layout, show_videos, muted
    try:
        s = QSettings("photocull", "photocull")
        show_hidden = s.value("show_hidden", False) in (True, "true")
        show_videos = s.value("show_videos", True) not in (False, "false")
        muted = s.value("muted", False) in (True, "true")
        dynamic_select = s.value("dynamic_select", False) in (True, "true")
        date_source = "capture" if s.value("date_source", "mtime") == "capture" else "mtime"
        persist_marks = s.value("persist_marks", True) not in (False, "false")
        mode = s.value("group_mode", "")
        if mode not in _GROUP_MODES:   # saved before the mode: a switch for date bands
            mode = "folder" if s.value("group_by_date", True) not in (False, "false") else "off"
        group_mode = mode
        group_similar = s.value("group_similar", True) not in (False, "false")
        last_dir = str(s.value("last_dir", "") or "")
        last_recursive = s.value("last_recursive", False) in (True, "true")
        sort = s.value("browser_sort", "mtime")
        browser_sort = sort if sort in BROWSER_SORTS else "mtime"
        browser_sort_reverse = s.value("browser_sort_reverse", False) in (True, "true")
        live_refresh = s.value("live_refresh", True) not in (False, "false")
        link_names = s.value("link_names", False) in (True, "true")
        layout = _layout(s.value("layout", ""))
    except Exception:
        pass


def set_show_hidden(value: bool) -> None:
    global show_hidden
    show_hidden = value
    try:
        QSettings("photocull", "photocull").setValue("show_hidden", value)
    except Exception:
        pass


def toggle_show_hidden() -> bool:
    set_show_hidden(not show_hidden)
    return show_hidden


def set_show_videos(value: bool) -> None:
    global show_videos
    show_videos = value
    try:
        QSettings("photocull", "photocull").setValue("show_videos", value)
    except Exception:
        pass


def toggle_show_videos() -> bool:
    set_show_videos(not show_videos)
    return show_videos


def set_muted(value: bool) -> None:
    global muted
    muted = value
    try:
        QSettings("photocull", "photocull").setValue("muted", value)
    except Exception:
        pass


def toggle_muted() -> bool:
    set_muted(not muted)
    return muted


def set_dynamic_select(value: bool) -> None:
    global dynamic_select
    dynamic_select = value
    try:
        QSettings("photocull", "photocull").setValue("dynamic_select", value)
    except Exception:
        pass


def toggle_dynamic_select() -> bool:
    set_dynamic_select(not dynamic_select)
    return dynamic_select


def set_date_source(value: str) -> None:
    global date_source
    date_source = "capture" if value == "capture" else "mtime"
    try:
        QSettings("photocull", "photocull").setValue("date_source", date_source)
    except Exception:
        pass


def toggle_date_source() -> str:
    set_date_source("capture" if date_source == "mtime" else "mtime")
    return date_source


def set_persist_marks(value: bool) -> None:
    global persist_marks
    persist_marks = value
    try:
        QSettings("photocull", "photocull").setValue("persist_marks", value)
    except Exception:
        pass


def toggle_persist_marks() -> bool:
    set_persist_marks(not persist_marks)
    return persist_marks


def grouping(recursive: bool) -> str:
    """The grid bands in effect. A flat folder has no subfolders to band by."""
    return "date" if group_mode == "folder" and not recursive else group_mode


def set_group_mode(value: str) -> None:
    global group_mode
    group_mode = value if value in _GROUP_MODES else "folder"
    try:
        QSettings("photocull", "photocull").setValue("group_mode", group_mode)
    except Exception:
        pass


def cycle_grouping(recursive: bool) -> str:
    """zg: folder, date, off with subfolders open; date and off in a flat one.
    Turning a flat folder's bands back on lets the next tree band by folder."""
    if recursive:
        set_group_mode(_GROUP_MODES[(_GROUP_MODES.index(group_mode) + 1) % len(_GROUP_MODES)])
    else:
        set_group_mode("off" if grouping(False) == "date" else "folder")
    return grouping(recursive)


def set_group_similar(value: bool) -> None:
    global group_similar
    group_similar = value
    try:
        QSettings("photocull", "photocull").setValue("group_similar", value)
    except Exception:
        pass


def toggle_group_similar() -> bool:
    set_group_similar(not group_similar)
    return group_similar


def set_link_names(value: bool) -> None:
    global link_names
    link_names = value
    try:
        QSettings("photocull", "photocull").setValue("link_names", value)
    except Exception:
        pass


def toggle_link_names() -> bool:
    set_link_names(not link_names)
    return link_names


def set_last_dir(path: Path, recursive: bool = False) -> None:
    global last_dir, last_recursive
    last_dir = str(path)
    last_recursive = recursive
    try:
        s = QSettings("photocull", "photocull")
        s.setValue("last_dir", last_dir)
        s.setValue("last_recursive", recursive)
    except Exception:
        pass


def set_layout(value: dict | None) -> None:
    global layout
    layout = value
    try:
        s = QSettings("photocull", "photocull")
        if value is None:
            s.remove("layout")
        else:
            s.setValue("layout", json.dumps(value))
    except Exception:
        pass


def set_browser_sort(key: str, reverse: bool) -> None:
    global browser_sort, browser_sort_reverse
    browser_sort = key if key in BROWSER_SORTS else "mtime"
    browser_sort_reverse = reverse
    try:
        s = QSettings("photocull", "photocull")
        s.setValue("browser_sort", browser_sort)
        s.setValue("browser_sort_reverse", reverse)
    except Exception:
        pass
