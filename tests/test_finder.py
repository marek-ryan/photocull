import os
import shutil
import threading
import time
from collections import OrderedDict
from pathlib import Path

import pytest
from PyQt6.QtCore import QPoint, QPointF, QRect, Qt
from PyQt6.QtGui import QKeyEvent, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from photocull import finder, settings, theme
from photocull.browser import _FIND_STEPS, FindPanel, _FolderPeek
from photocull.finder import Finder, Index, Search
from photocull.window import HelpOverlay, _key_tokens

import test_browser
from conftest import save_photo, scene
from test_browser import (
    CTRL, NONE, hover, hovered, listed, pane, send, settle as settle_ui, type_keys,
)

browser, tree = test_browser.browser, test_browser.tree   # the browser tests' fixtures


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    monkeypatch.setattr(finder, "_INDEXES", OrderedDict())


def index_of(*paths: str) -> Index:
    """Folders end in a slash."""
    index = Index(Path("/r"), False)
    index.extend((p.rstrip("/"), p.endswith("/")) for p in paths)
    index.complete = True
    return index


def ranked(index: Index, query: str, **kw) -> list[str]:
    search = Search(index, **kw)
    search.set_query(query)
    return [h.path for h in search.top()]


# ── scoring ───────────────────────────────────────────────────────────────────

def test_a_query_matches_as_a_subsequence_and_marks_its_letters():
    index = index_of("trips/tatry/", "trips/tatry/IMG_1.jpg", "travel/notes/", "berlin/")
    search = Search(index)
    search.set_query("ttry")
    hits = search.top()
    assert [h.path for h in hits] == ["trips/tatry", "trips/tatry/IMG_1.jpg"]
    assert hits[0].is_dir and not hits[1].is_dir
    assert [hits[0].path[i] for i in hits[0].marks] == list("ttry")


def test_segment_starts_beat_letters_inside_a_word():
    assert ranked(index_of("xtatry/", "a/tatry/"), "tatry") == ["a/tatry", "xtatry"]


def test_word_boundaries_and_unbroken_runs_beat_scattered_letters():
    index = index_of("dcim_xx/", "day-camera-images/", "dxcxixm/")
    assert ranked(index, "dcim") == ["dcim_xx", "day-camera-images", "dxcxixm"]


def test_a_basename_match_beats_the_same_match_in_a_parent():
    index = index_of("tatry/IMG_1.jpg", "2023/trips/tatry/")
    assert ranked(index, "tatry") == ["2023/trips/tatry", "tatry/IMG_1.jpg"]


def test_an_early_letter_at_a_word_start_beats_a_later_one():
    assert ranked(index_of("beta/", "alpha/"), "a") == ["alpha", "beta"]


def test_shorter_paths_break_ties():
    index = index_of("a/b/c/lisbon/", "a/lisbon/", "a/b/lisbon/")
    assert ranked(index, "lisbon") == ["a/lisbon", "a/b/lisbon", "a/b/c/lisbon"]


def test_smart_case():
    index = index_of("Tatry/", "tatry-2/", "TATRY/")
    assert sorted(ranked(index, "tatry")) == ["TATRY", "Tatry", "tatry-2"]
    assert ranked(index, "Tatry") == ["Tatry"]
    assert ranked(index, "TA") == ["TATRY"]


def test_an_empty_query_lists_the_shortest_paths_first():
    index = index_of("b/c/d/", "zz/", "b/", "b/c/")
    assert ranked(index, "") == ["b", "zz", "b/c", "b/c/d"]


def test_at_most_200_are_ranked():
    index = index_of(*(f"dir{i}/" for i in range(500)))
    search = Search(index)
    search.set_query("dir")
    assert len(search.top()) == 200 and search.count == 500


def test_a_big_match_set_still_finds_the_best():
    index = index_of(*(f"a{i}/b/c{i}.jpg" for i in range(5000)), "some/long/way/down/abc/")
    search = Search(index)
    search.set_query("abc")
    assert search.count == 5001 and search.top()[0].path == "some/long/way/down/abc"


def test_a_big_match_set_lists_each_path_once():
    index = index_of(*(f"I/M/G/img{i}.png" for i in range(10)),
                     *(f"I{i}/long/M/G.jpg" for i in range(1500)))
    paths = ranked(index, "IMG")
    assert len(paths) == 200 and len(set(paths)) == 200


def test_pick_mode_finds_folders_only():
    index = index_of("tatry/", "tatry/tatry.jpg")
    assert ranked(index, "tatry", dirs_only=True) == ["tatry"]
    assert ranked(index, "", dirs_only=True) == ["tatry"]


# ── incremental search ────────────────────────────────────────────────────────

def test_a_longer_query_filters_only_the_last_matches(monkeypatch):
    index = index_of("alpha/", "alps/", "bet/", "gamma/")
    search = Search(index)
    pools = []
    real = Search._filter
    monkeypatch.setattr(Search, "_filter",
                        lambda self, q, pool: pools.append(len(pool)) or real(self, q, pool))
    for query in ("a", "al", "alp"):
        search.set_query(query)
    assert pools == [4, 3, 2]
    assert [h.path for h in search.top()] == ["alps", "alpha"]


def test_backspace_brings_back_the_earlier_matches_without_a_filter(monkeypatch):
    index = index_of("alpha/", "alps/", "beta/")
    search = Search(index)
    for query in ("a", "al", "alp"):
        search.set_query(query)
    monkeypatch.setattr(Search, "_filter", lambda *a: pytest.fail("filtered again"))
    search.set_query("al")
    search.set_query("")
    assert search.count == 3


def test_a_different_query_starts_from_its_longest_typed_prefix():
    index = index_of("alpha/", "alps/", "beta/", "gamma/")
    search = Search(index)
    for query in ("a", "al", "alp", "al", "alm"):
        search.set_query(query)
    assert [h.path for h in search.top()] == []
    search.set_query("ama")
    assert [h.path for h in search.top()] == ["gamma"]


