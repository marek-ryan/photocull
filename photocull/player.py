"""Plays one video at a time and hands its frames over as upright QImages, so
the panel can paint them through the same zoom and pan as a photo.

QtMultimedia is imported on first use: photos have to work without it.
"""

import os
from functools import lru_cache
from pathlib import Path

from PyQt6.QtCore import QElapsedTimer, QObject, QSize, Qt, QTimer, QUrl, pyqtSignal

_FULL_HD = 1920 * 1088
_BIG_PAINT_MS = 33      # frames above 1080p take about 20 ms each to convert
_SEEK_LOST_MS = 1000
_NEAR_US = 250_000      # frames further from a jump's target are from before it
_EMPTY_MS = 10          # a clip's end is told just after the empty frame it sends
_CLOSE_MS = 10          # shorter than a frame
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


def _inside(times: tuple[int, int], ms: int) -> int:
    """`ms` moved off the edges of its frame, where trim.cut may take the next one."""
    first, last = -(-times[0] // 1000), times[1] // 1000 - 2
    return max(first, min(ms, last))


class ClipPlayer(QObject):
    """A loaded clip keeps quiet until the first play, seek or step, so the
    still stays up. `position` is where the clip is headed while a seek runs."""

    frame = pyqtSignal(object)         # QImage
    clock = pyqtSignal(int, int)       # position, duration in ms
    landed = pyqtSignal(int, int)      # a seek's target, and its place on the frame that came when they differ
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
        self._empty = True   # the sink holds no frame
        self._late = QTimer(self)
        self._late.setSingleShot(True)
        self._late.timeout.connect(self._seek_lost)
        self._turn = QTimer(self)   # the time of a range's end frame
        self._turn.setSingleShot(True)
        self._turn.setTimerType(Qt.TimerType.PreciseTimer)
        self._turn.timeout.connect(self._start_over)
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
        self._restart = False             # play was asked before the length was known
        self._unseen: int | None = None   # a seek's target while its own frame is missing
        self._blank: int | None = None    # looking for the last picture: none from here on
        self._seen: int | None = None     # and one up to here
        self._back = 0
        self._latest = None               # newest QVideoFrame
        self._times: tuple[int, int] | None = None   # its start and end in µs
        self._range: tuple[int, int | None] | None = None   # ms
        self._past_range = False          # a seek went past its end, so play may too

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
    def settled(self) -> bool:
        """Whether no seek runs, so `position` is that of the frame sent last."""
        return all(ms is None for ms in (self._wanted, self._sent, self._unseen, self._blank))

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
        self._past_range = False
        if self._at_end() or not self._in_range():
            self._blank = None
            self._wanted = self._first_ms()
        self._restart = not self._ready
        self._set_playing(True)
        if self._ready:
            if self._wanted is not None and self._sent is None:
                self._send()
            self._start()
            self._time_end()

    def pause(self) -> None:
        self._turn.stop()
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
        self._restart = False
        self._blank = None
        self._wanted = self.clamped(ms)
        self._past_range = self._ends_before(self._wanted * 1000)
        if self._ready and self._sent is None:
            self._send()
        self.clock.emit(self.position, self._duration)

    def clamped(self, ms: int) -> int:
        """`ms` held between the first and the last frame, once the length is known."""
        last = self._last_ms()
        return max(0, ms if last is None else min(ms, last))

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

    def set_range(self, start_ms: int | None, end_ms: int | None) -> None:
        """Play loops from the frame on screen at `start_ms` through the one at
        `end_ms`. None is the clip's own start or end, None twice no range."""
        self._turn.stop()
        self._range = None if start_ms is None and end_ms is None else (start_ms or 0, end_ms)
        self._past_range = False
        if self._playing:
            if self._in_range():
                self._time_end()
            else:
                self._start_over()

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        if self._sound is not None:
            self._sound.setMuted(muted)

    def release(self) -> None:
        """Let go of the clip. Its file is closed when this returns."""
        was_playing = self._playing
        self._paint.stop()
        self._late.stop()
        self._turn.stop()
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
        # Before any clip: on one already loaded the clock jumps seconds ahead
        # and the picture stands still until it is caught up.
        self._sound = qt.QAudioOutput(self)
        self._sound.setMuted(self._muted)
        # Qt's audio thread cuts its link to the output holding a lock, and PyQt
        # then takes the GIL to look for a Python disconnectNotify. The window's
        # thread, holding the GIL, may want that lock: a release froze for good.
        # PyQt looks only once per object, so have it look now.
        self._sound.mutedChanged.connect(self.pause)
        self._sound.mutedChanged.disconnect(self.pause)
        self._player.setAudioOutput(self._sound)
        self._sink.videoFrameChanged.connect(self._on_frame)
        self._player.mediaStatusChanged.connect(self._on_status)
        # Queued: whoever hears of the failure may release the player at once.
        self._player.errorOccurred.connect(self._on_error, Qt.ConnectionType.QueuedConnection)

    def _set_playing(self, playing: bool) -> None:
        if self._playing != playing:
            self._playing = playing
            self.playing_changed.emit(playing)

    def _start(self) -> None:
        device = _multimedia().QMediaDevices.defaultAudioOutput()
        if self._sound.device() != device:
            self._sound.setDevice(device)
        self._player.play()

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

    def _at_end(self) -> bool:
        if self._blank is not None or (self._ended and self._wanted is None and self._sent is None):
            return True
        last = self._last_ms()
        return last is not None and self.position >= last - self._span() / 2

    def _first_ms(self) -> int:
        return self._range[0] if self._range else 0

    def _ends_before(self, us: int) -> bool:
        """Whether the range is over for a frame that starts at `us`."""
        end = self._range[1] if self._range else None
        return end is not None and us >= (end + 1) * 1000   # an edge falls between two ms

    def _in_range(self) -> bool:
        if self._range is None:
            return True
        if self._wanted is None and self._sent is None and self._times:
            start, end = self._times
        else:
            start = end = self.position * 1000
        return end >= self._range[0] * 1000 and not self._ends_before(start)

    def _start_over(self) -> None:
        self._wanted = self._first_ms()
        if self._ready and self._sent is None:
            self._send()

    def _time_end(self) -> None:
        """The end frame has its time also when no other comes after it."""
        if (self._playing and not self._past_range and self._sent is None and self._times
                and self._ends_before(self._times[1])):
            self._turn.start(round(self._span()))

    def _send(self) -> None:
        self._turn.stop()
        self._sent, self._wanted = self.clamped(self._wanted), None
        self._unseen = None
        if self._ended:
            self._ended = False
            self._player.pause()   # a stopped player takes no seek
        if self._empty:   # or a seek to where there is no picture goes untold
            self._fill_sink()
        self._player.setPosition(self._sent + 1)   # past a frame's edge
        self._late.start(_SEEK_LOST_MS)

    def _fill_sink(self) -> None:
        """The sink tells of an empty frame only when it held another before."""
        qt = _multimedia()
        rgb = qt.QVideoFrameFormat.PixelFormat.Format_RGBX8888
        self._sink.blockSignals(True)
        self._sink.setVideoFrame(qt.QVideoFrame(qt.QVideoFrameFormat(QSize(2, 2), rgb)))
        self._sink.blockSignals(False)
        self._empty = False

    def _seek_lost(self) -> None:
        """The seek's frame never came. Playing, the sound goes on without it."""
        missed = self._unseen if self._sent is None else self._sent
        if self._empty and not self._playing and self._wanted is None:
            self._sent = None
            self._look_back(missed)
            return
        if self._blank is not None and self._wanted is None:
            self._sent, self._seen = None, missed   # Qt is stuck on a picture there
            self._look()
            return
        self._seek_over()
        if self._sent is None:
            self._unseen = missed

    def _look_back(self, missed: int) -> None:
        """No picture at `missed`, as where the sound outlasts it: find the last
        one, back in growing steps, then halving what is left."""
        if self._blank is None:
            self._seen, self._back = None, round(self._span()) or 33
        self._blank = missed
        self._look()

    def _look(self) -> None:
        if self._seen is None and self._blank > 0:
            self._wanted = max(0, self._blank - self._back)
            self._back *= 2
            self._send()
        elif self._seen is not None and not self._closed(self._seen):
            self._wanted = (self._seen + self._blank) // 2
            self._send()
        else:
            found = self._times and self._closed(self._times[1] // 1000)
            self._blank = None
            if self._times:
                self._position = sum(self._times) // 2000
            if found:
                self._found_last()
            self.clock.emit(self._position, self._duration)

    def _closed(self, seen: int) -> bool:
        """No room for a frame between `seen` and where there are none."""
        return self._blank - seen <= _CLOSE_MS

    def _found_last(self) -> None:
        """The newest frame is the clip's last. A file without a stored length
        gets it from there."""
        if self._times:
            self._last = sum(self._times) // 2000
            self._duration = self._duration or self._times[1] // 1000

    def _seek_over(self) -> None:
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
        if self._playing and self._restart and self._at_end():
            self._wanted = self._first_ms()
        if self._wanted is not None:
            self._send()
        if self._playing:
            self._start()
        else:
            self._player.pause()
        self.clock.emit(self.position, self._duration)

    def _finished(self) -> None:
        missed = self._unseen if self._sent is None else self._sent
        self._sent = self._unseen = None
        self._late.stop()
        self._ended = True
        # Asked for at the end of a clip without a length, or there is a range
        if self._playing and (self._range or (self._restart and missed is not None)):
            if missed is None:
                self._found_last()
            self._restart = self._past_range = False
            self._start_over()
            self._start()
            return
        self._set_playing(False)
        if self._wanted is not None:
            self._send()
            return
        if missed is not None:
            self._look_back(missed)
            return
        self._found_last()
        self._position = self._duration
        self.clock.emit(self._position, self._duration)

    def _on_error(self, _error, message: str) -> None:
        # Queued, so it may be about a clip that is gone; Qt clears the error then.
        if self._path is not None and self._player.error() != _multimedia().QMediaPlayer.Error.NoError:
            self._fail(message)

    def _fail(self, message: str) -> None:
        self._paint.stop()
        self._late.stop()
        self._turn.stop()
        was_playing = self._playing
        self._reset()
        if was_playing:
            self.playing_changed.emit(False)
        self.failed.emit(message)

    def _on_frame(self, frame) -> None:
        # Stopping and the end of a clip send an empty frame. The ones still
        # queued from the clip before arrive ahead of this one's LoadedMedia.
        self._empty = not frame.isValid()
        if not self._ready:
            return
        if self._empty:
            if not self._playing and (self._sent is not None or self._unseen is not None):
                self._late.start(_EMPTY_MS)
            return
        start = frame.startTime()
        times = start, max(start, frame.endTime())
        if self._sent is not None:
            target = self._sent * 1000
            if self._playing and not times[0] - _NEAR_US <= target <= times[1] + _NEAR_US:
                return
            if self._ends_before(times[0]) and not self._ends_before(target):
                return   # on its way back into the range
        elif self._playing and not self._past_range and self._ends_before(times[0]):
            self._start_over()
            return
        self._times = times
        if self._last is not None and times[0] > self._last * 1000:
            self._last = None
        if not self._acted:
            return
        landed, target = self._sent, self._unseen if self._sent is None else self._sent
        # Asked for the ms after it, Qt gives either frame when that is the edge between two
        here = target is not None and target * 1000 < times[1] and times[0] <= (target + 1) * 1000
        self._position = _inside(times, target) if here else sum(times) // 2000
        if landed is None:
            if here or self._playing:   # a paused one may get more from before the seek
                self._unseen = None
        else:
            self._sent = None
            self._restart = False
            self._seek_over()
            if self._blank is not None:
                self._seen = times[1] // 1000
                self._look()
            elif self._sent is None and not here:
                self._unseen = landed   # maybe a frame from before the seek
        if self._unseen is None and not self._ends_before(times[0]):
            self._past_range = False
        self._time_end()
        if here and target != self._position:
            self.landed.emit(target, self._position)
        self._latest = _multimedia().QVideoFrame(frame)   # the argument dies with this slot
        if not self._paint.isActive():
            size = frame.size()
            cap = _BIG_PAINT_MS if size.width() * size.height() > _FULL_HD else 0
            self._paint.start(max(0, cap - self._since_paint.elapsed()))

    def _show(self) -> None:
        self._since_paint.restart()
        latest, self._latest = self._latest, None
        # toImage crashes on a frame the GPU fails to hand back.
        if latest is None or not latest.map(_multimedia().QVideoFrame.MapMode.ReadOnly):
            return
        latest.unmap()
        image = latest.toImage()
        if image.isNull():
            return
        self.frame.emit(image)
        self.clock.emit(self.position, self._duration)
