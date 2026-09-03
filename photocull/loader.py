import hashlib
from pathlib import Path

from PIL import Image, ImageOps
from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

THUMB_SIZE     = (220, 165)
FULL_MAX_SIZE  = (2560, 2560)   # sufficient for culling + zoom; avoids 12MP in RAM
FULL_CACHE_MAX = 12

# Persistent thumbnail cache — keyed by path+mtime, auto-invalidates on edit
_DISK_CACHE = Path.home() / ".cache" / "photocull" / "thumbs"
_DISK_CACHE.mkdir(parents=True, exist_ok=True)


def _disk_key(path: Path) -> Path:
    mtime = int(path.stat().st_mtime * 1000)
    digest = hashlib.md5(f"{path}|{mtime}".encode()).hexdigest()
    return _DISK_CACHE / f"{digest}.jpg"


def _pil_to_qimage(img: Image.Image) -> QImage:
    img = img.convert("RGBA")
    raw = bytes(img.tobytes("raw", "RGBA"))
    qimg = QImage(raw, img.width, img.height, img.width * 4, QImage.Format.Format_RGBA8888)
    return qimg.copy()


class _Signals(QObject):
    done = pyqtSignal(object, object)  # Path, QImage


class _ThumbWorker(QRunnable):
    def __init__(self, path: Path, signals: _Signals):
        super().__init__()
        self.path = path
        self.signals = signals

    def run(self):
        try:
            cached = _disk_key(self.path)
            if cached.exists():
                img = Image.open(cached)
            else:
                img = Image.open(self.path)
                img.draft("RGB", THUMB_SIZE)   # decode JPEG at reduced res (4–8× faster)
                img = ImageOps.exif_transpose(img)
                img.thumbnail(THUMB_SIZE, Image.Resampling.LANCZOS)
                img.convert("RGB").save(cached, "JPEG", quality=82, optimize=True)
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
            img.draft("RGB", FULL_MAX_SIZE)    # decode JPEG at reduced res
            img = ImageOps.exif_transpose(img)
            if img.width > FULL_MAX_SIZE[0] or img.height > FULL_MAX_SIZE[1]:
                img.thumbnail(FULL_MAX_SIZE, Image.Resampling.LANCZOS)
            self.signals.done.emit(self.path, _pil_to_qimage(img))
        except Exception:
            pass


class ImageLoader(QObject):
    thumbnail_ready = pyqtSignal(object, object)  # Path, QPixmap
    full_ready      = pyqtSignal(object, object)  # Path, QPixmap

    def __init__(self, parent=None):
        super().__init__(parent)
        self._thumb_cache: dict[Path, QPixmap] = {}
        self._full_cache:  dict[Path, QPixmap] = {}
        self._full_lru:    list[Path]           = []
        self._pending_thumbs: set[Path] = set()
        self._pending_full:   set[Path] = set()

        self._thumb_signals = _Signals()
        self._thumb_signals.done.connect(self._on_thumb)

        self._full_signals = _Signals()
        self._full_signals.done.connect(self._on_full)

        # Separate pools so full-image loads never block thumbnail workers
        self._thumb_pool = QThreadPool()
        self._thumb_pool.setMaxThreadCount(4)

        self._full_pool = QThreadPool()
        self._full_pool.setMaxThreadCount(3)

    # ── thumbnails ────────────────────────────────────────────────────────────

    def get_thumbnail(self, path: Path) -> QPixmap | None:
        return self._thumb_cache.get(path)

    def request_thumbnail(self, path: Path) -> None:
        if path in self._thumb_cache or path in self._pending_thumbs:
            return
        self._pending_thumbs.add(path)
        self._thumb_pool.start(_ThumbWorker(path, self._thumb_signals))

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
        self._full_pool.start(_FullWorker(path, self._full_signals))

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

    # ── invalidation ──────────────────────────────────────────────────────────

    def invalidate(self, path: Path) -> None:
        """Drop every cached copy of `path`. Call before rewriting the file so
        the stale disk thumbnail (keyed on the old mtime) is removed too."""
        self._thumb_cache.pop(path, None)
        self._full_cache.pop(path, None)
        self._pending_thumbs.discard(path)
        self._pending_full.discard(path)
        if path in self._full_lru:
            self._full_lru.remove(path)
        try:
            _disk_key(path).unlink(missing_ok=True)
        except OSError:
            pass
