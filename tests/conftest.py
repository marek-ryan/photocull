"""Shared fixtures. Every cache and data dir points at a throwaway folder
before photocull is imported, since its paths are fixed at import time."""

import os
import random
import shutil
import tempfile
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

_ROOT = Path(tempfile.mkdtemp(prefix="photocull-tests-"))
for var, sub in (
    ("XDG_CACHE_HOME", "cache"),
    ("XDG_DATA_HOME", "data"),
    ("XDG_CONFIG_HOME", "config"),
    ("XDG_RUNTIME_DIR", "run"),
):
    os.environ[var] = str(_ROOT / sub)
os.environ["PULSE_SERVER"] = "unix:/dev/null"   # and none finds a sound device
os.environ["QT_QPA_PLATFORM"] = "offscreen"   # widget tests never open a window
os.environ["THEME_CURRENT"] = str(_ROOT / "theme")   # photocull's own palette, whatever the desktop theme

from photocull import loader, media  # noqa: E402

EXIF_IFD = 0x8769
DATETIME_ORIGINAL = 0x9003
ORIENTATION = 0x0112
CLIPS = Path(__file__).parent / "clips"


def scene(seed: int, size: tuple[int, int] = (640, 480)) -> Image.Image:
    """A photo-like test image: soft overlapping shapes placed by the seed."""
    rng = random.Random(seed)
    img = Image.new("RGB", size, tuple(rng.randrange(40, 200) for _ in range(3)))
    draw = ImageDraw.Draw(img)
    w, h = size
    for _ in range(14):
        x, y = rng.randrange(w), rng.randrange(h)
        r = rng.randrange(30, 160)
        color = tuple(rng.randrange(256) for _ in range(3))
        draw.ellipse((x - r, y - r, x + r, y + r), fill=color)
    return img.filter(ImageFilter.GaussianBlur(6))


def next_frame(img: Image.Image, shift: int = 6, brightness: float = 1.04) -> Image.Image:
    """The next shot of a burst: framing nudged sideways, exposure a touch off."""
    w, h = img.size
    moved = img.crop((shift, 0, w, h)).resize((w, h))
    return ImageEnhance.Brightness(moved).enhance(brightness)


def burst(seed: int, n: int) -> list[Image.Image]:
    """n frames of one burst, each a step on from the last."""
    frames = [scene(seed)]
    while len(frames) < n:
        frames.append(next_frame(frames[-1]))
    return frames


def save_photo(img: Image.Image, path: Path, *, taken: str | None = None,
               orientation: int | None = None, quality: int = 90) -> Path:
    exif = Image.Exif()
    if taken:
        exif.get_ifd(EXIF_IFD)[DATETIME_ORIGINAL] = taken
    if orientation:
        exif[ORIENTATION] = orientation
    if path.suffix.lower() in (".jpg", ".jpeg"):
        img.save(path, "JPEG", quality=quality, exif=exif.tobytes())
    elif path.suffix.lower() in (".tif", ".tiff"):
        img.save(path, "TIFF", exif=exif.tobytes())
    else:
        img.save(path)
    return path


def save_clip(path: Path, kind: str = "silent") -> Path:
    """A real clip under any name. "silent": 64x48, 1 s, no sound, no shot
    time, header last. "turned": 2 s with sound, 160x120 shown as 120x160,
    recording started 2025-06-15 07:42:10 UTC, header first. "tail": 64x48,
    1 s of picture under 3 s of sound. "endless": 64x48, 1 s, a webm that
    stores no length. All 10 fps, h264 but for the webm."""
    shutil.copyfile(next(CLIPS.glob(f"{kind}.*")), path)
    return path


def cache_thumb(path: Path) -> None:
    """Write the thumbnail the loader would, which is what fingerprints read.
    A video gets a stand-in picture, so no test needs ffmpeg for one."""
    target = loader._disk_key(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with scene(0) if media.is_video_name(path.name) else Image.open(path) as img:
        img.thumbnail(loader.THUMB_SIZE, Image.Resampling.LANCZOS)
        img.convert("RGB").save(target, "JPEG", quality=82)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "photos"
    path.mkdir()
    return path


@pytest.fixture
def clip(folder):
    """Copies a checked-in clip into the test's folder: clip("a.mov", "turned")."""
    def copy(name: str = "clip.mp4", kind: str = "silent") -> Path:
        return save_clip(folder / name, kind)
    return copy


@pytest.fixture(autouse=True)
def no_live_refresh(monkeypatch):
    """Folder watching stays off so window tests are deterministic; the live
    refresh tests turn it back on."""
    from photocull import settings
    monkeypatch.setattr(settings, "live_refresh", False)


@pytest.fixture(autouse=True)
def saved_settings(monkeypatch):
    """What a test writes to QSettings goes back after it, since a later
    load_persisted reads it: a split window's layout, zh's hidden files."""
    from PyQt6.QtCore import QSettings
    from photocull import settings
    monkeypatch.setattr(settings, "layout", None)
    monkeypatch.setattr(settings, "show_hidden", False)
    monkeypatch.setattr(settings, "show_videos", True)
    monkeypatch.setattr(settings, "muted", False)
    qs = QSettings("photocull", "photocull")
    before = {key: qs.value(key) for key in qs.allKeys()}
    yield
    for key in qs.allKeys():
        if key not in before:
            qs.remove(key)
    for key, value in before.items():
        if qs.value(key) != value:
            qs.setValue(key, value)


@pytest.fixture(autouse=True)
def no_places():
    """A test's windows open each folder on the photo it left there, never on
    one a test before it left."""
    from photocull import jumps
    jumps._FILE.unlink(missing_ok=True)
    yield
    jumps._FILE.unlink(missing_ok=True)


@pytest.fixture(scope="session")
def qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


@pytest.fixture
def open_window(qapp):
    """Opens a MainWindow on a folder. Teardown waits for its decode threads:
    a loader freed under a running worker crashes the process."""
    from PyQt6.QtCore import QEvent, QThreadPool
    from PyQt6.QtWidgets import QApplication
    from photocull.history import pool as history_pool
    from photocull.loader import ImageLoader
    from photocull.state import AppState
    from photocull.window import MainWindow
    made = []

    def open_(folder: Path, recursive: bool = False):
        win = MainWindow(AppState.from_directory(folder, recursive), ImageLoader())
        made.append(win)
        return win

    yield open_
    for win in made:
        win._stop_work()   # or an event below starts a worker the window doesn't outlive
        win.loader._thumb_pool.waitForDone(10000)
        win.loader._full_pool.waitForDone(10000)
        win._sound_pool.waitForDone(10000)
        win._leave_watch.clear()
        win._folder_watch.blockSignals(True)
        win._relist_timer.stop()
        win._folder_check.stop()
        win.thumb_bar._feeder.stop()
    if made:
        # A file op that lands after the window is gone would call into it.
        QThreadPool.globalInstance().waitForDone(10000)
        history_pool().waitForDone(10000)
        QApplication.processEvents()
    for win in made:
        win.deleteLater()
    # The tests never run an event loop, so deleteLater alone never lands and
    # every window outlives its test with its folder watches open. A CI
    # runner allows 128 inotify instances; past that Qt polls once a second.
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
