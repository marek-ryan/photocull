import colorsys
import json
import os
from collections.abc import Callable
from dataclasses import dataclass

from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QWidget


# ── Tint derivation ───────────────────────────────────────────────────────────
#
# Each accent-tinted surface is derived by taking the accent's hue and
# applying fixed lightness/saturation targets extracted from the original
# blue design. Three of the five tints may differ by 1-3 DN from the
# hand-tuned blue originals (hue drift ~3°); this is sub-JND at these
# luminance levels.

_TINT_PARAMS = {
    # name          L       S
    "cursor_bg":   (0.171, 0.425),
    "cursor_3p":   (0.214, 0.468),
    "parent_sel":  (0.155, 0.342),
    "cnt_bg":      (0.120, 0.574),
    "cnt_border":  (0.218, 0.532),
}


def _tint(accent_hex: str, key: str) -> str:
    r = int(accent_hex[1:3], 16) / 255
    g = int(accent_hex[3:5], 16) / 255
    b = int(accent_hex[5:7], 16) / 255
    h, _l, _s = colorsys.rgb_to_hls(r, g, b)
    l_t, s_t = _TINT_PARAMS[key]
    rr, gg, bb = colorsys.hls_to_rgb(h, l_t, s_t)
    return "#{:02x}{:02x}{:02x}".format(int(rr * 255), int(gg * 255), int(bb * 255))


_WHITE = QColor(255, 255, 255)


def contrast(a: QColor, b: QColor) -> float:
    """How well one reads on the other, 1 to 21 as WCAG counts it."""
    def light(color: QColor) -> float:
        parts = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                 for c in color.getRgbF()[:3])
        return sum(share * c for share, c in zip((0.2126, 0.7152, 0.0722), parts)) + 0.05
    low, high = sorted((light(a), light(b)))
    return high / low


# ── Theme dataclass ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Theme:
    name: str
    accent_hex: str
    tints: tuple[tuple[str, str], ...] = ()   # desktop theme surfaces; empty derives them

    def _surface(self, key: str) -> str:
        return dict(self.tints).get(key) or _tint(self.accent_hex, key)

    # Derived from accent — computed on access, not stored.
    @property
    def accent(self) -> QColor:
        return QColor(self.accent_hex)

    @property
    def bg_cursor(self) -> str:
        return self._surface("cursor_bg")

    @property
    def bg_cursor_3p(self) -> str:
        return self._surface("cursor_3p")

    @property
    def bg_parent_sel(self) -> str:
        return self._surface("parent_sel")

    @property
    def cnt_bg(self) -> str:
        return self._surface("cnt_bg")

    @property
    def cnt_border(self) -> str:
        return self._surface("cnt_border")

    @property
    def fg_accent(self) -> QColor:
        """Text on the accent: white, or dark where white is hard to read."""
        dark = QColor(on_accent_hex)
        return dark if self.tints or contrast(self.accent, _WHITE) < 3 else QColor(_WHITE)

    # mark_a tracks the accent color
    @property
    def mark_a(self) -> QColor:
        c = QColor(self.accent_hex)
        c.setAlpha(210)
        return c

    @property
    def mark_a_hex(self) -> str:
        return self.accent_hex


# ── Presets ───────────────────────────────────────────────────────────────────

PRESETS: dict[str, Theme] = {
    "blue":   Theme("blue",   "#4191eb"),
    "orange": Theme("orange", "#e8834e"),
    "purple": Theme("purple", "#a87adb"),
    "teal":   Theme("teal",   "#4ec5b8"),
    "green":  Theme("green",  "#5ab56a"),
}

_active: Theme = PRESETS["blue"]
_desktop: Theme | None = None   # the desktop theme, when one other than genfukei is set


def load_persisted() -> None:
    """Load the saved theme from QSettings. Call once after QApplication exists.
    A desktop theme wins over the saved preset; t still cycles the presets."""
    global _active
    _active = _desktop or PRESETS["blue"]
    if _desktop:
        return
    try:
        s = QSettings("photocull", "photocull")
        name = s.value("theme", "blue")
        if isinstance(name, str) and name in PRESETS:
            _active = PRESETS[name]
    except Exception:
        pass


def current() -> Theme:
    return _active


def set_current(name: str) -> None:
    global _active
    if name not in PRESETS:
        raise ValueError(f"Unknown theme preset: {name!r}")
    _active = PRESETS[name]
    try:
        QSettings("photocull", "photocull").setValue("theme", name)
    except Exception:
        pass


# ── Module-level proxy ────────────────────────────────────────────────────────
# __getattr__ delegates unknown module attributes to the active Theme so call
# sites continue using `theme.accent_hex` etc. without indirection.

