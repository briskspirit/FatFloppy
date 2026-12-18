"""North Star browser sessions with independent flux and no USB devices."""

from threading import Event, get_ident

import pytest
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.northstar import northstar_geometry
from fatfloppy.gui.dialogs import DriveSelectionDialog, SaveAsDialog

from .northstar_board import NorthStarBoard
from .sector_fixtures import make_sector_window  # noqa: F401
from .test_61_editor_transitions import select_file
from .test_nsdos_fs import image, slot


@pytest.fixture
def browser(sector_window, monkeypatch):
    errors = []
    for kind in ("critical", "warning", "information"):
        monkeypatch.setattr(
            QMessageBox,
            kind,
            lambda _parent, title, text, *_: errors.append((title, text)),
        )
    return sector_window, errors


def _choose(dialog, recording, *, double_step=False):
    dialog.device.setText("simulated port")
    dialog.size_combo.setCurrentIndex(dialog.size_combo.findData("5.25"))
    dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("1"))
    dialog.format_combo.setCurrentIndex(dialog.format_combo.findData(recording))
    dialog.set_drive_settings(DriveSettings(step_us=25000, pin2=False))
    dialog.double_step.setChecked(double_step)


def test_double_step_capture_reopens_with_recording_and_exports_nsi(
    browser, tmp_path, monkeypatch
):
    w, errors = browser
    data = bytes(image(256))
    board = NorthStarBoard(
        monkeypatch, northstar_geometry(len(data)), data, drive="1", step=2, rpm=360
    )
    main = get_ident()
    reads = []
    board.before_read = lambda *_: reads.append(get_ident())
    picks = []

    def choose(dialog):
        if not picks:
            _choose(dialog, "northstar.fm.ss", double_step=True)
        picks.append(
            (
                dialog.northstar_format,
                dialog.drive_settings,
                dialog.double_step.isChecked(),
                dialog.allow_writes.isEnabled(),
            )
        )
        return 1

    monkeypatch.setattr(DriveSelectionDialog, "exec", choose)
    w.open_physical_floppy()
    assert not errors
    assert w.controller.driver.read_only
    assert w.controller.filesystem.filesystem_type == "NSDOS"
    assert "North Star SSSD" in w.detected_format_info.text()
    assert "North Star SSSD" in w.media_label.text()
    assert "Measured speed: 360.0 RPM" in w.detected_format_info.text()
    assert "Read-Only: yes" in w.filesystem_info.text()
    assert not w.file_list.acceptDrops()
    assert set(board.reads) == {(track * 2, 0) for track in range(35)}
    assert reads and main not in reads
    w.choose_profile_action.trigger()
    assert (
        picks
        == [("northstar.fm.ss", DriveSettings(step_us=25000, pin2=False), True, False)]
        * 2
    )
    assert not errors and board.pin2 and not board.motor

    def export(dialog):
        dialog.directory_input.setText(str(tmp_path))
        return 1

    monkeypatch.setattr(SaveAsDialog, "exec", export)
    w.save_as_disk_image()
    assert not errors and board.closed and not board.writes
    assert w.controller.driver.driver_type == "IMG"
    assert (tmp_path / "disk.nsi").read_bytes() == data


def test_cancel_northstar_capture_drops_partial_disk_and_preserves_open_image(
    browser, monkeypatch
):
    from fatfloppy.gui.progress_dialog import ProgressDialog

    w, errors = browser
    old = w.controller
    data = bytes(image(256))
    board = NorthStarBoard(monkeypatch, northstar_geometry(len(data)), data, drive="1")
    clicked = Event()

    def choose(dialog):
        _choose(dialog, "northstar.fm.ss")
        return 1

    def pause(cylinder, _head):
        if cylinder == 2 and not clicked.wait(5):
            raise TimeoutError("Cancel never reached the worker")

    update = ProgressDialog.update_drive_activity

    def cancel(dialog, message, done, total):
        update(dialog, message, done, total)
        if total == 35 and done >= 2 and not clicked.is_set():
            dialog.cancel_button.click()
            clicked.set()

    board.before_read = pause
    monkeypatch.setattr(DriveSelectionDialog, "exec", choose)
    monkeypatch.setattr(ProgressDialog, "update_drive_activity", cancel)
    w.open_physical_floppy()
    assert clicked.is_set() and w.controller is old
    assert not errors and board.closed and not board.motor and not board.selected
    assert len(board.reads) < 35 and not board.writes and board.pin2


