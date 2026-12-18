"""MITS hard-sector sessions over Qt and the simulated Greaseweazle."""

from pathlib import Path
from threading import Event, get_ident
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QMessageBox

from fatfloppy.core.mits_recording import mits_geometry
from fatfloppy.gui.dialogs import (
    DriveSelectionDialog,
    DriveSettingsDialog,
    SaveAsDialog,
)
from fatfloppy.gui.mits_write import MITSWriteDialog
from fatfloppy.gui.progress_dialog import ProgressDialog

from .mits_board import FD400Board, MiniDiskBoard, MITSBoard
from .sector_fixtures import make_sector_window  # noqa: F401
from .test_61_editor_transitions import select_file

RESOURCES = Path(__file__).parents[1] / "resources/mits"
MINI = "synthetic_altair_mini.dsk"
LIFEBOAT = "lifeboat_cpm22_8inch.dsk"
CPM_MINI = "cpm22at11_mini_5inch.dsk"


@pytest.fixture
def browser(sector_window, monkeypatch):
    w = sector_window
    errors = []
    for name in ("critical", "warning", "information"):
        monkeypatch.setattr(
            QMessageBox,
            name,
            lambda _parent, title, message, *_: errors.append((title, message)),
        )
    assert not w.write_mits_action.isEnabled()
    return w, errors


def _open(w, tmp_path, source):
    path = tmp_path / source
    path.write_bytes((RESOURCES / source).read_bytes())
    w.disk_manager.open_disk_image_by_path(str(path))
    assert w.write_mits_action.isEnabled()
    assert (
        not w.write_h17_action.isEnabled() and not w.write_northstar_action.isEnabled()
    )
    return path


def _no_connection(monkeypatch):
    connection = Mock(side_effect=AssertionError("Unexpected physical drive access"))
    monkeypatch.setattr("fatfloppy.core.drivers.greaseweazle.open_board", connection)
    return connection


@pytest.mark.parametrize(
    "source,size,format_key,total,extra",
    [
        (MINI, "5.25", "mits.mini", 76720, 0),
        (CPM_MINI, "5.25", "mits.mini", 76720, 80),
        (LIFEBOAT, "8", "mits.8", 337568, 96),
    ],
)
def test_altair_review_excludes_emulator_tail_and_locks_drive_size(
    browser, monkeypatch, tmp_path, source, size, format_key, total, extra
):
    w, errors = browser
    path = _open(w, tmp_path, source)
    connection = _no_connection(monkeypatch)
    reviews = []

    def choose(dialog):
        assert (
            dialog.mits_format == format_key
            and not dialog.h17_format
            and not dialog.northstar_format
        )
        assert dialog.size_combo.currentData() == size
        assert not dialog.size_combo.isEnabled() and not dialog.format_combo.isEnabled()
        assert not dialog.double_step.isEnabled() and not dialog.ok_button.isEnabled()
        assert (
            "32 sector holes" if size == "8" else "16 sector holes"
        ) in dialog.recording_hint.text()
        dialog.device.setText("simulated")
        dialog.allow_writes.click()
        dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("2"))
        assert not dialog.allow_writes.isChecked()
        dialog.allow_writes.click()
        assert dialog.ok_button.isEnabled()
        return 1

    def decline(_parent, title, message, _options, default):
        reviews.append((title, message, default))
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(MITSWriteDialog, "exec", choose)
    monkeypatch.setattr(QMessageBox, "warning", decline)
    w.write_mits_action.trigger()
    assert not errors
    [(title, message, default)] = reviews
    assert "MITS Altair" in title
    assert default == QMessageBox.StandardButton.No
    for term in (f"{total:,} bytes", source, "137 bytes", "Shugart select 2"):
        assert term in message
    assert ("emulator" in message) == bool(extra)
    if extra:
        assert f"{extra} trailing" in message
    connection.assert_not_called()
    assert w.controller.driver.file_path == str(path)
    assert path.read_bytes() == (RESOURCES / source).read_bytes()


