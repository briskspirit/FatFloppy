"""North Star browser sessions with independent flux and no USB devices."""

from threading import Event, get_ident

import pytest
from PyQt6.QtWidgets import QMessageBox

from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.northstar import northstar_geometry
from fatfloppy.gui.dialogs import DriveSelectionDialog, SaveAsDialog

from .northstar_board import NorthStarBoard
from .sector_fixtures import make_sector_window  # noqa: F401
from .test_nsdos_fs import image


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
