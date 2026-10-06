"""Build a folder of free stock photos to try photocull on.

Downloads 30 Unsplash photos through picsum.photos by fixed id and writes them
out as a three-day trip with camera-style names and EXIF capture times. Two
bursts and one byte-identical copy give lookalike runs and duplicate detection
something to find. A few side folders give the browser something to show.

    python scripts/build_demo.py demo
    photocull "demo/Pictures/Trip 2025"

It only ever writes into a folder that is new or empty, and never deletes or
overwrites anything, so pointing it at a real folder by mistake does nothing.
Photographer credits for every photo land in demo/.sources.json.
"""

import argparse
import json
import os
import shutil
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageEnhance

SIZE = (2400, 1600)
FIRST_NUMBER = 4702

# (picsum id, capture time). Burst frames are listed separately below.
DAYS = {
    "2025-06-14": [("17", "09:12"), ("71", "09:58"), ("85", "10:41"), ("93", "11:27"),
                   ("110", "12:50"), ("112", "13:36"), ("116", "14:22"), ("165", "15:48"),
                   ("170", "17:05"), ("190", "18:40")],
    "2025-06-15": [("11", "08:47"), ("15", "09:33"), ("28", "10:19"), ("29", "11:02"),
                   ("66", "12:14"), ("118", "13:40"), ("125", "14:55"), ("128", "16:31"),
                   ("166", "17:44"), ("191", "19:08")],
    # 124 sits right before the 179 burst on purpose: it has the same
    # left-right shading and only the vertical hash keeps it out of the run.
    "2025-06-16": [("10", "08:21"), ("12", "09:15"), ("13", "10:02"), ("14", "11:30"),
                   ("16", "12:47"), ("37", "13:58"), ("77", "15:12"), ("124", "15:51"),
                   ("179", "16:24"), ("176", "18:36")],
}

# Base id -> extra frames as (crop shift x, crop shift y, zoom, brightness).
# Each frame is one second after the previous one, like a burst on a camera.
BURSTS = {
    "179": [(0.012, 0.004, 1.03, 1.04), (0.022, 0.010, 1.05, 0.97), (0.030, 0.006, 1.04, 1.07)],
    "128": [(0.010, 0.006, 1.03, 0.96), (0.018, 0.002, 1.05, 1.05)],
}

# Byte-identical copy, the usual result of sharing a photo and saving it back.
DUPLICATE_OF = "66"

# Extra folders so the browser has something to show besides the trip.
SIDE_FOLDERS = {
    "Pictures/Phone": ["10", "13", "17", "28", "66", "85", "93", "110", "116", "124", "165", "176", "190", "191"],
    "Pictures/Wallpapers": ["12", "15", "29", "37", "71", "77"],
    "Pictures/Keepers/2024 Summer": ["11", "14", "16", "112", "118", "125", "166", "170"],
    "Pictures/Keepers/2025 Spring": ["13", "28", "85", "124", "179"],
    "Pictures/Keepers/Prints": ["15", "116", "190"],
    "Pictures/Exports": ["10", "12", "29", "71", "77", "93", "118", "166", "176"],
    "Pictures/Film scans": ["11", "14", "16", "17", "28", "37", "66", "85", "110", "112", "125", "170"],
    "Pictures/Unsorted": ["10", "11", "12", "13", "14", "15", "16", "17", "28", "29", "37",
                          "66", "71", "77", "85", "93", "110", "112", "116", "118", "124"],
}
EMPTY_DIRS = ["Desktop", "Documents", "Downloads", "Music", "Videos", "Pictures/Keepers"]


def fetch(pid: str, cache: Path) -> Image.Image:
    target = cache / f"{pid}.jpg"
    if not target.exists():
        url = f"https://picsum.photos/id/{pid}/{SIZE[0]}/{SIZE[1]}"
        with urllib.request.urlopen(url, timeout=60) as resp:
            target.write_bytes(resp.read())
    return Image.open(target).convert("RGB")


def info(pid: str) -> dict:
    with urllib.request.urlopen(f"https://picsum.photos/id/{pid}/info", timeout=30) as resp:
        return json.load(resp)


def exif_bytes(shot: datetime) -> bytes:
    exif = Image.Exif()
    stamp = shot.strftime("%Y:%m:%d %H:%M:%S")
    exif[0x0132] = stamp                      # DateTime
    exif.get_ifd(0x8769)[0x9003] = stamp      # DateTimeOriginal
    return exif.tobytes()


def burst_frame(img: Image.Image, dx: float, dy: float, zoom: float, bright: float) -> Image.Image:
    w, h = img.size
    cw, ch = w / zoom, h / zoom
    left = (w - cw) / 2 + dx * w
    top = (h - ch) / 2 + dy * h
    frame = img.crop((int(left), int(top), int(left + cw), int(top + ch))).resize(SIZE, Image.Resampling.LANCZOS)
    return ImageEnhance.Brightness(frame).enhance(bright)


def save(img: Image.Image, path: Path, shot: datetime) -> None:
    img.save(path, "JPEG", quality=90, exif=exif_bytes(shot))
    ts = time.mktime(shot.timetuple())
    os.utime(path, (ts, ts))


def build(home: Path, cache: Path) -> None:
    if home.exists() and (not home.is_dir() or any(home.iterdir())):
        sys.exit(f"{home} already exists and is not an empty folder. Nothing was written; give a new one.")
    home.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    trip = home / "Pictures" / "Trip 2025"
    trip.mkdir(parents=True)

    sources = {}
    number = FIRST_NUMBER
    for day, shots in DAYS.items():
        for pid, hm in shots:
            shot = datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H:%M")
            img = fetch(pid, cache)
            name = f"IMG_{number}.JPG"
            save(img, trip / name, shot)
            sources[name] = pid
            number += 1
            for k, params in enumerate(BURSTS.get(pid, []), start=1):
                frame_name = f"IMG_{number}.JPG"
                save(burst_frame(img, *params), trip / frame_name, shot + timedelta(seconds=k))
                sources[frame_name] = f"{pid} (burst frame {k}, cropped and re-exposed)"
                number += 1
            if pid == DUPLICATE_OF:
                copy = trip / f"{name[:-4]} (1).JPG"
                shutil.copy2(trip / name, copy)
                sources[copy.name] = f"{pid} (byte-identical copy of {name})"

    for folder, ids in SIDE_FOLDERS.items():
        target = home / folder
        target.mkdir(parents=True)
        for i, pid in enumerate(ids):
            small = fetch(pid, cache).resize((1200, 800), Image.Resampling.LANCZOS)
            small.save(target / f"IMG_{1100 + i}.JPG", "JPEG", quality=85)
    for folder in EMPTY_DIRS:
        (home / folder).mkdir(parents=True, exist_ok=True)

    used = sorted({pid for shots in DAYS.values() for pid, _ in shots}, key=int)
    credits = {pid: info(pid) for pid in used}
    (home / ".sources.json").write_text(json.dumps(
        {"files": sources, "photos": credits}, indent=2))
    print(f"{len(list(trip.iterdir()))} files in {trip}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a folder of stock photos to try photocull on.")
    parser.add_argument("target", type=Path, help="a new or empty folder")
    parser.add_argument("--cache", type=Path,
                        help="keep downloads here between builds (default: inside target)")
    args = parser.parse_args()
    home = args.target.resolve()
    build(home, (args.cache or home / ".download-cache").resolve())


if __name__ == "__main__":
    main()
