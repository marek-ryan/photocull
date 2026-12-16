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

Tests: `pip install -e '.[test]'`, then `pytest`. The tests cover the folder state, saved sessions, the last-folder reopen, EXIF dates, lookalike runs, duplicate finding, rotation, lookalike-run focus, the grid cursor through a delete or move, panel keys, the 3-up layout, both folder browsers, the fuzzy finder, subfolder opens, live refresh, the drag payload and the refresh after a drag moves files out, with every cache pointed at a temp dir. CI runs them on Python 3.11 and 3.14.

Optional:

- `jpegtran` (libjpeg-turbo) for lossless JPEG rotation. Without it JPEG rotation re-encodes at quality 95.
- `./scripts/install-desktop.sh` adds a `.desktop` entry and icon so photocull shows up in app launchers. To make it the default image viewer:

```sh
xdg-mime default photocull.desktop image/jpeg image/heic image/heif image/png image/webp
```

## The culling workflow

### 1. Open a folder

- `photocull ~/Pictures/Trip` opens the folder, `photocull IMG_4734.JPG` opens it at that photo and no argument reopens the last folder I had open. The folder browser opens instead when that folder has no photos or has gone, and in my home folder on a first run. A named folder with no photos of its own opens in the browser too, where Shift+Enter opens it with its subfolders.
- `photocull -r DIR` (`--recursive`) opens the folder with every folder below it, for trees like `screenshots/<project>/<date-topic>/`. In the browser Shift+Enter opens the current folder that way and `E` the hovered one. Rounds reuse file names, so panels and the strip label those photos `round-2/A-1-morning.png` and the status bar and the image info (`i`) show the subfolder. In the grid's folder bands the band names the folder and each cell just the file. Hidden folders are walked only while hidden files are shown, symlinked folders are not followed, and a no-arg launch reopens it with its subfolders.
- The status bar and the browser header show home as `~` and cut a long path from the left, so its end stays in view. In the status bar the count, sort and notices after it stay in view too.
- `o` opens the three-pane folder browser and `b` the sidebar one. Both list a folder's photos under its subfolders, ranger style, and Enter works as `l` does in ranger: into a folder, and on a photo it opens the photo's folder at that photo. Both open on the photo in view, in its own subfolder in a `-r` open. The three-pane one previews the photo under the cursor in its right pane, from its thumbnail and then sharp from the full decode once the cursor rests, or lists what the hovered folder holds. It shows each folder's and photo's date beside its count, ranger style (`10:14` today, `Thu` this week, `9 Nov`, `20 Aug 2025` past a year), and the sidebar their age (`3d`, `5mo`, `2y`), a folder dated by its newest photo. Both side panes follow the `o` sort. `gg` and `G` jump to the first and last entry, within the filter when one is on. `zh` or Ctrl+H shows hidden files. As in ranger, a key that waits for a second one (`g`, `o`, `m`, `'`, `u`, and `z`, `y` or `'` over the panels) lists the keys that can follow in a panel over the bottom-left corner, with the sort in use and each setting as it stands, and the `f` filter and `n` new folder prompts are typed on the bottom line.
- The sidebar follows the photo in view. Whatever moves the panels, the grid cursor or the strip puts its cursor on that photo's row, and in a `-r` open it steps into the photo's round without adding to `H` / `L` or `''`. A new open takes it along: a photo opened from it with Enter or `l`, a folder opened with `E` or Shift+Enter, a found photo, `gj` / `gk`. It stays put while it is focused (a strip click still moves it), picks a destination or has a prompt up, and once it is browsed away from the open folder. The other way round, with the sidebar focused, its cursor landing on an open photo shows that photo in the active panel, or moves the grid cursor to it, and the focus stays in the sidebar. A filter or a relist landing on one counts too.
- Sorted by file modified time, newest first, the order the browsers list them in. `zs` switches the date sort to shot time from EXIF, where photos with no capture time fall back to file time and sort after the dated ones, since after a card copy every mtime is the copy time.
- `s` cycles name, newest, oldest and size.
- `gj` / `gk` open the next or previous folder beside this one in the order the browsers list them, skipping folders with no photos. A set of rounds side by side can be walked without the browser. From a subfolder open they open the next folder as a tree too, counting photos anywhere below it, so one project's rounds lead to the next project's.
- A folder opened again lands on the photo I last had in view there, after a restart too. Opening a photo itself, with `l` in a browser or `photocull IMG_4734.JPG`, still lands on that photo.
- `''` goes back to the folder I was on before, on the photo I left there, and `''` again comes back, as Ctrl+^ does in vim. A bookmark set in a browser with `m` works from the photos and the grid too: `'` and its key opens that folder the way I last opened it, as a tree if it was one. A bookmarked folder never opened before opens plain when it has photos of its own and in the browser when it has none. `'` lists the bookmarks in a popup, the way back first.
- Ctrl+O and Ctrl+I go back and forward through the folders I opened, each on its photo and as a tree if it was one, as in vim. They skip folders gone or unreadable since, and opening another folder after going back ends the way forward. The list lasts until I close the app.
- Launching it again hands the path to the window already open instead of starting a second one. Without a path it just brings that window forward.
- The open folder stays live. Photos written into it slot in at their sort place and photos deleted or moved away drop out with their marks. Every panel, the grid cursor and the strip stay on the photo they show, so a folder a screenshot tool or a tethered camera keeps writing to can be culled as it fills. A photo written over under its own name, in place or by a rename, reloads where it is shown and keeps its place and marks. An open browser stays live too: a new round folder shows up in its list and the counts keep up, with the cursor left on its entry.
- JPEG, PNG, TIFF, WebP, BMP and HEIC/HEIF.

