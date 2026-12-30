"""Plays one video at a time and hands its frames over as upright QImages, so
the panel can paint them through the same zoom and pan as a photo.

QtMultimedia is imported on first use: photos have to work without it.
"""

import os
from functools import lru_cache
from pathlib import Path

from PyQt6.QtCore import QElapsedTimer, QObject, Qt, QTimer, QUrl, pyqtSignal

_FULL_HD = 1920 * 1088
_BIG_PAINT_MS = 33      # frames above 1080p take about 20 ms each to convert
_SEEK_LOST_MS = 1000
_NEAR_US = 250_000      # frames further from a jump's target are from before it
_BACK_MS = (60, 100, 240)   # steps back where the sound outlasts the picture
_NO_QT = "Playing videos needs qt6-multimedia"


@lru_cache(maxsize=1)
def _multimedia():
    """The QtMultimedia module, or None."""
    # Qt tries every GPU interface on the machine before the first clip, which
    # froze the window for 1.8 s. These two decode, and encoding is not used.
    os.environ.setdefault("QT_FFMPEG_DECODING_HW_DEVICE_TYPES", "cuda,vaapi")
    os.environ.setdefault("QT_FFMPEG_ENCODING_HW_DEVICE_TYPES", ",")
    try:
        from PyQt6 import QtMultimedia
    except ImportError:
        return None
    return QtMultimedia


def available() -> bool:
    return _multimedia() is not None