def __getattr__(name: str):
    t = _active
    if hasattr(t, name):
        return getattr(t, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class ref:
    """A class attribute that reads a theme color on every access, so it follows a switch."""

    def __init__(self, name: str):
        self.name = name

    def __get__(self, _obj, _owner=None):
        return globals()[self.name]


_styled: dict[QWidget, Callable[[], str]] = {}


def style(widget: QWidget, sheet: Callable[[], str]) -> None:
    """Set a widget's stylesheet from `sheet()` now and again after every theme change."""
    if widget not in _styled:
        widget.destroyed.connect(lambda: _styled.pop(widget, None))
    _styled[widget] = sheet
    widget.setStyleSheet(sheet())


def restyle_widgets() -> None:
    for widget, sheet in list(_styled.items()):
        widget.setStyleSheet(sheet())


# ── Backgrounds / borders / foreground ───────────────────────────────────────
# photocull's own look; a desktop theme other than genfukei replaces them by
# the roles in _ROLES below. The accent presets only change accent surfaces.

bg              = QColor(18, 18, 18)
bg_hex          = "#121212"
# Behind photos and thumbnails: neutral under every theme, so colors judge true
bg_photo        = QColor(18, 18, 18)

bg_browser      = "#161616"
bg_header       = "#111111"
bg_overlay      = "#0e0e0e"
bg_marks        = "#08080f"
bg_marks_header = "#050508"

bg_cell         = QColor(36, 36, 36)
bg_thumb        = QColor(24, 24, 24)
bg_thumb_hex    = "#181818"

border          = QColor(44, 44, 44)
border_hex      = "#2c2c2c"

sep_hex         = "#252535"

fg              = QColor(200, 200, 200)
fg_dir_hex      = "#c8c8e0"
fg_file_hex     = "#8a8a9c"   # image rows in the browsers, a step under the folders
fg_date_hex     = "#74748a"   # browser dates of photos and folders with photos
fg_date_dim_hex = "#4c4c5c"   # browser dates of folders without photos
fg_dim          = QColor(75, 75, 75)
fg_dim_hex      = "#505060"
fg_label        = QColor(140, 140, 140)
fg_thumb_hex    = "#949494"

text_hex             = "#e0e0e0"
text_bright_hex      = "#ffffff"
fg_status_hex        = "#909090"
fg_key_hex           = "#74748a"   # info overlay
fg_value_hex         = "#d0d0e0"
fg_hint_hex          = "#5c5c70"
fg_help_key_hex      = "#78bce0"
fg_help_desc_hex     = "#6a6a7a"
fg_help_close_hex    = "#484858"
fg_help_search_hex   = "#d8d8e0"
fg_prompt_hint_hex   = "#555565"
fg_console_hint_hex  = "#303040"
fg_find_image_hex    = "#b4b4c4"
fg_find_dir_hex      = "#6c6c88"
fg_find_what_hex     = "#3c3c4c"
fg_panel_name        = QColor(226, 226, 232)
fg_panel_folder      = QColor(165, 165, 178)
fg_grid_hint         = QColor(65, 65, 65)
error_hex            = "#d05c5c"

bg_panel_name        = QColor(40, 40, 44)   # opaque, so it keeps one tone across a letterbox edge
bg_play              = QColor(0, 0, 0, 150)       # the play glyph sits on the picture itself
fg_play              = QColor(255, 255, 255, 235)
bg_seek              = QColor(84, 84, 92)         # the seek bar's line, on bg_panel_name
bg_thumb_cell        = QColor(42, 42, 42)
bg_info_header       = "#090909"
bg_section_hex       = "#1e1e1e"
bg_prompt_hex        = "#0d0d16"
bg_chip_hex          = "#1a1a2a"
bg_marks_cursor_hex  = "#12122a"
bg_button_hex        = "#2a2a2a"
bg_button_hover_hex  = "#3a3a3a"
on_accent_hex        = "#0d0d16"

border_key_hex       = "#363636"
border_button_hex    = "#444"
border_thumb_hex     = "#2a2a2a"
rule_hex             = "#3a3a4a"
rule_dim_hex         = "#2a2a3a"
rule_find_hex        = "#33334a"
rule_sidebar_hex     = "#1e1e1e"
rule_pane_hex        = "#1a1a1a"
scroll_handle_hex    = "#333"
scroll_handle_h_hex  = "#3a3a3a"

# pick-mode header color (orange browser mode indicator)
pick_color_hex  = "#e8834e"

# ── Semantic colors — fixed across all themes ─────────────────────────────────

delete_tint     = QColor(180, 30, 30, 110)
delete_label    = QColor(220, 55, 55)

mark_a_fg       = QColor(255, 255, 255, 230)
mark_b          = QColor(90, 181, 106, 210)
mark_b_fg       = QColor(255, 255, 255, 230)
mark_c          = QColor(224, 176, 74, 210)
mark_c_fg       = QColor(30, 30, 30, 230)

mark_b_hex      = "#5ab56a"
mark_c_hex      = "#e0b04a"


# ── Desktop theme ─────────────────────────────────────────────────────────────
# The desktop theme switcher writes the active theme's roles to colors.json.
# A missing file, another version or genfukei (the base look) keep the palette
# above. Marks, delete and lookalike colors carry meaning and never change.

_ROLES = {
    "shade":           ("bg_overlay", "bg_marks_header", "bg_info_header", "bg_prompt_hex"),
    "bg":              ("bg", "bg_hex", "bg_header", "bg_marks"),
    "raised":          ("bg_browser",),
    "surface":         ("bg_thumb", "bg_thumb_hex", "bg_section_hex", "bg_chip_hex"),
    "surface_alt":     ("bg_cell", "bg_thumb_cell", "bg_panel_name", "bg_button_hex"),
    "hover":           ("bg_button_hover_hex",),
    "selection":       ("bg_marks_cursor_hex",),
    "frame":           ("bg_seek", "border_button_hex", "scroll_handle_hex", "scroll_handle_h_hex"),
    "border":          ("border", "border_hex", "border_key_hex", "rule_hex", "rule_find_hex"),
    "border_inactive": ("sep_hex", "border_thumb_hex", "rule_dim_hex", "rule_sidebar_hex",
                        "rule_pane_hex"),
    "text":            ("fg", "fg_dir_hex", "text_hex", "fg_value_hex", "fg_help_search_hex",
                        "fg_find_image_hex", "fg_panel_name"),
    "text_bright":     ("text_bright_hex",),
    "dim":             ("fg_file_hex", "fg_label", "fg_thumb_hex", "fg_status_hex", "fg_panel_folder"),
    "muted":           ("fg_date_hex", "fg_key_hex", "fg_help_desc_hex", "fg_find_dir_hex"),
    "subtle":          ("fg_date_dim_hex", "fg_dim", "fg_dim_hex", "fg_hint_hex", "fg_help_close_hex",
                        "fg_prompt_hint_hex", "fg_console_hint_hex", "fg_find_what_hex",
                        "fg_grid_hint"),
    "highlight":       ("pick_color_hex",),
    "secondary":       ("fg_help_key_hex",),
    "on_accent":       ("on_accent_hex",),
    "error":           ("error_hex",),
}
_TINT_ROLES = {"cursor_bg": "selection", "cursor_3p": "selection", "parent_sel": "hover",
               "cnt_bg": "accent_dark", "cnt_border": "accent_deep"}
_OWN = {name: globals()[name] for names in _ROLES.values() for name in names}


def desktop_file() -> str:
    root = os.environ.get("THEME_CURRENT") or os.path.expanduser("~/.local/state/theme/current")
    return os.path.join(root, "colors.json")


def _stamp() -> tuple[str, int] | None:
    try:
        return os.path.realpath(desktop_file()), os.stat(desktop_file()).st_mtime_ns
    except OSError:
        return None


def _color(value: str) -> str:
    if not QColor.isValidColorName(value):
        raise ValueError(value)
    return QColor(value).name()


def _load_desktop() -> None:
    global _desktop
    try:
        with open(desktop_file()) as f:
            data = json.load(f)
        own = data["version"] != 1 or data["name"] == "genfukei"
        ui = None if own else {role: _color(data["ui"][role])
                               for role in [*_ROLES, *_TINT_ROLES.values(), "accent"]}
    except (OSError, ValueError, KeyError, TypeError):
        ui = None
    for role, names in _ROLES.items():
        for name in names:
            mine = _OWN[name]
            globals()[name] = mine if ui is None else (
                QColor(ui[role]) if isinstance(mine, QColor) else ui[role])
    _desktop = None if ui is None else Theme(
        data["name"], ui["accent"], tuple((key, ui[role]) for key, role in _TINT_ROLES.items()))


def follow_desktop() -> bool:
    """Re-read the desktop theme when its file changed or the link moved; True if it did."""
    global _seen
    stamp = _stamp()
    if stamp == _seen:
        return False
    _seen = stamp
    _load_desktop()
    load_persisted()
    return True


_seen = _stamp()
_load_desktop()
_active = _desktop or _active
