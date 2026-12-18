"""Heathkit physical-drive workflows with real Qt dialogs and simulated flux."""

from dataclasses import replace
from pathlib import Path
from threading import get_ident
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QMessageBox

from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.drivers.h17 import H17ImageDriver
from fatfloppy.core.h17_recording import H17Recording, h17_geometry
from fatfloppy.gui.dialogs import DriveSelectionDialog, SaveAsDialog
from fatfloppy.gui.h17_write import H17WriteDialog

from .h17_board import H17Board
from .sector_fixtures import make_sector_window  # noqa: F401
from .test_61_editor_transitions import select_file
from .test_h17_mount import _double_sided

RESOURCES = Path(__file__).parents[1] / "resources"


@pytest.fixture
def browser(sector_window, monkeypatch):
    errors = []
    for kind in ("critical", "warning", "information"):
        monkeypatch.setattr(
            QMessageBox,
            kind,
            lambda _parent, title, text, *_: errors.append((title, text)),
        )
    assert not sector_window.write_h17_action.isEnabled()
    return sector_window, errors


@pytest.fixture
def hdos():
    """Give the distribution disk a distinct volume and non-sequential slots."""
    driver = H17ImageDriver(str(RESOURCES / "HDOS/HDOS_2-0_TEST.h17disk"))
    source = H17Recording.from_driver(driver)
    data = bytearray(source.data)
    data[9 * 256] = 37
    return replace(
        source,
        data=bytes(data),
        volumes=bytes(10) + bytes([37]) * 390,
        order=bytes([3, 6, 9, 2, 5, 8, 1, 4, 7, 0]) * 40,
    )


def test_write_h17_preserves_headers_and_leaves_source_open(
    browser, hdos, monkeypatch, tmp_path
):
    w, errors = browser
    path = tmp_path / "source.h17disk"
    hdos.save(path)
    original = path.read_bytes()
    w.disk_manager.open_disk_image_by_path(str(path))
    assert w.write_h17_action.isEnabled() and not w.write_northstar_action.isEnabled()
    controller = w.controller
    board = H17Board(monkeypatch, h17_geometry(hdos.format), None, drive="B")
    main = get_ident()
    threads, picks, reviews = [], [], []
    board.before_write = board.before_read = lambda *_: threads.append(get_ident())

    def choose(dialog):
        picks.append(
            (
                dialog.h17_format,
                dialog.northstar_format,
                dialog.format_combo.isEnabled(),
                dialog.size_combo.isEnabled(),
                dialog.double_step.isEnabled(),
                dialog.ok_button.isEnabled(),
            )
        )
        dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("B"))
        dialog.allow_writes.click()
        return 1

    def confirm(_parent, title, text, _options, default):
        reviews.append((title, text, default))
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(H17WriteDialog, "exec", choose)
    monkeypatch.setattr(QMessageBox, "warning", confirm)
    w.write_h17_action.trigger()
    assert not errors and picks == [(hdos.format, None, False, False, False, False)]
    [(title, text, default)] = reviews
    assert default == QMessageBox.StandardButton.No
    assert "Heathkit H17" in title
    assert all(s in text for s in (path.name, "PC drive B", "40 tracks", "preserved"))
    assert threads and main not in threads
    assert board.closed and not board.motor and not board.selected
    assert set(board.writes) == {(c, 0) for c in range(40)}
    for c in range(40):
        ids = hdos.order[c * 10 : (c + 1) * 10]
        assert board.recorded_headers(c, 0) == tuple(
            bytes([hdos.volumes[c * 10 + sector], c, sector]) for sector in ids
        )
        assert board.recorded_track(c, 0) == hdos.data[c * 2560 : (c + 1) * 2560]
    assert w.controller is controller and path.read_bytes() == original
    assert "verified" in w.statusBar().currentMessage()


