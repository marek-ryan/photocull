import hashlib
import os
from collections import OrderedDict
from heapq import heappop, heappush
from itertools import count
from threading import Lock
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageOps
from PyQt6.QtCore import QCoreApplication, QObject, QRunnable, QThreadPool, QTimer, pyqtSignal
from PyQt6.QtGui import QImage, QPixmap

from . import paths, video
from .media import is_video_name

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
POSTERS_MAX    = 2              # videos read at a time, one ffmpeg each
STILL_FIRST    = 1 << 30        # a video's still for a panel goes ahead of any thumbnail
SHUTDOWN_SECS  = 1.0            # the longest a quit waits for the workers

# Persistent thumbnail cache — keyed by path, mtime and size, auto-invalidates on edit
_DISK_CACHE = paths.CACHE / "thumbs"


def _stamp(path: Path) -> tuple:
    """What tells a file from the one that had its name before. The inode is
    for a replacement that kept the size and mtime."""
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size, st.st_ino)
    except (OSError, ValueError):   # ValueError: a name the system can't take
        return ()


def _disk_key(path: Path, stamp: tuple = ()) -> Path:
    """The disk thumbnail for the bytes behind a stamp, the file's current one
    by default. The size is in it too, as in the memory cache: a file written
    again within one clock tick keeps its mtime. The inode stays out, or every
    thumbnail made before it would be lost."""
    mtime_ns, size = (stamp or _stamp(path) or (0, 0))[:2]
    digest = hashlib.md5(f"{path}|{mtime_ns}|{size}".encode("utf-8", "surrogateescape")).hexdigest()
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
    closed = False   # a worker still going when the interpreter tears down finds these deleted

    def finish(self, path: Path, image: QImage | None, stamp: tuple) -> None:
        if self.closed:
            return
        if image is None:
            self.failed.emit(path, stamp)
        else:
            self.done.emit(path, image, stamp)


class _PosterTurns:
    """Keeps videos to POSTERS_MAX threads across both pools. A worker that
    finds them taken leaves its job here and gives its thread back to the
    photos; those at work do it next, the highest priority first."""

    def __init__(self):
        self._lock = Lock()
        self._running = 0
        self._stopped = False
        self._waiting: list[tuple] = []
        self._order = count()

    def run(self, priority: int, job) -> None:
        with self._lock:
            if self._stopped:
                return
            if self._running == POSTERS_MAX:
                heappush(self._waiting, (-priority, next(self._order), job))
                return
            self._running += 1
        while job is not None:
            job()
            with self._lock:
                if self._waiting:
                    job = heappop(self._waiting)[2]
                else:
                    job = None
                    self._running -= 1

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            self._waiting.clear()


class _ThumbWorker(QRunnable):
    def __init__(self, path: Path, signals: _Signals, turns: _PosterTurns, priority: int = 0):
        super().__init__()
        self.path = path
        self.signals = signals
        self.turns = turns
        self.priority = priority

    def run(self):
        if is_video_name(self.path.name) and not self._on_disk():
            self.turns.run(self.priority, self._load)
        else:
            self._load()

    def _on_disk(self) -> bool:
        try:
            return _disk_key(self.path).exists()
        except Exception:   # nothing may leave run(); _load fails on it again and says so
            return False

    def _load(self):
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
                if is_video_name(self.path.name):
                    img = video.poster(self.path, THUMB_SIZE)
                else:
                    img = Image.open(self.path)
                    img.draft("RGB", THUMB_SIZE)   # decode JPEG at reduced res (4–8× faster)
                    img = ImageOps.exif_transpose(img)
                    img.thumbnail(THUMB_SIZE, Image.Resampling.LANCZOS)
                fd, tmp = tempfile.mkstemp(dir=str(_DISK_CACHE), suffix=".jpg")
                os.close(fd)
                img.convert("RGB").save(tmp, "JPEG", quality=82, optimize=True)
                os.replace(tmp, cached)
            image = _pil_to_qimage(img)
        except Exception:
            image = None
        self.signals.finish(self.path, image, stamp)


