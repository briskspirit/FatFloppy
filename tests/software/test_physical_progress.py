"""Use the real modal dialog and a stalled drive, without opening any USB ports."""

from threading import Event, get_ident

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from fatfloppy.core.drive_activity import drive_activity
from fatfloppy.gui.physical_io import run_physical_io
from fatfloppy.gui.progress_dialog import ProgressDialog

from .sector_fixtures import make_sector_window  # noqa: F401


def test_activity_is_live_during_a_blocked_read(sector_window, monkeypatch):
    w = sector_window
    main = get_ident()
    release = Event()
    observed = []
    monkeypatch.setattr(w.controller.driver, "driver_category", "physical")

    def stall(progress_callback):
        assert get_ident() != main
        drive_activity("Reading cylinder 6, head 1")
        progress_callback(3, 4, "Extracting FILE.TXT")
        if not release.wait(4):
            raise TimeoutError("GUI did not process drive activity")
        return b"read complete"

    def poll():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, ProgressDialog) and dialog.progress_bar.value() == 75:
            observed.append((dialog.drive_label.text(), dialog.detail_label.text()))
            release.set()

    timer = QTimer(w)
    timer.timeout.connect(poll)
    timer.start(10)
    try:
        assert run_physical_io(w, "Reading files", stall) == b"read complete"
    finally:
        timer.stop()
        release.set()
    activity, operation = observed[0]
    assert activity.startswith("Reading cylinder 6, head 1")
    assert operation == "Extracting FILE.TXT"


def test_only_drive_io_uses_a_worker_and_preserves_errors(sector_window, monkeypatch):
    w = sector_window
    main = get_ident()
    assert run_physical_io(w, "Image", get_ident) == main
    monkeypatch.setattr(w.controller.driver, "driver_category", "physical")

    def failed():
        assert get_ident() != main
        assert run_physical_io(w, "Nested call", get_ident) == get_ident()
        raise OSError("No index")

    with pytest.raises(OSError, match="No index"):
        run_physical_io(w, "Drive", failed)


def test_unknown_work_starts_busy_then_switches_to_a_percentage(sector_window):
    dialog = ProgressDialog(parent=sector_window)
    assert dialog.progress_bar.maximum() == 0
    dialog.update_progress(3, 8, "Reading")
    assert dialog.progress_bar.maximum() == 100
    assert dialog.progress_bar.value() == 37


def test_browser_reads_allocation_once_off_the_gui_thread(sector_window, monkeypatch):
    w = sector_window
    main = get_ident()
    calls = []
    controller = w.controller
    monkeypatch.setattr(controller.driver, "driver_category", "physical")

    def watch(obj, name):
        read = getattr(obj, name)

        def check(*args, **kwargs):
            calls.append((name, get_ident()))
            return read(*args, **kwargs)

        monkeypatch.setattr(obj, name, check)

    for method in (
        "list_directory",
        "get_free_space",
        "get_allocated_units",
        "get_file_map_units",
    ):
        watch(controller, method)
    watch(controller.filesystem, "get_display_info")
    w.refresh_filesystem_ui()
    w.disk_manager.update_file_selection("/FIRST.TXT")
    assert all(thread != main for _, thread in calls)
    assert sorted(name for name, _ in calls) == [
        "get_allocated_units",
        "get_display_info",
        "get_file_map_units",
        "get_free_space",
        "list_directory",
    ]


def test_progress_tracks_real_preflight_write_and_verify(sector_window, monkeypatch):
    from pathlib import Path

    from fatfloppy.core.controller import DiskController
    from fatfloppy.core.drive_activity import report_drive_activity

    from .greaseweazle_board import SimulatedBoard

    source = sector_window.controller
    board = SimulatedBoard(
        monkeypatch, source.physical_format, Path(source.driver.file_path).read_bytes()
    )
    events = []
    controller = DiskController()
    with report_drive_activity(lambda *event: events.append(event)):
        assert controller.open_disk(
            None, "physical", "A", "5.25", allow_physical_writes=True
        )
        assert any("Scanning cylinder" in msg for msg, *_ in events)
        controller.disk.write_sector(13, 1, 2, b"a" * 512)
        controller.flush()
        controller.close_disk()
    phases = [(name, done, total) for name, done, total in events if total]
    assert phases[0][0].startswith("Checking cylinder 0")
    assert phases[-2][0] == "Writing cylinder 13, head 1"
    assert phases[-1][0] == "Verifying cylinder 13, head 1"
    assert [(n, t) for _, n, t in phases] == [
        (n, len(phases)) for n in range(len(phases))
    ]
    assert board.writes == {(13, 1): 1}

    dialog = ProgressDialog(parent=sector_window)
    dialog.update_progress(0, 1)
    dialog.update_drive_activity("Starting drive")
    assert dialog.progress_bar.maximum() == 0
    dialog.update_drive_activity("Verifying", 2, 3)
    assert dialog.progress_bar.value() == 66
    dialog.update_progress(1, 4, "Importing")
    dialog.update_drive_activity("Checking", 0, 5)
    assert dialog.progress_bar.value() == 25
