from pathlib import Path

from PIL import Image

from photocull import loader, similar

from conftest import burst, cache_thumb, next_frame, save_photo, scene


def fingerprinted(folder: Path, images: dict[str, Image.Image]) -> list[Path]:
    paths = [save_photo(img, folder / name) for name, img in images.items()]
    for path in paths:
        cache_thumb(path)
    similar.forget(folder)
    similar.load_dir(paths)
    return paths


def shading(top_bright: bool) -> Image.Image:
    """Bright in the middle and dark at the sides, like a vignetted shot, with
    the vertical light running one way or the other."""
    img = Image.new("L", (640, 480))
    px = img.load()
    for y in range(480):
        for x in range(640):
            across = 1 - abs(x - 320) / 320
            down = 1 - y / 480 if top_bright else y / 480
            px[x, y] = int(40 + 120 * across + 80 * down)
    return img.convert("RGB")


def test_frames_of_a_burst_are_alike(folder):
    first = scene(7)
    a, b, c = fingerprinted(folder, {
        "1.jpg": first,
        "2.jpg": next_frame(first),
        "3.jpg": next_frame(next_frame(first)),
    })
    assert similar.alike(a, b) and similar.alike(b, c)


def test_different_scenes_are_not_alike(folder):
    a, b = fingerprinted(folder, {"1.jpg": scene(1), "2.jpg": scene(2)})
    assert not similar.alike(a, b)


def test_matching_left_right_shading_alone_is_not_a_match(folder):
    a, b = fingerprinted(folder, {"1.jpg": shading(True), "2.jpg": shading(False)})
    across = lambda bits: bits >> 64
    # The old across-only hash called these the same shot.
    assert across(similar.hash_of(a)) == across(similar.hash_of(b))
    assert not similar.alike(a, b)


def test_a_flat_frame_is_never_compared(folder):
    gray = Image.new("RGB", (640, 480), (128, 128, 128))
    a, b = fingerprinted(folder, {"1.jpg": gray, "2.jpg": gray.copy()})
    assert not similar.informative(similar.hash_of(a))
    assert not similar.alike(a, b)


def test_distance_takes_the_worse_direction():
    across, down = 0b1011 << 64, 0b1
    assert similar.distance(across | down, 0) == 3
    assert similar.distance(down, 0) == 1


def test_no_thumbnail_means_no_fingerprint_yet(folder):
    photo = save_photo(scene(3), folder / "new.jpg")
    similar.forget(folder)
    similar.load_dir([photo])
    assert similar.hash_of(photo) is None


def test_runs_are_consecutive_lookalikes_of_two_or_more(folder):
    shots = [*burst(7, 3), scene(1), *burst(9, 2), scene(2)]
    paths = fingerprinted(folder, {f"{i}.jpg": img for i, img in enumerate(shots)})
    assert similar.runs(paths) == [(0, 2), (4, 5)]


def test_a_run_stops_at_the_end_of_a_day(folder):
    paths = fingerprinted(folder, {f"{i}.jpg": img for i, img in enumerate(burst(7, 4))})
    assert similar.runs(paths, days=["sat", "sat", "sun", "sun"]) == [(0, 1), (2, 3)]


def test_a_run_never_crosses_into_another_folder(folder):
    frames = burst(7, 4)
    for sub in ("round-1", "round-2"):
        (folder / sub).mkdir()
    paths = [save_photo(img, folder / ("round-1" if i < 2 else "round-2") / f"{i}.jpg")
             for i, img in enumerate(frames)]
    for path in paths:
        cache_thumb(path)
    similar.load_dir(paths)
    assert all(similar.hash_of(p) is not None for p in paths)
    assert similar.runs(paths) == [(0, 1), (2, 3)]


def test_a_clip_never_joins_a_run(folder, clip):
    paths = fingerprinted(folder, {f"{i}.jpg": img for i, img in enumerate(burst(7, 4))})
    video = clip("1b.mp4")
    target = loader._disk_key(video)
    target.write_bytes(loader._disk_key(paths[1]).read_bytes())   # the same still
    listed = [*paths[:2], video, *paths[2:]]
    similar.load_dir(listed)
    assert similar.hash_of(video) is None
    assert similar.runs(listed) == [(0, 1), (3, 4)]


def test_a_clip_is_settled_once_without_a_thumbnail(folder, clip, monkeypatch):
    video = clip()
    similar.load_dir([video])
    monkeypatch.setattr(similar, "_fingerprint", lambda path: (_ for _ in ()).throw(AssertionError))
    similar.load_dir([video])
    similar.forget(folder)   # a later session
    similar.load_dir([video])
    assert similar.hash_of(video) is None