class _FullWorker(QRunnable):
    def __init__(self, path: Path, signals: _Signals, turns: _PosterTurns, priority: int = 0):
        super().__init__()
        self.path = path
        self.signals = signals
        self.turns = turns
        self.priority = priority

    def run(self):
        if is_video_name(self.path.name):
            self.turns.run(self.priority, self._load)
        else:
            self._load()

    def _load(self):
        stamp = _stamp(self.path)
        try:
            if is_video_name(self.path.name):
                img = video.poster(self.path, FULL_MAX_SIZE)
            else:
                img = Image.open(self.path)
                img.draft("RGB", FULL_MAX_SIZE)    # decode JPEG at reduced res
                img = ImageOps.exif_transpose(img)
                if img.width > FULL_MAX_SIZE[0] or img.height > FULL_MAX_SIZE[1]:
                    img.thumbnail(FULL_MAX_SIZE, Image.Resampling.LANCZOS)
            image = _pil_to_qimage(img)
        except Exception:
            image = None
        self.signals.finish(self.path, image, stamp)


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

        self._turns = _PosterTurns()
        self._stills = count(STILL_FIRST)   # the video landed on last goes first
        self._closed = False
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)

    def shutdown(self) -> None:
        """Stop for good: a worker that outlives the interpreter aborts the
        process. Requests and results after this are dropped."""
        self._closed = True
        self.blockSignals(True)
        self._thumb_signals.closed = self._full_signals.closed = True
        self._turns.stop()
        self._thumb_pool.clear()
        self._full_pool.clear()
        deadline = time.monotonic() + SHUTDOWN_SECS
        # Again and again, since a poster ended on its first try starts the next.
        while (not (self._thumb_pool.waitForDone(10) and self._full_pool.waitForDone(10))
               and time.monotonic() < deadline):
            video.stop()

    # ── thumbnails ────────────────────────────────────────────────────────────

    def get_thumbnail(self, path: Path) -> QPixmap | None:
        if not self._fresh(self._thumb_cache, path):
            return None
        self._thumb_cache.move_to_end(path)
        return self._thumb_cache[path][0]

    def request_thumbnail(self, path: Path, priority: int = 0) -> None:
        """Queue a decode. A higher priority starts ahead of everything
        queued with a lower one."""
        if self._closed:
            return
        if self._fresh(self._thumb_cache, path) or path in self._pending_thumbs:
            return
        if self.thumb_failed(path):
            return   # same bytes failed already; a rewrite changes the stamp
        self._pending_thumbs.add(path)
        self._thumb_pool.start(_ThumbWorker(path, self._thumb_signals, self._turns, priority), priority)

    def thumb_failed(self, path: Path) -> bool:
        """The bytes now in the file already failed to decode."""
        failed = self._thumb_failed.get(path)
        return failed is not None and failed == _stamp(path)

    def thumbs_in_flight(self, videos: bool | None = None) -> int:
        """All of them, or only the videos or only the photos."""
        if videos is None:
            return len(self._pending_thumbs)
        return sum(is_video_name(p.name) is videos for p in self._pending_thumbs)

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
        if self._closed:
            return
        if self._fresh(self._full_cache, path) or path in self._pending_full:
            return
        if self._full_failed.get(path) == _stamp(path):
            return
        self._pending_full.add(path)
        self._full_pool.start(_FullWorker(path, self._full_signals, self._turns, next(self._stills)))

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
        """Photos only: a video's still costs a process, and would push photos
        out of the cache."""
        for path in paths:
            if not is_video_name(path.name):
                self.request_full(path)

    # ── invalidation ──────────────────────────────────────────────────────────

    @staticmethod
    def _fresh(cache: dict, path: Path) -> bool:
        entry = cache.get(path)
        return entry is not None and entry[1] == _stamp(path)

    def invalidate(self, path: Path, was: tuple | None = None) -> None:
        """Drop every cached copy of `path`. Call before rewriting the file so
        the stale disk thumbnail (keyed on the old stamp) is removed too, or
        after with the size and mtime it had."""
        self._thumb_cache.pop(path, None)
        self._full_cache.pop(path, None)
        self._pending_thumbs.discard(path)
        self._pending_full.discard(path)
        self._thumb_failed.pop(path, None)
        self._full_failed.pop(path, None)
        if path in self._full_lru:
            self._full_lru.remove(path)
        try:
            _disk_key(path, (was[1], was[0]) if was else ()).unlink(missing_ok=True)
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
