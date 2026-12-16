# photocull

Keyboard-driven photo culler. Open a folder straight off a camera or phone, reject the bad shots, sort the keepers into up to three selections, then move, copy or trash each set without touching the mouse.

![Grid view of a three-day trip: one band per day, burst runs tinted with a x4 / x3 badge, rejects dimmed with DEL, keepers badged A, B and C](images/grid.jpg)

No catalog and no import step. It works on the folder as it is, and nothing leaves the folder until I confirm it.

## Run it

Python 3.11+. Developed on Linux under Wayland.

```sh
pipx install git+https://github.com/marek-ryan/photocull
photocull ~/Pictures/some-folder
```

To try it on the demo folder from the screenshots, run this from a clone. The script only writes into a new or empty folder and never deletes anything:

```sh
python -m venv .venv && .venv/bin/pip install pillow
.venv/bin/python scripts/build_demo.py demo     # downloads 30 Unsplash photos
photocull "demo/Pictures/Trip 2025"
```

Tests: `pip install -e '.[test]'`, then `pytest`. CI runs them on Python 3.11 and 3.14.

Optional:

- `jpegtran` (libjpeg-turbo) for lossless JPEG rotation. Without it JPEG rotation re-encodes at quality 95.
- `./scripts/install-desktop.sh` adds a `.desktop` entry and icon so photocull shows up in app launchers. To make it the default image viewer:

```sh
xdg-mime default photocull.desktop image/jpeg image/heic image/heif image/png image/webp
```

## The culling workflow

### 1. Open a folder

- `photocull ~/Pictures/Trip` opens the folder, `photocull IMG_4734.JPG` opens it at that photo and no argument reopens the last folder I had open. When that folder has no photos or has gone, the folder browser opens instead.
- `photocull -r DIR` (`--recursive`) opens the folder with every folder below it, for trees like `screenshots/<project>/<date-topic>/`. Rounds reuse file names, so panels and the strip label those photos `round-2/A-1-morning.png`.
- `o` opens the three-pane folder browser and `b` the sidebar one. Both list a folder's photos under its subfolders, ranger style, and Enter goes into a folder or opens a photo's folder at that photo. The three-pane one previews the photo or folder under the cursor. As in ranger, a key that waits for a second one lists the keys that can follow.
- The sidebar follows the photo in view. With the sidebar focused, landing its cursor on an open photo shows that photo.
- Sorted by file modified time, newest first. `zs` switches to shot time from EXIF, since after a card copy every mtime is the copy time. `s` cycles name, newest, oldest and size.
- `gj` / `gk` open the next or previous folder beside this one, skipping folders with no photos, so a set of rounds side by side can be walked without the browser.
- A folder opened again lands on the photo I last had in view there, after a restart too.
- `''` goes back to the folder I was on before, as Ctrl+^ does in vim, and Ctrl+O / Ctrl+I go back and forward through the folders I opened. A bookmark set in a browser with `m` works from the photos and the grid too: `'` and its key opens that folder.
- Launching it again hands the path to the window already open instead of starting a second one.
- The open folder stays live. Photos written into it slot in at their sort place and photos deleted or moved away drop out with their marks, so a folder a screenshot tool or a tethered camera keeps writing to can be culled as it fills.
- JPEG, PNG, TIFF, WebP, BMP and HEIC/HEIF.

### 2. Find the bursts and the copies

- Enter opens the grid, one band per day, or per folder in a `-r` open. `n` / `N` jump between bands.
- Runs of near-identical neighbors get a tint and an `xN` badge (`zb` toggles it). `w` / `W` jump from run to run.
- `zf` finds duplicate copies, byte-identical or the same picture re-encoded, keeps one of each set and delete-marks the rest after a y/n prompt.
- In the 36-photo demo folder above, the grid picks out both bursts (4 and 3 frames), and `zf` finds the one copy, `IMG_4716 (1).JPG`. That pair is the `x2` run.

### 3. Compare

![Four-up compare of a four-frame burst: two frames marked DELETE, the keeper in selection A](images/compare.jpg)

- `1`, `2`, `3` and `4` switch between one, two, three and four panels. Each panel steps through the folder on its own.
- Shift+O opens a folder in the active panel only, so last round's screenshots sit next to this round's. Each panel then steps, sorts, marks and renames in its own folder, and the strip and status bar follow the active panel. A restart without a path brings the panels back as I left them.
- `zl` links the panels by file name: stepping in the active panel moves each panel on another folder to the photo with the same path below its folder, else the same name. So `2-single-info-open-1366-B-pill.png` from two rounds stays side by side while I step through.
- Shift+V on a burst frame narrows the view to that run: two or three shots side by side, four or more in four panels. Shift+V or Esc goes back.
- `+` / `-` zoom the active panel up to 12x, arrows pan and `0` resets.
- `p` is preview mode: the grid on the left, the photo under the cursor large on the right. `f` hides the grid.

![Preview mode: grid on the left, the selected burst frame on the right](images/preview.jpg)

### 4. Mark

