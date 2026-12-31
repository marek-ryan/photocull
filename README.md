# photocull

Keyboard-driven photo culler. Open a folder straight off a camera or phone, reject the bad shots, sort the keepers into up to three selections, then move, copy or trash each set without touching the mouse.

![Grid view of a three-day trip: one band per day, burst runs tinted with a x4 / x3 badge, rejects dimmed with DEL, keepers badged A, B and C](images/grid.jpg)

## What it does

- Works directly on a normal folder of photos. There is no import step and no separate library to manage.
- Finds bursts, runs of near-identical shots next to each other, and tints them with a count badge such as x4.
- Finds duplicate copies, byte-identical or the same picture re-encoded.
- Compares up to four photos side by side, also from two different folders.
- Lists videos among the photos and plays them in the panel, with sound. They are marked, selected, moved and trashed like photos.
- Puts delete marks on the bad shots and sorts the keepers into three named selections, A, B and C.
- Moves, copies or trashes a whole selection. Every move, copy, trash, undo and quit asks first with a y/n prompt that defaults to no.
- Undoes and redoes the last 5 moves, copies, rotations, renames and trims.
- Rotates photos and videos on disk, so every viewer shows them the same way.
- Trims a video to a new clip beside it, without re-encoding.
- Remembers marks and selections per folder in `~/.local/share/photocull/sessions.json` (or under `$XDG_DATA_HOME`). A photo edited elsewhere drops its mark.

## Run it

Python 3.11+. Linux only so far, developed under Wayland. Reads JPEG, PNG, TIFF, WebP, BMP and HEIC/HEIF photos, and MP4, MOV, M4V, 3GP, MKV, WebM and AVI video.

```sh
pipx install git+https://github.com/marek-ryan/photocull
photocull ~/Pictures/some-folder
```

To try it on the demo folder from the screenshots, run this from a clone. The script only writes into a new or empty folder and deletes nothing:

```sh
python -m venv .venv && .venv/bin/pip install pillow
.venv/bin/python scripts/build_demo.py demo     # downloads 30 Unsplash photos
photocull "demo/Pictures/Trip 2025"
```

Optional:

- `jpegtran` (libjpeg-turbo) for lossless JPEG rotation. Without it JPEG rotation re-encodes at quality 95.
- `ffmpeg` for video posters, the full video details under `i`, the sound on the track, trimming, and rotating MKV and WebM. Videos play without it.
- QtMultimedia plays the videos. The PyQt6 wheel includes it; a distro PyQt6 needs `qt6-multimedia`.
- `./scripts/install-desktop.sh` adds a `.desktop` entry and icon so photocull shows up in app launchers. To make it the default image viewer:

```sh
xdg-mime default photocull.desktop image/jpeg image/heic image/heif image/png image/webp
```

To open videos with it too:

```sh
xdg-mime default photocull.desktop video/mp4 video/quicktime video/3gpp video/matroska video/x-matroska video/webm video/vnd.avi
```

## The culling workflow

The steps below name only the main keys. `?` shows every binding and `/` searches them.

### 1. Open a folder

- `photocull ~/Pictures/Trip` opens a folder. With no argument it reopens the last one.
- `photocull -r DIR` (`--recursive`) opens a folder together with every folder below it. The panels and the thumbnail strip label each photo with its subfolder, as in `round-2/A-1-morning.png`.
- `o` opens a three-pane folder browser and `b` a sidebar one, both working like the ranger file manager. `gj` / `gk` open the next or previous folder.

### 2. Find bursts and duplicates

- Enter opens the grid, one band per day, or per folder in a `-r` open.
- `w` / `W` jump from burst to burst.
- `zf` finds duplicate copies, keeps one of each set and delete-marks the rest.

### 3. Compare

![Four-up compare of a four-frame burst: two frames marked DELETE, the keeper in selection A](images/compare.jpg)

- `1`, `2`, `3` and `4` switch between one, two, three and four panels. Each panel steps through the folder on its own.
- Shift+O opens a different folder in the active panel only, so two folders can be compared side by side.
- `p` is preview mode: the grid on the left, the photo under the cursor large on the right.

![Preview mode: grid on the left, the selected burst frame on the right](images/preview.jpg)

### 4. Mark

- `x` puts a delete mark on a photo.
- Space, `e` and `r` put a photo in selection A, B or C. A photo sits in one selection at a time.
- `v` narrows the folder to one selection for a second pass over the keepers. `v` or Esc goes back.

### 5. Act on it

![Picking a move destination in the three-pane browser](images/browser.png)

- `m` / `c` move or copy a selection to a folder picked in the three-pane browser.
- `d` trashes a selection and Ctrl+D trashes everything marked `x`. Both go to the desktop trash (Send2Trash).
- Ctrl+U / Ctrl+R undo and redo. Trashing clears the history.

![Keyboard shortcut sheet](images/help.png)

## Videos

A video shows a still with its length until you play it. These keys work in the image view and in preview mode:

- `;` or a click on the picture plays and pauses, in any panel with the first click.
- Left / Right seek 5 s, Shift+Left / Shift+Right 30 s. Zoomed in, the arrows pan.
- `,` / `.` step one frame back or forward.
- The bar at the bottom of the panel seeks on click or drag. Once you play or seek, it grows into a track with the video's sound. In a small panel it stays thin.
- Shift+M mutes. The setting is remembered.
- `[` / `]` set where a trim starts and ends, at the frame in view. Play then loops inside it, and `\` clears it. One of them alone keeps the rest of the video on its other side.
- The handles at the two ends of the track do the same with the mouse. The picture follows the handle, Esc takes a drag back, and `Save` and `×` on the right do what Ctrl+S and `\` do.
- Ctrl+S saves the trim as `name_trim.mp4` beside the original, and asks whether to keep the original or mark it for deletion. Keeping it takes off a delete mark it had. Undo trashes the new clip and puts the marks back.
- Shift+R rotates 90 degrees, as on a photo. The picture is not re-encoded.
- `zv` hides or shows videos in the open folders.

## Limits

- Bursts only join neighbors in the current sort order, so a burst split by another photo shows as two bursts.
- 4K shows at up to about 30 fps.
- One video plays at a time.
- A trimmed clip keeps up to about a second from before its start in the file. Players skip it, but it is there.
- MKV, WebM and AVI can only be cut on a keyframe, so `[` or the left handle moves the start back to one. The clip can run a few frames past its end.
- AVI videos can't be rotated, nor MP4s in fragments, which may still be recording.

## Stack

Python, PyQt6, Pillow, pillow-heif, Send2Trash. jpegtran and ffmpeg optional.

Screenshot photos are from [Unsplash](https://unsplash.com/license) via [Lorem Picsum](https://picsum.photos), used under the Unsplash License. The burst frames and the duplicate were made from those photos for the demo. `scripts/build_demo.py` rebuilds the folder and writes each photographer's name to `demo/.sources.json`.
