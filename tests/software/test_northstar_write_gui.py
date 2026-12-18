"""Destructive whole-disk commands must stay behind explicit consent."""

from threading import get_ident
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QMessageBox

from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.northstar import northstar_geometry
from fatfloppy.gui.northstar_write import NorthStarWriteDialog, write_northstar_floppy

from .northstar_board import NorthStarBoard
from .sector_fixtures import make_sector_window  # noqa: F401
from .test_nsdos_fs import image


@pytest.fixture
def source(sector_window, tmp_path, monkeypatch):
    w = sector_window
    assert not w.write_northstar_action.isEnabled()
    path = tmp_path / "horizon.nsi"
    data = bytes(image(256))
    path.write_bytes(data)
    w.disk_manager.open_disk_image_by_path(str(path))
    assert w.write_northstar_action.isEnabled()
    board = NorthStarBoard(monkeypatch, northstar_geometry(len(data)), None, drive="B")
    return w, path, data, board


def test_write_uses_verified_recording_and_leaves_source_mounted(source, monkeypatch):
    w, path, data, board = source
    initial = w.controller
    main = get_ident()
    picks, writes, errors, reviews = [], [], [], []
    before = board.delays

    def choose(dialog):
        picks.append(
            (
                dialog.northstar_format,
                dialog.size_combo.currentData(),
                dialog.format_combo.isEnabled(),
                dialog.size_combo.isEnabled(),
                dialog.double_step.isEnabled(),
                dialog.ok_button.isEnabled(),
            )
        )
        dialog.allow_writes.click()
        dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("B"))
        picks.append(dialog.allow_writes.isChecked())
        dialog.device.setText("test-port")
        dialog.set_drive_settings(DriveSettings(50000, 25000, 15, 1000, False))
        dialog.allow_writes.click()
        return 1

    def confirm(_parent, _title, text, _options, default):
        reviews.append((text, default))
        return QMessageBox.StandardButton.Yes

    def record(*_):
        writes.append((board.delays[:4], board.pin2, get_ident()))

    board.before_write = record
    monkeypatch.setattr(NorthStarWriteDialog, "exec", choose)
    monkeypatch.setattr(QMessageBox, "warning", confirm)
    monkeypatch.setattr(QMessageBox, "critical", lambda *args: errors.append(args))
    w.write_northstar_action.trigger()
    assert not errors
    assert picks == [("northstar.fm.ss", "5.25", False, False, False, False), False]
    [(text, default)] = reviews
    assert default == QMessageBox.StandardButton.No
    assert all(
        s in text for s in ("horizon.nsi", "PC drive B", "test-port", "Pin 2 low")
    )
    assert len(writes) == 35 and board.device == "test-port"
    for delays, pin2, thread in writes:
        assert delays == (50000, 25000, 15, 1000) and not pin2 and thread != main
    assert board.closed and not board.motor and not board.selected
    assert board.delays == before and board.pin2
    assert b"".join(board.recorded_track(i, 0) for i in range(35)) == data
    assert path.read_bytes() == data and w.controller is initial
    assert w.controller.driver.file_path == str(path)
    assert "verified" in w.statusBar().currentMessage()


@pytest.mark.parametrize(
    "stop", ["unsaved", "decline", "no opt-in", "double step", "stale", "changed"]
)
def test_failed_preconditions_never_connect_to_the_target(source, monkeypatch, stop):
    w, path, data, board = source
    initial = w.controller
    connect = Mock(wraps=board.connect)
    monkeypatch.setattr("greaseweazle.tools.util.usb_open", connect)
    messages = []

    def choose(dialog):
        dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("B"))
        dialog.allow_writes.setChecked(stop != "no opt-in")
        if stop == "double step":
            dialog.double_step.setChecked(True)
        return 1

    def confirm(_parent, _title, message, *_args):
        messages.append(message)
        if stop == "changed":
            path.write_bytes(b"edited in another application")
        if stop == "decline":
            return QMessageBox.StandardButton.No
        return QMessageBox.StandardButton.Yes

    picker = Mock(side_effect=choose)
    monkeypatch.setattr(NorthStarWriteDialog, "exec", lambda dialog: picker(dialog))
    monkeypatch.setattr(QMessageBox, "warning", confirm)
    monkeypatch.setattr(QMessageBox, "critical", confirm)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Cancel
    )
    if stop == "stale":
        path.write_bytes(b"newer file")
    elif stop == "unsaved":
        w.editor_manager.text_editor_modified = True
    write_northstar_floppy(w)
    assert w.controller is initial and w.controller.driver.image_bytes() == data
    assert not board.reads and not board.writes and board.closed
    connect.assert_not_called()
    if stop in ("stale", "unsaved"):
        picker.assert_not_called()
    if stop in ("stale", "changed"):
        assert "changed outside" in messages[-1]
    elif stop == "decline":
        assert len(messages) == 1 and "overwrites" in messages[0]
    else:
        assert not messages


def test_failed_whole_disk_write_keeps_source_and_releases_board(source, monkeypatch):
    w, path, data, board = source
    initial = w.controller
    board.write_protected = True
    errors = []

    def allow(dialog):
        dialog.device.setText("simulated")
        dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("B"))
        dialog.allow_writes.click()
        return 1

    run = Mock(wraps=w._run_threaded_operation)
    monkeypatch.setattr(w, "_run_threaded_operation", run)
    monkeypatch.setattr(NorthStarWriteDialog, "exec", allow)
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *_: QMessageBox.StandardButton.Yes
    )
    monkeypatch.setattr(
        QMessageBox, "critical", lambda _, _title, text: errors.append(text)
    )
    w.write_northstar_action.trigger()
    run.assert_called_once()
    assert run.call_args.kwargs["cancelable"] is False
    assert len(errors) == 1 and "Write Protected" in errors[0]
    assert board.closed and not board.writes and not board.motor and not board.selected
    assert w.controller is initial and path.read_bytes() == data
