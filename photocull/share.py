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


def _image_payload(path: Path) -> tuple[str, bytes] | None:
    """(mime, bytes) for the image flavour, transcoding what apps won't take."""
    mime = _DIRECT.get(path.suffix.lower())
    try:
        if mime:
            if path.stat().st_size > MAX_INLINE:
                return None
            return mime, path.read_bytes()
        from PIL import Image
        with Image.open(path) as img:
            buf = io.BytesIO()
            img.convert("RGB").save(buf, "JPEG", quality=92)
        return "image/jpeg", buf.getvalue()
    except Exception:
        return None


def to_clipboard(paths: list[Path]) -> str:
    """Copy paths to the clipboard. Returns a message for the status bar."""
    paths = [p for p in paths if p.exists()]
    if not paths:
        return "Nothing to copy."

    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    mime.setText("\n".join(str(p) for p in paths))

    if len(paths) == 1:
        payload = _image_payload(paths[0])
        if payload:
            mime.setData(payload[0], payload[1])
        QGuiApplication.clipboard().setMimeData(mime)
        return f"Copied {paths[0].name}"

    QGuiApplication.clipboard().setMimeData(mime)
    return f"Copied {len(paths)} images — as files, not as one picture"
