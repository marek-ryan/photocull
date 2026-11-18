import hashlib
import os
from collections import OrderedDict
import tempfile
from pathlib import Path

from PIL import Image, ImageOps
from PyQt6.QtCore import QObject, QRunnable, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap

from . import paths

try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    pass

THUMB_SIZE     = (220, 165)
THUMB_CACHE_MAX = 600           # ~80 MB of decoded thumbs; folders can be huge
FULL_MAX_SIZE  = (2560, 2560)   # sufficient for culling + zoom; avoids 12MP in RAM
FULL_CACHE_MAX = 12
RETRY_MS       = 250            # a file still being copied fails every read; look again at this pace

# Persistent thumbnail cache — keyed by path+mtime, auto-invalidates on edit
_DISK_CACHE = paths.CACHE / "thumbs"


def _stamp(path: Path) -> tuple:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return ()


def _disk_key(path: Path, stamp: tuple = ()) -> Path:
    """The disk thumbnail for the bytes behind a stamp, the file's current one
    by default. The size is in it too, as in the memory cache: a file written
    again within one clock tick keeps its mtime."""
    mtime_ns, size = stamp or _stamp(path) or (0, 0)
    digest = hashlib.md5(f"{path}|{mtime_ns}|{size}".encode()).hexdigest()
    return _DISK_CACHE / f"{digest}.jpg"


def _pil_to_qimage(img: Image.Image) -> QImage:
    img = img.convert("RGBA")
    raw = bytes(img.tobytes("raw", "RGBA"))
    qimg = QImage(raw, img.width, img.height, img.width * 4, QImage.Format.Format_RGBA8888)
    return qimg.copy()


class _Signals(QObject):
    # The stamp is read before the decode starts, so a file rewritten while
    # it was being read is never cached as the new bytes.
    done = pyqtSignal(object, object, object)   # Path, QImage, stamp
    failed = pyqtSignal(object, object)         # Path, stamp


class _ThumbWorker(QRunnable):
    def __init__(self, path: Path, signals: _Signals):
        super().__init__()
        self.path = path
        self.signals = signals

    def run(self):
        stamp = _stamp(self.path)
        try:
            _DISK_CACHE.mkdir(parents=True, exist_ok=True)
            cached = _disk_key(self.path, stamp)
            img = None
            if cached.exists():
                try:
                    img = Image.open(cached)
                    img.load()
                except Exception:
                    cached.unlink(missing_ok=True)   # truncated write, redo it
                    img = None
            if img is None:
                img = Image.open(self.path)
                img.draft("RGB", THUMB_SIZE)   # decode JPEG at reduced res (4–8× faster)
                img = ImageOps.exif_transpose(img)
                img.thumbnail(THUMB_SIZE, Image.Resampling.LANCZOS)
                fd, tmp = tempfile.mkstemp(dir=str(_DISK_CACHE), suffix=".jpg")
                os.close(fd)
                img.convert("RGB").save(tmp, "JPEG", quality=82, optimize=True)
                os.replace(tmp, cached)
            self.signals.done.emit(self.path, _pil_to_qimage(img), stamp)
        except Exception:
            self.signals.failed.emit(self.path, stamp)


class _FullWorker(QRunnable):
    def __init__(self, path: Path, signals: _Signals):
        super().__init__()
        self.path = path
        self.signals = signals

    def run(self):
        stamp = _stamp(self.path)
        try:
            img = Image.open(self.path)
            img.draft("RGB", FULL_MAX_SIZE)    # decode JPEG at reduced res
            img = ImageOps.exif_transpose(img)
            if img.width > FULL_MAX_SIZE[0] or img.height > FULL_MAX_SIZE[1]:
                img.thumbnail(FULL_MAX_SIZE, Image.Resampling.LANCZOS)
            self.signals.done.emit(self.path, _pil_to_qimage(img), stamp)
        except Exception:
            self.signals.failed.emit(self.path, stamp)