### 2. Find the bursts and the copies

- Enter opens the grid, one band per day (the file's day, or the shooting day under the shot-time sort), or per folder in a `-r` open, where the sort keeps each folder's photos together. `zg` cycles folder, date and off there, and turns the date bands off and on in a plain folder. `n` / `N` jump between bands.
- Runs of near-identical neighbors get a tint and an `xN` badge (`zb` toggles it). `w` / `W` jump from run to run.
- `zf` finds duplicate copies, byte-identical or the same picture re-encoded, keeps one of each set and delete-marks the rest after a y/n prompt.
- In the 36-photo demo folder above, the grid picks out both bursts (4 and 3 frames), and `zf` finds the one copy, `IMG_4716 (1).JPG`. That pair is the `x2` run.

### 3. Compare

![Four-up compare of a four-frame burst: two frames marked DELETE, the keeper in selection A](images/compare.jpg)

- `1`, `2`, `3` and `4` switch between one, two, three and four panels; two and three sit in one row. Each panel steps through the folder on its own, and Ctrl+hjkl, Tab or Shift+hjkl moves the focus.
- Shift+O opens a folder in the active panel only, so last round's screenshots sit next to this round's. When the panel is wide enough (two or four panels on a 1366 px screen) the browser opens inside it and the other panels stay in view; otherwise it covers the window. Its header names the panel the pick goes to, and a click on another panel or the strip closes it. With one panel Shift+O is `o`, and `o` still opens a folder for the whole window and names the folders it closed.
- While the panels show different folders each name pill starts with its folder, `B/1-single-info-open.png`. A panel steps, sorts, marks and renames in its own folder, and the strip and status bar follow the active panel. `gj` / `gk`, `''`, `'{c}` and Ctrl+O / Ctrl+I move only the active panel. Each panel has its own way back with `''`, and Ctrl+O / Ctrl+I walk one list for the whole window. `d` and Ctrl+D trash in the active panel's folder, and the confirm says what stays marked in the others; quitting lists the marks per folder. `m` and `c` into a folder another panel shows land in its list there, and Ctrl+U puts them back wherever they went. `v`, Shift+V and `p` take the whole window for the active panel's folder and give the panels back as they were when they end.
- Going to fewer panels asks only when a folder would drop out of view: `t` keeps the active panel's folder, `m` the left one and `s` both side by side. A restart without a path brings the panels back as I left them, each on its folder, photo and view, and a panel whose folder has gone since shows the left one.
- A tree and one of its own subfolders can sit side by side, like a folder of design rounds and one round beside it. A mark or selection made in either shows in both, each panel counts only its own photos, and quitting counts a photo both list once. For those photos the folder open first wins: a mark saved only in the other folder's record is dropped, and the flash says how many.
- `zl` links the panels by file name: stepping in the active panel moves each panel on another folder to the photo with the same path below its folder, else the same name, else the same name with another extension, and leaves it where it is when there is none. So `2-single-info-open-1366-B-pill.png` from two rounds stays side by side while I step through. The status bar shows `linked`, and the setting is kept across runs.
- Shift+V on a burst frame narrows the view to that run: two or three shots side by side, four or more in four panels. Shift+V or Esc goes back. It works with the `zb` tint off too.
- `+` / `-` zoom the active panel up to 12x, arrows pan and `0` resets.
- `p` is preview mode: the grid on the left, the photo under the cursor large on the right. `f` hides the grid.

![Preview mode: grid on the left, the selected burst frame on the right](images/preview.jpg)

### 4. Mark

- `x` puts a delete mark on a photo. Nothing is deleted until Ctrl+D, and that asks first.
- Space, `e` and `r` put a photo in selection A, B or C. A photo sits in one selection at a time. `u` clears one selection, Shift+U all of them.
- In the grid Ctrl+X, Ctrl+Space and Ctrl+E put the whole row on delete, A or B.
- `zd` turns on dynamic marking: every mark also steps to the next photo.
- `v` narrows the folder to one selection in a 2-up view, for a second pass over the keepers. `v` or Esc goes back; Esc outside it offers to clear every selection.
- Marks and selections are saved per folder and come back the next time it is opened (`zm` turns this off). A `-r` open keeps its own record, keyed by the path below the root.

### 5. Act on it

![Picking a move destination in the three-pane browser](images/browser.png)

- `m` / `c` move or copy a selection. A ranger-style three-pane browser picks the destination: Enter takes the folder it is in and `E` the one under the cursor, h/l for parent and child, `gg` / `G` the first or last entry, `gj` / `gk` the next or previous folder beside it, empty ones too, in the order the left pane lists them, `H` / `L` back and forward through the folders visited, `n` makes a folder, `m{c}` sets a bookmark, `'{c}` jumps to it, from the photos too, and `um{c}` deletes it. `o` sorts as in ranger: `om` modified (the default, newest first, a folder by its newest photo, so culling one does not lift it to the top), `on` name, `os` size (image count for a folder), `oe` extension, a capital for the other way round and `or` to reverse. The sort is kept across runs. `f` filters the folder by name. `/` opens a fuzzy finder laid out like fzf over the whole window: the folders and photos anywhere below the folder, the best match at the bottom with the prompt under it, and the found folder's contents or the found photo in a box on the right. It walks with `fd` when it is installed and takes fzf's syntax: terms split by spaces all have to match, `'` asks for an unbroken run, `^` and `$` for the start and end of the path, `!` leaves a term out and `|` offers a choice between terms. As in fzf, letters match without their accents, so `kosice` finds `Košice`. A folder searched before answers at once from the last walk and is walked again behind it, so a round made since joins the results. Ctrl+J/K, Ctrl+N/P, the arrows and PgUp/PgDn move through the results and Ctrl+W drops the last word. Esc or `q` closes the browser.
- Every file lands straight in the destination. From a `-r` open, of two files with one name only the first goes, and the confirm says how many are skipped. A file already in the destination stays where it is and keeps its name, so a namesake from another folder is skipped.
- `d` trashes a selection and Ctrl+D trashes everything marked `x`. Both go through the desktop trash (Send2Trash) on a worker thread, never a plain delete.
- Ctrl+U / Ctrl+R undo and redo the last 5 moves, copies, rotations and renames. Trashing clears the history, since the trash has no restore call to undo it with.
- `R` rotates 90 degrees clockwise on disk, lossless through jpegtran for JPEGs when it is installed. The file keeps its name, permissions and modified time, so the photo and its folder keep their place in a newest-first sort. A rotation that comes out the same size moves the time by 1 ms, so Syncthing and other sync tools still pick up the change.
- Shift+A or F2 renames the photo I'm on: the one in view, under the grid cursor or under a browser's cursor. The name comes up selected up to its extension, so typing replaces it, Right adds to its end and End goes past the extension. A name already taken is refused, never written over, and so is one the folder would stop listing, a non-photo extension or a leading dot while hidden files are off. Marks, selections and the photo's place in view go with it, and so do the marks saved for it in a tree opened above its folder. Ctrl+U undoes it.
- `yy` puts the photo on the clipboard as file bytes, file URL and path, so it pastes into a chat app, a file picker or a terminal. `yn` / `yp` copy the name or the full path.
- Drag a photo from the grid, the strip or the image panel into a browser upload, Thunar or a terminal. A photo in a selection brings the whole selection in display order, and Ctrl+drag takes just that one. Drags copy; Shift+drag lets Thunar move the files, and the ones that leave drop out of the view. Hold Shift or Ctrl before pressing the button: on Wayland a key pressed mid-gesture can stop the drag from starting. Zoomed in, a quick drag pans, so press and hold for a moment first.

`?` shows all 88 bindings and `/` searches them.

![Keyboard shortcut sheet](images/help.png)

## How it works

- About 13,000 lines of Python over 23 modules. The grid, image panels and thumbnail strip are painted with QPainter. Grid and panel keys go through one dispatcher in `window.py`, with `y` and `z` as chord prefixes. The help sheet, pickers, rename and panel prompts, key popups, find panel and info panel are child widgets rather than dialogs, so on Wayland they never become a separate window.
- Images decode with Pillow on two thread pools, 4 threads for thumbnails and 3 for full images, so a slow full-size decode never holds up the thumbnails. JPEGs use `draft()` to decode at reduced size, and full images are capped at 2560 px.
- Thumbnails are cached on disk keyed by path, mtime and size, 600 of them in memory, plus the last 12 full images. The strip keeps a cell-sized copy of each thumbnail in the list and loads the ones in view first, then the rest a few at a time. An edited file invalidates its own cache entries.
- Capture times come from EXIF DateTimeOriginal, read once per folder and cached on disk against each file's mtime and size.
- Lookalike runs use a dHash in both directions: the cached thumbnail shrunk to 9x8 grayscale with each pixel compared to its right neighbor, then to 8x9 with each pixel compared to the one below. Adjacent shots within 12 bits in both halves form a run, and near-flat frames (a blank wall, a black frame) are never compared. No model and no network, just arithmetic on a thumbnail.
- The second direction is there because one is not enough. Smooth, vignetted shots share the same left-right shading, and across the 435 pairs of unrelated photos in the demo folder the horizontal hash alone put 15 inside the cutoff. With both directions none pass, while burst frames still sit 1 to 3 bits apart.
- Duplicates are byte-identical when size and the SHA-1 of the first and last 64 KB match. A re-encoded copy has to pass three checks: dHash within 4 bits both ways, the same dimensions, and a mean thumbnail difference of at most 3 out of 255. Union-find merges the pairs into sets. The keeper is a real file over a symlink, one I have not marked, then the largest, then the shortest name.
- Marks are saved to `~/.local/share/photocull/sessions.json` (or under `$XDG_DATA_HOME`) with each file's mtime and size, so a photo edited elsewhere drops its stale mark instead of carrying it. Writes are atomic with fsync, and two windows on the same folder merge their marks rather than the last one winning.
- Rotation folds any existing EXIF orientation into the pixels and resets the tag, so every viewer shows the same thing.
- A drag carries file URLs and plain paths but no image bytes, so a browser uploads the file itself rather than a nameless copy. Hyprland passes no copy or move result back to the app, and Thunar turns any drag that allows a move into one on the same disk, so only Shift+drag offers it. The app then watches the folder and drops each dragged file once it is gone, however long the move takes.
- Live refresh is a `QFileSystemWatcher` on the open folder, and in a subfolder open on every folder the walk looks in, empty ones too, so a folder made for a new round is picked up as well, and on every listed photo, since a write in place reaches only a watch on the file itself. It lists the folder again once changes go quiet for 400 ms, or every 2 s while they keep coming. A new file waits until its size and mtime hold still between two looks and it decodes, so a half-written PNG never shows up broken. A listed photo whose size or mtime moved waits the same way, then drops its cached thumbnail, full image, capture time and fingerprint, and every view showing it loads it again. A confirm, a file operation, a drag or the folder browser holds the refresh until it closes, and by then the app's own trashes and moves are already out of the list, so nothing is removed twice. An open browser has a watcher of its own on the folder it shows and the folders listed in it, and in the overlay also the parent and the hovered folder or photo, so a screenshot shot again under its own name shows anew in the preview; it lists again 300 ms after a change, and 300 ms after the last write to the hovered photo. `live_refresh=false` under `[General]` in `~/.config/photocull/photocull.conf` turns it off.
- Trash, move, copy, undo and quit all go through a y/n prompt that defaults to no. A stray Enter or Esc does nothing.

## Theme

It follows a desktop theme file when there is one: `colors.json` in the folder `$THEME_CURRENT` names, else in `~/.local/state/theme/current/`. Its color roles set the backgrounds, borders, text and accent, and selection A takes the accent. The gray behind photos and thumbnails, the delete mark, selections B and C and the burst tint stay fixed, so colors judge true and marks keep their meaning. The file is checked every 2 s, and a change shows in the open window without a restart. Without the file, or with one it cannot read, the built-in look stays.

## Limits

- Linux only so far. The single-instance handoff uses a Unix socket, and it has only been run under Wayland.
- Runs only join neighbors in the current sort order, so a burst split by another photo shows as two runs.

## Stack

Python, PyQt6, Pillow, pillow-heif, Send2Trash. jpegtran optional.

Screenshot photos are from [Unsplash](https://unsplash.com/license) via [Lorem Picsum](https://picsum.photos), used under the Unsplash License. The burst frames and the duplicate were made from those photos for the demo. `scripts/build_demo.py` rebuilds the folder and writes each photographer's name to `demo/.sources.json`.
