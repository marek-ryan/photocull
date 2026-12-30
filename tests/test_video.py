"""Pictures and info rows from ffmpeg, and how the loader shares its threads
between them and the photos."""

import shutil
import subprocess
import threading
import time

import pytest
from PyQt6.QtWidgets import QApplication

from photocull import exif, loader as loader_module, video
from photocull.loader import FULL_MAX_SIZE, THUMB_SIZE, ImageLoader

from conftest import save_photo, scene

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="ffmpeg is not installed")


def wait_for(cond, secs: float = 5.0) -> bool:
    deadline = time.monotonic() + secs
    while not cond() and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.01)
    return bool(cond())


# ── posters and info ──────────────────────────────────────────────────────────

@needs_ffmpeg
def test_a_poster_is_upright_and_fits_the_box(clip):
    img = video.poster(clip("a.mp4", "turned"), (60, 60))
    assert img.height == 60 and 44 <= img.width <= 46   # shown 120 x 160


@needs_ffmpeg
def test_a_clip_too_short_for_the_usual_moment_still_gives_its_first_frame(clip):
    assert video.poster(clip(), FULL_MAX_SIZE).size == (64, 48)   # and is not blown up


@needs_ffmpeg
def test_a_poster_keeps_the_colors_of_an_hd_clip(folder):
    path = folder / "green.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=0x20A040:s=320x240:r=5:d=1",
         "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,setparams=colorspace=bt709",
         "-c:v", "libx264", "-threads", "2", str(path)], check=True, timeout=20)
    pixel = video.poster(path, THUMB_SIZE).convert("RGB").getpixel((100, 80))
    assert all(abs(a - b) <= 8 for a, b in zip(pixel, (0x20, 0xA0, 0x40)))


@needs_ffmpeg
def test_a_broken_file_has_no_poster_and_no_rows(folder):
    path = folder / "a.mp4"
    path.write_bytes(b"not a video")
    with pytest.raises(ValueError):
        video.poster(path, THUMB_SIZE)
    assert video.describe(path) == []


@needs_ffmpeg
def test_the_info_rows_of_a_clip(clip):
    rows = dict(video.describe(clip("PXL_20250615_074208000.mp4", "turned")))
    assert list(rows) == ["Length", "Dimensions", "FPS", "Codec", "Audio", "Bitrate", "Date"]
    assert rows["Length"] == "0:02" and rows["Dimensions"] == "120 × 160"
    assert (rows["FPS"], rows["Codec"], rows["Audio"]) == ("10", "H.264", "AAC")
    assert rows["Bitrate"].endswith(" kbps")
    assert dict(video.describe(clip("b.mp4")))["Audio"] == "none"


@needs_ffmpeg
def test_the_date_row_is_the_time_the_sort_uses(clip, monkeypatch):
    monkeypatch.setattr(exif, "stamp", lambda _path: 20250615164208)
    assert dict(video.describe(clip("a.mp4", "turned")))["Date"] == "2025-06-15 16:42"


def test_without_ffmpeg_the_header_still_fills_some_rows(clip, monkeypatch):
    monkeypatch.setenv("PATH", "")
    path = clip("VID_20250615_094208.mp4", "turned")
    assert not video.available()
    assert video.describe(path) == [
        ("Length", "0:02"), ("Dimensions", "120 × 160"), ("Date", "2025-06-15 09:42")]
    with pytest.raises(OSError):
        video.poster(path, THUMB_SIZE)


@pytest.mark.parametrize("tags, camera", [
    ({"com.android.manufacturer": "Google", "com.android.model": "Pixel 8"}, "Google Pixel 8"),
    ({"com.apple.quicktime.make": "Apple", "com.apple.quicktime.model": "iPhone 15"}, "Apple iPhone 15"),
    ({"make": "Canon", "model": "Canon EOS R6"}, "Canon EOS R6"),
    ({"com.android.version": "14"}, None),
])
def test_the_camera_row_shows_only_when_the_clip_names_one(clip, monkeypatch, tags, camera):
    monkeypatch.setattr(video, "_probe", lambda _path: {"format": {"tags": tags}})
    assert dict(video.describe(clip())).get("Camera") == camera


