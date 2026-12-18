"""Exercise the real drive picker and threaded open without USB hardware."""

from threading import Event, get_ident

import pytest
from PyQt6.QtWidgets import QMessageBox

from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.gui.dialogs import DriveSelectionDialog

from .greaseweazle_board import SimulatedBoard
from .sector_fixtures import make_sector_window  # noqa: F401


def choose_drive(dialog):
    dialog.device.setText("  test-port ")
    dialog.size_combo.setCurrentIndex(dialog.size_combo.findData("5.25"))
    dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("1"))
    return 1


def test_connection_failure_preserves_the_image_and_explains_why(
    sector_window, monkeypatch
):
    w = sector_window
    previous = w.controller
    main = get_ident()
    attempts = []

    def unavailable(device):
        attempts.append((device, get_ident()))
        raise OSError("Test port is already in use")

    errors = []
    monkeypatch.setattr(DriveSelectionDialog, "exec", choose_drive)
    monkeypatch.setattr(gw, "open_board", unavailable)
    w.disk_manager.error_occurred.disconnect()
    w.disk_manager.error_occurred.connect(
        lambda _title, message: errors.append(message)
    )
    w.open_physical_floppy()
    assert len(attempts) == 1 and attempts[0][0] == "test-port"
    assert attempts[0][1] != main
    assert w.controller is previous
    assert w.controller.read_file("/FIRST.TXT") == b"Text on the disk.\n"
    assert len(errors) == 1 and "Test port is already in use" in errors[0]


@pytest.mark.parametrize("writable", [False, True])
def test_ambiguous_port_preserves_the_image_without_touching_the_drive(
    sector_window, monkeypatch, writable
):
    from copy import copy

    w = sector_window
    previous = w.controller
    board = SimulatedBoard(
        monkeypatch, previous.physical_format, previous.driver.image_bytes(), drive="1"
    )
    first = gw.util.comports()[0]
    second = copy(first)
    second.device, second.serial_number = "other-port", "GW-SECOND"
    monkeypatch.setattr(gw.util, "comports", lambda: [first, second])

    def choose(dialog):
        choose_drive(dialog)
        dialog.device.clear()
        dialog.allow_writes.setChecked(writable)
        return 1

    errors = []
    monkeypatch.setattr(DriveSelectionDialog, "exec", choose)
    w.disk_manager.error_occurred.disconnect()
    w.disk_manager.error_occurred.connect(
        lambda _title, message: errors.append(message)
    )
    w.open_physical_floppy()
    assert w.controller is previous
    assert len(errors) == 1 and "other-port, simulated" in errors[0]
    assert board.closed and not board.motor_starts and not board.delay_writes
    assert not board.pin2_writes and not board.reads and not board.writes


def mount_drive(w, tmp_path, monkeypatch, *, writable=False):
    board = SimulatedBoard(
        monkeypatch,
        w.controller.physical_format,
        (tmp_path / "work.img").read_bytes(),
        drive="1",
    )
    main = get_ident()
    reads = []
    board.before_read = lambda *_: reads.append(get_ident())

    def accept(dialog):
        result = choose_drive(dialog)
        dialog.allow_writes.setChecked(writable)
        return result

    monkeypatch.setattr(DriveSelectionDialog, "exec", accept)
    w.open_physical_floppy()
    assert w.controller.driver.driver_category == "physical"
    assert w.controller.driver.read_only is not writable
    assert board.device == "test-port"
    assert reads and main not in reads
    return board


def test_reopen_releases_old_board_and_invalidates_sector_cache(
    sector_window, tmp_path, monkeypatch
):
    w = sector_window
    board = mount_drive(w, tmp_path, monkeypatch)
    assert "Drive 1" in w.media_label.text()
    assert w.close_disk_action.isEnabled()
    assert w.controller.read_file("/FIRST.TXT") == b"Text on the disk.\n"
    board.data = board.data.replace(b"Text on the disk.", b"Text on new disk.")
    board.tracks.clear()
    w.open_physical_floppy()
    assert w.controller.read_file("/FIRST.TXT") == b"Text on new disk.\n"
    w.close_disk_action.trigger()
    assert board.closed and not board.selected and not board.motor
    assert w.controller is None and not w.close_disk_action.isEnabled()
    assert not w.file_list.topLevelItemCount()


