"""Hand photos and videos to another app, through the clipboard or a drag.

A clipboard entry carries three flavors: the original file bytes, a file URL
and the plain path. Chat apps take the bytes and send the photo untouched;
file pickers take the URL; a terminal takes the text. A video goes as a file
only, without its bytes. So does a drag: a browser offered the bytes may upload
a nameless image.png.
"""

import io
from pathlib import Path

from PIL import Image
from PyQt6.QtCore import QMimeData, QUrl
from PyQt6.QtGui import QGuiApplication

from . import media

# Types a messaging app will accept straight from the clipboard.
_DIRECT = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

MAX_INLINE = 40 * 1024 * 1024   # don't push a huge file through the clipboard


def _image_payload(path: Path):
    """(mime, bytes) for the image flavor plus why it is missing, if it is.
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
        with Image.open(path) as img:
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=92)
        return ("image/jpeg", buf.getvalue()), ""
    except Exception:
        return None, unreadable


def build_mime(paths: list[Path]) -> QMimeData:
    """File URLs plus the plain paths, one per line."""
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    mime.setText("\n".join(str(p) for p in paths))
    return mime


def to_clipboard(paths: list[Path]) -> str:
    """Copy paths to the clipboard. Returns a message for the status bar."""
    asked = len(paths)
    videos = any(media.is_video_name(p.name) for p in paths)
    paths = [p for p in paths if p.exists()]
    if not paths:
        return "Nothing to copy — the file is no longer there."
    lost = asked - len(paths)

    mime = build_mime(paths)

    if asked == 1 and not videos:
        payload, why = _image_payload(paths[0])
        if payload:
            mime.setData(payload[0], payload[1])
        QGuiApplication.clipboard().setMimeData(mime)
        if payload:
            return f"Copied {paths[0].name}"
        return f"Copied {paths[0].name} as a file link only — {why}"

    QGuiApplication.clipboard().setMimeData(mime)
    if asked == 1:
        return f"Copied {paths[0].name} as a file"
    if lost:
        kind = "files" if videos else "images as files"
        return f"Copied {len(paths)} of {asked} {kind} — {lost} no longer there"
    if videos:
        return f"Copied {len(paths)} files"
    return f"Copied {len(paths)} images — as files, not as one picture"