@pytest.mark.parametrize("stop", ["bad checksum", "no consent", "wrong size", "stale"])
def test_altair_failed_review_never_touches_target(
    browser, monkeypatch, tmp_path, stop
):
    w, errors = browser
    path = _open(w, tmp_path, MINI)
    connection = _no_connection(monkeypatch)
    if stop == "bad checksum":
        w.controller.driver.image_data[-5] ^= 1

    def choose(dialog):
        dialog.device.setText("simulated")
        if stop == "wrong size":
            dialog.size_combo.setCurrentIndex(dialog.size_combo.findData("8"))
        dialog.allow_writes.setChecked(stop != "no consent")
        return 1

    def stale(_parent, _title, _text, *_args):
        path.write_bytes(b"changed during review")
        return QMessageBox.StandardButton.Yes

    if stop == "stale":
        monkeypatch.setattr(QMessageBox, "warning", stale)
    picker = Mock(side_effect=choose)
    monkeypatch.setattr(MITSWriteDialog, "exec", lambda d: picker(d))
    w.write_mits_action.trigger()
    connection.assert_not_called()
    if stop == "bad checksum":
        picker.assert_not_called()
        assert len(errors) == 1 and "checksum" in errors[0][1]
    elif stop == "stale":
        assert len(errors) == 1 and "changed outside" in errors[0][1]
    else:
        assert not errors


def test_altair_review_explains_unchecked_fill_before_overwrite(
    browser, monkeypatch, tmp_path
):
    w, errors = browser
    _open(w, tmp_path, MINI)
    connection = _no_connection(monkeypatch)
    w.controller.driver.image_data[-137:] = b"\xff" * 136 + b"\x00"

    def choose(dialog):
        dialog.device.setText("simulated")
        dialog.allow_writes.click()
        return 1

    monkeypatch.setattr(MITSWriteDialog, "exec", choose)
    w.write_mits_action.trigger()
    assert (
        len(errors) == 1
        and "unchecked fill data" in errors[0][1]
        and "(1)" in errors[0][1]
    )
    connection.assert_not_called()


def _configure(dialog, fmt):
    dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("2"))
    dialog.device.setText("simulated-port")
    assert dialog.mits_format == fmt
    dialog.settings_button.click()


def _use_preset(dialog):
    tg43 = dialog.pin2.findData("tg43")
    dialog.timing_preset.setCurrentText(
        "Pertec FD400" if tg43 >= 0 else "Altair 88-MDS"
    )
    if tg43 >= 0:
        dialog.pin2.setCurrentIndex(tg43)
    return 1


@pytest.mark.parametrize("source,fmt", [(MINI, "mits.mini"), (LIFEBOAT, "mits.8")])
def test_gui_writes_all_frames_with_selected_mechanical_delays(
    browser, monkeypatch, tmp_path, source, fmt
):
    w, errors = browser
    path = _open(w, tmp_path, source)
    original = path.read_bytes()
    pf = mits_geometry(fmt)
    if fmt == "mits.8":
        b = FD400Board(monkeypatch, pf, None, drive="2", cold=True, tg43=True)
    else:
        b = MiniDiskBoard(monkeypatch, pf, None, drive="2")
    c = w.controller
    original_delays = b.delays
    main = get_ident()
    threads = []
    reviews = []
    b.before_write = b.before_read = lambda *_: threads.append(get_ident())

    def allow(dialog):
        _configure(dialog, fmt)
        dialog.allow_writes.click()
        return 1

    def confirm(_parent, _title, message, *_):
        reviews.append(message)
        return QMessageBox.StandardButton.Yes

    progress = []
    update = ProgressDialog.update_drive_activity

    def observe(dialog, message, done, total):
        update(dialog, message, done, total)
        if total:
            progress.append((done, total, dialog.cancel_button))

    monkeypatch.setattr(ProgressDialog, "update_drive_activity", observe)
    monkeypatch.setattr(DriveSettingsDialog, "exec", _use_preset)
    monkeypatch.setattr(MITSWriteDialog, "exec", allow)
    monkeypatch.setattr(QMessageBox, "warning", confirm)
    w.write_mits_action.trigger()
    assert not errors and len(reviews) == 1
    assert ("TG43" in reviews[0]) == (fmt == "mits.8")
    assert "simulated-port" in reviews[0] and "Shugart select 2" in reviews[0]
    assert b.closed and not b.motor and not b.selected
    assert b.pin2 and b.delays == original_delays and threads and main not in threads
    assert len(b.writes) == pf.cylinders
    # Write, verify immediately, then revisit every track.
    total = 3 * pf.cylinders
    assert progress == [(done, total, None) for done in range(total + 1)]
    if fmt == "mits.8":
        assert b.pin2_at_write == [(i, i < 43) for i in reversed(range(77))]
    copy = b"".join(b.recorded_track(i, 0) for i in range(pf.cylinders))
    assert copy == original[: pf.total_sectors * 137]
    assert w.controller is c and path.read_bytes() == original
    assert "verified" in w.statusBar().currentMessage()


