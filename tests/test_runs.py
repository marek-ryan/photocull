import os
from datetime import datetime

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent

from photocull import session, settings, similar
from photocull.state import Mark
from photocull.window import MainWindow

from conftest import burst, cache_thumb, save_photo, scene

SHIFT = Qt.KeyboardModifier.ShiftModifier


def press(win, key, mods=Qt.KeyboardModifier.NoModifier):
    win.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, mods))


@pytest.fixture
def window(open_window, folder, monkeypatch):
    """Builds a window over named shots; frames of one burst share a seed.
    They sort and band by shot time."""
    monkeypatch.setattr(settings, "date_source", "capture")
    def build(groups: list[list], taken: list[str] | None = None) -> MainWindow:
        shots = [(f"{g}-{f}.jpg", img) for g, frames in enumerate(groups)
                 for f, img in enumerate(frames)]
        taken = taken or [f"2025:06:14 10:00:{s:02d}" for s in range(len(shots))]
        for (name, img), when in zip(shots, taken):
            cache_thumb(save_photo(img, folder / name, taken=when))
        session.forget(folder)
        similar.forget(folder)
        return open_window(folder)

    return build


def index(win, name: str) -> int:
    return next(i for i, p in enumerate(win.state.images) if p.name == name)


def show(win, name: str, slot: int = 0) -> None:
    win.panel_imgs[slot] = index(win, name)


def shown(win, slot: int) -> str:
    return win.state.images[win.panel_imgs[slot]].name


def names(win) -> list[str]:
    return sorted(p.name for p in win.state.images)


def test_shift_v_opens_the_run_side_by_side(window):
    win = window([burst(7, 3), [scene(1)], burst(9, 2)])
    show(win, "0-1.jpg")
    press(win, Qt.Key.Key_V, SHIFT)
    assert win.state.focus_run and names(win) == ["0-0.jpg", "0-1.jpg", "0-2.jpg"]
    assert win.mode == 3 and win.panel_imgs == [0, 1, 2, None]
    assert shown(win, win.active_panel) == "0-1.jpg"
    assert "RUN 3 shots" in win._status.currentMessage()


def test_a_two_shot_run_opens_2_up(window):
    win = window([burst(7, 3), [scene(1)], burst(9, 2)])
    show(win, "2-0.jpg")
    press(win, Qt.Key.Key_V, SHIFT)
    assert names(win) == ["2-0.jpg", "2-1.jpg"] and win.mode == 2


def test_a_long_run_keeps_the_current_shot_in_view(window):
    win = window([burst(7, 6)])
    show(win, win.state.images[-1].name)
    press(win, Qt.Key.Key_V, SHIFT)
    assert win.mode == 4 and win.panel_imgs == [2, 3, 4, 5] and win.active_panel == 3


def test_esc_goes_back_to_every_photo(window):
    win = window([burst(7, 3), [scene(1)], burst(9, 2)])
    show(win, "0-1.jpg")
    press(win, Qt.Key.Key_V, SHIFT)
    press(win, Qt.Key.Key_Escape)
    assert not win.state.focused and len(win.state.images) == 6 and win.mode == 1


def test_a_run_opened_from_the_grid_goes_back_to_it(window):
    win = window([burst(7, 3), [scene(1)]])
    win._enter_grid(0)
    win._grid_panels[0].set_selection(1)
    press(win, Qt.Key.Key_V, SHIFT)
    assert win.state.focus_run and win._slot_mode[0] == "image"
    press(win, Qt.Key.Key_V, SHIFT)
    assert not win.state.focused and win._slot_mode[0] == "grid"


def test_a_photo_outside_any_run_stays_put(window):
    win = window([burst(7, 3), [scene(1)], [scene(2)]])
    show(win, "1-0.jpg")
    press(win, Qt.Key.Key_V, SHIFT)
    assert not win.state.focused and len(win.state.images) == 5
    assert "not in a lookalike run" in win._status.currentMessage()


def test_v_leaves_a_run_too(window):
    win = window([burst(7, 3), [scene(1)]])
    show(win, "0-1.jpg")
    press(win, Qt.Key.Key_V, SHIFT)
    press(win, Qt.Key.Key_V)
    assert not win.state.focused and len(win.state.images) == 4


def test_a_burst_over_midnight_is_two_runs_in_the_grid_and_for_shift_v(window):
    taken = ["2025:06:14 23:59:58", "2025:06:14 23:59:59",
             "2025:06:15 00:00:00", "2025:06:15 00:00:01"]
    win = window([burst(7, 4)], taken)
    gp = win._grid_panels[0]
    gp.refresh_groups()
    assert [gp.group_bounds(i) for i in range(4)] == [(0, 1), (0, 1), (2, 3), (2, 3)]
    assert gp.jump_group(True) == 2
    show(win, "0-2.jpg")
    press(win, Qt.Key.Key_V, SHIFT)
    assert names(win) == ["0-2.jpg", "0-3.jpg"]


def test_zs_regroups_the_runs_by_the_new_clock(open_window, folder, monkeypatch):
    monkeypatch.setattr(settings, "date_source", "capture")
    monkeypatch.setattr(settings, "group_mode", "date")
    monkeypatch.setattr(settings, "group_similar", True)
    taken = ["2025:06:14 23:59:58", "2025:06:14 23:59:59",
             "2025:06:15 00:00:00", "2025:06:15 00:00:01"]
    noon = datetime(2025, 6, 20, 12).timestamp()
    for i, (img, when) in enumerate(zip(burst(7, 4), taken)):
        path = save_photo(img, folder / f"0-{i}.jpg", taken=when)
        os.utime(path, (noon + i, noon + i))   # one file day, in shot order
        cache_thumb(path)
    session.forget(folder)
    similar.forget(folder)
    win = open_window(folder)
    gp = win._grid_panels[0]
    gp.refresh_groups()
    assert [gp.group_bounds(i) for i in range(4)] == [(0, 1), (0, 1), (2, 3), (2, 3)]
    order = list(win.state.images)
    press(win, Qt.Key.Key_Z)
    press(win, Qt.Key.Key_S)
    assert settings.date_source == "mtime" and win.state.images == order
    gp.refresh_groups()
    assert gp.group_bounds(0) == (0, 3)


