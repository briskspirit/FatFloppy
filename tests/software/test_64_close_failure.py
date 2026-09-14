"""A failed close must retain pending data and an open controller for retry."""

import errno
from unittest.mock import Mock, patch

import pytest
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import QApplication, QMessageBox

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.main_window import FileBrowserApp
from fatfloppy.gui.managers.settings_manager import SettingsManager


@pytest.fixture
def pending_image(tmp_path):
    controller = DiskController()
    path = tmp_path / "pending.img"
    assert controller.format_disk_media("ibm_5.25_160k", file_path=str(path))
    before = path.read_bytes()
    with (
        patch(
            "fatfloppy.core.drivers.img.atomic_write",
            side_effect=OSError(errno.ENOSPC, "injected disk full"),
        ),
        pytest.raises(OSError),
    ):
        controller.write_file("/NEW.TXT", b"pending file content")
    assert controller.driver.dirty
    assert path.read_bytes() == before
    yield controller, path, before
    controller.close_disk()


@pytest.mark.parametrize("operation", ["close", "open", "export"])
def test_failed_flush_retains_pending_data_and_all_state(
    pending_image, tmp_path, operation
):
    controller, path, before = pending_image
    state = controller.__dict__.copy()
    target = tmp_path / "other.img"
    target.write_bytes(before)
    with (
        patch(
            "fatfloppy.core.drivers.img.atomic_write",
            side_effect=OSError(errno.ENOSPC, "injected disk full"),
        ),
        pytest.raises(OSError),
    ):
        if operation == "close":
            controller.close_disk()
        elif operation == "open":
            controller.open_disk(str(target))
        else:
            controller.export_disk(str(target), "IMG")

    assert controller.__dict__ == state
    assert controller.driver.dirty
    assert controller.read_file("/NEW.TXT") == b"pending file content"
    assert path.read_bytes() == before
    assert target.read_bytes() == before
    controller.close_disk()
    assert controller.driver is None
    assert controller.open_disk(str(path))
    assert controller.read_file("/NEW.TXT") == b"pending file content"


def test_close_does_not_release_driver_after_failed_flush(pending_image):
    controller, _, _ = pending_image
    close = Mock()
    with (
        patch.object(controller.driver, "close", close, create=True),
        patch.object(controller.driver, "flush", side_effect=OSError("disk full")),
        pytest.raises(OSError),
    ):
        controller.close_disk()
    close.assert_not_called()


def test_driver_close_failure_keeps_controller_for_retry(tmp_path):
    controller = DiskController()
    assert controller.format_disk_media(
        "ibm_5.25_160k", file_path=str(tmp_path / "source.img")
    )
    state = controller.__dict__.copy()
    with (
        patch.object(
            controller.driver,
            "close",
            side_effect=OSError("disconnect failed"),
            create=True,
        ),
        pytest.raises(OSError),
    ):
        controller.close_disk()
    assert controller.__dict__ == state
    controller.close_disk()
    assert controller.driver is None


def test_close_success_flushes_and_repeated_close_is_safe(pending_image):
    controller, path, _ = pending_image
    controller.close_disk()
    controller.close_disk()
    assert controller.disk is None
    assert controller.open_disk(str(path))
    assert controller.read_file("/NEW.TXT") == b"pending file content"