# ── the loader ────────────────────────────────────────────────────────────────

@pytest.fixture
def loader(qapp):
    made = ImageLoader()
    yield made
    made._thumb_pool.waitForDone(10000)   # a loader freed under a worker crashes
    made._full_pool.waitForDone(10000)


class Posters:
    """Stands in for video.poster: each call waits until the test lets it go."""

    def __init__(self):
        self.asked = []
        self.running = self.most = 0
        self.go = threading.Event()
        self._lock = threading.Lock()

    def __call__(self, path, box):
        with self._lock:
            self.asked.append((path.name, box))
            self.running += 1
            self.most = max(self.most, self.running)
        self.go.wait(10)
        with self._lock:
            self.running -= 1
        return scene(0, (64, 48))


@pytest.fixture
def posters(monkeypatch):
    held = Posters()
    monkeypatch.setattr(video, "poster", held)
    yield held
    held.go.set()   # the loader's teardown waits for its threads


def test_photos_load_while_the_videos_wait_their_turn(folder, clip, loader, posters):
    clips = [clip(f"c{i}.mp4") for i in range(6)]
    photo = save_photo(scene(1), folder / "a.jpg")
    for path in clips:
        loader.request_thumbnail(path)
        loader.request_full(path)
    loader.request_thumbnail(photo)
    loader.request_full(photo)
    assert wait_for(lambda: loader.get_thumbnail(photo) and loader.get_full(photo))
    assert posters.running == 2 and loader.thumbs_in_flight(videos=True) == 6
    posters.go.set()
    assert wait_for(lambda: all(loader.get_thumbnail(p) and loader.get_full(p) for p in clips))
    assert posters.most == 2


def test_stills_go_ahead_of_the_thumbnails(clip, loader, posters):
    clips = [clip(f"c{i}.mp4") for i in range(6)]
    for path in clips[:2]:
        loader.request_thumbnail(path)
    assert wait_for(lambda: posters.running == 2)
    for path in clips[2:4]:
        loader.request_thumbnail(path)
    for path in clips[4:]:
        loader.request_full(path)
    assert wait_for(lambda: len(loader._turns._waiting) == 4)
    posters.go.set()
    assert wait_for(lambda: len(posters.asked) == 6)
    # Both turns free up at once, so the two stills may start in either order.
    assert {name for name, _ in posters.asked[2:4]} == {"c5.mp4", "c4.mp4"}


def test_a_thumbnail_on_disk_needs_no_second_poster(clip, loader, posters):
    path = clip()
    posters.go.set()
    loader.request_thumbnail(path)
    assert wait_for(lambda: loader.get_thumbnail(path))
    loader._thumb_cache.clear()
    loader.request_thumbnail(path)
    assert wait_for(lambda: loader.get_thumbnail(path))
    assert posters.asked == [("clip.mp4", THUMB_SIZE)]


def test_prefetch_leaves_videos_alone(folder, clip, loader, posters):
    photo = save_photo(scene(1), folder / "a.jpg")
    loader.prefetch([clip(), photo])
    assert wait_for(lambda: loader.get_full(photo))
    assert not posters.asked and not loader._pending_full


def test_a_clip_without_a_poster_is_asked_for_once_per_file(clip, loader, monkeypatch):
    path, asked = clip(), []

    def missing(*args):
        asked.append(args)
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr(loader_module.video, "poster", missing)
    loader.request_thumbnail(path)
    assert wait_for(lambda: loader.thumb_failed(path))
    loader.request_thumbnail(path)
    assert not loader.thumbs_in_flight() and len(asked) == 1