def _mount(monkeypatch, fmt, *, writable=False, step=1):
    picks = []

    def choose(dialog):
        if not picks:
            size = "8" if fmt == "mits.8" else "5.25"
            dialog.size_combo.setCurrentIndex(dialog.size_combo.findData(size))
            dialog.format_combo.setCurrentIndex(dialog.format_combo.findData(fmt))
            _configure(dialog, fmt)
            if step == 2:
                dialog.double_step.click()
            if writable:
                dialog.allow_writes.click()
        picks.append(
            (
                dialog.mits_format,
                dialog.drive_settings,
                dialog.double_step.isChecked(),
                dialog.allow_writes.isChecked(),
            )
        )
        return 1

    monkeypatch.setattr(DriveSelectionDialog, "exec", choose)
    monkeypatch.setattr(DriveSettingsDialog, "exec", _use_preset)
    return picks


@pytest.mark.parametrize(
    "source,fmt,step", [(CPM_MINI, "mits.mini", 2), (LIFEBOAT, "mits.8", 1)]
)
def test_mits_capture_reopen_save_as_and_read_file(
    browser, monkeypatch, tmp_path, source, fmt, step
):
    w, errors = browser
    raw = (RESOURCES / source).read_bytes()
    pf = mits_geometry(fmt)
    if step == 2:
        b = MITSBoard(monkeypatch, pf, raw, drive="2", step=2, rpm=360)
        member = "/U0:AFORMAT.COM"
    else:
        b = FD400Board(monkeypatch, pf, raw, drive="2", cold=True)
        member = "/U0:MOVCPM.COM"
    picks = _mount(monkeypatch, fmt, step=step)
    w.open_physical_floppy()
    assert not errors and w.controller.driver.read_only
    assert w.controller.filesystem.filesystem_type == "CPM"
    assert not w.write_mits_action.isEnabled() and not w.file_list.acceptDrops()
    assert (
        "MITS Altair" in w.media_label.text()
        and "360.0 RPM" in w.detected_format_info.text()
    )
    assert set(b.reads) == {(c * step, 0) for c in range(pf.cylinders)}
    reads = b.reads.copy()
    expected = w.controller.read_stored_file(member)
    assert expected and b.reads == reads
    w.choose_profile_action.trigger()
    assert not errors and len(picks) == 2 and picks[0] == picks[1]
    assert picks[1][1].tg43 == (fmt == "mits.8")
    assert picks[1][2] == (step == 2)

    def export(dialog):
        dialog.directory_input.setText(str(tmp_path))
        return 1

    monkeypatch.setattr(SaveAsDialog, "exec", export)
    w.save_as_disk_image()
    assert not errors and b.closed and not b.writes
    assert w.controller.driver.driver_type == "MITS_DSK"
    assert w.write_mits_action.isEnabled()
    assert (tmp_path / "disk.dsk").read_bytes() == raw[: pf.total_sectors * 137]
    assert w.controller.read_stored_file(member) == expected


def test_cancel_mini_capture_drops_partial_floppy_and_preserves_image(
    browser, monkeypatch, tmp_path
):
    w, errors = browser
    path = _open(w, tmp_path, LIFEBOAT)
    old = w.controller
    b = MiniDiskBoard(
        monkeypatch,
        mits_geometry("mits.mini"),
        (RESOURCES / MINI).read_bytes(),
        drive="2",
    )
    _mount(monkeypatch, "mits.mini")
    clicked = Event()
    update = ProgressDialog.update_drive_activity

    def pause(cylinder, _head):
        if cylinder == 2 and not clicked.wait(5):
            raise TimeoutError("The drive worker never received cancellation")

    def cancel(dialog, message, done, total):
        update(dialog, message, done, total)
        if total == 35 and done >= 2 and not clicked.is_set():
            dialog.cancel_button.click()
            clicked.set()

    b.before_read = pause
    monkeypatch.setattr(ProgressDialog, "update_drive_activity", cancel)
    w.open_physical_floppy()
    assert clicked.is_set() and not errors and w.controller is old
    assert w.write_mits_action.isEnabled() and old.driver.file_path == str(path)
    assert b.closed and not b.motor and not b.selected and b.pin2
    assert len(b.reads) < 35 and not b.writes


