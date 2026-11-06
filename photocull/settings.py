from pathlib import Path

from PyQt6.QtCore import QSettings

show_hidden: bool = False
dynamic_select: bool = False  # marking an image also advances to the next one
date_source: str = "capture"  # "capture" (EXIF) or "mtime" for date sorting
persist_marks: bool = True    # remember marks/selections per directory
group_by_date: bool = True    # date headers in the grid
group_similar: bool = True    # highlight runs of near-identical shots
last_dir: str = ""            # reopened when launched without a path
browser_sort: str = "name"    # folder list order in both browsers, one of BROWSER_SORTS
browser_sort_reverse: bool = False

BROWSER_SORTS = ("name", "mtime", "size", "ext")


def is_hidden(path: Path) -> bool:
    return path.name.startswith(".")


def load_persisted() -> None:
    global show_hidden, dynamic_select, date_source, persist_marks, group_by_date
    global group_similar, last_dir, browser_sort, browser_sort_reverse
    try:
        s = QSettings("photocull", "photocull")
        show_hidden = s.value("show_hidden", False) in (True, "true")
        dynamic_select = s.value("dynamic_select", False) in (True, "true")
        date_source = "mtime" if s.value("date_source", "capture") == "mtime" else "capture"
        persist_marks = s.value("persist_marks", True) not in (False, "false")
        group_by_date = s.value("group_by_date", True) not in (False, "false")
        group_similar = s.value("group_similar", True) not in (False, "false")
        last_dir = str(s.value("last_dir", "") or "")
        sort = s.value("browser_sort", "name")
        browser_sort = sort if sort in BROWSER_SORTS else "name"
        browser_sort_reverse = s.value("browser_sort_reverse", False) in (True, "true")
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
    date_source = "mtime" if value == "mtime" else "capture"
    try:
        QSettings("photocull", "photocull").setValue("date_source", date_source)
    except Exception:
        pass


def toggle_date_source() -> str:
    set_date_source("mtime" if date_source == "capture" else "capture")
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


def set_group_by_date(value: bool) -> None:
    global group_by_date
    group_by_date = value
    try:
        QSettings("photocull", "photocull").setValue("group_by_date", value)
    except Exception:
        pass


def toggle_group_by_date() -> bool:
    set_group_by_date(not group_by_date)
    return group_by_date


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


def set_last_dir(path: Path) -> None:
    global last_dir
    last_dir = str(path)
    try:
        QSettings("photocull", "photocull").setValue("last_dir", last_dir)
    except Exception:
        pass


def set_browser_sort(key: str, reverse: bool) -> None:
    global browser_sort, browser_sort_reverse
    browser_sort = key if key in BROWSER_SORTS else "name"
    browser_sort_reverse = reverse
    try:
        s = QSettings("photocull", "photocull")
        s.setValue("browser_sort", browser_sort)
        s.setValue("browser_sort_reverse", reverse)
    except Exception:
        pass
