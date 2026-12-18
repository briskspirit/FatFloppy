"""MITS hard-sector sessions over Qt and the simulated Greaseweazle."""

from pathlib import Path
from unittest.mock import Mock

import pytest
from PyQt6.QtWidgets import QMessageBox

from fatfloppy.gui.mits_write import MITSWriteDialog

from .sector_fixtures import make_sector_window  # noqa: F401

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
    dialog.mits_button.click()
    tg43 = dialog.pin2.findData("tg43")
    if tg43 >= 0:
        dialog.pin2.setCurrentIndex(tg43)
    return 1


@pytest.mark.parametrize("source,fmt", [(MINI, "mits.mini"), (LIFEBOAT, "mits.8")])
def test_gui_writes_all_frames_with_selected_mechanical_delays(
    browser, monkeypatch, tmp_path, source, fmt
):
    from threading import get_ident

    from fatfloppy.core.mits_recording import mits_geometry
    from fatfloppy.gui.dialogs import DriveSettingsDialog

    from .mits_board import FD400Board, MiniDiskBoard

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
    if fmt == "mits.8":
        assert b.pin2_at_write == [(i, i < 43) for i in reversed(range(77))]
    copy = b"".join(b.recorded_track(i, 0) for i in range(pf.cylinders))
    assert copy == original[: pf.total_sectors * 137]
    assert w.controller is c and path.read_bytes() == original
    assert "verified" in w.statusBar().currentMessage()