def _open_for_edit(monkeypatch, w):
    b = MiniDiskBoard(
        monkeypatch,
        mits_geometry("mits.mini"),
        (RESOURCES / MINI).read_bytes(),
        drive="2",
    )
    picks = _mount(monkeypatch, "mits.mini", writable=True)
    w.open_physical_floppy()
    assert w.controller.driver.native_framing
    assert w.controller.filesystem.filesystem_type == "ALTAIR"
    assert not w.controller.write_block_reason and w.file_list.acceptDrops()
    assert not w.write_mits_action.isEnabled()
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    return b, picks


def test_mini_text_edit_import_and_delete_survive_a_fresh_capture(
    browser, monkeypatch, tmp_path
):
    w, errors = browser
    b, picks = _open_for_edit(monkeypatch, w)
    main = get_ident()
    threads = []
    b.before_read = b.before_write = lambda *_: threads.append(get_ident())
    select_file(w, "HELLO")
    w.view_file_content()
    assert not w.text_viewer.isReadOnly()
    w.text_viewer.setPlainText('10 PRINT "MITS"\n20 END\n')
    assert w.save_file()
    edited = b'10 PRINT "MITS"\r\n20 END\r\n'
    assert not errors and w.controller.read_stored_file("/HELLO") == edited

    game = tmp_path / "GAME"
    game.write_bytes(bytes(range(256)) * 5)
    tmp = tmp_path / "TMP"
    tmp.write_bytes(b"temporary")
    w.import_multiple_paths([str(game), str(tmp)], "/")
    assert not errors and w.controller.read_stored_file("/GAME") == game.read_bytes()
    select_file(w, "TMP")
    w.delete_selected_items()
    assert not errors and b.writes and threads and main not in threads

    w.choose_profile_action.trigger()
    assert not errors and len(picks) == 2 and picks[0][3] and not picks[1][3]
    assert w.controller.driver.read_only and not w.file_list.acceptDrops()
    assert w.controller.read_stored_file("/HELLO") == edited
    assert w.controller.read_stored_file("/GAME") == game.read_bytes()
    assert "TMP" not in [row["name"] for row in w.controller.list_directory("/")]


def test_write_protection_stales_the_mini_capture_but_keeps_unsaved_text(
    browser, monkeypatch
):
    w, errors = browser
    b, _ = _open_for_edit(monkeypatch, w)
    select_file(w, "HELLO")
    w.view_file_content()
    w.text_viewer.setPlainText("keep this edit")
    b.write_protected = True
    assert not w.save_file()
    assert not b.writes and not b.motor and not b.selected
    [(_title, text)] = errors
    assert "Write Protected" in text and "Reopen" in text
    assert "Reopen" in w.media_label.text()
    assert not w.controller.filesystem and not w.controller.driver.image_data
    assert not w.file_list.topLevelItemCount() and not w.file_list.acceptDrops()
    assert w.close_disk_action.isEnabled() and w.choose_profile_action.isEnabled()
    assert not w.search.action.isEnabled() and not w.sectors.go_action.isEnabled()
    assert not w.save_as_action.isEnabled() and not w.write_mits_action.isEnabled()
    assert not w.save_action.isEnabled() and w.save_copy_action.isEnabled()
    assert (
        w.text_viewer.isReadOnly() and w.text_viewer.toPlainText() == "keep this edit"
    )


