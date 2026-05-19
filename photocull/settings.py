from pathlib import Path

from PyQt6.QtCore import QSettings

show_hidden: bool = False


def is_hidden(path: Path) -> bool:
    return path.name.startswith(".")


def load_persisted() -> None:
    global show_hidden
    try:
        s = QSettings("photocull", "photocull")
        val = s.value("show_hidden", False)
        show_hidden = val in (True, "true")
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