class ImageLoader(QObject):
    thumbnail_ready = pyqtSignal(object, object)  # Path, QPixmap
    full_ready      = pyqtSignal(object, object)  # Path, QPixmap

    def __init__(self, parent=None):
        super().__init__(parent)
        # path -> (pixmap, stamp). The stamp is what stops a same-named file
        # written over the old one from being culled as the image it replaced.
        self._thumb_cache: OrderedDict = OrderedDict()
        self._full_cache:  dict[Path, tuple] = {}
        self._full_lru:    list[Path]         = []
        self._pending_thumbs: set[Path] = set()
        self._pending_full:   set[Path] = set()

        # A file half-written when we first read it must be retried once it
        # settles, so failures are remembered by stamp, not by path.
        self._thumb_failed: dict[Path, tuple] = {}
        self._full_failed:  dict[Path, tuple] = {}

        self._thumb_signals = _Signals()
        self._thumb_signals.done.connect(self._on_thumb)
        self._thumb_signals.failed.connect(self._on_thumb_failed)

        self._full_signals = _Signals()
        self._full_signals.done.connect(self._on_full)
        self._full_signals.failed.connect(self._on_full_failed)

        # Separate pools so full-image loads never block thumbnail workers
        self._thumb_pool = QThreadPool()
        self._thumb_pool.setMaxThreadCount(4)

        self._full_pool = QThreadPool()
        self._full_pool.setMaxThreadCount(3)

    # ── thumbnails ────────────────────────────────────────────────────────────

    def get_thumbnail(self, path: Path) -> QPixmap | None:
        if not self._fresh(self._thumb_cache, path):
            return None
        self._thumb_cache.move_to_end(path)
        return self._thumb_cache[path][0]

    def request_thumbnail(self, path: Path, priority: int = 0) -> None:
        """Queue a decode. A higher priority starts ahead of everything
        queued with a lower one."""
        if self._fresh(self._thumb_cache, path) or path in self._pending_thumbs:
            return
        if self.thumb_failed(path):
            return   # same bytes failed already; a rewrite changes the stamp
        self._pending_thumbs.add(path)
        self._thumb_pool.start(_ThumbWorker(path, self._thumb_signals), priority)

    def thumb_failed(self, path: Path) -> bool:
        """The bytes now in the file already failed to decode."""
        failed = self._thumb_failed.get(path)
        return failed is not None and failed == _stamp(path)

    def thumbs_in_flight(self) -> int:
        return len(self._pending_thumbs)

    def _on_thumb_failed(self, path: Path, stamp) -> None:
        self._pending_thumbs.discard(path)
        self._thumb_failed[path] = stamp
        if stamp != _stamp(path):   # it changed mid-read
            QTimer.singleShot(RETRY_MS, lambda: self.request_thumbnail(path))

    def _on_full_failed(self, path: Path, stamp) -> None:
        self._pending_full.discard(path)
        self._full_failed[path] = stamp
        if stamp != _stamp(path):
            QTimer.singleShot(RETRY_MS, lambda: self.request_full(path))

    def _on_thumb(self, path: Path, qimage: QImage, stamp) -> None:
        self._pending_thumbs.discard(path)
        now = _stamp(path)
        if stamp != now:
            if stamp and not now:
                # Renamed or trashed mid-decode: nothing asks for the thumbnail
                # just written under the name it left.
                try:
                    _disk_key(path, stamp).unlink(missing_ok=True)
                except OSError:
                    pass
            self.request_thumbnail(path)   # these are the bytes it replaced
            return
        self._thumb_failed.pop(path, None)
        pixmap = QPixmap.fromImage(qimage)
        self._thumb_cache[path] = (pixmap, stamp)
        self._thumb_cache.move_to_end(path)
        while len(self._thumb_cache) > THUMB_CACHE_MAX:
            self._thumb_cache.popitem(last=False)
        self.thumbnail_ready.emit(path, pixmap)

    # ── full images ───────────────────────────────────────────────────────────

    def get_full(self, path: Path) -> QPixmap | None:
        if not self._fresh(self._full_cache, path):
            return None
        return self._full_cache[path][0]

    def request_full(self, path: Path) -> None:
        if self._fresh(self._full_cache, path) or path in self._pending_full:
            return
        if self._full_failed.get(path) == _stamp(path):
            return
        self._pending_full.add(path)
        self._full_pool.start(_FullWorker(path, self._full_signals))

    def _on_full(self, path: Path, qimage: QImage, stamp) -> None:
        self._pending_full.discard(path)
        if stamp != _stamp(path):
            self.request_full(path)
            return
        self._full_failed.pop(path, None)
        pixmap = QPixmap.fromImage(qimage)

        if path in self._full_lru:
            self._full_lru.remove(path)
        self._full_lru.append(path)

        if len(self._full_lru) > FULL_CACHE_MAX:
            evict = self._full_lru.pop(0)
            self._full_cache.pop(evict, None)

        self._full_cache[path] = (pixmap, stamp)
        self.full_ready.emit(path, pixmap)

    def prefetch(self, paths: list[Path]) -> None:
        for path in paths:
            self.request_full(path)

    # ── invalidation ──────────────────────────────────────────────────────────

    @staticmethod
    def _fresh(cache: dict, path: Path) -> bool:
        entry = cache.get(path)
        return entry is not None and entry[1] == _stamp(path)

    def invalidate(self, path: Path) -> None:
        """Drop every cached copy of `path`. Call before rewriting the file so
        the stale disk thumbnail (keyed on the old stamp) is removed too."""
        self._thumb_cache.pop(path, None)
        self._full_cache.pop(path, None)
        self._pending_thumbs.discard(path)
        self._pending_full.discard(path)
        self._thumb_failed.pop(path, None)
        self._full_failed.pop(path, None)
        if path in self._full_lru:
            self._full_lru.remove(path)
        try:
            _disk_key(path).unlink(missing_ok=True)
        except OSError:
            pass

    def rename(self, old: Path, new: Path) -> None:
        """`old` took the name `new`, its bytes untouched. What is cached of it
        moves to the new name, the disk thumbnail too, so nothing decodes again."""
        for held in (self._thumb_cache, self._full_cache, self._thumb_failed, self._full_failed):
            if old in held:
                held[new] = held.pop(old)
        if old in self._full_lru:
            self._full_lru[self._full_lru.index(old)] = new
        stamp = _stamp(new)   # a rename keeps the mtime and size the old key was made of
        try:
            os.replace(_disk_key(old, stamp), _disk_key(new, stamp))
        except OSError:
            pass   # none on disk yet
