# photocull

Keyboard-centric photo culling tool. Browse folders, mark keepers/rejects/alternates, move or copy selections to output directories.

## Requirements

- Python 3.11+
- PyQt6
- `pillow-heif` (HEIC support)
- `send2trash`

## Installation

**Binary:**

```sh
pipx install .
# or
pip install -e .
```

**Launcher / Rofi integration:**

```sh
./scripts/install-desktop.sh
```

Resolves the `photocull` binary from `PATH` and installs a `.desktop` entry to `$XDG_DATA_HOME/applications/` (default: `~/.local/share/applications/`).

**Set as default image handler (optional):**

```sh
xdg-mime default photocull.desktop image/jpeg image/heic image/heif image/png image/webp
```

## Usage

```sh
photocull [directory]
```

Open a folder of JPEGs or HEICs. Use keyboard shortcuts to mark images, then move or copy selections to an output folder. Press `?` inside the app for the full keybind reference.