def test_binary_replacement_crosses_fd400_write_current_boundary(
    browser, monkeypatch, tmp_path
):
    from PyQt6.QtWidgets import QFileDialog

    from .test_altair_fs import AltairDisk, entry

    w, errors = browser
    disk = AltairDisk()
    disk.frame(disk.directory, 0, data=entry(b"GAME", 42, 0) + b"\xff")
    # Sequential chains can skip slots. Odd sectors occupy the other half-track.
    for track in (42, 43):
        disk.frame(track, 0, 1, bytes(128), (track, 1))
        disk.frame(track, 1, 1, bytes(128), (43, 0) if track == 42 else (0, 0))
    b = FD400Board(
        monkeypatch,
        mits_geometry("mits.8"),
        bytes(disk.raw),
        drive="2",
        cold=True,
        tg43=True,
    )
    _mount(monkeypatch, "mits.8", writable=True)
    w.open_physical_floppy()
    assert not errors and not w.controller.write_block_reason
    assert w.controller.read_stored_file("/GAME") == bytes(512)
    game = tmp_path / "game.bin"
    payload = b"".join(bytes([i]) * 128 for i in range(1, 5))
    game.write_bytes(payload)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(game), ""))
    item = select_file(w, "GAME")
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.No
    )
    w.file_manager.replace_from_computer(item.node)
    assert not errors and not b.writes
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    w.file_manager.replace_from_computer(item.node)
    assert not errors and b.pin2 and not b.motor
    assert b.pin2_at_write == [(43, False), (42, True)]
    for i, track in enumerate((42, 43)):
        raw = b.recorded_track(track, 0)
        assert (
            raw[7:135] + raw[17 * 137 + 7 : 17 * 137 + 135]
            == payload[i * 256 : (i + 1) * 256]
        )
    assert w.controller.read_stored_file("/GAME") == payload


@pytest.mark.parametrize(
    "source,fmt,member",
    [
        (CPM_MINI, "mits.mini", "/U0:AFORMAT.COM"),
        (LIFEBOAT, "mits.8", "/U0:MOVCPM.COM"),
    ],
)
def test_import_program_into_altair_cpm_and_read_it_back(
    browser, monkeypatch, tmp_path, source, fmt, member
):
    w, errors = browser
    original = (RESOURCES / source).read_bytes()
    pf = mits_geometry(fmt)
    if fmt == "mits.mini":
        b = MiniDiskBoard(monkeypatch, pf, original, drive="2")
    else:
        b = FD400Board(monkeypatch, pf, original, drive="2", tg43=True)
    _mount(monkeypatch, fmt, writable=True)
    w.open_physical_floppy()
    assert (
        not errors and not w.controller.write_block_reason and w.file_list.acceptDrops()
    )
    preserved = w.controller.read_stored_file(member)
    # Cross a block boundary on both layouts. The Mini has just 3 KiB free.
    game = tmp_path / "GAME.COM"
    game.write_bytes(bytes(range(256)) * 9)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    w.import_multiple_paths([str(game)], "/")
    assert not errors and b.writes
    # Both BIOSes reserve the first 64 physical frames.
    assert min(track for track, _ in b.writes) >= 64 // b.sectors
    w.choose_profile_action.trigger()
    assert not errors and w.controller.driver.read_only
    assert w.controller.driver.image_data[: 64 * 137] == original[: 64 * 137]
    assert w.controller.read_stored_file(member) == preserved
    assert w.controller.read_stored_file("/U0:GAME.COM") == game.read_bytes()


def test_unknown_mini_can_be_saved_without_losing_the_physical_session(
    browser, monkeypatch, tmp_path
):
    w, messages = browser
    pf = mits_geometry("mits.mini")
    # Every slot has D7 set, but checksums and catalog data are meaningless.
    raw = b"\x80" * (pf.total_sectors * 137)
    b = MiniDiskBoard(monkeypatch, pf, raw, drive="2")
    _mount(monkeypatch, "mits.mini", writable=True)
    w.open_physical_floppy()
    driver = w.controller.driver
    assert not w.controller.filesystem and w.controller.write_block_reason
    assert w.save_as_action.isEnabled() and not w.file_list.acceptDrops()
    assert "MITS Altair" in w.media_label.text()
    assert not messages
    reads = b.reads.copy()
    loaded = []
    w.disk_manager.disk_opened.connect(loaded.append)

    def export(dialog):
        dialog.directory_input.setText(str(tmp_path))
        return 1

    monkeypatch.setattr(SaveAsDialog, "exec", export)
    w.save_as_action.trigger()
    assert (tmp_path / "disk.dsk").read_bytes() == raw
    [(_title, message)] = messages
    assert (
        "could not recognize" in message and "physical floppy remains open" in message
    )
    assert not loaded and w.controller.driver is driver and not b.closed
    assert w.choose_profile_action.isEnabled() and not w.write_mits_action.isEnabled()
    assert "disk.dsk" in w.statusBar().currentMessage()
    assert b.reads == reads and not b.writes
