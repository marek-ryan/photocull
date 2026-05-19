from PyQt6.QtGui import QColor


# ── Accent / brand ────────────────────────────────────────────────────────────

accent          = QColor(65, 145, 235)      # #4191eb  — active border, count badge, browser ACC
accent_hex      = "#4191eb"

pick_color_hex  = "#e8834e"                 # orange — browser pick-mode header

# ── Backgrounds ───────────────────────────────────────────────────────────────

bg              = QColor(18, 18, 18)        # #121212  — image/grid panel fill
bg_hex          = "#121212"

bg_browser      = "#161616"                 # browser widget bg
bg_header       = "#111111"                 # browser header bar
bg_overlay      = "#0e0e0e"                 # filter bar, info overlay, base overlay
bg_marks        = "#08080f"                 # marks panel body
bg_marks_header = "#050508"                 # marks panel header strip

bg_cell         = QColor(36, 36, 36)        # #242424  — grid cell placeholder
bg_thumb        = QColor(24, 24, 24)        # #181818  — thumb bar cell bg
bg_thumb_hex    = "#181818"

bg_cursor       = "#192a3e"                 # FileBrowserWidget cursor row (sidebar)
bg_cursor_3p    = "#1d3250"                 # ThreePaneBrowser center-pane cursor
bg_parent_sel   = "#1a2535"                 # ThreePaneBrowser left-pane current-dir row

cnt_bg          = "#0d1f30"                 # image-count badge background
cnt_border      = "#1a3555"                 # image-count badge border

# ── Borders / separators ──────────────────────────────────────────────────────

border          = QColor(44, 44, 44)        # #2c2c2c  — primary border
border_hex      = "#2c2c2c"

sep_hex         = "#252535"                 # ThreePaneBrowser pane separator

# ── Foreground / text ─────────────────────────────────────────────────────────

fg              = QColor(200, 200, 200)     # #c8c8c8  — image panel filename label
fg_dir_hex      = "#c8c8e0"                 # browser directory name text
fg_dim          = QColor(75, 75, 75)        # #4b4b4b  — image panel placeholder
fg_dim_hex      = "#505060"                 # browser dim text / hint icons
fg_label        = QColor(140, 140, 140)     # #8c8c8c  — grid cell filename label
fg_thumb_hex    = "#949494"                 # thumb bar filename label

# ── Semantic (delete / selection marks) — do not theme ───────────────────────

delete_tint     = QColor(180, 30, 30, 110)  # red wash over deleted-marked image
delete_label    = QColor(220, 55, 55)       # "DEL" text in grid / thumb

mark_a          = QColor(65, 145, 235, 210) # SELECT_A badge bg  — blue (= accent)
mark_a_fg       = QColor(255, 255, 255, 230)
mark_b          = QColor(90, 181, 106, 210) # SELECT_B badge bg  — green
mark_b_fg       = QColor(255, 255, 255, 230)
mark_c          = QColor(224, 176, 74, 210) # SELECT_C badge bg  — amber
mark_c_fg       = QColor(30, 30, 30, 230)

mark_a_hex      = "#4191eb"                 # SELECT_A border / color (= accent_hex)
mark_b_hex      = "#5ab56a"
mark_c_hex      = "#e0b04a"
