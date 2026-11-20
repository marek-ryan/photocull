import json
import os
from pathlib import Path

import pytest

from photocull import session
from photocull.state import AppState, Mark

from conftest import save_photo, scene


@pytest.fixture
def listed(folder: Path) -> AppState:
    for i in range(4):
        save_photo(scene(i), folder / f"IMG_{i}.jpg")
    session.forget(folder)
    return AppState.from_directory(folder)


def fresh(folder: Path) -> AppState:
    """A new window on the same folder."""
    return AppState.from_directory(folder)


def by_name(st: AppState, name: str) -> Path:
    return next(p for p in st.images if p.name == name)


def test_marks_and_selections_come_back(folder, listed):
    listed.toggle_delete(by_name(listed, "IMG_0.jpg"))
    listed.toggle_select(by_name(listed, "IMG_1.jpg"), Mark.SELECT_B)
    session.save(listed)

    again = fresh(folder)
    assert session.restore(again)[:2] == (1, 1)
    assert again.marks == {by_name(again, "IMG_0.jpg"): Mark.DELETE}
    assert again.selections == {by_name(again, "IMG_1.jpg"): Mark.SELECT_B}


def test_an_edited_file_does_not_inherit_old_marks(folder, listed):
    photo = by_name(listed, "IMG_2.jpg")
    listed.toggle_delete(photo)
    session.save(listed)
    save_photo(scene(99), photo)   # rewritten in an editor: new size and mtime
    os.utime(photo, (1_900_000_000, 1_900_000_000))

    again = fresh(folder)
    marks, sels, carried, _ = session.restore(again)
    assert (marks, sels) == (0, 0)
    assert "IMG_2.jpg" in carried


def test_a_trashed_file_leaves_the_record(folder, listed):
    photo = by_name(listed, "IMG_3.jpg")
    listed.toggle_delete(photo)
    session.save(listed)
    photo.unlink()
    listed.remove_images({photo})
    session.save(listed, dropped={"IMG_3.jpg"})

    assert session.restore(fresh(folder)) == (0, 0, {}, set())


def test_an_empty_listing_never_wipes_the_record(folder, listed):
    listed.toggle_delete(by_name(listed, "IMG_0.jpg"))
    session.save(listed)
    empty = AppState(directory=folder, images=[])
    assert session.save(empty) is False
    assert session.restore(fresh(folder))[0] == 1


def test_two_windows_on_one_folder_merge(folder, listed):
    other = fresh(folder)
    seen = session._fingerprint()

    listed.toggle_delete(by_name(listed, "IMG_0.jpg"))
    session.save(listed)

    other.toggle_select(by_name(other, "IMG_1.jpg"), Mark.SELECT_A)
    assert session.save(other, seen=seen) is True   # the other window wrote meanwhile

    again = fresh(folder)
    assert session.restore(again)[:2] == (1, 1)


def test_another_folders_save_is_no_merge(folder, listed, tmp_path):
    photo = by_name(listed, "IMG_0.jpg")
    listed.toggle_delete(photo)
    session.save(listed)
    seen, record = session._fingerprint(), session.saved(folder)
    (tmp_path / "other").mkdir()
    save_photo(scene(9), tmp_path / "other" / "o.jpg")
    elsewhere = AppState.from_directory(tmp_path / "other")
    elsewhere.toggle_delete(elsewhere.images[0])
    session.save(elsewhere)   # another window, on another folder

    listed.toggle_delete(photo)
    assert session.save(listed, seen=seen, record=record) is False
    assert session.restore(fresh(folder))[:2] == (0, 0)


def test_a_merge_keeps_the_other_windows_pick_and_this_ones_unmark(folder, listed):
    photo = by_name(listed, "IMG_0.jpg")
    listed.toggle_delete(photo)
    session.save(listed)
    seen, record = session._fingerprint(), session.saved(folder)
    other = fresh(folder)
    session.restore(other)
    other.toggle_select(by_name(other, "IMG_1.jpg"), Mark.SELECT_A)
    session.save(other)

    listed.toggle_delete(photo)
    assert session.save(listed, seen=seen, record=record) is True
    again = fresh(folder)
    assert session.restore(again)[:2] == (0, 1)
    assert again.selections == {by_name(again, "IMG_1.jpg"): Mark.SELECT_A}


@pytest.fixture
def rounds(folder: Path) -> Path:
    """The same two names in two rounds, plus one loose photo at the top."""
    for i, rnd in enumerate(("round-1", "round-2")):
        (folder / rnd).mkdir()
        for name in ("A.jpg", "B.jpg"):
            save_photo(scene(i * 10 + len(name)), folder / rnd / name)
    save_photo(scene(5), folder / "A.jpg")
    session.forget(folder)
    session.forget(folder, recursive=True)
    return folder


def test_a_tree_keeps_same_named_files_apart(rounds):
    st = AppState.from_directory(rounds, recursive=True)
    st.toggle_delete(rounds / "round-1" / "A.jpg")
    st.toggle_select(rounds / "round-2" / "A.jpg", Mark.SELECT_C)
    st.toggle_select(rounds / "A.jpg", Mark.SELECT_A)
    session.save(st)

    again = AppState.from_directory(rounds, recursive=True)
    assert session.restore(again)[:2] == (1, 2)
    assert again.marks == {rounds / "round-1" / "A.jpg": Mark.DELETE}
    assert again.selections == {rounds / "round-2" / "A.jpg": Mark.SELECT_C,
                                rounds / "A.jpg": Mark.SELECT_A}


def test_an_old_flat_record_still_loads(rounds):
    photo = rounds / "A.jpg"
    st = photo.stat()
    session._FILE.parent.mkdir(parents=True, exist_ok=True)
    session._FILE.write_text(json.dumps({"version": 1, "dirs": {
        os.path.realpath(rounds): {"saved": 1, "files": {
            "A.jpg": ["xB", int(st.st_mtime * 1000), st.st_size]}}}}))
    flat = AppState.from_directory(rounds)
    assert session.restore(flat)[:2] == (1, 1)
    assert flat.marks == {photo: Mark.DELETE} and flat.selections == {photo: Mark.SELECT_B}


def test_a_flat_and_a_tree_open_of_one_folder_keep_their_own_marks(rounds):
    flat = AppState.from_directory(rounds)
    flat.toggle_delete(rounds / "A.jpg")
    session.save(flat)
    assert session.restore(AppState.from_directory(rounds, recursive=True))[:2] == (0, 0)

    tree = AppState.from_directory(rounds, recursive=True)
    tree.toggle_select(rounds / "A.jpg", Mark.SELECT_B)
    session.save(tree)
    again = AppState.from_directory(rounds)
    session.restore(again)
    assert again.marks == {rounds / "A.jpg": Mark.DELETE} and not again.selections

    session.forget(rounds, recursive=True)
    assert session.restore(AppState.from_directory(rounds, recursive=True))[:2] == (0, 0)
    assert session.restore(AppState.from_directory(rounds))[0] == 1


def test_a_dropped_file_below_the_root_leaves_the_tree_record(rounds):
    st = AppState.from_directory(rounds, recursive=True)
    gone = rounds / "round-2" / "B.jpg"
    st.toggle_delete(gone)
    st.toggle_delete(rounds / "round-1" / "B.jpg")
    session.save(st)
    gone.unlink()
    st.remove_images({gone})
    session.save(st, dropped={"round-2/B.jpg"})
    again = AppState.from_directory(rounds, recursive=True)
    assert session.restore(again) == (1, 0, {}, set())
