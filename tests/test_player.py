"""The video player, on real clips: loading, playing, seeking, stepping, and
letting go of the file. conftest leaves no audio device to be found."""

import os
import time

import pytest
from PyQt6.QtWidgets import QApplication

from photocull import player as player_module
from photocull.player import ClipPlayer

pytestmark = pytest.mark.skipif(not player_module.available(), reason="needs QtMultimedia")

FRAME = 100   # ms, both clips run at 10 fps


def wait_for(ready, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while not ready():
        if time.monotonic() > end:
            return False
        QApplication.processEvents()
        time.sleep(0.002)
    return True


def settle(ms: int = 150) -> None:
    wait_for(lambda: False, ms / 1000)


class Heard:
    """What a player said, in order."""

    def __init__(self, player: ClipPlayer):
        self.frames, self.clocks, self.playing, self.failures = [], [], [], []
        player.frame.connect(self.frames.append)
        player.clock.connect(lambda *t: self.clocks.append(t))
        player.playing_changed.connect(self.playing.append)
        player.failed.connect(self.failures.append)


@pytest.fixture
def player(qapp):
    made = ClipPlayer()
    made.set_muted(True)
    yield made
    made.release()
    made.deleteLater()


@pytest.fixture
def heard(player):
    return Heard(player)


def opened(player: ClipPlayer, path, at_ms: int = 0) -> None:
    player.load(path, at_ms)
    assert wait_for(lambda: player.duration > 0)
    settle()   # the first frame


def landed(player: ClipPlayer, heard: Heard) -> None:
    """Waits until a seek's frame is out."""
    heard.frames.clear()
    assert wait_for(lambda: heard.frames)
    settle()


def holds_open(path) -> bool:
    fds = "/proc/self/fd"
    links = []
    for fd in os.listdir(fds):
        try:
            links.append(os.readlink(f"{fds}/{fd}"))
        except OSError:
            pass
    return str(path) in links


def test_a_loaded_clip_is_paused_and_quiet(player, heard, clip):
    path = clip()
    opened(player, path)
    assert (player.path, player.playing, player.position) == (path, False, 0)
    assert player.duration == 1000
    assert heard.frames == [] and heard.clocks == [(0, 1000)]


def test_play_sends_frames_and_stops_on_the_last(player, heard, clip):
    opened(player, clip())
    player.play()
    assert player.playing
    assert wait_for(lambda: not player.playing)
    settle()
    assert heard.playing == [True, False]
    assert len(heard.frames) >= 5
    assert not any(image.isNull() for image in heard.frames)
    assert player.position == 1000 and heard.clocks[-1] == (1000, 1000)


def test_play_after_the_end_starts_over(player, heard, clip):
    opened(player, clip())
    player.play()
    assert wait_for(lambda: not player.playing)
    settle()
    heard.clocks.clear()
    player.play()
    assert wait_for(lambda: len(heard.clocks) > 2)
    assert player.playing and heard.clocks[0][0] < 400


def test_play_on_the_last_frame_starts_over_too(player, heard, clip):
    opened(player, clip())
    player.seek(99_999)
    landed(player, heard)
    heard.clocks.clear()
    player.play()
    assert wait_for(lambda: len(heard.clocks) > 2)
    assert player.playing and heard.clocks[0][0] < 400


@pytest.mark.parametrize("name, kind, end", [("a.mp4", "turned", 2000), ("a.webm", "endless", 1000)])
def test_play_on_a_clip_reopened_at_its_end_starts_over(player, heard, clip, name, kind, end):
    player.load(clip(name, kind), end)
    player.play()
    assert wait_for(lambda: len(heard.clocks) > 3 and player.position > 100)
    assert player.playing and player.position < 900


def test_a_seek_to_the_end_after_play_stays_there_when_the_clip_opens(player, heard, clip):
    player.load(clip("a.mp4", "turned"), 1000)
    player.play()
    player.seek(99_999)
    assert wait_for(lambda: heard.playing == [True, False])
    assert min(pos for pos, _ in heard.clocks) > 1500


def test_play_before_the_clip_is_open_starts_it_when_it_is(player, heard, clip):
    player.load(clip())
    player.play()
    assert player.playing
    assert wait_for(lambda: heard.frames)


def test_a_second_toggle_before_the_clip_is_open_leaves_it_paused(player, heard, clip):
    player.load(clip())
    player.toggle()
    player.toggle()
    assert wait_for(lambda: player.duration > 0)
    settle(300)
    assert not player.playing and player.position < FRAME
    assert heard.playing == [True, False]


def test_a_seek_lands_on_the_frame_at_that_time(player, heard, clip):
    opened(player, clip("a.mp4", "turned"))
    player.seek(1250)
    assert player.position == 1250   # at once, for the seek bar
    landed(player, heard)
    start, end = player._times
    assert start <= 1_250_000 < end
    assert player.position == 1250 and not player.playing


def test_a_time_on_a_frame_edge_gives_the_frame_that_starts_there(player, heard, clip):
    opened(player, clip())
    player.seek(300)
    landed(player, heard)
    assert player._times[0] == 300_000


def test_a_turned_clip_comes_out_upright(player, heard, clip):
    opened(player, clip("a.mp4", "turned"))
    player.seek(500)
    landed(player, heard)
    assert (heard.frames[-1].width(), heard.frames[-1].height()) == (120, 160)


def test_steps_go_one_frame_each_way(player, heard, clip):
    opened(player, clip())
    player.seek(450)
    landed(player, heard)
    for direction, start in ((1, 500), (1, 600), (-1, 500), (-1, 400), (-1, 300)):
        player.step(direction)
        landed(player, heard)
        assert player._times[0] == start * 1000


def test_steps_faster_than_the_frames_come_all_count(player, heard, clip):
    opened(player, clip())
    for _ in range(4):
        player.step(1)
    landed(player, heard)
    assert wait_for(lambda: player._times[0] == 400_000)


def test_a_step_pauses(player, heard, clip):
    opened(player, clip("a.mp4", "turned"))
    player.play()
    assert wait_for(lambda: len(heard.frames) > 2)
    player.step(1)
    assert not player.playing


def test_a_step_back_from_the_end_shows_the_frame_before_the_last(player, heard, clip):
    opened(player, clip())
    player.play()
    assert wait_for(lambda: not player.playing)
    settle()
    player.step(-1)
    landed(player, heard)
    assert player._times[0] == 800_000


def test_seeks_stay_inside_the_clip(player, heard, clip):
    opened(player, clip())
    player.seek(5000)
    landed(player, heard)
    assert player._times[0] == 900_000 and player.position < 1000
    player.nudge(-5000)
    landed(player, heard)
    assert player._times[0] == 0 and player.position == 0


def test_a_seek_past_the_last_picture_backs_off_to_one(player, heard, clip):
    opened(player, clip("a.mp4", "turned"))
    player._duration = 2300   # as when the sound outlasts the picture
    player.seek(99_999)
    landed(player, heard)
    assert player._times[0] >= 1_800_000
    assert not player.playing and player.position < 2000


@pytest.mark.parametrize("target", [1700, 2300, 99_999])
def test_a_paused_seek_to_where_only_sound_is_left_shows_the_last_frame(player, heard, clip, target):
    opened(player, clip("a.mp4", "tail"))   # its sound goes on 2 s longer
    player.seek(300)
    landed(player, heard)
    player.seek(target)
    assert wait_for(lambda: player._last is not None, 10)
    settle()
    assert player._times[0] == 900_000 and player.position == 950
    assert heard.clocks[-1] == (950, player.duration)
    player.step(-1)
    landed(player, heard)
    assert player._times[0] == 800_000


def test_a_seek_from_the_search_for_the_last_frame_wins(player, heard, clip):
    opened(player, clip("a.mp4", "tail"))
    player.seek(2500)
    assert wait_for(lambda: player._blank is not None)
    player.seek(200)
    assert wait_for(lambda: player._sent is None and player._wanted is None)
    settle(300)
    assert player.position == 200 and player._times[0] == 200_000


def test_a_clip_without_a_length_has_one_once_it_ended(player, heard, clip):
    player.load(clip("a.webm", "endless"))
    player.play()
    assert wait_for(lambda: heard.playing == [True, False])
    settle()
    assert (player.position, player.duration) == (1000, 1000)
    assert heard.clocks[-1] == (1000, 1000)
    player.nudge(-300)
    landed(player, heard)
    assert player.position == 700
    player.nudge(5000)
    landed(player, heard)
    assert player._times[0] == 900_000


def test_nudges_add_up_while_the_first_is_still_landing(player, clip):
    opened(player, clip("a.mp4", "turned"))
    for _ in range(3):
        player.nudge(400)
    assert player.position == 1200


def test_a_burst_of_seeks_ends_on_the_last_and_skips_most(player, heard, clip, monkeypatch):
    opened(player, clip("a.mp4", "turned"))
    sent = []
    real = player._send
    monkeypatch.setattr(player, "_send", lambda: (sent.append(player._wanted), real()))
    for ms in range(0, 1500, 10):
        player.seek(ms)
    assert len(sent) == 1
    assert wait_for(lambda: player._sent is None)
    settle()
    assert sent == [0, 1490]
    assert player._times[0] == 1_400_000


def test_a_seek_while_playing_goes_on_from_there(player, heard, clip):
    opened(player, clip("a.mp4", "turned"))
    player.play()
    assert wait_for(lambda: len(heard.frames) > 1)
    heard.clocks.clear()
    player.seek(1500)
    assert wait_for(lambda: len(heard.clocks) > 3)
    assert player.playing
    assert all(pos >= 1500 for pos, _ in heard.clocks)   # none from before the jump


def test_a_clip_can_be_opened_where_it_was_left(player, heard, clip):
    opened(player, clip("a.mp4", "turned"), 1250)
    assert wait_for(lambda: heard.frames)
    assert player.position == 1250 and not player.playing
    assert len(heard.frames) == 1
    assert player._times[0] == 1_200_000


def test_frames_of_the_clip_before_never_reach_the_next(player, heard, clip):
    first, second = clip("a.mp4", "turned"), clip("b.mp4", "silent")
    for _ in range(5):
        opened(player, first)
        player.play()
        assert wait_for(lambda: heard.frames)
        player.load(second)
        heard.frames.clear()
        assert wait_for(lambda: player.duration == 1000)
        player.play()
        assert wait_for(lambda: heard.frames)
        assert all(image.width() == 64 for image in heard.frames)
        heard.frames.clear()


def test_release_closes_the_file(player, heard, clip):
    path = clip()
    opened(player, path)
    player.play()
    assert holds_open(path)
    player.release()
    assert not holds_open(path)
    assert (player.path, player.playing, player.position, player.duration) == (None, False, 0, 0)
    assert heard.playing == [True, False]
    heard.frames.clear()
    settle()
    assert heard.frames == []


def test_a_released_player_ignores_every_key(player, heard, clip):
    for act in (player.play, player.pause, player.toggle, player.release):
        act()
    player.seek(100)
    player.nudge(100)
    player.step(1)
    assert (heard.frames, heard.clocks, heard.playing) == ([], [], [])


def test_a_broken_file_fails_and_the_next_clip_plays(player, heard, folder, clip):
    bad = folder / "bad.mp4"
    bad.write_bytes(b"not a video" * 100)
    player.failed.connect(lambda _: player.release())   # as the window may
    player.load(bad)
    player.play()
    assert wait_for(lambda: heard.failures)
    assert not player.playing and player.path is None
    opened(player, clip())
    player.play()
    assert wait_for(lambda: heard.frames)
    assert len(heard.failures) == 1


def test_a_failure_of_a_clip_already_left_is_not_reported(player, heard, folder, clip):
    bad = folder / "bad.mp4"
    bad.write_bytes(b"not a video" * 100)
    player.load(bad)
    player.load(clip())
    assert wait_for(lambda: player.duration > 0)
    settle()
    assert heard.failures == []


@pytest.mark.parametrize("muted", [True, False])
def test_the_sound_is_there_before_the_clip_even_muted(player, clip, monkeypatch, muted):
    """Added to a clip already loaded it threw the clock seconds ahead."""
    had = []
    qt = player_module._multimedia()
    real = qt.QMediaPlayer.setSource

    class Player(qt.QMediaPlayer):
        def setSource(self, url):
            sound = self.audioOutput()
            had.append(sound is not None and sound.isMuted())
            real(self, url)

    monkeypatch.setattr(qt, "QMediaPlayer", Player)
    player.set_muted(muted)
    player.load(clip("a.mp4", "turned"))
    assert had == [muted] and player._player.audioOutput() is not None


def test_mute_works_while_it_plays(player, heard, clip):
    opened(player, clip("a.mp4", "turned"))
    player.play()
    assert wait_for(lambda: heard.frames)
    sound = player._player.audioOutput()
    player.set_muted(False)
    assert not sound.isMuted()
    player.set_muted(True)
    assert sound.isMuted() and player.playing and player._player.audioOutput() is sound


def test_a_clip_with_sound_plays_without_an_audio_device(player, heard, clip):
    assert player_module._multimedia().QMediaDevices.defaultAudioOutput().isNull()
    player.set_muted(False)
    opened(player, clip("a.mp4", "turned"))
    player.play()
    assert wait_for(lambda: player.position > 500 and len(heard.frames) > 3)


def test_a_frame_that_cannot_be_mapped_is_skipped(player, heard, clip):
    opened(player, clip())
    qt = player_module._multimedia()

    class Unmappable(qt.QVideoFrame):
        def map(self, _mode):
            return False

        def toImage(self):
            raise AssertionError("crashes Qt")

    player._latest = Unmappable()
    player._show()
    assert heard.frames == []
    player.seek(300)
    landed(player, heard)
    assert len(heard.frames) == 1


@pytest.mark.parametrize("chosen", [None, "vaapi"])
def test_a_decoder_chosen_in_the_environment_is_kept(monkeypatch, chosen):
    names = "QT_FFMPEG_DECODING_HW_DEVICE_TYPES", "QT_FFMPEG_ENCODING_HW_DEVICE_TYPES"
    for name in names:
        monkeypatch.setenv(name, chosen or "")
        if chosen is None:
            monkeypatch.delenv(name)
    player_module._multimedia.__wrapped__()
    ours = "cuda,vaapi", ","
    assert [os.environ[name] for name in names] == [chosen or own for own in ours]


def test_without_qtmultimedia_a_load_says_what_is_missing(player, heard, clip, monkeypatch):
    monkeypatch.setattr(player_module, "_multimedia", lambda: None)
    assert not player_module.available()
    player.load(clip())
    player.play()
    assert heard.failures == ["Playing videos needs qt6-multimedia"]
    assert player.path is None and not player.playing
