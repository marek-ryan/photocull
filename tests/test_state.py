import os
from pathlib import Path

import pytest

from photocull import exif, settings, state
from photocull.state import AppState, Mark, SortKey

from conftest import save_clip, save_photo, scene


@pytest.fixture
def shots(folder: Path, monkeypatch) -> list[Path]:
    """Three dated JPEGs, one undated PNG, plus files that are not photos.
    Dates sort by shot time here."""
    monkeypatch.setattr(settings, "date_source", "capture")
    paths = [
        save_photo(scene(1), folder / "b.jpg", taken="2025:06:14 09:00:00"),
        save_photo(scene(2), folder / "a.jpg", taken="2025:06:16 18:30:00"),
        save_photo(scene(3), folder / "c.jpg", taken="2025:06:15 12:00:00"),
        save_photo(scene(4), folder / "d.png"),
    ]
    (folder / "notes.txt").write_text("not a photo")
    save_photo(scene(5), folder / ".hidden.jpg")
    # Copying a card resets mtimes; make the undated PNG the newest file so a
    # mtime sort and a capture sort disagree.
    os.utime(folder / "d.png", (2_000_000_000, 2_000_000_000))
    exif.forget(folder)
    return paths


def names(paths: list[Path]) -> list[str]:
    return [p.name for p in paths]


def test_only_visible_photos_are_listed(folder, shots):
    st = AppState.from_directory(folder)
    assert sorted(names(st.images)) == ["a.jpg", "b.jpg", "c.jpg", "d.png"]


def test_an_unreadable_folder_lists_nothing(tmp_path):
    assert AppState.from_directory(tmp_path / "gone").images == []


def test_capture_time_sort_puts_undated_files_last(folder, shots):
    st = AppState.from_directory(folder)
    assert names(st.images) == ["a.jpg", "c.jpg", "b.jpg", "d.png"]
    st.sort(SortKey.DATE_OLDEST)
    assert names(st.images) == ["b.jpg", "c.jpg", "a.jpg", "d.png"]


def test_name_sort_ignores_case(folder):
    for name in ("B.jpg", "a.jpg", "c.JPG"):
        save_photo(scene(0), folder / name)
    st = AppState.from_directory(folder)
    st.sort(SortKey.NAME)
    assert names(st.images) == ["a.jpg", "B.jpg", "c.JPG"]


def test_a_photo_sits_in_one_selection_at_a_time(folder, shots):
    st = AppState.from_directory(folder)
    photo = st.images[0]
    st.toggle_select(photo, Mark.SELECT_A)
    st.toggle_select(photo, Mark.SELECT_B)
    assert st.selections == {photo: Mark.SELECT_B}
    st.toggle_select(photo, Mark.SELECT_B)
    assert st.selections == {}


def test_focus_shows_one_selection_and_gives_the_rest_back(folder, shots):
    st = AppState.from_directory(folder)
    everything = list(st.images)
    st.toggle_select(everything[1], Mark.SELECT_A)
    st.toggle_select(everything[3], Mark.SELECT_A)
    st.enter_focus(Mark.SELECT_A)
    assert st.images == [everything[1], everything[3]]
    st.exit_focus()
    assert st.images == everything


def test_removing_a_photo_drops_its_marks(folder, shots):
    st = AppState.from_directory(folder)
    photo = st.images[0]
    st.toggle_delete(photo)
    st.toggle_select(photo, Mark.SELECT_A)
    st.remove_images({photo})
    assert photo not in st.images
    assert not st.marks and not st.selections


def test_trash_reports_only_real_failures(tmp_path, monkeypatch):
    kept = tmp_path / "locked.jpg"
    kept.write_bytes(b"x")
    already_gone = tmp_path / "gone.jpg"
    unplugged = tmp_path / "card" / "pulled.jpg"
    trashed = []

    def fake_send2trash(path):
        path = Path(path)
        if path == kept or not path.exists():
            raise OSError("cannot trash")
        trashed.append(path)

    monkeypatch.setattr(state, "send2trash", fake_send2trash)
    failed = state.trash([kept, already_gone, unplugged])
    # A file that is already gone is fine; one on a vanished card is not.
    assert failed == [kept, unplugged]
    assert trashed == []


def test_a_failed_delete_stays_marked(folder, shots, monkeypatch):
    st = AppState.from_directory(folder)
    keep, lose = st.images[0], st.images[1]
    st.toggle_delete(keep)
    st.toggle_delete(lose)

    def fake_send2trash(path):
        if Path(path) == keep:
            raise OSError("read-only card")
        Path(path).unlink()

    monkeypatch.setattr(state, "send2trash", fake_send2trash)
    trashed, failed = st.execute_delete()
    assert (trashed, failed) == (1, [keep])
    assert keep in st.images and lose not in st.images
    assert st.marks == {keep: Mark.DELETE}


