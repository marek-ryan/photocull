from pathlib import Path

from PyQt6.QtCore import QSettings

show_hidden: bool = False
dynamic_select: bool = False  # marking an image also advances to the next one


def is_hidden(path: Path) -> bool:
    return path.name.startswith(".")


def load_persisted() -> None:
    global show_hidden, dynamic_select
    try:
        s = QSettings("photocull", "photocull")
        show_hidden = s.value("show_hidden", False) in (True, "true")
        dynamic_select = s.value("dynamic_select", False) in (True, "true")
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