@pytest.mark.parametrize("system", ["HDOS", "HDOS-DS", "CPM"])
def test_raw_review_explains_generated_headers_before_connecting(
    browser, hdos, monkeypatch, tmp_path, system
):
    w, errors = browser
    source = tmp_path / "source.h8d"
    tracks = "cylinder number"
    if system == "HDOS":
        source.write_bytes(hdos.data)
        expected = "first 10 sectors) uses volume 0. Other tracks use HDOS volume 37."
    elif system == "HDOS-DS":
        source.write_bytes(_double_sided(tmp_path, 80).data)
        tracks = "Even track numbers go on the bottom side, odd numbers on the top"
        expected = "first 10 sectors) uses volume 0. Other tracks use HDOS volume 1."
    else:
        path = RESOURCES / "cpm_h17/cpm22_h17_disk_1.h17disk"
        source.write_bytes(H17Recording.from_driver(H17ImageDriver(str(path))).data)
        expected = "CP/M volume 0"
    w.disk_manager.open_disk_image_by_path(str(source))
    assert w.write_h17_action.isEnabled() and not w.write_northstar_action.isEnabled()
    connect = Mock()
    monkeypatch.setattr("greaseweazle.tools.util.usb_open", connect)
    reviews = []

    def choose(dialog):
        dialog.device.setText("simulated")
        dialog.allow_writes.click()
        return 1

    def decline(_parent, _title, text, *_):
        reviews.append(text)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(H17WriteDialog, "exec", choose)
    monkeypatch.setattr(QMessageBox, "warning", decline)
    w.write_h17_action.trigger()
    connect.assert_not_called()
    assert not errors
    [text] = reviews
    assert all(s in text for s in (expected, "ID order 0–9", tracks))


def test_corrupt_source_stops_before_choosing_drive(
    browser, hdos, monkeypatch, tmp_path
):
    w, errors = browser
    path = tmp_path / "source.h17disk"
    hdos.save(path)
    w.disk_manager.open_disk_image_by_path(str(path))
    w.controller.driver.sector_metadata[1, 0, 2].header_checksum ^= 1
    picker = Mock(return_value=0)
    monkeypatch.setattr(H17WriteDialog, "exec", picker)
    w.write_h17_action.trigger()
    picker.assert_not_called()
    [(title, text)] = errors
    assert title == "Cannot Write Floppy" and "checksum" in text


def _drive(monkeypatch, hdos, *, double_step=False):
    settings = DriveSettings(step_us=25000, pin2=False)
    board = H17Board(
        monkeypatch,
        h17_geometry(hdos.format),
        hdos.data,
        volumes=hdos.volumes,
        order=hdos.order,
        tracks=hdos.tracks,
        drive="1",
        step=2 if double_step else 1,
        rpm=360 if double_step else 300,
    )
    picks = []

    def choose(dialog):
        if not picks:
            dialog.device.setText("test-port")
            dialog.size_combo.setCurrentIndex(dialog.size_combo.findData("5.25"))
            dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("1"))
            dialog.format_combo.setCurrentIndex(
                dialog.format_combo.findData(hdos.format)
            )
            dialog.set_drive_settings(settings)
            if double_step:
                dialog.double_step.setChecked(True)
            else:
                dialog.allow_writes.click()
        picks.append(
            (
                dialog.h17_format,
                dialog.drive_settings,
                dialog.double_step.isChecked(),
                dialog.allow_writes.isEnabled(),
            )
        )
        return 1

    monkeypatch.setattr(DriveSelectionDialog, "exec", choose)
    return board, picks


