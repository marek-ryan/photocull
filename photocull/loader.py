from pathlib import Path

from PIL import Image, ImageOps
from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

THUMB_SIZE = (220, 165)
FULL_CACHE_MAX = 12
PREFETCH_AHEAD = 3


def _pil_to_qimage(img: Image.Image) -> QImage:
    img = img.convert("RGBA")
    raw = bytes(img.tobytes("raw", "RGBA"))
    qimg = QImage(raw, img.width, img.height, img.width * 4, QImage.Format.Format_RGBA8888)
    return qimg.copy()  # owns its own data, safe across threads


class _Signals(QObject):
    done = pyqtSignal(object, object)  # Path, QImage


class _ThumbWorker(QRunnable):
    def __init__(self, path: Path, signals: _Signals):
        super().__init__()
        self.path = path
        self.signals = signals

    def run(self):
        try:
            img = Image.open(self.path)
            img = ImageOps.exif_transpose(img)
            img.thumbnail(THUMB_SIZE, Image.LANCZOS)
            self.signals.done.emit(self.path, _pil_to_qimage(img))
        except Exception:
            pass


class _FullWorker(QRunnable):
    def __init__(self, path: Path, signals: _Signals):
        super().__init__()
        self.path = path
        self.signals = signals

    def run(self):
        try:
            img = Image.open(self.path)
            img = ImageOps.exif_transpose(img)
            self.signals.done.emit(self.path, _pil_to_qimage(img))
        except Exception:
            pass


class ImageLoader(QObject):
    thumbnail_ready = pyqtSignal(object, object)  # Path, QPixmap
    full_ready = pyqtSignal(object, object)        # Path, QPixmap

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thumb_cache: dict[Path, QPixmap] = {}
        self._full_cache: dict[Path, QPixmap] = {}
        self._full_lru: list[Path] = []
        self._pending_thumbs: set[Path] = set()
        self._pending_full: set[Path] = set()

        self._thumb_signals = _Signals()
        self._thumb_signals.done.connect(self._on_thumb)

        self._full_signals = _Signals()
        self._full_signals.done.connect(self._on_full)

    # ── thumbnails ────────────────────────────────────────────────────────────

    def get_thumbnail(self, path: Path) -> QPixmap | None:
        return self._thumb_cache.get(path)

    def request_thumbnail(self, path: Path) -> None:
        if path in self._thumb_cache or path in self._pending_thumbs:
            return
        self._pending_thumbs.add(path)
        QThreadPool.globalInstance().start(_ThumbWorker(path, self._thumb_signals))

    def _on_thumb(self, path: Path, qimage: QImage) -> None:
        self._pending_thumbs.discard(path)
        pixmap = QPixmap.fromImage(qimage)
        self._thumb_cache[path] = pixmap
        self.thumbnail_ready.emit(path, pixmap)

    # ── full images ───────────────────────────────────────────────────────────

    def get_full(self, path: Path) -> QPixmap | None:
        return self._full_cache.get(path)

    def request_full(self, path: Path) -> None:
        if path in self._full_cache or path in self._pending_full:
            return
        self._pending_full.add(path)
        QThreadPool.globalInstance().start(_FullWorker(path, self._full_signals))

    def _on_full(self, path: Path, qimage: QImage) -> None:
        self._pending_full.discard(path)
        pixmap = QPixmap.fromImage(qimage)

        if path in self._full_lru:
            self._full_lru.remove(path)
        self._full_lru.append(path)

        if len(self._full_lru) > FULL_CACHE_MAX:
            evict = self._full_lru.pop(0)
            self._full_cache.pop(evict, None)

        self._full_cache[path] = pixmap
        self.full_ready.emit(path, pixmap)

    def prefetch(self, paths: list[Path]) -> None:
        for path in paths:
            self.request_full(path)
