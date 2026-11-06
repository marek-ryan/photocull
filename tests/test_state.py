import os
from pathlib import Path

import pytest

from photocull import exif, state
from photocull.state import AppState, Mark, SortKey

from conftest import save_photo, scene


@pytest.fixture
def shots(folder: Path) -> list[Path]:
    """Three dated JPEGs, one undated PNG, plus files that are not photos."""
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
