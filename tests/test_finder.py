import shutil
import threading
from collections import OrderedDict
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from photocull import finder
from photocull.finder import Finder, Index, Search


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


# ── walks ─────────────────────────────────────────────────────────────────────

@pytest.fixture
def tree(tmp_path):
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
def test_walks_list_folders_and_images_and_hidden_ones_only_when_shown(walk, tree, hidden):
    found = {item for batch in walk(tree, hidden, threading.Event()) for item in batch}
    assert found == (VISIBLE | HIDDEN if hidden else VISIBLE)


def test_walks_stop_when_canceled(walk, tree):
    cancel = threading.Event()
    cancel.set()
    assert list(walk(tree, False, cancel)) == []


def test_the_python_walk_is_used_without_fd(monkeypatch, tree):
    monkeypatch.setattr(finder, "_fd", lambda: None)
    monkeypatch.setattr(finder, "walk_fd", lambda *a: pytest.fail("ran fd"))
    assert list(finder.walk(tree, False, threading.Event()))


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


def test_a_finder_streams_the_walk_into_its_index(qapp, tree):
    f = Finder()
    done = []
    f.finished.connect(lambda: done.append(True))
    index = f.open(tree, False)
    assert f.searching
    settle(f)
    assert not f.searching and done
    assert set(zip(index.paths, index.dirs)) == VISIBLE


def test_a_second_open_is_served_from_the_cache(qapp, tree, monkeypatch):
    f = Finder()
    first = f.open(tree, False)
    settle(f)
    f.stop()
    monkeypatch.setattr(finder, "walk", lambda *a: pytest.fail("walked again"))
    assert Finder().open(tree, False) is first


def test_showing_hidden_files_walks_again(qapp, tree):
    f = Finder()
    plain = f.open(tree, False)
    settle(f)
    shown = f.open(tree, True)
    assert shown is not plain and f.searching
    settle(f)
    assert set(zip(shown.paths, shown.dirs)) == VISIBLE | HIDDEN


def test_the_same_root_keeps_its_running_walk(qapp, tree, monkeypatch):
    gate = threading.Event()

    def slow(root, hidden, cancel):
        gate.wait(5)
        yield [("a", True)]

    monkeypatch.setattr(finder, "walk", slow)
    f = Finder()
    index = f.open(tree, False)
    assert f.open(tree, False) is index
    gate.set()
    settle(f)
    assert index.paths == ["a"]


def test_batches_from_a_replaced_walk_are_dropped(qapp, tree, tmp_path, monkeypatch):
    gate = threading.Event()

    def walk(root, hidden, cancel):
        if root == tree:
            gate.wait(5)   # still running when it is replaced
        yield [(root.name, True)]

    monkeypatch.setattr(finder, "walk", walk)
    f = Finder()
    stale = f.open(tree, False)
    other = tmp_path / "other"
    other.mkdir()
    fresh = f.open(other, False)
    gate.set()
    settle(f)
    assert stale.paths == [] and not stale.complete
    assert fresh.paths == ["other"] and fresh.complete
    assert list(finder._INDEXES) == [(other, False)]


def test_a_stopped_walk_is_not_cached(qapp, tree):
    f = Finder()
    f.open(tree, False)
    f.stop()
    settle(f)
    assert not finder._INDEXES and f.index is None
