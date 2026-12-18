"""Exercise the read-only menu, normal Qt worker, result and retry path."""

from threading import get_ident
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

from fatfloppy.core.drive_presets import timing_presets
from fatfloppy.gui.drive_diagnostics import (
    DriveDiagnosticsDialog,
    DriveReportDialog,
    show_drive_diagnostics,
)

from .greaseweazle_board import SimulatedBoard
from .sector_fixtures import make_sector_window  # noqa: F401


@pytest.mark.parametrize("device", ["", "chosen-port"])
def test_diagnostics_and_retry_keep_current_disk_and_settings(
    sector_window, monkeypatch, device
):
    window = sector_window
    c = window.controller
    data = c.driver.image_bytes()
    board = SimulatedBoard(monkeypatch, c.physical_format, data, drive="2", rpm=299.5)
    board.write_protected = True
    board.no_index = True
    original = board.delays
    main = get_ident()
    threads = set()
    board.before_read = lambda *_: threads.add(get_ident())
    calls = []
    saved = DriveDiagnosticsDialog.exec

    def choose(picker):
        assert not picker.allow_writes.isVisible()
        assert picker.format_combo.findData("custom") == -1
        if not calls:
            picker.size_combo.setCurrentIndex(picker.size_combo.findData("5.25"))
            picker.drive_combo.setCurrentIndex(picker.drive_combo.findData("2"))
            picker.device.setText(device)
            picker.set_drive_settings(timing_presets("5.25")["Tandon TM100-1 / -2"])
            picker.check_head_1.click()
        else:
            assert len(calls) == 1
            assert picker.device.text() == (device or "simulated")
            assert (
                picker.drive_settings.motor_ms == 500
                and picker.check_head_1.isChecked()
            )
        QTimer.singleShot(0, picker.ok_button.click)
        return saved(picker)

    clipboard = Mock()
    monkeypatch.setattr(QApplication, "clipboard", lambda: clipboard)

    def result(dialog):
        assert (
            get_ident() == main
            and board.closed
            and not board.selected
            and not board.motor
        )
        assert board.delays == original and not board.writes
        dialog.copy_button.click()
        calls.append(clipboard.setText.call_args[0][0])
        if len(calls) == 1:
            # A retry must still reach the selected port without discovery.
            monkeypatch.setattr("greaseweazle.tools.util.comports", lambda: [])
            board.no_index = False
            return 1
        return 0

    monkeypatch.setattr(DriveDiagnosticsDialog, "exec", choose)
    monkeypatch.setattr(DriveReportDialog, "exec", result)
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: errors.append(args))
    assert window.drive_diagnostics_action.isEnabled()
    window.drive_diagnostics_action.trigger()
    assert not errors
    warning, report = calls
    assert (device or "simulated") in report and board.device == (device or "simulated")
    assert "Check these items" in warning and "No index" in warning
    assert "299.5 RPM" in report and "pin 28 low" in report and "C0/H1" in report
    assert "Check these items" not in report
    assert threads and main not in threads
    assert window.controller is c and c.driver.image_bytes() == data


def test_single_head_and_target_changes_clear_optional_side(sector_window):
    d = DriveDiagnosticsDialog(sector_window)
    d.size_combo.setCurrentIndex(d.size_combo.findData("5.25"))
    d.check_head_1.click()
    d.format_combo.setCurrentIndex(d.format_combo.findData("h17.40.ss"))
    assert not d.check_head_1.isEnabled() and not d.options()["check_head_1"]
    d.format_combo.setCurrentIndex(d.format_combo.findData("northstar.mfm.ds"))
    assert d.check_head_1.isEnabled()
    d.check_head_1.click()
    d.device.setText("different")
    assert not d.check_head_1.isChecked()
    d.reject()
    d.deleteLater()


def test_hard_sector_hints_describe_only_the_read_checks(sector_window):
    d = DriveDiagnosticsDialog(sector_window)
    for size, recording, expected in (
        ("5.25", "northstar.mfm.ds", "10 sector holes"),
        ("5.25", "h17.40.ss", "10 sector holes"),
        ("5.25", "h17.80.ds", "96 TPI"),
        ("5.25", "mits.mini", "16 sector holes"),
        ("8", "mits.8", "32 sector holes"),
    ):
        d.size_combo.setCurrentIndex(d.size_combo.findData(size))
        d.format_combo.setCurrentIndex(d.format_combo.findData(recording))
        hint = d.recording_hint.text()
        assert not d.recording_hint.isHidden() and expected in hint
        assert "DOS" not in hint and "CP/M" not in hint and "writing" not in hint
    d.format_combo.setCurrentIndex(0)
    assert d.recording_hint.isHidden()
    d.deleteLater()


def test_diagnostics_refuses_a_second_physical_session(sector_window, monkeypatch):
    window = sector_window
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)
    monkeypatch.setattr(window.controller.driver, "driver_category", "physical")
    window._update_media_actions()
    assert not window.drive_diagnostics_action.isEnabled()
    show_drive_diagnostics(window)
    assert "Close the physical floppy" in warning.call_args[0][-1]
