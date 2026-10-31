from photocull.share import build_mime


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