@pytest.mark.parametrize("discard", [True, False])
def test_dirty_physical_close_requires_an_explicit_choice(
    discard, sector_window, tmp_path, monkeypatch
):
    w = sector_window
    board = mount_drive(w, tmp_path, monkeypatch, writable=True)
    c = w.controller
    main = get_ident()
    writes = []
    board.before_write = lambda *_: writes.append(get_ident())
    c.disk.write_sector(12, 1, 2, b"X" * 512)
    board.write_protected = True
    with pytest.raises(OSError):
        c.flush()
    board.write_protected = False
    writes.clear()
    answers = [
        QMessageBox.StandardButton.Cancel,
        QMessageBox.StandardButton.Discard
        if discard
        else QMessageBox.StandardButton.Retry,
    ]
    monkeypatch.setattr(QMessageBox, "warning", lambda *_: answers.pop(0))
    assert c.pending_physical_writes and "Close Disk" in c.write_block_reason
    with pytest.raises(OSError, match="pending physical writes"):
        c.export_disk(str(tmp_path / "other.img"), "IMG")
    assert not w.reset_ui()
    assert not board.closed and w.controller is c and not writes
    assert w.reset_ui()
    assert board.closed and not c.driver and not answers
    assert main not in writes
    assert board.writes == ({} if discard else {(12, 1): 1})


@pytest.mark.parametrize("cancel", [False, True])
def test_save_as_reports_tracks_and_cancels_before_publication(
    sector_window, tmp_path, monkeypatch, cancel
):
    from PyQt6.QtWidgets import QApplication

    from fatfloppy.gui.dialogs import SaveAsDialog
    from fatfloppy.gui.progress_dialog import ProgressDialog

    w = sector_window
    board = mount_drive(w, tmp_path, monkeypatch)
    target = tmp_path / "copy.img"
    if cancel:
        target.write_bytes(b"previous copy")
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    monkeypatch.setattr(SaveAsDialog, "exec", lambda _: 1)
    monkeypatch.setattr(SaveAsDialog, "get_selection", lambda _: (str(target), "IMG"))
    clicked = Event()

    def wait_for_cancel(cylinder, head):
        # Ideal synthetic flux can finish before Qt paints a dialog.
        # Hold a single read until the real Cancel button has been clicked.
        if cancel and (cylinder, head) == (3, 0) and not clicked.wait(5):
            raise TimeoutError("Drive progress never reached the GUI")

    board.before_read = wait_for_cancel
    progress = []
    original = ProgressDialog.update_progress
    errors = []
    w.disk_manager.error_occurred.disconnect()
    w.disk_manager.error_occurred.connect(lambda _, error: errors.append(error))

    def record(dialog, done, total, message):
        original(dialog, done, total, message)
        if total == 80:
            progress.append(done)
            if cancel and done == 6:
                assert QApplication.activeModalWidget() is dialog
                dialog.cancel_button.click()
                clicked.set()

    monkeypatch.setattr(ProgressDialog, "update_progress", record)
    before = board.motor_starts
    w.save_as_disk_image()
    assert not errors
    assert board.motor_starts - before == 1
    assert not board.motor and not board.selected
    if cancel:
        assert not board.closed and not board.writes
        assert target.read_bytes() == b"previous copy"
        assert w.controller.driver.driver_category == "physical"
        assert 6 in progress and len(progress) < 80
        assert not list(tmp_path.glob(".fatfloppy-*"))
    else:
        assert board.closed and not board.writes
        assert target.read_bytes() == (tmp_path / "work.img").read_bytes()
        assert progress == list(range(80))
        assert w.controller.driver.file_path == str(target)
    assert w.controller.read_file("/FIRST.TXT") == b"Text on the disk.\n"


def test_missing_index_releases_port_without_opening_a_guessed_disk(
    sector_window, tmp_path, monkeypatch
):
    w = sector_window
    old = w.controller
    board = SimulatedBoard(
        monkeypatch,
        old.physical_format,
        (tmp_path / "work.img").read_bytes(),
        drive="1",
    )
    board.no_index = True
    errors = []
    w.disk_manager.error_occurred.disconnect()
    w.disk_manager.error_occurred.connect(lambda _, error: errors.append(error))
    monkeypatch.setattr(DriveSelectionDialog, "exec", choose_drive)
    w.open_physical_floppy()
    assert w.controller is old
    assert len(errors) == 1 and "No index pulse from drive 1" in errors[0]
    assert board.closed and not board.selected and not board.motor
    assert not board.writes
    board.no_index = False
    w.open_physical_floppy()
    assert w.controller is not old and w.controller.driver.read_only