def test_the_other_panels_get_their_photos_back(window):
    win = window([burst(7, 3), [scene(1)]])
    press(win, Qt.Key.Key_2)
    show(win, "1-0.jpg", 0)
    show(win, "0-1.jpg", 1)
    win.active_panel = 1
    press(win, Qt.Key.Key_V, SHIFT)
    press(win, Qt.Key.Key_V, SHIFT)
    assert win.mode == 2 and shown(win, 0) == "1-0.jpg" and shown(win, 1) == "0-1.jpg"


def test_a_run_opened_in_preview_goes_back_to_preview(window):
    win = window([burst(7, 3), [scene(1)]])
    win._enter_preview_mode()
    win._grid_panels[0].set_selection(index(win, "0-1.jpg"))
    press(win, Qt.Key.Key_V, SHIFT)
    assert win.state.focus_run and not win._preview_mode
    press(win, Qt.Key.Key_V, SHIFT)
    assert win._preview_mode and win._slot_mode[:2] == ["grid", "image"]


def test_trashing_the_whole_run_lands_where_it_was(window, tmp_path):
    win = window([[scene(1)], burst(7, 3), [scene(2)], [scene(3)]])
    full = [p.name for p in win.state.images]
    show(win, "1-1.jpg")
    press(win, Qt.Key.Key_V, SHIFT)
    run = list(win.state.images)
    for path in run:
        path.rename(tmp_path / path.name)
    win._files_left(run)
    after = full[max(full.index(p.name) for p in run) + 1]
    assert not win.state.focused and shown(win, 0) == after


def test_a_second_grid_keeps_its_cursor(window):
    win = window([burst(7, 3), [scene(1)], [scene(2)]])
    press(win, Qt.Key.Key_2)
    show(win, "2-0.jpg", 0)   # the grid cursor moves off the panel's photo below
    for slot, name in ((0, "1-0.jpg"), (1, "0-1.jpg")):
        win._enter_grid(slot)
        win._grid_panels[slot].set_selection(index(win, name))
    win.active_panel = 1
    press(win, Qt.Key.Key_V, SHIFT)
    press(win, Qt.Key.Key_V, SHIFT)
    assert win._slot_mode[:2] == ["grid", "grid"]
    assert win.state.images[win._grid_panels[0].selection].name == "1-0.jpg"


def test_a_photo_without_a_thumbnail_yet_says_so(window, monkeypatch):
    win = window([burst(7, 3)])
    show(win, "0-1.jpg")
    monkeypatch.setattr(similar, "hash_of", lambda _path: None)
    press(win, Qt.Key.Key_V, SHIFT)
    assert not win.state.focused
    assert "No thumbnail" in win._status.currentMessage()


def test_v_focus_round_trip_keeps_its_layout(window):
    win = window([burst(7, 3), [scene(1)], [scene(2)]])
    for name in ("0-1.jpg", "0-0.jpg"):
        win.state.toggle_select(win.state.images[index(win, name)], Mark.SELECT_A)
    press(win, Qt.Key.Key_2)
    show(win, "2-0.jpg", 0)
    show(win, "1-0.jpg", 1)
    win.active_panel = 1
    press(win, Qt.Key.Key_V)
    assert win.state.focus_mark is Mark.SELECT_A and win.mode == 2
    # Panels used during focus keep their photo; the active one is the last viewed.
    during = [shown(win, 0), shown(win, 1)]
    press(win, Qt.Key.Key_V)
    assert not win.state.focused and win.mode == 2 and win.active_panel == 1
    assert [shown(win, 0), shown(win, 1)] == during


def test_a_saved_grid_cursor_moves_on_when_its_photo_goes(window, tmp_path):
    win = window([[scene(1)], [scene(2)], burst(7, 3), [scene(3)]])
    full = [p.name for p in win.state.images]   # newest first: 3-0, 2-2 ... 0-0
    press(win, Qt.Key.Key_2)
    show(win, "3-0.jpg", 0)
    for slot, name in ((0, "1-0.jpg"), (1, "2-1.jpg")):
        win._enter_grid(slot)
        win._grid_panels[slot].set_selection(index(win, name))
    win.active_panel = 1
    press(win, Qt.Key.Key_V, SHIFT)
    gone = [p for p in win.state.full_images if p.name == "1-0.jpg"]   # outside the run
    gone[0].rename(tmp_path / gone[0].name)
    win._files_left(gone)
    press(win, Qt.Key.Key_V, SHIFT)
    after = full[full.index("1-0.jpg") + 1]
    assert win.state.images[win._grid_panels[0].selection].name == after


def test_trashing_the_run_and_a_photo_before_it_still_lands_after_it(window, tmp_path):
    win = window([[scene(1)], [scene(4)], burst(7, 3), [scene(2)], [scene(3)]])
    full = [p.name for p in win.state.images]   # newest first: 4-0, 3-0, 2-2 ... 0-0
    show(win, "2-1.jpg")
    press(win, Qt.Key.Key_V, SHIFT)
    gone = [p for p in win.state.full_images if p.name.startswith("2-") or p.name == "4-0.jpg"]
    for path in gone:
        path.rename(tmp_path / path.name)
    win._files_left(gone)
    assert not win.state.focused and shown(win, 0) == full[full.index("2-0.jpg") + 1]