- `x` puts a delete mark on a photo. Nothing is deleted until Ctrl+D, and that asks first.
- Space, `e` and `r` put a photo in selection A, B or C. A photo sits in one selection at a time. `u` clears one selection, Shift+U all of them.
- In the grid Ctrl+X, Ctrl+Space and Ctrl+E put the whole row on delete, A or B.
- `zd` turns on dynamic marking: every mark also steps to the next photo.
- `v` narrows the folder to one selection in a 2-up view, for a second pass over the keepers. `v` or Esc goes back.
- Marks and selections are saved per folder and come back the next time it is opened (`zm` turns this off).

### 5. Act on it

![Picking a move destination in the three-pane browser](images/browser.png)

- `m` / `c` move or copy a selection. A ranger-style three-pane browser picks the destination: h/l for parent and child, Enter takes the folder it is in and `E` the one under the cursor, `n` makes a folder, `m{c}` sets a bookmark and `'{c}` jumps to it. `o` sorts as in ranger and `f` filters the folder by name.
- `/` opens a fuzzy finder laid out like fzf over the folders and photos anywhere below the folder. It walks with `fd` when it is installed and takes fzf's syntax.
- Every file lands straight in the destination. A file already in the destination stays where it is and keeps its name. From a `-r` open, of two files with one name only the first goes, and the confirm says how many are skipped.
- `d` trashes a selection and Ctrl+D trashes everything marked `x`. Both go through the desktop trash (Send2Trash), never a plain delete.
- Ctrl+U / Ctrl+R undo and redo the last 5 moves, copies, rotations and renames. Trashing clears the history, since the trash has no restore call to undo it with.
- `R` rotates 90 degrees clockwise on disk, lossless through jpegtran for JPEGs when it is installed. The file keeps its name, its permissions and its place in a newest-first sort.
- Shift+A or F2 renames the photo I'm on. A name already taken is refused, never written over. Marks and selections go with it, and Ctrl+U undoes it.
- `yy` puts the photo on the clipboard as file bytes, file URL and path, so it pastes into a chat app, a file picker or a terminal. `yn` / `yp` copy the name or the full path.
- Drag a photo from the grid, the strip or the image panel into a browser upload, Thunar or a terminal. A photo in a selection brings the whole selection, and Ctrl+drag takes just that one. Drags copy, and Shift+drag lets Thunar move the files. On Wayland, hold Shift or Ctrl before pressing the button, since a key pressed mid-gesture can stop the drag from starting.

`?` shows all 88 bindings and `/` searches them.

![Keyboard shortcut sheet](images/help.png)

## How it works

- The grid, image panels and thumbnail strip are painted with QPainter. The help sheet, pickers, prompts and info panel are child widgets rather than dialogs, so on Wayland they never become a separate window.
- Images decode with Pillow on two thread pools, so a slow full-size decode never holds up the thumbnails. JPEGs use `draft()` to decode at reduced size, and full images are capped at 2560 px.
- Thumbnails are cached on disk keyed by path, mtime and size. Capture times come from EXIF DateTimeOriginal, read once per folder and cached on disk against each file's mtime and size.
- Lookalike runs use a dHash in both directions: the cached thumbnail shrunk to 9x8 grayscale with each pixel compared to its right neighbor, then to 8x9 with each pixel compared to the one below. Adjacent shots within 12 bits in both halves form a run. No model and no network, just arithmetic on a thumbnail.
- One direction is not enough. Across the 435 pairs of unrelated photos in the demo folder the horizontal hash alone put 15 inside the cutoff. With both directions none pass, while burst frames still sit 1 to 3 bits apart.
- Duplicates are byte-identical when size and the SHA-1 of the first and last 64 KB match. A re-encoded copy has to match on dHash, dimensions and a mean thumbnail difference. The keeper is a real file over a symlink, one I have not marked, then the largest, then the shortest name.
- Marks are saved to `~/.local/share/photocull/sessions.json` (or under `$XDG_DATA_HOME`) with each file's mtime and size, so a photo edited elsewhere drops its stale mark. Two windows on the same folder merge their marks rather than the last one winning.
- Rotation folds any existing EXIF orientation into the pixels and resets the tag, so every viewer shows the same thing.
- Live refresh is a `QFileSystemWatcher` on the open folder and its photos. A new or changed file waits until its size and mtime hold still and it decodes, so a half-written PNG never shows up broken. `live_refresh=false` under `[General]` in `~/.config/photocull/photocull.conf` turns it off.
- Trash, move, copy, undo and quit all go through a y/n prompt that defaults to no. A stray Enter or Esc does nothing.

## Theme

It follows a desktop theme file when there is one: `colors.json` in the folder `$THEME_CURRENT` names, else in `~/.local/state/theme/current/`. Selection A takes its accent. The gray behind photos, the delete mark, selections B and C and the burst tint stay fixed, so colors judge true. Changes show without a restart, and without the file the built-in look stays.

## Limits

- Linux only so far. The single-instance handoff uses a Unix socket, and it has only been run under Wayland.
- Runs only join neighbors in the current sort order, so a burst split by another photo shows as two runs.

## Stack

Python, PyQt6, Pillow, pillow-heif, Send2Trash. jpegtran optional.

Screenshot photos are from [Unsplash](https://unsplash.com/license) via [Lorem Picsum](https://picsum.photos), used under the Unsplash License. The burst frames and the duplicate were made from those photos for the demo. `scripts/build_demo.py` rebuilds the folder and writes each photographer's name to `demo/.sources.json`.