def test_items_found_later_join_the_current_query_and_its_earlier_ones():
    index = Index(Path("/r"), False)
    index.extend([("alpha", True)])
    search = Search(index)
    search.set_query("a")
    search.set_query("al")
    index.extend([("also", True), ("beta", True)])
    search.sync()
    assert sorted(h.path for h in search.top()) == ["alpha", "also"]
    search.set_query("a")
    assert search.count == 3


# ── extended search ───────────────────────────────────────────────────────────

TRIPS = ("trips/", "trips/tatry/", "trips/tatry/IMG_1.jpg", "old/trips/", "t/a/t/r/y/",
         "tatry.heic")


def test_a_quoted_term_matches_an_unbroken_run():
    assert sorted(ranked(index_of(*TRIPS), "'tatry")) == [
        "tatry.heic", "trips/tatry", "trips/tatry/IMG_1.jpg"]


def test_a_caret_term_matches_the_start_of_the_path():
    assert sorted(ranked(index_of(*TRIPS), "^trips")) == [
        "trips", "trips/tatry", "trips/tatry/IMG_1.jpg"]


def test_a_dollar_term_matches_the_end_of_the_path():
    assert ranked(index_of(*TRIPS), "trips$") == ["trips", "old/trips"]


def test_caret_and_dollar_match_the_whole_path():
    assert ranked(index_of(*TRIPS), "^trips/tatry$") == ["trips/tatry"]


def test_inverse_terms_drop_what_they_match():
    index = index_of(*TRIPS)
    assert sorted(ranked(index, "!tatry")) == ["old/trips", "t/a/t/r/y", "trips"]
    assert sorted(ranked(index, "!^trips")) == ["old/trips", "t/a/t/r/y", "tatry.heic"]
    assert sorted(ranked(index, "!trips$")) == [
        "t/a/t/r/y", "tatry.heic", "trips/tatry", "trips/tatry/IMG_1.jpg"]
    assert ranked(index, "tatry !^trips") == ["tatry.heic", "t/a/t/r/y"]


def test_only_inverse_terms_list_the_shortest_paths_first():
    index = index_of("b/c/d/", "zz/", "b/", "b/c/", "x/")
    assert ranked(index, "!x") == ["b", "zz", "b/c", "b/c/d"]


def test_a_term_with_only_its_markers_matches_everything():
    index = index_of("b/", "zz/")
    for query in ("'", "^", "!", "' ^ !"):
        assert ranked(index, query) == ["b", "zz"]
    assert ranked(index, "zz ^") == ["zz"]


def test_a_lone_dollar_and_a_second_bar_are_letters_as_in_fzf():
    index = index_of("a/", "a$/", "b|c/", "b/")
    assert ranked(index, "$") == ["a$"] and ranked(index, "!$") == ["a", "b", "b|c"]
    assert ranked(index, "a | | b") == ["b|c"]   # (a or |) and b


def test_quotes_at_both_ends_match_a_whole_word():
    index = index_of("Split 2019/", "a-split-b/", "splits/", "xsplit/")
    assert sorted(ranked(index, "'split'")) == ["Split 2019", "a-split-b"]


def test_an_inverse_quoted_term_leaves_out_fuzzy_matches():
    index = index_of("f_o_o/", "foo/", "bar/")
    assert ranked(index, "!'foo") == ["bar"] and ranked(index, "!foo") == ["bar", "f_o_o"]


def test_letters_match_without_their_accents_as_in_fzf():
    index = index_of("Výlet Tatry/", "Košice/IMG_1.jpg", "kosice-2/")
    assert ranked(index, "vylet") == ["Výlet Tatry"]
    assert ranked(index, "Vý") == ["Výlet Tatry"] and ranked(index, "vY") == []
    search = Search(index)
    search.set_query("kosice")
    hits = search.top()
    assert [h.path for h in hits] == ["kosice-2", "Košice/IMG_1.jpg"]
    assert hits[1].marks == (0, 1, 2, 3, 4, 5)   # where the letters sit in the path as written


def test_a_big_or_query_ranks_every_alternative(monkeypatch):
    monkeypatch.setattr(finder, "_RERANK", 50)
    index = index_of(*[f"beach-{i:03d}.jpg" for i in range(120)],
                     *[f"italy-{i:03d}.jpg" for i in range(30)])
    for query in ("beach | italy", "italy | beach"):
        found = ranked(index, query)
        assert any(p.startswith("italy") for p in found) and any(p.startswith("beach") for p in found)


def filtered(index: Index, *queries: str) -> int:
    """How many candidates the last query was filtered from."""
    search, pools = Search(index), []
    real = search._filter
    search._filter = lambda query, pool: pools.append(len(pool)) or real(query, pool)
    for query in queries:
        search.set_query(query)
    return pools[-1]


SPREAD = index_of("2019/beach/", "2020/crete/", "raw/c/", "a/c/", "a b/", "ab/", "zz/")


@pytest.mark.parametrize("earlier, query, matched", [
    ("2019 | 2020 b", "2019 | 2020 be", 1), ("!raw c", "!raw cr", 3), ("a !b", "a !b c", 2)])
def test_typing_on_after_a_bar_or_an_inverse_term_narrows_the_earlier_matches(
        earlier, query, matched):
    assert filtered(SPREAD, earlier, query) == matched


@pytest.mark.parametrize("earlier, query", [
    ("!b", "!bc"), ("a", "a | b"), ("ab$", "ab$c"), ("foo\\", "foo\\ b"), ("ab", "a b")])
def test_a_query_that_could_match_more_filters_everything_again(earlier, query):
    assert filtered(SPREAD, earlier, query) == len(SPREAD)


def test_a_bar_makes_its_neighbors_alternatives():
    index = index_of("2026/a.jpg", "2026/b.heic", "2026/c.png", "2025/d.jpg")
    assert sorted(ranked(index, "^2026 jpg$ | heic$")) == ["2026/a.jpg", "2026/b.heic"]