def test_sector_inspection_map_and_search_on_read_only_drive(
    sector_window, tmp_path, monkeypatch
):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QFileDialog

    from fatfloppy.gui.search_dialog import CONTENTS, DISK, NAMES

    w = sector_window
    board = mount_drive(w, tmp_path, monkeypatch)
    main = get_ident()
    reads = []
    board.before_read = lambda *_: reads.append(get_ident())
    raw = (tmp_path / "work.img").read_bytes()
    last = len(raw) // 512 - 1
    w.sectors.jump(last)
    assert not reads and w.disk_map.selected_lba == last
    w.sectors.inspect_current()
    assert reads and w.sectors.inspector.sector.data == raw[-512:]
    count = len(reads)
    w.sectors.jump(last - 12)
    assert len(reads) == count and w.sectors.inspector.sector is None
    w.sectors.inspect_current()
    assert len(reads) > count
    target = tmp_path / "sector.bin"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(target), ""))
    w.sectors.export_sector()
    assert target.read_bytes() == raw[-13 * 512 : -12 * 512]

    dialog = w.search
    for scope in (NAMES, CONTENTS, DISK):
        dialog.open_find()
        dialog.scope.setCurrentText(scope)
        dialog.encoding.setCurrentText("ASCII")
        dialog.query.setText("SECOND.BIN" if scope == NAMES else "sample")
        QTest.keyClick(dialog.query, Qt.Key.Key_Return)
        assert dialog.results.topLevelItemCount() == 1, dialog.status.text()
        if scope != NAMES:
            hit = dialog.results.topLevelItem(0)
            assert hit.childCount() == 1
            dialog.results.setCurrentItem(hit.child(0))
            dialog.navigate()
            assert w.disk_map.selected_lba == raw.index(b"sample") // 512 + 1
            assert w.sectors.inspector.sector.data.startswith(b"ample")
    assert main not in reads
    assert not board.writes and not board.selected and not board.motor


def test_reopen_with_profile_keeps_connection_but_never_inherits_writes(
    sector_window, tmp_path, monkeypatch
):
    w = sector_window
    board = mount_drive(w, tmp_path, monkeypatch, writable=True)
    original = w.controller
    assert w.choose_profile_action.isEnabled()
    assert "Shugart 1" in w.detected_format_info.text()
    assert "Drive speed: 300 RPM" in w.detected_format_info.text()
    picks = []

    def choose_profile(dialog):
        picks.append(
            (
                dialog.get_selection(),
                dialog.device.text(),
                dialog.allow_writes.isChecked(),
            )
        )
        if len(picks) == 1:
            return 0
        dialog.format_combo.setCurrentIndex(
            dialog.format_combo.findData("ibm_5.25_360k")
        )
        return 1

    monkeypatch.setattr(DriveSelectionDialog, "exec", choose_profile)
    w.choose_profile_action.trigger()
    assert w.controller is original and not board.closed
    w.choose_profile_action.trigger()
    assert picks == [(("1", "5.25", {}), "test-port", False)] * 2
    assert w.controller is not original and w.controller.driver.read_only
    assert w.controller.read_file("/FIRST.TXT") == b"Text on the disk.\n"
    assert not board.writes


def test_drive_settings_from_picker_reach_first_read_and_follow_same_drive(
    sector_window, tmp_path, monkeypatch
):
    from fatfloppy.core.drive_settings import DriveSettings
    from fatfloppy.gui.dialogs import DriveSettingsDialog

    w = sector_window
    board = SimulatedBoard(
        monkeypatch,
        w.controller.physical_format,
        (tmp_path / "work.img").read_bytes(),
        drive="2",
    )
    before = board.delays
    main = get_ident()
    settings = DriveSettings(50000, 25000, 15, 1000, False)
    observed = []
    opened = []

    def observe(*_):
        observed.append((board.delays, board.pin2, get_ident()))

    def accept_settings(settings_dialog):
        settings_dialog.timing_preset.setCurrentText("Belt drive")
        settings_dialog.pin2.setCurrentIndex(settings_dialog.pin2.findData(False))
        return 1

    def pick(dialog):
        if not opened:
            choose_drive(dialog)
            dialog.device.clear()
            dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("2"))
            dialog.settings_button.click()
        else:
            assert dialog.device.text() == "simulated"
            monkeypatch.setattr(gw.util, "comports", lambda: [])
        opened.append(dialog.drive_settings)
        return 1

    board.before_read = observe
    monkeypatch.setattr(DriveSettingsDialog, "exec", accept_settings)
    monkeypatch.setattr(DriveSelectionDialog, "exec", pick)
    w.open_physical_floppy()
    assert w.controller.driver.drive_settings == settings
    assert settings.summary in w.detected_format_info.text()
    assert board.pin2 and board.delays == before
    w.choose_profile_action.trigger()
    assert opened == [settings, settings]
    w.close_disk_action.trigger()
    assert observed
    for delays, pin, thread in observed:
        assert thread != main
        assert delays == (50000, 25000, 15, 1000, *before[4:])
        assert pin is False
    assert board.closed and board.pin2 and board.delays == before and not board.writes