@pytest.fixture
def gui_window(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(SettingsManager, "load_window_state", lambda *_: None)
    monkeypatch.setattr(SettingsManager, "save_window_state", lambda *_: None)
    monkeypatch.setattr(SettingsManager, "add_to_recent_files", lambda *_: None)
    monkeypatch.setattr(
        QMessageBox, "critical", lambda *_: QMessageBox.StandardButton.Ok
    )
    window = FileBrowserApp()
    yield window
    window.editor_manager.text_editor_modified = False
    window.close()
    app.processEvents()


def test_gui_close_rejects_failed_flush_then_retries(gui_window, pending_image):
    controller, path, before = pending_image
    gui_window.controller = controller
    event = QCloseEvent()
    with patch.object(controller.driver, "flush", side_effect=OSError("disk full")):
        gui_window.closeEvent(event)
    assert not event.isAccepted()
    assert gui_window.controller is controller
    assert controller.read_file("/NEW.TXT") == b"pending file content"
    assert path.read_bytes() == before
    retry = QCloseEvent()
    gui_window.closeEvent(retry)
    assert retry.isAccepted()
    assert controller.open_disk(str(path))
    assert controller.read_file("/NEW.TXT") == b"pending file content"


def test_gui_reset_retains_ui_on_failed_flush(gui_window, pending_image):
    controller, _, _ = pending_image
    gui_window.controller = controller
    gui_window.refresh_filesystem_ui()
    root = gui_window.root_node
    first_item = gui_window.file_list.topLevelItem(0)
    with patch.object(controller.driver, "flush", side_effect=OSError("disk full")):
        assert gui_window.reset_ui() is False
    assert gui_window.controller is controller
    assert gui_window.root_node is root
    assert gui_window.file_list.topLevelItem(0) is first_item
    assert controller.read_file("/NEW.TXT") == b"pending file content"


def test_gui_restart_stops_when_pending_flush_fails(
    gui_window, pending_image, monkeypatch
):
    controller, path, before = pending_image
    gui_window.controller = controller
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    monkeypatch.setattr("fatfloppy.gui.managers.settings_manager.QSettings", Mock())
    quit_app = Mock()
    start_process = Mock()
    monkeypatch.setattr(QApplication, "quit", quit_app)
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.subprocess.Popen", start_process
    )
    with patch.object(controller.driver, "flush", side_effect=OSError("disk full")):
        assert gui_window.settings_manager.reset_layout() is False
    quit_app.assert_not_called()
    start_process.assert_not_called()
    assert gui_window.controller is controller
    assert path.read_bytes() == before
    assert controller.read_file("/NEW.TXT") == b"pending file content"


@pytest.mark.parametrize("alias", [False, True], ids=["same-path", "symlink"])
def test_gui_reopen_flushes_pending_bytes_before_loading_candidate(
    gui_window, pending_image, tmp_path, alias
):
    controller, path, _before = pending_image
    gui_window.controller = controller
    gui_window.refresh_filesystem_ui()
    target = path
    if alias:
        target = tmp_path / "alias.img"
        target.symlink_to(path)

    gui_window.disk_manager.open_disk_image_by_path(str(target))

    reopened = gui_window.controller
    assert reopened is not controller
    assert reopened.read_file("/NEW.TXT") == b"pending file content"
    assert [entry["name"] for entry in reopened.list_directory("/")] == ["NEW.TXT"]
    assert reopened.write_file("/NEXT.TXT", b"later write")
    verifier = DiskController()
    assert verifier.open_disk(str(target))
    try:
        assert [entry["name"] for entry in verifier.list_directory("/")] == [
            "NEW.TXT",
            "NEXT.TXT",
        ]
        assert verifier.read_file("/NEW.TXT") == b"pending file content"
        assert verifier.read_file("/NEXT.TXT") == b"later write"
    finally:
        verifier.close_disk()


@pytest.mark.parametrize("alias", [False, True], ids=["same-path", "symlink"])
def test_gui_failed_flush_aborts_before_opening_candidate(
    gui_window, pending_image, tmp_path, monkeypatch, alias
):
    controller, path, before = pending_image
    gui_window.controller = controller
    gui_window.refresh_filesystem_ui()
    root = gui_window.root_node
    item = gui_window.file_list.topLevelItem(0)
    target = path
    if alias:
        target = tmp_path / "alias.img"
        target.symlink_to(path)
    opens = []
    original_open = DiskController.open_disk

    def observe_open(candidate, *args, **kwargs):
        opens.append(args)
        return original_open(candidate, *args, **kwargs)

    monkeypatch.setattr(DiskController, "open_disk", observe_open)
    with patch.object(controller.driver, "flush", side_effect=OSError("disk full")):
        gui_window.disk_manager.open_disk_image_by_path(str(target))

    assert opens == []
    assert gui_window.controller is controller
    assert gui_window.root_node is root
    assert gui_window.file_list.topLevelItem(0) is item
    assert controller.driver.dirty
    assert controller.read_file("/NEW.TXT") == b"pending file content"
    assert path.read_bytes() == before