def test_typing_another_alternative_brings_its_matches_back():
    index = index_of("a.jpg", "b.heic", "c.png")
    search = Search(index)
    for query in ("j", "jp", "jpg", "jpg$", "jpg$ ", "jpg$ |", "jpg$ | ", "jpg$ | h"):
        search.set_query(query)
    assert sorted(h.path for h in search.top()) == ["a.jpg", "b.heic"]


def test_smart_case_goes_term_by_term():
    index = index_of("a/IMG_1.JPG", "a/img_2.jpg", "a/IMG_3.jpg", "a/IMG_4.png")
    assert sorted(ranked(index, "IMG jpg")) == ["a/IMG_1.JPG", "a/IMG_3.jpg"]


def test_an_escaped_space_stays_inside_its_term():
    index = index_of("summer trip/", "summer/trip/", "trip summer/")
    assert ranked(index, "summer\\ trip") == ["summer trip"]
    assert sorted(ranked(index, "summer trip")) == ["summer trip", "summer/trip", "trip summer"]


def test_typing_an_escaped_space_keeps_its_matches():
    index = index_of("summer trip/", "summer/trip/")
    search = Search(index)
    for query in ("summer", "summer\\", "summer\\ ", "summer\\ t"):
        search.set_query(query)
    assert [h.path for h in search.top()] == ["summer trip"]


def test_scores_of_every_term_add_up_and_their_marks_join():
    search = Search(index_of("xab/cd/", "ab/qq/cd/", "ab/cqd/"))
    search.set_query("ab cd")
    hits = search.top()
    assert [h.path for h in hits] == ["ab/qq/cd", "ab/cqd", "xab/cd"]
    assert hits[0].marks == (0, 1, 6, 7)


def test_typing_on_an_inverse_term_brings_matches_back():
    index = index_of("foo/", "fox/", "bar/")
    search = Search(index)
    for query in ("!", "!f", "!fo"):
        search.set_query(query)
    assert [h.path for h in search.top()] == ["bar"]
    search.set_query("!fox")
    assert [h.path for h in search.top()] == ["bar", "foo"]


def test_backspace_returns_to_an_earlier_extended_query(monkeypatch):
    index = index_of("foo/", "fox/", "bar/", "baz.jpg")
    search = Search(index)
    for query in ("b", "b ", "b !", "b !a", "b !ar"):
        search.set_query(query)
    assert [h.path for h in search.top()] == ["baz.jpg"]
    monkeypatch.setattr(Search, "_filter", lambda *a: pytest.fail("filtered again"))
    search.set_query("b !a")
    assert search.count == 0
    search.set_query("b")
    assert sorted(h.path for h in search.top()) == ["bar", "baz.jpg"]


def test_items_found_later_join_a_query_of_several_terms():
    index = Index(Path("/r"), False)
    index.extend([("trips/a.jpg", False)])
    search = Search(index)
    search.set_query("^trips !b jpg$ | heic$")
    index.extend([("trips/b.jpg", False), ("trips/c.heic", False), ("old/d.jpg", False)])
    search.sync()
    assert sorted(h.path for h in search.top()) == ["trips/a.jpg", "trips/c.heic"]


# ── walks ─────────────────────────────────────────────────────────────────────

@pytest.fixture
def files(tmp_path):
    root = tmp_path / "root"
    for rel in ("trips/tatry", "trips/node_modules/pkg", "src/__pycache__",
                ".cache/thumbs", "trips/.edits"):
        (root / rel).mkdir(parents=True)
    for rel in ("trips/tatry/IMG_1.JPG", "trips/tatry/notes.txt", "trips/node_modules/pkg/a.png",
                "trips/.hidden.jpg", ".cache/thumbs/t.jpg", "trips/.edits/e.heic", "top.webp"):
        (root / rel).touch()
    (root / "linked").symlink_to(root / "trips", target_is_directory=True)
    return root


VISIBLE = {("src", True), ("trips", True), ("trips/tatry", True),
           ("trips/tatry/IMG_1.JPG", False), ("top.webp", False)}
HIDDEN = {(".cache", True), (".cache/thumbs", True), (".cache/thumbs/t.jpg", False),
          ("trips/.edits", True), ("trips/.edits/e.heic", False), ("trips/.hidden.jpg", False)}


def backends():
    yield "python"
    yield pytest.param("fd", marks=pytest.mark.skipif(not finder._fd(), reason="no fd 9+"))


@pytest.fixture(params=list(backends()))
def walk(request, monkeypatch):
    if request.param == "python":
        monkeypatch.setattr(finder, "_fd", lambda: None)
    return finder.walk


@pytest.mark.parametrize("hidden", [False, True])
def test_walks_list_folders_and_images_and_hidden_ones_only_when_shown(walk, files, hidden):
    found = {item for batch in walk(files, hidden, threading.Event()) for item in batch}
    assert found == (VISIBLE | HIDDEN if hidden else VISIBLE)


@pytest.mark.parametrize("show", [False, True])
def test_walks_find_videos_unless_they_are_hidden(walk, files, monkeypatch, show):
    monkeypatch.setattr(settings, "show_videos", show)
    (files / "trips" / "MVI_2.MOV").touch()
    found = {item for batch in walk(files, False, threading.Event()) for item in batch}
    assert found == VISIBLE | ({("trips/MVI_2.MOV", False)} if show else set())


