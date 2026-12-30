import pytest
from PyQt6.QtGui import QGuiApplication

from photocull.share import build_mime, to_clipboard

from conftest import save_photo, scene


def test_a_drag_carries_file_urls_and_plain_paths(folder):
    paths = [folder / "IMG_2.jpg", folder / "IMG 1.jpg"]
    mime = build_mime(paths)
    assert [u.toLocalFile() for u in mime.urls()] == [str(p) for p in paths]
    assert mime.text() == f"{paths[0]}\n{paths[1]}"
    assert not [f for f in mime.formats() if f.startswith("image/")]


def test_the_uri_list_is_percent_encoded_with_crlf_lines(folder):
    mime = build_mime([folder / "IMG 1.jpg", folder / "día.jpg"])
    lines = bytes(mime.data("text/uri-list")).decode().split("\r\n")
    assert lines[0].startswith("file:///") and lines[0].endswith("/IMG%201.jpg")
    assert lines[1].endswith("/d%C3%ADa.jpg")
    assert lines[2] == ""


@pytest.fixture
def clipboard(qapp):
    board = QGuiApplication.clipboard()
    yield board
    board.clear()


def test_a_copied_video_is_a_file_without_its_bytes(clip, clipboard):
    video = clip("beach.mp4")
    assert to_clipboard([video]) == "Copied beach.mp4 as a file"
    mime = clipboard.mimeData()
    assert [u.toLocalFile() for u in mime.urls()] == [str(video)]
    assert mime.text() == str(video)
    assert not [f for f in mime.formats() if f.startswith(("image/", "video/"))]


def test_a_copied_photo_still_carries_its_bytes(folder, clipboard):
    photo = save_photo(scene(1), folder / "a.jpg")
    assert to_clipboard([photo]) == "Copied a.jpg"
    assert bytes(clipboard.mimeData().data("image/jpeg")) == photo.read_bytes()


def test_several_copies_with_a_video_among_them_read_as_files(folder, clip, clipboard):
    photos = [save_photo(scene(i), folder / f"{i}.jpg") for i in (1, 2)]
    video = clip()
    assert to_clipboard([*photos, video]) == "Copied 3 files"
    assert len(clipboard.mimeData().urls()) == 3
    assert to_clipboard(photos) == "Copied 2 images — as files, not as one picture"
    video.unlink()
    assert to_clipboard([*photos, video]) == "Copied 2 of 3 files — 1 no longer there"
