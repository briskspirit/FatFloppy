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
        assert "40-track, 48 TPI" in dialog.allow_writes.text()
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


@pytest.mark.parametrize(
    ("name", "size", "expected"),
    [
        ("ibm_3.5_720k", "3.5", "DD at 250"),
        ("ibm_5.25_1.2m", "5.25", "96 TPI"),
        ("ibm_3.5_1.44m", "3.5", "HD at 500"),
        ("ibm_3.5_1.72m", "3.5", "beyond 80 cylinders"),
        ("ibm_3.5_2.88m", "3.5", "ED at 1000"),
        ("hdos_5.25_400k_dssd", "5.25", "96 TPI"),
        ("hdos_8_1m_dsdd", "8", "write-current"),
        ("cpm_8_ssdd_imsai_mixed", "8", "FM + MFM"),
    ],
)
def test_write_picker_describes_fixed_recording(sector_window, name, size, expected):
    dialog = SoftSectorWriteDialog(name, sector_window)
    dialog.show()
    assert dialog.size_combo.currentData() == size
    assert dialog.format_combo.currentData() == name
    assert dialog.recording_hint.isVisible()
    assert expected in dialog.recording_hint.text()
    assert not dialog.ok_button.isEnabled()
    if "1.72m" in name:
        assert "cylinder 81" in dialog.allow_writes.text()
    if size == "5.25":
        assert "80-track, 96 TPI" in dialog.allow_writes.text()
    dialog.reject()
    dialog.deleteLater()


@pytest.mark.parametrize("image", ["CPM/disk17.imd", "TD0/mbc775.td0"])
def test_archive_is_reviewed_as_a_recording(sector_window, image):
    path = Path(__file__).parents[1] / "resources" / image
    sector_window.disk_manager.open_disk_image_by_path(str(path))
    assert sector_window.write_soft_sector_action.isEnabled()
    controller = sector_window.controller
    snapshot = SoftSectorWriteDialog.snapshot(controller)
    text = SoftSectorWriteDialog.review_details(controller, snapshot)
    assert "standard track gaps" in text and "deleted data marks" in text
    assert snapshot.profile_name in text


def test_selecting_compaq_layout_arms_review_but_does_not_start_writing(
    sector_window, monkeypatch
):
    from PyQt6.QtWidgets import QInputDialog

    window = sector_window
    path = Path(__file__).parents[1] / "resources/nobpb_fat12/msdos125_compaq_320k.img"
    window.disk_manager.open_disk_image_by_path(str(path))
    assert not window.write_soft_sector_action.isEnabled()

    def choose(_parent, _title, _text, labels, *_args):
        return next(label for label in labels if "ibm_5.25_320k" in label), True

    monkeypatch.setattr(QInputDialog, "getItem", choose)
    window.choose_profile_action.trigger()
    assert window.write_soft_sector_action.isEnabled()
    snapshot = SoftSectorWriteDialog.snapshot(window.controller)
    assert snapshot.early_dos and snapshot.drive_size == "5.25"
    assert "original boot sector" in SoftSectorWriteDialog.review_details(
        window.controller, snapshot
    )


@pytest.mark.parametrize("case", ["none", "two", "new port", "new board", "moved"])
def test_autodetection_never_picks_between_boards_or_changes_target(
    mounted, monkeypatch, case
):
    from copy import copy

    from greaseweazle.tools import util

    window, board, _path = mounted
    ports = util.comports()
    if case == "none":
        ports.clear()
    if case == "two":
        ports.append(copy(ports[0]))
        ports[-1].device = "other"
    monkeypatch.setattr(util, "comports", lambda: ports)
    reviews, errors = [], []

    def choose(dialog):
        dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("2"))
        dialog.allow_writes.click()
        return 1

    def review(_parent, _title, text, *_args):
        reviews.append(text)
        if case == "new port":
            ports[0].device = "other"
        elif case == "new board":
            ports[0].serial_number = "GW-DIFFERENT"
        elif case == "moved":
            ports[0].location = "5-7.1"
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(SoftSectorWriteDialog, "exec", choose)
    monkeypatch.setattr(QMessageBox, "warning", review)
    monkeypatch.setattr(
        QMessageBox, "critical", lambda _, _title, text: errors.append(text)
    )
    window.write_soft_sector_action.trigger()
    assert board.closed and not board.motor_starts and not board.writes
    [error] = errors
    if case in ("none", "two"):
        assert not reviews
        assert ("Multiple" if case == "two" else "No Greaseweazle") in error
    else:
        [message] = reviews
        assert "on simulated?" in message and "GW-SIMULATED" in message
        assert "changed" in error