class ClipPlayer(QObject):
    """A loaded clip keeps quiet until the first play, seek or step, so the
    still stays up. `position` is where the clip is headed while a seek runs."""

    frame = pyqtSignal(object)         # QImage
    clock = pyqtSignal(int, int)       # position, duration in ms
    playing_changed = pyqtSignal(bool)
    failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._player = None
        self._sink = None
        self._sound = None
        self._muted = False
        self._paint = QTimer(self)
        self._paint.setSingleShot(True)
        self._paint.timeout.connect(self._show)
        self._since_paint = QElapsedTimer()
        self._since_paint.start()
        self._late = QTimer(self)
        self._late.setSingleShot(True)
        self._late.setInterval(_SEEK_LOST_MS)
        self._late.timeout.connect(self._seek_over)
        self._reset()

    def _reset(self) -> None:
        self._path: Path | None = None
        self._ready = False
        self._acted = False
        self._playing = False
        self._ended = False
        self._duration = 0
        self._position = 0
        self._wanted: int | None = None   # the next seek, only the latest is kept
        self._sent: int | None = None     # the one Qt is working on
        self._last: int | None = None     # last ms with a picture, once known
        self._backed_off = 0
        self._latest = None               # newest QVideoFrame
        self._times: tuple[int, int] | None = None   # its start and end in µs

    # ── public API ────────────────────────────────────────────────────────────

    @property
    def path(self) -> Path | None:
        return self._path

    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def position(self) -> int:
        for target in (self._wanted, self._sent):
            if target is not None:
                return target
        return self._position

    @property
    def duration(self) -> int:
        return self._duration

    def load(self, path: Path, at_ms: int = 0) -> None:
        """Open `path` paused. With `at_ms` it carries on from there, and that
        frame is sent."""
        self.release()
        if not available():
            self.failed.emit(_NO_QT)
            return
        self._make_player()
        self._path = path
        if at_ms > 0:
            self._acted = True
            self._wanted = at_ms
        self._player.setSource(QUrl.fromLocalFile(str(path)))

    def play(self) -> None:
        if self._path is None or self._playing:
            return
        self._acted = True
        if self._at_end():
            self._wanted = 0
        self._set_playing(True)
        if self._ready:
            if self._wanted is not None and self._sent is None:
                self._send()
            self._start()

    def pause(self) -> None:
        if self._playing:
            self._set_playing(False)
            if self._ready:
                self._player.pause()

    def toggle(self) -> None:
        self.pause() if self._playing else self.play()

    def seek(self, ms: int) -> None:
        if self._path is None:
            return
        self._acted = True
        self._wanted = self._clamped(ms)
        if self._ready and self._sent is None:
            self._send()
        self.clock.emit(self.position, self._duration)

    def nudge(self, ms: int) -> None:
        self.seek(self.position + ms)

    def step(self, direction: int) -> None:
        """One frame on or back. Aims at the middle of the frame, since its
        edge can give the one before."""
        self.pause()
        if self._times and self._wanted is None and self._sent is None:
            start, end = self._times
            half = (end - start) // 2
            self.seek((end + half if direction > 0 else start - half) // 1000)
        else:
            self.nudge(round(direction * (self._span() or 33)))

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        if self._sound is not None:
            self._sound.setMuted(muted)
        elif self._playing and self._ready:
            self._open_sound()

    def release(self) -> None:
        """Let go of the clip. Its file is closed when this returns."""
        was_playing = self._playing
        self._paint.stop()
        self._late.stop()
        self._reset()
        if self._player is not None and not self._player.source().isEmpty():
            self._player.stop()   # alone it keeps the file open
            self._player.setSource(QUrl())
        if was_playing:
            self.playing_changed.emit(False)

    # ── internal ──────────────────────────────────────────────────────────────

    def _make_player(self) -> None:
        if self._player is not None:
            return
        qt = _multimedia()
        self._player = qt.QMediaPlayer(self)
        self._sink = qt.QVideoSink(self)
        self._player.setVideoSink(self._sink)
        self._sink.videoFrameChanged.connect(self._on_frame)
        self._player.mediaStatusChanged.connect(self._on_status)
        # Queued: whoever hears of the failure may release the player at once.
        self._player.errorOccurred.connect(self._on_error, Qt.ConnectionType.QueuedConnection)

    def _set_playing(self, playing: bool) -> None:
        if self._playing != playing:
            self._playing = playing
            self.playing_changed.emit(playing)

    def _start(self) -> None:
        self._open_sound()
        self._player.play()

    def _open_sound(self) -> None:
        """Only for a clip that is heard, on the device that is the default now."""
        if self._muted or not self._player.hasAudio():
            return
        qt = _multimedia()
        if self._sound is None:
            self._sound = qt.QAudioOutput(self)
            self._player.setAudioOutput(self._sound)
        device = qt.QMediaDevices.defaultAudioOutput()
        if self._sound.device() != device:
            self._sound.setDevice(device)

    def _span(self) -> float:
        """Length of a frame in ms, 0 before the first."""
        return (self._times[1] - self._times[0]) / 1000 if self._times else 0

    def _last_ms(self) -> int | None:
        """The furthest a seek goes: at the very end there may be no frame."""
        if self._last is not None:
            return self._last
        if self._duration <= 0:
            return None
        return max(0, self._duration - (round(self._span() / 2) or 20))

    def _clamped(self, ms: int) -> int:
        last = self._last_ms()
        return max(0, ms if last is None else min(ms, last))

    def _at_end(self) -> bool:
        if self._ended and self._wanted is None and self._sent is None:
            return True
        last = self._last_ms()
        return last is not None and self.position >= last - self._span() / 2

    def _send(self) -> None:
        self._sent, self._wanted = self._clamped(self._wanted), None
        if self._ended:
            self._ended = False
            self._player.pause()   # a stopped player takes no seek
        self._player.setPosition(self._sent + 1)   # past a frame's edge
        self._late.start()

    def _seek_over(self) -> None:
        """The seek landed, or its frame never came."""
        self._late.stop()
        if self._sent is not None:
            self._position, self._sent = self._sent, None
        if self._wanted is not None:
            self._send()

    def _on_status(self, status) -> None:
        if self._path is None:
            return
        known = _multimedia().QMediaPlayer.MediaStatus
        if status == known.LoadedMedia and not self._ready:
            self._opened()
        elif status == known.EndOfMedia and self._ready:
            self._finished()

    def _opened(self) -> None:
        if not self._player.hasVideo():
            self._fail("No video in this file")
            return
        self._ready = True
        self._duration = self._player.duration()
        if self._wanted is not None:
            self._send()
        if self._playing:
            self._start()
        else:
            self._player.pause()
        self.clock.emit(self.position, self._duration)

    def _finished(self) -> None:
        missed, self._sent = self._sent, None
        self._late.stop()
        self._ended = True
        self._set_playing(False)
        if self._wanted is None and missed is not None and self._backed_off < len(_BACK_MS):
            self._last = max(0, missed - _BACK_MS[self._backed_off])
            self._backed_off += 1
            self._wanted = self._last
        if self._wanted is not None:
            self._send()
            return
        if missed is None and self._times:
            self._last = sum(self._times) // 2000
        self._backed_off = 0
        self._position = self._duration
        self.clock.emit(self._position, self._duration)

    def _on_error(self, _error, message: str) -> None:
        # Queued, so it may be about a clip that is gone; Qt clears the error then.
        if self._path is not None and self._player.error() != _multimedia().QMediaPlayer.Error.NoError:
            self._fail(message)

    def _fail(self, message: str) -> None:
        self._paint.stop()
        self._late.stop()
        was_playing = self._playing
        self._reset()
        if was_playing:
            self.playing_changed.emit(False)
        self.failed.emit(message)

    def _on_frame(self, frame) -> None:
        # Stopping and the end of a clip send an empty frame. The ones still
        # queued from the clip before arrive ahead of this one's LoadedMedia.
        if not self._ready or not frame.isValid():
            return
        start = frame.startTime()
        times = start, max(start, frame.endTime())
        if self._sent is not None:
            target = self._sent * 1000
            if self._playing and not times[0] - _NEAR_US <= target <= times[1] + _NEAR_US:
                return
        self._times = times
        if not self._acted:
            return
        landed, self._position = self._sent, sum(times) // 2000
        if landed is not None:
            self._backed_off = 0
            if times[0] <= landed * 1000 < times[1]:
                self._position = landed
            self._sent = None
            self._seek_over()
        self._latest = _multimedia().QVideoFrame(frame)   # the argument dies with this slot
        if not self._paint.isActive():
            size = frame.size()
            cap = _BIG_PAINT_MS if size.width() * size.height() > _FULL_HD else 0
            self._paint.start(max(0, cap - self._since_paint.elapsed()))

    def _show(self) -> None:
        self._since_paint.restart()
        latest, self._latest = self._latest, None
        image = latest.toImage() if latest is not None else None
        if image is None or image.isNull():
            return
        self.frame.emit(image)
        self.clock.emit(self.position, self._duration)
