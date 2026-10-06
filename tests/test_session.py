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
    marks, sels, carried = session.restore(again)
    assert (marks, sels) == (0, 0)
    assert "IMG_2.jpg" in carried


def test_a_trashed_file_leaves_the_record(folder, listed):
    photo = by_name(listed, "IMG_3.jpg")
    listed.toggle_delete(photo)
    session.save(listed)
    photo.unlink()
    listed.remove_images({photo})
    session.save(listed, dropped={"IMG_3.jpg"})

    assert session.restore(fresh(folder)) == (0, 0, {})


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
