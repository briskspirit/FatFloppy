"""Cooperative cancellation through the actual progress dialog and Qt worker."""

import os
from threading import Event

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication

from fatfloppy.gui.progress_dialog import ProgressDialog
from fatfloppy.gui.search_dialog import CONTENTS, DISK
from fatfloppy.gui.worker import DiskOperationWorker

from .sector_fixtures import make_sector_window  # noqa: F401


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("action", ["button", "escape", "close"])
def test_cancel_running_operation(app, action):
    started = Event()
    resume = Event()

    def search(*, progress_callback, is_cancelled):
        before = is_cancelled()
        progress_callback(1, 2, "running")
        started.set()
        assert resume.wait(5)
        progress_callback(2, 2, "late")
        return before, is_cancelled()

    worker = DiskOperationWorker(search)
    dialog = ProgressDialog(cancelable=True)
    dialog.cancellation_requested.connect(worker.cancel)
    worker.finished.connect(dialog.accept)
    requests = QSignalSpy(dialog.cancellation_requested)
    updates = QSignalSpy(worker.progress)
    dialog.show()
    worker.start()
    try:
        assert started.wait(5)
        app.processEvents()
        if action == "button":
            dialog.cancel_button.click()
        elif action == "escape":
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
        else:
            dialog.close()
        assert dialog.was_cancelled()
        assert not dialog.cancel_button.isEnabled()
        dialog.reject()
        assert len(requests) == 1
        assert dialog.isVisible()
    finally:
        resume.set()
        assert worker.wait(5000)
        app.processEvents()

    assert not dialog.isVisible()
    assert worker.error is None
    assert worker.result == (False, True)
    assert list(updates) == [[1, 2, "running"]]


def test_cancellation_without_progress_can_precede_start():
    worker = DiskOperationWorker(lambda is_cancelled: is_cancelled())
    worker.cancel()
    worker.start()
    assert worker.wait(5000)
    assert worker.error is None
    assert worker.result is True


def test_only_requested_callbacks_are_supplied(app):
    def copy(source, progress_callback, **options):
        progress_callback(1, 1)
        return source, options

    worker = DiskOperationWorker(copy, "disk", verify=True)
    updates = QSignalSpy(worker.progress)
    worker.start()
    assert worker.wait(5000)
    app.processEvents()
    assert worker.error is None
    assert worker.result == ("disk", {"verify": True})
    assert list(updates) == [[1, 1, ""]]


@pytest.mark.parametrize("scope", [DISK, CONTENTS])
def test_short_image_scan_skips_sheet_but_physical_scan_opens_it(
    sector_window, monkeypatch, scope
):
    # Leave ample scheduling headroom on shared CI runners.
    monkeypatch.setattr("fatfloppy.gui.search_dialog.IMAGE_SEARCH_DELAY_MS", 5000)
    shown = []
    original = ProgressDialog.exec

    def record(dialog):
        shown.append(dialog.windowTitle())
        return original(dialog)

    monkeypatch.setattr(ProgressDialog, "exec", record)
    search = sector_window.search
    search.open_find()
    search.scope.setCurrentText(scope)
    search.query.setText("sample")
    search.find.click()
    assert search.results.topLevelItemCount() == 1
    assert shown == []

    monkeypatch.setattr(sector_window.controller.driver, "driver_category", "physical")
    search.find.click()
    assert search.results.topLevelItemCount() == 1
    assert shown == ["Searching disk"]


def test_slow_image_scan_stays_modal_until_canceled_read_returns(
    sector_window, monkeypatch
):
    search = sector_window.search
    search.open_find()
    search.scope.setCurrentText(DISK)
    search.query.setText("sample")
    disk = sector_window.controller.disk
    read = disk.inspect_sector
    started, release = Event(), Event()
    reads, state = [], []

    def slow_read(lba):
        reads.append(lba)
        started.set()
        if not release.wait(5):
            raise TimeoutError("Cancel was unreachable")
        return read(lba)

    def cancel():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, ProgressDialog) and started.wait(5):
            dialog.cancel_button.click()
            state.append((dialog.isVisible(), search.isEnabled()))
        release.set()

    monkeypatch.setattr(disk, "inspect_sector", slow_read)
    QTimer.singleShot(0, cancel)
    search.find.click()
    assert state == [(True, False)]
    assert reads == [0]
    assert search.isEnabled()
    assert search.status.text() == "Search canceled."
    assert not search.results.topLevelItemCount()