def test_gui_create_at_current_path_is_not_overwritten_by_old_pending_buffer(
    gui_window, pending_image, monkeypatch
):
    controller, path, _before = pending_image
    gui_window.controller = controller
    gui_window.refresh_filesystem_ui()
    dialog = Mock()
    dialog.exec.return_value = True
    dialog.get_selection.return_value = (
        str(path),
        {"profile_name": "ibm_5.25_360k"},
        "NEWVOL",
        "IMG",
    )
    monkeypatch.setattr("fatfloppy.gui.dialogs.CreateImageDialog", lambda *_: dialog)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )

    gui_window.disk_manager.create_disk_image()

    assert gui_window.controller is not controller
    assert controller.driver is None
    assert path.stat().st_size == 360 * 1024
    assert gui_window.controller.list_directory("/") == []
    verifier = DiskController()
    assert verifier.open_disk(str(path))
    try:
        assert verifier.list_directory("/") == []
        assert verifier.filesystem.get_volume_label() == "NEWVOL"
    finally:
        verifier.close_disk()


def test_gui_failed_flush_aborts_creation_without_replacing_current_image(
    gui_window, pending_image, monkeypatch
):
    controller, path, before = pending_image
    gui_window.controller = controller
    gui_window.refresh_filesystem_ui()
    root = gui_window.root_node
    item = gui_window.file_list.topLevelItem(0)
    dialog = Mock()
    dialog.exec.return_value = True
    dialog.get_selection.return_value = (
        str(path),
        {"profile_name": "ibm_5.25_360k"},
        "NEWVOL",
        "IMG",
    )
    monkeypatch.setattr("fatfloppy.gui.dialogs.CreateImageDialog", lambda *_: dialog)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    with patch.object(controller.driver, "flush", side_effect=OSError("disk full")):
        gui_window.disk_manager.create_disk_image()

    assert gui_window.controller is controller
    assert gui_window.root_node is root
    assert gui_window.file_list.topLevelItem(0) is item
    assert controller.driver.dirty
    assert controller.read_file("/NEW.TXT") == b"pending file content"
    assert path.read_bytes() == before


@pytest.mark.parametrize("flush_fails", [False, True])
def test_gui_physical_open_flushes_source_before_attempting_candidate(
    gui_window, pending_image, monkeypatch, flush_fails
):
    controller, path, before = pending_image
    gui_window.controller = controller
    gui_window.refresh_filesystem_ui()
    root = gui_window.root_node
    item = gui_window.file_list.topLevelItem(0)
    dialog = Mock()
    dialog.exec.return_value = True
    dialog.get_selection.return_value = ("A", "3.5", {})
    monkeypatch.setattr("fatfloppy.gui.dialogs.DriveSelectionDialog", lambda *_: dialog)
    pending_at_open = []
    candidate = Mock()

    def unavailable_device(*_args, **_kwargs):
        pending_at_open.append(controller.driver.dirty)
        raise OSError("simulated unavailable device; no hardware accessed")

    candidate.open_disk.side_effect = unavailable_device
    monkeypatch.setattr(
        "fatfloppy.gui.managers.disk_manager.DiskController", lambda: candidate
    )
    # Exercise the real worker/runner; the candidate cannot instantiate hardware.
    failure = OSError("disk full") if flush_fails else None
    with patch.object(
        controller.driver, "flush", wraps=controller.driver.flush, side_effect=failure
    ):
        gui_window.disk_manager.open_physical_floppy()

    assert pending_at_open == ([] if flush_fails else [False])
    assert gui_window.controller is controller
    assert gui_window.root_node is root
    assert gui_window.file_list.topLevelItem(0) is item
    assert controller.read_file("/NEW.TXT") == b"pending file content"
    if flush_fails:
        assert controller.driver.dirty
        assert path.read_bytes() == before
    else:
        assert not controller.driver.dirty
        verifier = DiskController()
        assert verifier.open_disk(str(path))
        try:
            assert verifier.read_file("/NEW.TXT") == b"pending file content"
        finally:
            verifier.close_disk()
