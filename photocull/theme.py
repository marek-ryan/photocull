import colorsys
from dataclasses import dataclass

from PyQt6.QtCore import QSettings
from PyQt6.QtGui import QColor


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


# ── Theme dataclass ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Theme:
    name: str
    accent_hex: str

    # Derived from accent — computed on access, not stored.
    @property
    def accent(self) -> QColor:
        return QColor(self.accent_hex)

    @property
    def bg_cursor(self) -> str:
        return _tint(self.accent_hex, "cursor_bg")

    @property
    def bg_cursor_3p(self) -> str:
        return _tint(self.accent_hex, "cursor_3p")

    @property
    def bg_parent_sel(self) -> str:
        return _tint(self.accent_hex, "parent_sel")

    @property
    def cnt_bg(self) -> str:
        return _tint(self.accent_hex, "cnt_bg")

    @property
    def cnt_border(self) -> str:
        return _tint(self.accent_hex, "cnt_border")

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


def load_persisted() -> None:
    """Load the saved theme from QSettings. Call once after QApplication exists."""
    global _active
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


# ── Fixed backgrounds / borders / foreground ─────────────────────────────────
# These do not vary across themes (dark app; only accent surfaces change).

bg              = QColor(18, 18, 18)
bg_hex          = "#121212"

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