def test_a_drag_takes_the_whole_selection_in_display_order(folder, shots):
    st = AppState.from_directory(folder)
    a, b, c, d = st.images
    for path in (c, a, b):
        st.toggle_select(path, Mark.SELECT_A)
    st.toggle_select(d, Mark.SELECT_B)
    assert st.drag_set(b) == [a, b, c]
    st.enter_focus(Mark.SELECT_A)
    assert st.drag_set(c) == [a, b, c]


def test_ctrl_drag_and_unselected_photos_go_alone(folder, shots):
    st = AppState.from_directory(folder)
    a, b, _, d = st.images
    st.toggle_select(a, Mark.SELECT_A)
    st.toggle_select(b, Mark.SELECT_A)
    assert st.drag_set(a, alone=True) == [a]
    assert st.drag_set(d) == [d]


@pytest.mark.parametrize("key", list(SortKey))
def test_new_photos_slot_in_where_a_reopen_would_put_them(folder, shots, key):
    st = AppState.from_directory(folder)
    st.sort(key)
    before = list(st.images)
    new = [save_photo(scene(6), folder / "e.jpg", taken="2025:06:15 18:00:00"),
           save_photo(scene(7, (200, 150)), folder / "0.png")]
    st.add_images(new)
    fresh = AppState.from_directory(folder)
    fresh.sort(key)
    assert st.images == fresh.images
    assert [p for p in st.images if p not in new] == before


def test_a_photo_that_moves_a_clip_has_all_sorted_again(folder, shots, monkeypatch):
    zone = {"minutes": 0}
    monkeypatch.setattr(exif, "_offset_near", lambda *_: zone["minutes"])
    clip = save_clip(folder / "v.mp4", "turned")   # 07:42 UTC on the 15th
    st = AppState.from_directory(folder)
    assert names(st.images) == ["a.jpg", "c.jpg", "v.mp4", "b.jpg", "d.png"]
    zone["minutes"] = 9 * 60
    new = save_photo(scene(6), folder / "e.jpg", taken="2025:06:15 14:00:00")
    assert st.add_images([new]) == [clip]
    assert names(st.images) == ["a.jpg", "v.mp4", "e.jpg", "c.jpg", "b.jpg", "d.png"]


def test_new_photos_wait_in_the_full_list_while_focused(folder, shots):
    st = AppState.from_directory(folder)
    picked = st.images[1]
    st.toggle_select(picked, Mark.SELECT_A)
    st.enter_focus(Mark.SELECT_A)
    new = save_photo(scene(6), folder / "e.jpg", taken="2025:06:17 08:00:00")
    st.add_images([new])
    assert st.images == [picked]
    assert st.full_images[0] == new
    st.exit_focus()
    assert st.images[0] == new and len(st.images) == 5


@pytest.fixture
def tree(folder: Path) -> Path:
    """Two rounds of screenshots with the same names, plus the traps a walk
    can fall into."""
    for rnd in ("round-1", "round-2"):
        (folder / rnd).mkdir()
        for name in ("A-1-morning.png", "B-2-noon.png"):
            save_photo(scene(len(rnd + name)), folder / rnd / name)
    (folder / "round-2" / "deeper").mkdir()
    save_photo(scene(7), folder / "round-2" / "deeper" / "C.png")
    save_photo(scene(8), folder / "top.png")
    (folder / ".hidden").mkdir()
    save_photo(scene(9), folder / ".hidden" / "secret.png")
    save_photo(scene(10), folder / "round-1" / ".dot.png")
    (folder / "round-1" / "loop").symlink_to(folder, target_is_directory=True)
    return folder


def rels(st: AppState) -> list[str]:
    return [st.rel(p) for p in st.images]


def test_a_flat_open_lists_only_the_top_folder(tree):
    assert rels(AppState.from_directory(tree)) == ["top.png"]


def test_a_tree_open_walks_every_visible_subfolder(tree, monkeypatch):
    monkeypatch.setattr(state.settings, "show_hidden", False)
    st = AppState.from_directory(tree, recursive=True)
    assert st.recursive
    assert sorted(rels(st)) == [
        "round-1/A-1-morning.png", "round-1/B-2-noon.png",
        "round-2/A-1-morning.png", "round-2/B-2-noon.png",
        "round-2/deeper/C.png", "top.png",
    ]


def test_hidden_folders_and_files_are_walked_once_shown(tree, monkeypatch):
    monkeypatch.setattr(state.settings, "show_hidden", True)
    listed = rels(AppState.from_directory(tree, recursive=True))
    assert ".hidden/secret.png" in listed and "round-1/.dot.png" in listed


def test_a_symlink_back_up_the_tree_is_not_followed(tree):
    listed = rels(AppState.from_directory(tree, recursive=True))
    assert not any("loop" in r for r in listed)
    assert len(listed) == len(set(listed))


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_an_unreadable_subfolder_is_skipped(tree):
    locked = tree / "round-2" / "deeper"
    locked.chmod(0)
    try:
        listed = rels(AppState.from_directory(tree, recursive=True))
    finally:
        locked.chmod(0o755)
    assert "round-2/A-1-morning.png" in listed
    assert not any(r.startswith("round-2/deeper") for r in listed)