def test_walks_from_a_symlinked_root_or_below_one(walk, files, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(files, target_is_directory=True)
    found = {item for batch in walk(link, False, threading.Event()) for item in batch}
    assert found == VISIBLE
    below = {item for batch in walk(link / "trips", False, threading.Event()) for item in batch}
    assert below == {("tatry", True), ("tatry/IMG_1.JPG", False)}


def test_walks_stop_when_canceled(walk, files):
    cancel = threading.Event()
    cancel.set()
    assert list(walk(files, False, cancel)) == []


def test_a_find_from_the_root_skips_the_kernel_folders(monkeypatch):
    monkeypatch.setattr(finder, "_fd", lambda: "fd")
    cmd = finder.fd_command(Path("/"), False)
    assert all(f"/{name}" in cmd for name in finder.KERNEL)
    assert "/proc" not in finder.fd_command(Path("/home"), False)
    cancel = threading.Event()
    first = next(finder.walk_python(Path("/"), False, cancel))
    cancel.set()
    names = {path for path, _ in first if "/" not in path}
    assert names and not names & set(finder.KERNEL)


def test_the_python_walk_is_used_without_fd(monkeypatch, files):
    monkeypatch.setattr(finder, "_fd", lambda: None)
    monkeypatch.setattr(finder, "walk_fd", lambda *a: pytest.fail("ran fd"))
    assert list(finder.walk(files, False, threading.Event()))


@pytest.mark.skipif(shutil.which("fd") is None, reason="no fd")
def test_fd_without_folder_slashes_is_not_used(monkeypatch):
    finder._fd.cache_clear()
    monkeypatch.setattr(finder.subprocess, "run",
                        lambda *a, **kw: type("R", (), {"stdout": "fd 8.7.1\n"})())
    try:
        assert finder._fd() is None
    finally:
        finder._fd.cache_clear()


# ── background index ──────────────────────────────────────────────────────────

def settle(f: Finder) -> None:
    assert f.wait(5000)
    QApplication.processEvents()


def test_a_finder_streams_the_walk_into_its_index(qapp, files):
    f = Finder()
    done = []
    f.finished.connect(lambda: done.append(True))
    index = f.open(files, False)
    assert f.searching
    settle(f)
    assert not f.searching and done
    assert set(zip(index.paths, index.dirs)) == VISIBLE


def test_a_second_open_is_served_from_the_cache_and_walked_again(qapp, files):
    f = Finder()
    first = f.open(files, False)
    settle(f)
    f.stop()
    (files / "trips" / "round-5").mkdir()
    shutil.rmtree(files / "src")
    again = Finder()
    done = []
    again.finished.connect(lambda: done.append(True))
    assert again.open(files, False) is first and not again.searching
    settle(again)
    fresh = again.index
    assert fresh is not first and fresh.complete and done
    assert set(zip(fresh.paths, fresh.dirs)) == VISIBLE - {("src", True)} | {("trips/round-5", True)}
    assert finder._INDEXES[(files, False, True)] is fresh


def test_each_open_of_a_walked_root_walks_it_again(qapp, files):
    f = Finder()
    f.open(files, False)
    settle(f)
    (files / "round-6").mkdir()
    f.open(files, False)
    settle(f)
    assert "round-6" in f.index.paths


def test_a_walk_again_already_running_is_not_started_twice(qapp, files, monkeypatch):
    f = Finder()
    f.open(files, False)
    settle(f)
    gate = threading.Event()
    walks = []

    def slow(root, hidden, cancel):
        walks.append(root)
        gate.wait(5)
        yield [("a", True)]

    monkeypatch.setattr(finder, "walk", slow)
    cached = f.open(files, False)
    assert f.open(files, False) is cached
    gate.set()
    settle(f)
    assert walks == [files] and f.index.paths == ["a"]


def test_a_stopped_walk_again_keeps_the_cached_index(qapp, files, monkeypatch):
    f = Finder()
    first = f.open(files, False)
    settle(f)
    monkeypatch.setattr(finder, "walk", lambda root, hidden, cancel: iter([[("a", True)]]))
    f.open(files, False)
    f.stop()
    settle(f)
    assert finder._INDEXES[(files, False, True)] is first and f.index is None


def test_showing_hidden_files_walks_again(qapp, files):
    f = Finder()
    plain = f.open(files, False)
    settle(f)
    shown = f.open(files, True)
    assert shown is not plain and f.searching
    settle(f)
    assert set(zip(shown.paths, shown.dirs)) == VISIBLE | HIDDEN


def test_hiding_the_videos_walks_again(qapp, files, monkeypatch):
    (files / "trips" / "MVI_2.MOV").touch()
    f = Finder()
    f.open(files, False)
    settle(f)
    assert "trips/MVI_2.MOV" in f.index.paths
    monkeypatch.setattr(settings, "show_videos", False)
    index = f.open(files, False)
    assert f.searching
    settle(f)
    assert set(zip(index.paths, index.dirs)) == VISIBLE


def test_the_same_root_keeps_its_running_walk(qapp, files, monkeypatch):
    gate = threading.Event()

    def slow(root, hidden, cancel):
        gate.wait(5)
        yield [("a", True)]

    monkeypatch.setattr(finder, "walk", slow)
    f = Finder()
    index = f.open(files, False)
    assert f.open(files, False) is index
    gate.set()
    settle(f)
    assert index.paths == ["a"]


def test_batches_from_a_replaced_walk_are_dropped(qapp, files, tmp_path, monkeypatch):
    gate = threading.Event()

    def walk(root, hidden, cancel):
        if root == files:
            gate.wait(5)   # still running when it is replaced
        yield [(root.name, True)]

    monkeypatch.setattr(finder, "walk", walk)
    f = Finder()
    stale = f.open(files, False)
    other = tmp_path / "other"
    other.mkdir()
    fresh = f.open(other, False)
    gate.set()
    settle(f)
    assert stale.paths == [] and not stale.complete
    assert fresh.paths == ["other"] and fresh.complete
    assert list(finder._INDEXES) == [(other, False, True)]


def test_a_stopped_walk_is_not_cached(qapp, files):
    f = Finder()
    f.open(files, False)
    f.stop()
    settle(f)
    assert not finder._INDEXES and f.index is None


# ── in the browsers ───────────────────────────────────────────────────────────

def finish(browser) -> None:
    assert browser._finder.wait(5000)
    QApplication.processEvents()


def find(browser, query: str = "") -> None:
    send(browser, Qt.Key.Key_Slash, "/")
    type_keys(browser, query)
    finish(browser)


def panel(browser) -> FindPanel:
    return browser._find_panel


def found(browser) -> list[str]:
    """The matches the panel lists, best first."""
    return [h.path + "/" if h.is_dir else h.path for h in panel(browser)._hits]


def wait_for(cond, secs: float = 5) -> None:
    deadline = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < deadline
        QApplication.processEvents()
        time.sleep(0.005)


def test_slash_finds_folders_and_images_below_the_folder(browser, tree):
    find(browser, "img")
    assert found(browser) == ["alpha/IMG_0.jpg", "alpha/IMG_1.jpg", "gamma/IMG_0.jpg"]
    assert browser._current == tree and panel(browser).isVisible()
    assert (panel(browser)._count, panel(browser)._total) == (3, 7)
    send(browser, Qt.Key.Key_Backspace)
    send(browser, Qt.Key.Key_Backspace)
    send(browser, Qt.Key.Key_Backspace)
    assert found(browser) == ["beta/", "alpha/", "gamma/", "gamma/inner/", "alpha/IMG_0.jpg",
                              "alpha/IMG_1.jpg", "gamma/IMG_0.jpg"]


def test_the_panel_covers_the_window_with_the_best_match_on_the_bottom_row(browser, tree):
    find(browser, "a")
    shown, host = panel(browser), browser.window()
    assert shown.geometry() == host.rect()
    bottom = shown._list_bottom()
    assert shown._index_at(QPoint(20, bottom - 2)) == 0
    assert shown._index_at(QPoint(20, bottom - shown._ROW_H - 2)) == 1
    host.resize(host.width() + 40, host.height() + 30)
    QApplication.processEvents()
    assert shown.geometry() == host.rect()


def test_found_paths_dim_their_folders_and_light_the_match(browser, tree):
    accent, dirs, name = theme.accent_hex, FindPanel._DIR_PART, theme.fg_dir_hex
    find(browser, "gin")
    shown = panel(browser)
    assert shown._segments(shown._hits[0], 900) == [
        ("g", accent), ("amma/", dirs), ("in", accent), ("ner/", name)]
    send(browser, Qt.Key.Key_Escape)
    find(browser, "ig")
    image = FindPanel.IMAGE
    assert shown._segments(shown._hits[0], 900) == [
        ("alpha/", dirs), ("I", accent), ("M", image), ("G", accent), ("_0.jpg", image)]


def test_a_long_path_is_cut_from_the_left_so_its_name_stays(browser, tree):
    deep = tree / "gamma" / "inner" / "a-folder-name-far-too-long-for-the-room"
    deep.mkdir()
    find(browser, "room")
    shown = panel(browser)
    texts = [text for text, _ in shown._segments(shown._hits[0], 200)]
    assert texts[0].startswith("…") and "".join(texts).endswith("-room/")


def test_ctrl_jk_ctrl_np_and_arrows_move_up_and_down_the_screen(browser, tree):
    find(browser, "a")
    host = browser.parent()
    moves = [(Qt.Key.Key_K, CTRL, 1), (Qt.Key.Key_P, CTRL, 2), (Qt.Key.Key_Up, None, 3),
             (Qt.Key.Key_J, CTRL, 2), (Qt.Key.Key_N, CTRL, 1), (Qt.Key.Key_Down, None, 0),
             (Qt.Key.Key_Down, None, 0)]
    for key, mods, hit in moves:
        send(browser, key, mods=mods or Qt.KeyboardModifier.NoModifier)
        assert browser._hit == hit and panel(browser)._hit == hit
    assert host.keys == [] and browser._finding


def test_page_up_and_down_move_a_screen_of_matches(browser, tree):
    for i in range(60):
        (tree / f"a{i:02d}").mkdir()
    find(browser, "a")
    page = panel(browser).rows()
    send(browser, Qt.Key.Key_PageUp)
    assert browser._hit == page
    send(browser, Qt.Key.Key_PageUp)
    send(browser, Qt.Key.Key_PageUp)
    assert browser._hit == min(3 * page, len(browser._hits) - 1)
    for _ in range(4):
        send(browser, Qt.Key.Key_PageDown)
    assert browser._hit == 0


def test_ctrl_w_drops_the_last_word(browser, tree):
    find(browser, "gam inn")
    send(browser, Qt.Key.Key_W, mods=CTRL)
    assert panel(browser)._query == "gam "
    send(browser, Qt.Key.Key_W, mods=CTRL)
    assert panel(browser)._query == "" and browser._finding


def test_space_separated_terms_all_have_to_match(browser, tree):
    find(browser, "alp img")
    assert found(browser) == ["alpha/IMG_0.jpg", "alpha/IMG_1.jpg"]
    send(browser, Qt.Key.Key_Escape)
    find(browser, "img !alpha")
    assert found(browser) == ["gamma/IMG_0.jpg"]


def test_a_click_picks_a_match_and_a_double_click_opens_it(browser, tree):
    find(browser, "a")
    shown = panel(browser)
    second = QPoint(20, shown._list_bottom() - shown._ROW_H - 2)
    QTest.mouseClick(shown, Qt.MouseButton.LeftButton, pos=second)
    assert browser._hit == 1 and browser._finding
    target = browser._hits[1]
    QTest.mouseDClick(shown, Qt.MouseButton.LeftButton, pos=second)
    assert not browser._finding and not shown.isVisible()
    if target.is_dir:
        assert browser._current == tree / target.path


def test_the_wheel_steps_a_match_a_notch_either_way_in_small_parts(browser, tree):
    find(browser, "a")
    shown = panel(browser)

    def roll(delta, times):
        for _ in range(times):
            QApplication.sendEvent(shown, QWheelEvent(
                QPointF(20, 100), QPointF(20, 100), QPoint(), QPoint(0, delta),
                Qt.MouseButton.NoButton, NONE, Qt.ScrollPhase.NoScrollPhase, False))

    roll(15, 8)   # a touchpad's notch up the screen
    assert browser._hit == 1
    roll(-15, 3)
    assert browser._hit == 1
    roll(-15, 5)
    assert browser._hit == 0


def test_a_click_above_the_top_row_picks_nothing(browser, tree):
    for i in range(60):
        (tree / f"a{i:02d}").mkdir()
    find(browser, "a")
    shown = panel(browser)
    top = shown._list_bottom() - shown.rows() * shown._ROW_H
    assert shown._index_at(QPoint(20, top)) == shown.rows() - 1
    assert shown._index_at(QPoint(20, top - 1)) is None


@pytest.mark.parametrize("height", [129, 200, 420])
def test_folder_thumbnails_fit_under_the_title_and_a_row(qapp, tree, height):
    for i in range(3):
        save_photo(scene(i), tree / "alpha" / f"IMG_{i}.jpg")
    peek = _FolderPeek()
    peek.resize(560, height)
    peek.show_folder(tree / "alpha", "alpha/")
    tile = peek._thumb_size()
    room = height - 2 * peek._PAD - 2 * peek._ROW_H - 12
    assert tile.isEmpty() or (tile.height() <= room and abs(tile.width() * 3 - tile.height() * 4) < 4)


def test_a_found_folder_lists_in_the_browser_sort(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "show_hidden", False)
    monkeypatch.setattr(settings, "browser_sort", "mtime")
    monkeypatch.setattr(settings, "browser_sort_reverse", False)
    root = tmp_path / "found"
    for name, stamp in (("early", 1000), ("late", 2000)):
        (root / name).mkdir(parents=True)
        os.utime(save_photo(scene(1, (64, 48)), root / name / "IMG_0.jpg"), (stamp, stamp))
    for i, stamp in enumerate((1000, 3000, 2000)):
        os.utime(save_photo(scene(i, (64, 48)), root / f"IMG_{i}.jpg"), (stamp, stamp))
    peek = _FolderPeek()
    peek.show_folder(root, "found/")
    assert [row[0] for row in peek._rows] == [
        "late/", "early/", "IMG_1.jpg", "IMG_2.jpg", "IMG_0.jpg"]
    assert list(peek._thumbs) == [root / n for n in ("IMG_1.jpg", "IMG_2.jpg", "IMG_0.jpg")]


def test_letters_go_into_the_query_not_the_browser_keys(browser, tree):
    find(browser, "jkhlqeonm")
    assert browser._search.query == "jkhlqeonm" and browser._current == tree
    assert browser.parent().keys == [] and browser._finding


def test_enter_on_a_found_folder_goes_there(browser, tree):
    find(browser, "inner")
    send(browser, Qt.Key.Key_Return)
    assert browser._current == tree / "gamma" / "inner"
    assert not browser._finding and not panel(browser).isVisible()


def test_enter_on_a_found_image_opens_it(browser, tree):
    opened = []
    browser.directory_selected.connect(opened.append)
    find(browser, "gaimg")
    send(browser, Qt.Key.Key_Return)
    assert opened == [tree / "gamma" / "IMG_0.jpg"]
    assert not browser._finding and browser._current == tree


def test_escape_leaves_the_folder_listing_and_cursor_as_they_were(browser, tree):
    hover(browser, tree / "gamma")
    rows = list(pane(browser)._rows)
    find(browser, "inner")
    assert found(browser) == ["gamma/inner/"] and pane(browser)._rows == rows
    send(browser, Qt.Key.Key_Escape)
    assert pane(browser)._rows == rows and hovered(browser) == tree / "gamma"
    assert not browser._finding and not panel(browser).isVisible()


def test_escape_puts_a_hand_scrolled_list_back_where_it_was(browser, tree):
    for i in range(40):
        (tree / "many" / f"d{i:02d}").mkdir(parents=True)
    browser.set_directory(tree / "many")
    settle_ui()
    bar = pane(browser).verticalScrollBar()
    bar.setValue(300)
    pane(browser)._scrolled_by_hand(0)
    find(browser, "d1")
    settle_ui()
    send(browser, Qt.Key.Key_Escape)
    settle_ui()
    assert bar.value() == 300


def test_backspace_on_an_empty_query_closes_the_finder(browser, tree):
    find(browser, "al")
    send(browser, Qt.Key.Key_Backspace)
    send(browser, Qt.Key.Key_Backspace)
    assert browser._finding and browser._search.query == ""
    send(browser, Qt.Key.Key_Backspace)
    assert not browser._finding and browser._current == tree
    assert "alpha" in listed(browser)


def test_hidden_folders_are_found_only_with_hidden_files_shown(browser, tree, monkeypatch):
    find(browser, "secret")
    assert found(browser) == []
    monkeypatch.setattr(settings, "show_hidden", True)
    browser.set_directory(browser._current)   # what the window's hidden toggle does
    assert browser._finding and panel(browser)._query == "secret"
    finish(browser)
    assert found(browser) == [".secret/"]
    send(browser, Qt.Key.Key_Escape)
    assert ".secret" in listed(browser)


def test_a_video_toggle_mid_find_finds_again(browser, tree, monkeypatch):
    (tree / "alpha" / "surf.mp4").touch()
    find(browser, "surf")
    assert found(browser) == ["alpha/surf.mp4"]
    monkeypatch.setattr(settings, "show_videos", False)
    browser.set_directory(browser._current)   # what the window's video toggle does
    assert browser._finding and panel(browser)._query == "surf"
    finish(browser)
    assert found(browser) == []


def test_a_walk_left_running_by_a_closed_find_ends_at_a_video_toggle(browser, tree, monkeypatch):
    gate = threading.Event()

    def walk(root, hidden, cancel):
        gate.wait(5)
        yield [("alpha", True)]

    monkeypatch.setattr(finder, "walk", walk)
    send(browser, Qt.Key.Key_Slash, "/")
    send(browser, Qt.Key.Key_Escape)
    monkeypatch.setattr(settings, "show_videos", False)
    browser.set_directory(browser._current)
    gate.set()
    settle(browser._finder)
    assert not finder._INDEXES


def test_escape_after_a_hidden_toggle_mid_find_puts_the_cursor_back(browser, tree, monkeypatch):
    hover(browser, tree / "gamma")
    find(browser, "secret")
    monkeypatch.setattr(settings, "show_hidden", True)
    browser.set_directory(browser._current)
    finish(browser)
    assert found(browser) == [".secret/"]
    send(browser, Qt.Key.Key_Escape)
    assert hovered(browser) == tree / "gamma" and test_browser.cursor_on_screen(browser)


def test_the_count_says_searching_while_the_walk_runs(browser, tree, monkeypatch):
    gate = threading.Event()

    def walk(root, hidden, cancel):
        yield [("alpha", True)]
        gate.wait(5)
        yield [("alps", True), ("beta", True)]

    monkeypatch.setattr(finder, "walk", walk)
    send(browser, Qt.Key.Key_Slash, "/")
    type_keys(browser, "al")
    wait_for(lambda: found(browser) == ["alpha/"])
    assert panel(browser)._searching
    gate.set()
    finish(browser)
    assert found(browser) == ["alps/", "alpha/"]
    assert (panel(browser)._count, panel(browser)._total, panel(browser)._searching) == (2, 3, False)


def test_a_second_find_shows_the_cached_results_then_folds_in_the_changes(
        browser, tree, monkeypatch):
    find(browser, "round")
    assert found(browser) == []
    send(browser, Qt.Key.Key_Escape)
    (tree / "alpha" / "round-5").mkdir()
    (tree / "beta").rmdir()
    gate = threading.Event()
    real = finder.walk

    def slow(root, hidden, cancel):
        gate.wait(5)
        yield from real(root, hidden, cancel)

    monkeypatch.setattr(finder, "walk", slow)
    send(browser, Qt.Key.Key_Slash, "/")
    type_keys(browser, "bet")
    assert found(browser) == ["beta/"]   # the cached index, at once
    gate.set()
    finish(browser)
    assert found(browser) == [] and panel(browser)._query == "bet"
    for _ in range(3):
        send(browser, Qt.Key.Key_Backspace)
    type_keys(browser, "round")
    assert found(browser) == ["alpha/round-5/"]


def test_a_walk_again_keeps_the_cursor_on_its_hit(browser, tree):
    find(browser, "a")
    send(browser, Qt.Key.Key_Escape)
    send(browser, Qt.Key.Key_Slash, "/")
    type_keys(browser, "a")
    send(browser, Qt.Key.Key_K, mods=CTRL)
    held = browser._hits[browser._hit].path
    (tree / "alpha" / "zz-new").mkdir()
    finish(browser)
    assert browser._hits[browser._hit].path == held


def test_pick_mode_finds_folders_only_in_the_browser(browser, tree):
    browser.set_mode("pick")
    find(browser, "a")
    assert found(browser) == ["alpha/", "beta/", "gamma/", "gamma/inner/"]
    assert panel(browser)._dirs_only and panel(browser)._total == 4


def test_restyle_keeps_the_results(browser, tree):
    find(browser, "inner")
    browser.restyle()
    assert found(browser) == ["gamma/inner/"]


def test_a_sort_from_the_other_browser_keeps_the_results(browser, tree, monkeypatch):
    hover(browser, tree / "beta")
    find(browser, "inner")
    monkeypatch.setattr(settings, "browser_sort", "name")
    monkeypatch.setattr(settings, "browser_sort_reverse", True)
    browser.resort()
    assert browser._finding and found(browser) == ["gamma/inner/"]
    send(browser, Qt.Key.Key_Escape)
    assert listed(browser) == ["gamma", "beta", "alpha"] and hovered(browser) == tree / "beta"


def test_hiding_the_browser_closes_the_finder(browser, tree):
    find(browser, "inner")
    browser.hide()
    assert not browser._finding and not browser._finder.searching
    assert not panel(browser).isVisible()
    browser.show()
    assert "alpha" in listed(browser)


def test_the_preview_lists_a_found_folder_and_shows_a_found_image(browser, tree):
    os.utime(tree / "alpha" / "IMG_1.jpg", (0, 0))   # newest first; IMG_1 can land a clock tick later
    find(browser, "alpha")
    shown = panel(browser)
    assert found(browser)[:2] == ["alpha/", "alpha/IMG_0.jpg"]
    assert shown._side.currentWidget() is shown._folder
    assert [name for name, _, _ in shown._folder._rows] == ["IMG_0.jpg", "IMG_1.jpg"]
    assert shown._folder._count == "2 photos"
    send(browser, Qt.Key.Key_K, mods=CTRL)
    assert shown._side.currentWidget() is shown._image
    assert shown._image._name == "IMG_0.jpg"


def test_the_preview_waits_for_the_top_hit_to_change(browser, tree, monkeypatch):
    find(browser, "al")
    shown = panel(browser)
    listed_again = []
    real = shown._folder.show_folder
    monkeypatch.setattr(shown._folder, "show_folder",
                        lambda *a: listed_again.append(a[0]) or real(*a))
    type_keys(browser, "ph")
    assert listed_again == [] and found(browser)[0] == "alpha/"
    type_keys(browser, "x")
    assert listed_again == [] and not shown._side.isVisible()


def test_the_preview_follows_the_cursor_back_to_an_unchanged_top_hit(browser, tree):
    find(browser, "al")
    shown = panel(browser)
    send(browser, Qt.Key.Key_K, mods=CTRL)
    assert shown._side.currentWidget() is shown._image
    type_keys(browser, "p")
    assert browser._hit == 0 and shown._shown == tree / "alpha"
    send(browser, Qt.Key.Key_K, mods=CTRL)
    send(browser, Qt.Key.Key_Backspace)
    assert browser._hit == 0 and shown._side.currentWidget() is shown._folder


def test_f_still_filters(browser, tree):
    send(browser, Qt.Key.Key_F, "f")
    type_keys(browser, "am")
    assert listed(browser) == ["gamma"] and not browser._finding


# ── inside the main window ────────────────────────────────────────────────────

@pytest.fixture
def win(open_window, tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "trip" / "day1").mkdir(parents=True)
    save_photo(scene(0), home / "trip" / "start.jpg")
    for i in range(2):
        save_photo(scene(i + 1), home / "trip" / "day1" / f"IMG_{i}.jpg")
    monkeypatch.setattr(settings, "show_hidden", False)
    w = open_window(home / "trip")
    w.show()
    w.activateWindow()
    QApplication.processEvents()
    return w


@pytest.mark.parametrize("where", ["sidebar", "overlay"])
def test_a_found_image_opens_its_folder_at_that_image(win, where):
    day1 = win.state.directory / "day1"
    if where == "sidebar":
        win._open_sidebar()
        browser = win._sidebar
    else:
        win._open_overlay("open")
        browser = win._embedded_browser
    find(browser, "img1")
    send(browser, Qt.Key.Key_Return)
    assert win.state.directory == day1
    assert win.state.images[win.panel_imgs[0]] == day1 / "IMG_1.jpg"
    assert not win._browser_active


@pytest.mark.parametrize("where", ["sidebar", "overlay"])
def test_the_panel_covers_the_window_above_the_strip(win, where):
    if where == "sidebar":
        win._open_sidebar()
        browser = win._sidebar
    else:
        win._open_overlay("open")
        browser = win._embedded_browser
    find(browser, "img")
    shown = panel(browser)
    strip = win.thumb_bar.mapTo(win, QPoint(0, 0)).y()
    assert shown.isVisible() and shown.geometry() == QRect(0, 0, win.width(), strip)
    win.resize(win.width() - 100, win.height() - 60)
    QApplication.processEvents()
    strip = win.thumb_bar.mapTo(win, QPoint(0, 0)).y()
    assert shown.geometry() == QRect(0, 0, win.width(), strip)


def test_the_preview_loads_a_found_folders_first_photos_and_a_found_photo(win):
    win._open_sidebar()
    browser = win._sidebar
    day1 = win.state.directory / "day1"
    for i, stamp in enumerate((2000, 1000)):   # newest first, as the browser lists them
        os.utime(day1 / f"IMG_{i}.jpg", (stamp, stamp))
    find(browser, "day1")
    shown = panel(browser)
    assert shown._side.currentWidget() is shown._folder
    assert list(shown._folder._thumbs) == [day1 / "IMG_0.jpg", day1 / "IMG_1.jpg"]
    wait_for(lambda: None not in shown._folder._thumbs.values())
    send(browser, Qt.Key.Key_K, mods=CTRL)
    assert shown._side.currentWidget() is shown._image
    wait_for(lambda: shown._full)
    assert shown._image._pixmap is win.loader.get_full(shown._shown)


def test_z_in_the_sidebar_finder_is_typed_not_a_chord(win):
    win._open_sidebar()
    find(win._sidebar, "z")
    assert win._chord_prefix is None and win._sidebar._search.query == "z"


def test_z_in_the_overlay_finder_is_typed_not_a_chord(win):
    win._open_overlay("open")
    browser = win._embedded_browser
    find(browser, "d")
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Z, NONE, "z"))
    assert win._chord_prefix is None and browser._search.query == "dz"


