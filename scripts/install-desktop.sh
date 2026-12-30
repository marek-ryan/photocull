#!/bin/sh
set -e

PHOTOCULL_BIN=$(command -v photocull 2>/dev/null) || {
    echo "error: photocull not found on PATH" >&2
    echo "install first: pipx install . or pip install -e ." >&2
    exit 1
}

REPO_ROOT=$(cd "$(dirname "$0")/.." && pwd)
SRC="$REPO_ROOT/packaging/photocull.desktop"

if [ ! -f "$SRC" ]; then
    echo "error: $SRC not found" >&2
    exit 1
fi

DEST_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$DEST_DIR"
DEST="$DEST_DIR/photocull.desktop"

sed "s|Exec=photocull %F|Exec=$PHOTOCULL_BIN %F|" "$SRC" > "$DEST"

ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
mkdir -p "$ICON_DIR"
cp "$REPO_ROOT/packaging/photocull.svg" "$ICON_DIR/photocull.svg"

if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$DEST" && echo "desktop-file-validate: ok"
else
    echo "warning: desktop-file-validate not found, skipping validation"
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DEST_DIR"
fi

echo "installed: $DEST"
echo "Exec line: $(grep '^Exec=' "$DEST")"
echo ""
echo "to set as default image handler:"
echo "  xdg-mime default photocull.desktop image/jpeg image/heic image/heif image/png image/webp"
echo "to open videos with it too:"
echo "  xdg-mime default photocull.desktop video/mp4 video/quicktime video/3gpp video/matroska video/x-matroska video/webm video/vnd.avi"