def _writable_drive(w, monkeypatch, data, recording):
    board = NorthStarBoard(monkeypatch, northstar_geometry(len(data)), data, drive="1")

    def choose(dialog):
        _choose(dialog, recording)
        dialog.allow_writes.click()
        return 1

    monkeypatch.setattr(DriveSelectionDialog, "exec", choose)
    w.open_physical_floppy()
    assert w.controller.driver.driver_category == "physical"
    assert not w.controller.write_block_reason and w.file_list.acceptDrops()
    assert not w.write_northstar_action.isEnabled()
    return board


def test_binary_replacement_verifies_both_sides_and_only_after_confirmation(
    browser, monkeypatch, tmp_path
):
    w, errors = browser
    board = _writable_drive(w, monkeypatch, bytes(image(512, 2)), "northstar.mfm.ds")
    payload = bytes(range(256)) * 4
    replacement = tmp_path / "modified"
    replacement.write_bytes(payload)
    main = get_ident()
    threads = []
    board.before_write = board.before_read = lambda *_: threads.append(get_ident())
    reviews = []

    def confirm(_parent, _title, text, _options, default):
        reviews.append((text, default))
        if len(reviews) == 1:
            return QMessageBox.StandardButton.No
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(
        QFileDialog, "getOpenFileName", lambda *_: (str(replacement), "")
    )
    monkeypatch.setattr(QMessageBox, "question", confirm)
    item = select_file(w, "CHESS/SD")
    w.file_manager.replace_from_computer(item.node)
    assert not board.writes
    w.file_manager.replace_from_computer(item.node)
    assert not errors and len(reviews) == 2
    assert all(
        "physical floppy" in text and default == QMessageBox.StandardButton.No
        for text, default in reviews
    )
    assert threads and main not in threads
    assert board.writes == {(34, 0): 1, (34, 1): 1}
    assert board.recorded_track(34, 0)[-512:] == payload[:512]
    assert board.recorded_track(34, 1)[:512] == payload[512:]
    assert w.controller.read_stored_file("/CHESS/SD") == payload
    assert w._selected_map_path() == "/CHESS/SD"


@pytest.mark.parametrize("operation", ["save", "batch"])
def test_incomplete_update_clears_stale_disk_but_rescues_unsaved_text(
    browser, monkeypatch, tmp_path, operation
):
    w, errors = browser
    data = image(256)
    data[64:80] = slot(b"NOTES", 5, 1, 0)
    data[5 * 256 : 6 * 256] = b"initial".ljust(256, b"\0")
    board = _writable_drive(w, monkeypatch, bytes(data), "northstar.fm.ss")
    select_file(w, "NOTES")
    w.view_file_content()
    assert not w.text_viewer.isReadOnly()
    board.write_protected = True
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Discard
    )
    if operation == "save":
        w.text_viewer.setPlainText("rescue this")
        assert not w.save_file()
    else:
        sources = [tmp_path / name for name in ("ITEM1", "ITEM2")]
        for source in sources:
            source.write_bytes(source.name.encode())
        w.import_multiple_paths(list(map(str, sources)), "/")
    assert len(errors) == 1
    assert "Reopen" in errors[0][1] and "Write Protected" in errors[0][1]
    assert not w.controller.filesystem and not w.controller.driver.image_data
    assert not w.file_list.topLevelItemCount() and not w.file_list.acceptDrops()
    assert w.close_disk_action.isEnabled() and w.choose_profile_action.isEnabled()
    assert not w.search.action.isEnabled() and not w.sectors.go_action.isEnabled()
    assert not w.save_as_action.isEnabled() and not w.save_action.isEnabled()
    assert not w.save_button.isEnabled() and w.text_viewer.isReadOnly()
    assert not w.hex_viewer.toPlainText()
    if operation == "save":
        assert w.editor_manager.has_unsaved_changes() and w.save_copy_action.isEnabled()
        assert w.text_viewer.toPlainText() == "rescue this"
        rescued = tmp_path / "rescue.txt"
        monkeypatch.setattr(
            QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Save
        )
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *_: (str(rescued), "")
        )
    else:
        assert not w.text_viewer.toPlainText() and "Skipped:\nITEM2" in errors[0][1]
    board.write_protected = False
    w.close_disk_action.trigger()
    assert board.closed and not board.writes and not w.controller
    if operation == "save":
        assert rescued.read_bytes() == b"rescue this".ljust(256, b"\0")