def test_ctrl_jk_in_the_sidebar_finder_keep_the_focus(win):
    win._open_sidebar()
    find(win._sidebar, "")
    send(win._sidebar, Qt.Key.Key_K, mods=CTRL)
    assert win._sidebar_has_focus() and win._sidebar._hit == 1


def test_other_ctrl_keys_in_the_sidebar_finder_stay_in_the_finder(win):
    win._open_sidebar()
    find(win._sidebar, "da")
    mode = win.mode
    for key, text in ((Qt.Key.Key_X, "\x18"), (Qt.Key.Key_E, "\x05"), (Qt.Key.Key_2, "2")):
        send(win._sidebar, key, text, mods=CTRL)
    assert not win.state.marks and not win.state.selections and win.mode == mode
    assert win._sidebar._finding and win._sidebar._search.query == "da"


@pytest.mark.parametrize("where", ["sidebar", "overlay"])
def test_ctrl_h_while_finding_shows_hidden_files_and_finds_again(win, where):
    (win.state.directory / ".edits").mkdir()
    if where == "sidebar":
        win._open_sidebar()
        browser = win._sidebar
    else:
        win._open_overlay("open")
        browser = win._embedded_browser
    find(browser, "edits")
    assert found(browser) == []
    send(browser if where == "sidebar" else win, Qt.Key.Key_H, mods=CTRL)
    finish(browser)
    assert settings.show_hidden and browser._finding and found(browser) == [".edits/"]
    send(browser if where == "sidebar" else win, Qt.Key.Key_H, mods=CTRL)   # it is saved
    assert not settings.show_hidden


@pytest.mark.parametrize("where", ["sidebar", "overlay"])
def test_closing_the_window_waits_out_a_running_walk(win, where, monkeypatch):
    ended = threading.Event()

    def walk(root, hidden, cancel):
        yield [("trip", True)]
        cancel.wait(5)
        time.sleep(0.2)   # fd still being killed
        ended.set()

    monkeypatch.setattr(finder, "walk", walk)
    if where == "sidebar":
        win._open_sidebar()
        browser = win._sidebar
    else:
        win._open_overlay("open")
        browser = win._embedded_browser
    send(browser, Qt.Key.Key_Slash, "/")
    assert browser._finder.searching
    win.close()
    assert ended.is_set()


def test_the_help_sheet_names_every_key_that_moves_in_the_results(qapp):
    row = next(k for _, rows in HelpOverlay._SECTIONS for k, what in rows if "find results" in what)
    tokens = {t.lower() for t in _key_tokens(row)}
    assert {chr(key.value).lower() for key in _FIND_STEPS} <= tokens
    help_sheet = HelpOverlay(QWidget())
    for query in ("ctrl+j", "ctrl+n"):
        assert [k for _, rows in help_sheet._filtered(query) for k, _ in rows] == [row]
