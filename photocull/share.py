"""Put images on the clipboard so they can be pasted into another app.

One clipboard entry carries three flavours: the original file bytes, a file URL
and the plain path. Chat apps take the bytes and send the photo untouched;
file pickers take the URL; a terminal takes the text.
"""

import io
from pathlib import Path

from PyQt6.QtCore import QMimeData, QUrl
from PyQt6.QtGui import QGuiApplication

# Types a messaging app will accept straight from the clipboard.
_DIRECT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

MAX_INLINE = 40 * 1024 * 1024   # don't push a huge file through the clipboard


def _image_payload(path: Path):
    """(mime, bytes) for the image flavour plus why it is missing, if it is.
    Transcodes what chat apps will not take."""
    unreadable = "could not be read"
    try:
        if path.stat().st_size > MAX_INLINE:
            return None, "too large for the clipboard"
    except OSError:
        return None, unreadable
    mime = _DIRECT.get(path.suffix.lower())
    try:
        if mime:
            return (mime, path.read_bytes()), ""
        from PIL import Image
        with Image.open(path) as img:
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=92)
        return ("image/jpeg", buf.getvalue()), ""
    except Exception:
        return None, unreadable


def to_clipboard(paths: list[Path]) -> str:
    """Copy paths to the clipboard. Returns a message for the status bar."""
    asked = len(paths)
    paths = [p for p in paths if p.exists()]
    if not paths:
        return "Nothing to copy — the file is no longer there."
    lost = asked - len(paths)

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    mime.setText("\n".join(str(p) for p in paths))

    if asked == 1:
        payload, why = _image_payload(paths[0])
        if payload:
            mime.setData(payload[0], payload[1])
        QGuiApplication.clipboard().setMimeData(mime)
        if payload:
            return f"Copied {paths[0].name}"
        return f"Copied {paths[0].name} as a file link only — {why}"

    QGuiApplication.clipboard().setMimeData(mime)
    if lost:
        return f"Copied {len(paths)} of {asked} images as files — {lost} no longer there"
    return f"Copied {len(paths)} images — as files, not as one picture"