def test_h17_double_step_reopen_and_lossless_capture(
    browser, hdos, monkeypatch, tmp_path
):
    w, errors = browser
    board, picks = _drive(monkeypatch, hdos, double_step=True)
    main = get_ident()
    reads = []
    board.before_read = lambda *_: reads.append(get_ident())
    w.open_physical_floppy()
    assert not errors
    assert w.controller.driver.read_only and not w.file_list.acceptDrops()
    assert (
        not w.write_h17_action.isEnabled() and not w.write_northstar_action.isEnabled()
    )
    assert w.controller.filesystem.filesystem_type == "HDOS"
    assert "Heathkit H17" in w.detected_format_info.text()
    assert "Heathkit H17 · 40 tracks · 1 side" in w.media_label.text()
    assert "360.0 RPM" in w.detected_format_info.text()
    assert set(board.reads) == {(2 * c, 0) for c in range(40)}
    assert reads and main not in reads
    w.choose_profile_action.trigger()
    assert not errors and board.pin2 and not board.motor
    assert (
        picks
        == [(hdos.format, DriveSettings(step_us=25000, pin2=False), True, False)] * 2
    )

    def export(dialog):
        dialog.directory_input.setText(str(tmp_path))
        return 1

    monkeypatch.setattr(SaveAsDialog, "exec", export)
    w.save_as_disk_image()
    assert not errors and board.closed and not board.writes
    assert w.write_h17_action.isEnabled() and w.controller.driver.driver_type == "H17"
    assert w.controller.driver.file_path == str(tmp_path / "disk.h17disk")
    assert H17Recording.from_driver(w.controller.driver) == hdos


def test_h17_physical_delete_import_and_text_edit_survive_fresh_capture(
    browser, hdos, monkeypatch, tmp_path
):
    w, errors = browser
    board, picks = _drive(monkeypatch, hdos)
    w.open_physical_floppy()
    assert not errors and not w.controller.write_block_reason
    assert w.file_list.acceptDrops() and not w.write_h17_action.isEnabled()
    threads = []
    main = get_ident()
    board.before_write = board.before_read = lambda *_: threads.append(get_ident())
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )

    # The original distribution is full. Delete an unprotected file first.
    select_file(w, "H47LIB.ACM")
    w.delete_selected_items()
    assert not errors and board.writes
    source = tmp_path / "NOTE.TXT"
    source.write_bytes(b"initial")
    w.import_multiple_paths([str(source)], "/")
    assert not errors and w.controller.read_file("/NOTE.TXT").startswith(b"initial")
    select_file(w, "NOTE.TXT")
    w.view_file_content()
    assert not w.text_viewer.isReadOnly()
    w.text_viewer.setPlainText("edited on the floppy")
    assert w.save_file()
    assert not errors and threads and main not in threads

    w.choose_profile_action.trigger()
    assert len(picks) == 2 and not errors
    assert w.controller.driver.read_only
    actual = H17Recording.from_driver(w.controller.driver)
    assert actual.order == hdos.order and actual.volumes == hdos.volumes
    assert actual.data[:2560] == hdos.data[:2560]
    assert w.controller.read_file("/NOTE.TXT").startswith(b"edited on the floppy")
    assert "H47LIB.ACM" not in [row["name"] for row in w.controller.list_directory("/")]


def test_h17_failed_apply_clears_stale_files_and_prevents_export(
    browser, hdos, monkeypatch
):
    w, errors = browser
    board, _ = _drive(monkeypatch, hdos)
    w.open_physical_floppy()
    assert not errors and w.file_list.acceptDrops()
    board.write_protected = True
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    select_file(w, "H47LIB.ACM")
    w.delete_selected_items()
    assert not board.writes and not board.motor and not board.selected
    [(_title, text)] = errors
    assert "Write Protected" in text and "Reopen" in text
    assert "Reopen" in w.media_label.text()
    assert not w.controller.filesystem and not w.controller.driver.image_data
    assert not w.file_list.topLevelItemCount() and not w.file_list.acceptDrops()
    assert w.close_disk_action.isEnabled() and w.choose_profile_action.isEnabled()
    assert not w.search.action.isEnabled() and not w.sectors.go_action.isEnabled()
    assert not w.save_as_action.isEnabled() and not w.write_h17_action.isEnabled()
