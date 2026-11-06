import shutil
import threading
import time
from collections import OrderedDict
from pathlib import Path

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication, QWidget

from photocull import finder, settings, theme
from photocull.browser import _FIND_STEPS
from photocull.finder import Finder, Index, Search
from photocull.window import HelpOverlay, _key_tokens

import test_browser
from conftest import save_photo, scene
from test_browser import (
    CTRL, NONE, drawn, hex_color, hover, hovered, listed, overlay_only, pane, send,
    settle as settle_ui, sidebar_only, type_keys,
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
    assert finder._INDEXES[(files, False)] is fresh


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
    assert finder._INDEXES[(files, False)] is first and f.index is None


def test_showing_hidden_files_walks_again(qapp, files):
    f = Finder()
    plain = f.open(files, False)
    settle(f)
    shown = f.open(files, True)
    assert shown is not plain and f.searching
    settle(f)
    assert set(zip(shown.paths, shown.dirs)) == VISIBLE | HIDDEN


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
    assert list(finder._INDEXES) == [(other, False)]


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


def found(browser) -> list[str]:
    return [r.text for r in pane(browser)._rows]


def right(browser) -> list[str]:
    return [r.text for r in browser._right._rows]


def wait_for(cond, secs: float = 5) -> None:
    deadline = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < deadline
        QApplication.processEvents()
        time.sleep(0.005)


def test_slash_finds_folders_and_images_below_the_folder(browser, tree):
    find(browser, "img")
    assert found(browser) == ["alpha/IMG_0.jpg", "alpha/IMG_1.jpg", "gamma/IMG_0.jpg"]
    assert browser._current == tree and browser._sbar.isVisible()
    assert browser._sinfo.text() == "3"
    send(browser, Qt.Key.Key_Backspace)
    send(browser, Qt.Key.Key_Backspace)
    send(browser, Qt.Key.Key_Backspace)
    assert found(browser) == ["beta/", "alpha/", "gamma/", "gamma/inner/", "alpha/IMG_0.jpg",
                              "alpha/IMG_1.jpg", "gamma/IMG_0.jpg"]


def test_found_folders_and_images_are_drawn_apart_with_the_match_lit(browser, tree):
    accent, lit, img = map(hex_color, (theme.accent_hex, theme.fg_dir_hex, theme.fg_thumb_hex))
    find(browser, "gin")
    assert drawn(pane(browser)) == {
        0: [("g", accent), ("amma/", lit), ("in", accent), ("ner/", lit)]}
    send(browser, Qt.Key.Key_Escape)
    find(browser, "ig")
    assert drawn(pane(browser))[0][-5:] == [
        ("alpha/", img), ("I", accent), ("M", img), ("G", accent), ("_0.jpg", img)]


def test_ctrl_jk_ctrl_np_and_arrows_move_through_the_results(browser, tree):
    find(browser, "a")
    host = browser.parent()
    moves = [(Qt.Key.Key_J, CTRL, 1), (Qt.Key.Key_N, CTRL, 2), (Qt.Key.Key_Down, None, 3),
             (Qt.Key.Key_K, CTRL, 2), (Qt.Key.Key_P, CTRL, 1), (Qt.Key.Key_Up, None, 0),
             (Qt.Key.Key_Up, None, 0)]
    for key, mods, hit in moves:
        send(browser, key, mods=mods or Qt.KeyboardModifier.NoModifier)
        assert browser._hit == hit and pane(browser)._cursor == hit
    assert host.keys == [] and browser._finding


def test_letters_go_into_the_query_not_the_browser_keys(browser, tree):
    find(browser, "jkhlqeonm")
    assert browser._search.query == "jkhlqeonm" and browser._current == tree
    assert browser.parent().keys == [] and browser._finding


def test_enter_on_a_found_folder_goes_there(browser, tree):
    find(browser, "inner")
    send(browser, Qt.Key.Key_Return)
    assert browser._current == tree / "gamma" / "inner"
    assert not browser._finding and not browser._sbar.isVisible()


def test_enter_on_a_found_image_opens_it(browser, tree):
    opened = []
    browser.directory_selected.connect(opened.append)
    find(browser, "gaimg")
    send(browser, Qt.Key.Key_Return)
    assert opened == [tree / "gamma" / "IMG_0.jpg"]
    assert not browser._finding and browser._current == tree


def test_escape_puts_the_folder_listing_and_cursor_back(browser, tree):
    hover(browser, tree / "gamma")
    rows = list(pane(browser)._rows)
    find(browser, "inner")
    assert found(browser) == ["gamma/inner/"]
    send(browser, Qt.Key.Key_Escape)
    assert pane(browser)._rows == rows and hovered(browser) == tree / "gamma"
    assert not browser._finding and not browser._sbar.isVisible()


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
    assert browser._finding and browser._stxt.text() == "secret"
    finish(browser)
    assert found(browser) == [".secret/"]
    send(browser, Qt.Key.Key_Escape)
    assert ".secret" in listed(browser)


def test_escape_after_a_hidden_toggle_mid_find_puts_the_cursor_back(browser, tree, monkeypatch):
    hover(browser, tree / "gamma")
    find(browser, "secret")
    monkeypatch.setattr(settings, "show_hidden", True)
    browser.set_directory(browser._current)
    finish(browser)
    assert found(browser) == [".secret/"]
    send(browser, Qt.Key.Key_Escape)
    assert hovered(browser) == tree / "gamma" and test_browser.cursor_on_screen(browser)


def test_the_bar_says_searching_while_the_walk_runs(browser, tree, monkeypatch):
    gate = threading.Event()

    def walk(root, hidden, cancel):
        yield [("alpha", True)]
        gate.wait(5)
        yield [("alps", True), ("beta", True)]

    monkeypatch.setattr(finder, "walk", walk)
    send(browser, Qt.Key.Key_Slash, "/")
    type_keys(browser, "al")
    wait_for(lambda: found(browser) == ["alpha/"])
    assert "searching" in browser._sinfo.text()
    gate.set()
    finish(browser)
    assert found(browser) == ["alps/", "alpha/"] and browser._sinfo.text() == "2"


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
    assert found(browser) == [] and browser._stxt.text() == "bet"
    for _ in range(3):
        send(browser, Qt.Key.Key_Backspace)
    type_keys(browser, "round")
    assert found(browser) == ["alpha/round-5/"]


def test_a_walk_again_keeps_the_cursor_on_its_hit(browser, tree):
    find(browser, "a")
    send(browser, Qt.Key.Key_Escape)
    send(browser, Qt.Key.Key_Slash, "/")
    type_keys(browser, "a")
    send(browser, Qt.Key.Key_J, mods=CTRL)
    held = browser._hits[browser._hit].path
    (tree / "alpha" / "zz-new").mkdir()
    finish(browser)
    assert browser._hits[browser._hit].path == held


def test_pick_mode_finds_folders_only_in_the_browser(browser, tree):
    browser.set_mode("pick")
    find(browser, "a")
    assert found(browser) == ["alpha/", "beta/", "gamma/", "gamma/inner/"]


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
    browser.show()
    assert "alpha" in listed(browser)


@overlay_only
def test_overlay_preview_follows_the_found_folder(browser, tree):
    find(browser, "alpha")
    assert found(browser)[:2] == ["alpha/", "alpha/IMG_0.jpg"]
    assert right(browser) == ["IMG_0.jpg", "IMG_1.jpg"]
    send(browser, Qt.Key.Key_J, mods=CTRL)
    assert browser._side.currentWidget() is browser._preview
    assert browser._preview._name == "IMG_0.jpg"


def test_the_preview_waits_for_the_top_hit_to_change(browser, tree, monkeypatch):
    find(browser, "al")
    previews = []
    monkeypatch.setattr(browser, "_preview_hit", lambda: previews.append(len(browser._hits)))
    type_keys(browser, "ph")
    assert previews == [] and found(browser)[0] == "alpha/"
    type_keys(browser, "x")
    assert previews == [0]


@overlay_only
def test_the_preview_follows_the_cursor_back_to_an_unchanged_top_hit(browser, tree):
    find(browser, "al")
    send(browser, Qt.Key.Key_J, mods=CTRL)
    assert browser._right._rows == []
    type_keys(browser, "p")
    assert browser._hit == 0 and right(browser) == ["IMG_0.jpg", "IMG_1.jpg"]
    send(browser, Qt.Key.Key_J, mods=CTRL)
    send(browser, Qt.Key.Key_Backspace)
    assert browser._hit == 0 and right(browser) == ["IMG_0.jpg", "IMG_1.jpg"]


@sidebar_only
def test_sidebar_elides_long_paths_from_the_left(browser, tree):
    deep = tree / "gamma" / "inner" / "a-folder-name-far-too-long-for-the-sidebar"
    deep.mkdir()
    find(browser, "sidebar")
    texts = [t for t, _ in drawn(pane(browser))[0]]
    assert texts[0].startswith("…") and "".join(texts).endswith("-sidebar/")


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
    send(win._sidebar, Qt.Key.Key_J, mods=CTRL)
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
