"""Write an image to a different drive without relinquishing the open image."""

from pathlib import Path
from threading import get_ident

import pytest
from PyQt6.QtWidgets import QMessageBox

from fatfloppy.gui.soft_sector_write import SoftSectorWriteDialog

from .greaseweazle_board import SimulatedBoard
from .sector_fixtures import make_sector_window  # noqa: F401


@pytest.fixture
def mounted(sector_window, monkeypatch, tmp_path):
    window = sector_window
    path = tmp_path / "Compaq.img"
    path.write_bytes(
        (
            Path(__file__).parents[1] / "resources/populated_read_test_360k.img"
        ).read_bytes()
    )
    window.disk_manager.open_disk_image_by_path(str(path))
    assert window.write_soft_sector_action.isEnabled()
    assert not window.write_h17_action.isEnabled()
    board = SimulatedBoard(
        monkeypatch, window.controller.physical_format, None, drive="2", rpm=303
    )
    return window, board, path


def test_review_then_write_in_worker(mounted, monkeypatch):
    window, board, path = mounted
    initial = window.controller
    data = path.read_bytes()
    writers = set()
    main = get_ident()
    board.before_write = lambda *_: writers.add(get_ident())

    def choose(dialog):
        assert not dialog.size_combo.isEnabled() and not dialog.format_combo.isEnabled()
        assert not dialog.double_step.isEnabled() and not dialog.ok_button.isEnabled()
        assert dialog.size_combo.currentData() == "5.25"
        assert dialog.format_combo.currentData() == "ibm_5.25_360k"
        assert "48 TPI" in dialog.recording_hint.text()
        dialog.allow_writes.click()
        dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("2"))
        assert not dialog.ok_button.isEnabled()
        dialog.device.setText("simulated")
        dialog.allow_writes.click()
        return 1

    reviews = []
    errors = []

    def confirm(_window, _title, text, _buttons, default):
        assert not board.motor_starts and board.closed
        assert default == QMessageBox.StandardButton.No
        reviews.append(text)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(SoftSectorWriteDialog, "exec", choose)
    monkeypatch.setattr(QMessageBox, "warning", confirm)
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: errors.append(args))
    window.write_soft_sector_action.trigger()
    assert not errors
    [review] = reviews
    for detail in (
        "Compaq.img",
        "368,640",
        "Shugart select 2",
        "48 TPI",
        "300 RPM",
        "simulated",
    ):
        assert detail in review
    assert len(writers) == 1 and main not in writers
    assert len(board.writes) == 80 and not board.motor and board.closed
    assert window.controller is initial and path.read_bytes() == data
    assert "verified" in window.statusBar().currentMessage()


@pytest.mark.parametrize(
    "stop",
    [
        "decline",
        "no consent",
        "double step",
        "wrong profile",
        "stale",
        "changed",
        "pending",
    ],
)
def test_review_cannot_be_bypassed(mounted, monkeypatch, stop):
    window, board, path = mounted
    seen = []

    def choose(dialog):
        seen.append("picker")
        if stop == "double step":
            dialog.double_step.setChecked(True)
        elif stop == "wrong profile":
            dialog.format_combo.setCurrentIndex(0)
        dialog.allow_writes.setChecked(stop != "no consent")
        return 1

    def review(_parent, _title, text, *_args):
        seen.append(text)
        if stop == "changed":
            path.write_bytes(b"new source")
        return (
            QMessageBox.StandardButton.No
            if stop == "decline"
            else QMessageBox.StandardButton.Yes
        )

    monkeypatch.setattr(SoftSectorWriteDialog, "exec", choose)
    monkeypatch.setattr(QMessageBox, "warning", review)
    monkeypatch.setattr(QMessageBox, "critical", review)
    if stop == "pending":
        monkeypatch.setattr(
            window.editor_manager, "confirm_pending_changes", lambda: False
        )
    if stop == "stale":
        path.write_bytes(b"changed outside")
    window.write_soft_sector_action.trigger()
    assert (
        board.closed
        and not board.selected
        and not board.motor_starts
        and not board.writes
    )
    if stop in ("pending", "stale"):
        assert "picker" not in seen
    if stop in ("changed", "stale"):
        assert "changed outside" in seen[-1]