def test_name_sort_keeps_each_folder_together(tree):
    save_photo(scene(11), tree / "aaa.png")   # root photos on both sides of round-*
    st = AppState.from_directory(tree, recursive=True)
    st.sort(SortKey.NAME)
    assert rels(st) == [
        "aaa.png", "top.png",
        "round-1/A-1-morning.png", "round-1/B-2-noon.png",
        "round-2/A-1-morning.png", "round-2/B-2-noon.png",
        "round-2/deeper/C.png",
    ]


def test_equal_dates_and_sizes_break_ties_by_relative_path(tree, monkeypatch):
    monkeypatch.setattr(state.settings, "date_source", "mtime")
    monkeypatch.setattr(state.settings, "group_mode", "off")   # no folder bands to keep whole
    st = AppState.from_directory(tree, recursive=True)
    same = [p for p in st.images if p.name == "A-1-morning.png"]
    for path in same:
        os.utime(path, (1_750_000_000, 1_750_000_000))
    st.sort(SortKey.DATE_NEWEST)
    assert [st.rel(p) for p in st.images if p in same] == [
        "round-1/A-1-morning.png", "round-2/A-1-morning.png"]
    monkeypatch.setattr(state, "_size", lambda p: 1)
    st.sort(SortKey.SIZE)
    assert rels(st)[:3] == ["top.png", "round-1/A-1-morning.png", "round-1/B-2-noon.png"]


def test_a_top_level_photo_is_its_bare_name(tree):
    st = AppState.from_directory(tree, recursive=True)
    assert st.rel(tree / "top.png") == "top.png"
    assert st.rel(tree / "round-2" / "deeper" / "C.png") == "round-2/deeper/C.png"


def test_new_photos_in_a_tree_join_their_folder_band(folder, monkeypatch):
    monkeypatch.setattr(state.settings, "group_mode", "folder")
    monkeypatch.setattr(state.settings, "date_source", "capture")

    def at(sub, name, hour):
        (folder / sub).mkdir(exist_ok=True)
        return save_photo(scene(hour), folder / sub / name, taken=f"2025:06:14 {hour:02d}:00:00")

    old = [at("r1", "a.jpg", 9), at("r1", "b.jpg", 10), at("r2", "a.jpg", 12), at("r2", "b.jpg", 13)]
    st = AppState.from_directory(folder, recursive=True)
    assert st.images == old[::-1]
    late = at("r1", "c.jpg", 20)    # newest of all, in the band that sorts last
    fresh = at("r3", "a.jpg", 15)   # a folder of its own, newer than every band's top
    stale = at("r0", "a.jpg", 8)    # older than all of them
    st.add_images([late, fresh, stale])
    assert st.images == [fresh, old[3], old[2], late, old[1], old[0], stale]


def test_the_folders_a_walk_looks_in_include_empty_ones(tree):
    (tree / "empty").mkdir()
    walked = {p.relative_to(tree).as_posix() for p in state.list_folders(tree, True)}
    assert walked == {".", "empty", "round-1", "round-2", "round-2/deeper"}
    assert state.list_folders(tree) == [tree]


def test_one_rule_says_what_is_listed_and_what_is_shown(tmp_path, monkeypatch):
    from photocull.state import listed_name
    assert listed_name("IMG_1.JPG") and listed_name("a.b.heic") and listed_name("MVI_1.MOV")
    assert not listed_name("notes.txt") and not listed_name(".jpg")
    monkeypatch.setattr(settings, "show_videos", False)
    assert listed_name("IMG_1.JPG") and not listed_name("MVI_1.MOV")
    monkeypatch.setattr(settings, "show_hidden", False)
    assert settings.visible(tmp_path / "a.jpg") and not settings.visible(tmp_path / ".a.jpg")
    monkeypatch.setattr(settings, "show_hidden", True)
    assert settings.visible(tmp_path / ".a.jpg")


def test_videos_are_listed_among_the_photos_unless_they_are_hidden(folder, clip, monkeypatch):
    photo = save_photo(scene(1), folder / "b.jpg")
    video = clip("a.MP4")
    assert set(state.list_images(folder)) == {photo, video}
    assert set(AppState.from_directory(folder).images) == {photo, video}
    assert set(AppState.from_files([photo, video]).images) == {photo, video}
    monkeypatch.setattr(settings, "show_videos", False)
    assert state.list_images(folder) == [photo]
    assert AppState.from_files([photo, video]).images == [photo]


def test_a_folder_of_only_videos_has_something_to_open(folder, clip, monkeypatch):
    clip()
    assert state.has_images(folder)
    monkeypatch.setattr(settings, "show_videos", False)
    assert not state.has_images(folder)


@pytest.mark.parametrize("name, default", [("show_videos", True), ("muted", False)])
def test_the_video_settings_survive_a_restart(monkeypatch, name, default):
    monkeypatch.setattr(settings, name, default)
    assert getattr(settings, f"toggle_{name}")() is not default
    setattr(settings, name, default)
    settings.load_persisted()
    assert getattr(settings, name) is not default
