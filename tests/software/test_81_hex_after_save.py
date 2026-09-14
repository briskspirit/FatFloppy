"""After saving, the byte viewer must show persisted bytes or no stale preview."""

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6 import QtCore  # noqa: E402
from PyQt6.QtCore import QSettings, QThread  # noqa: E402
from PyQt6.QtGui import QTextCursor  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from fatfloppy.core.controller import DiskController  # noqa: E402
from fatfloppy.gui.main_window import FileBrowserApp  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def editor(qapp, tmp_path, monkeypatch):
    def settings(*_args):
        return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)

    monkeypatch.setattr(QtCore, "QSettings", settings)
    monkeypatch.setattr("fatfloppy.gui.managers.settings_manager.QSettings", settings)
    errors = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: errors.append(_args))
    monkeypatch.setattr(QMessageBox, "critical", lambda *_args: errors.append(_args))
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Discard
    )
    window = FileBrowserApp()
    window.controller = DiskController()
    yield window, tmp_path / "edit.img", errors
    window.editor_manager.text_editor_modified = False
    window.controller.close_disk()
    window.controller = None
    window.close()
    window.deleteLater()
    qapp.processEvents()


def _open(editor, *, cpm=False):
    window, path, _errors = editor
    profile = "cpm_8_sssd_250k" if cpm else "ibm_5.25_160k"
    assert window.controller.format_disk_media(profile, file_path=str(path))
    assert window.controller.write_file("/NOTE.BIN", b"original")
    raw = window.controller.read_file("/NOTE.BIN")
    window.editor_manager._display_in_viewers("/NOTE.BIN", "NOTE.BIN", raw)
    window.text_viewer.moveCursor(QTextCursor.MoveOperation.End)
    window.text_viewer.insertPlainText("X")
    assert window.editor_manager.has_unsaved_changes()


def _hex_bytes(window):
    lines = window.hex_viewer.toPlainText().splitlines()
    return bytes.fromhex(" ".join(line[10:58] for line in lines))


def _reopen(path):
    controller = DiskController()
    assert controller.open_disk(str(path))
    try:
        return controller.read_file("/NOTE.BIN")
    finally:
        controller.close_disk()


@pytest.mark.parametrize("cpm", [False, True], ids=["fat", "cpm-record-padding"])
@pytest.mark.parametrize("physical", [False, True], ids=["image", "physical-worker"])
def test_gui_save_refreshes_hex_from_actual_file_bytes(
    editor, monkeypatch, cpm, physical
):
    window, path, errors = editor
    _open(editor, cpm=cpm)
    raised = []
    monkeypatch.setattr(window.hex_viewer_dock, "raise_", lambda: raised.append(True))
    reads = []
    original_read = window.controller.read_file

    def read(file_path):
        reads.append(QThread.currentThread())
        return original_read(file_path)

    monkeypatch.setattr(window.controller, "read_file", read)
    if physical:
        # Exercise actual Qt workers against this disposable image; no device I/O.
        window.controller.driver.driver_category = "physical"
    assert window.editor_manager.save_file() is True
    expected = b"originalX".ljust(128, b"\x1a") if cpm else b"originalX"
    assert _hex_bytes(window) == _reopen(path) == expected
    assert window.hex_viewer_dock.windowTitle() == (
        f"Hex Viewer - NOTE.BIN ({len(expected)} bytes)"
    )
    assert window.editor_manager.current_hex_file_path == "/NOTE.BIN"
    assert reads and all(
        (thread != QApplication.instance().thread()) == physical for thread in reads
    )
    assert not raised
    assert not window.editor_manager.has_unsaved_changes()
    assert errors == []


def test_gui_failed_save_preserves_hex_and_retry_updates_it(editor, monkeypatch):
    window, path, errors = editor
    _open(editor)
    original_hex = window.hex_viewer.toPlainText()
    original_title = window.hex_viewer_dock.windowTitle()
    before = path.read_bytes()
    replace = Path.replace

    def fail_publish(source, target):
        if Path(target) == path:
            raise OSError("injected publication failure")
        return replace(source, target)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "replace", fail_publish)
        assert window.editor_manager.save_file() is False
    assert window.hex_viewer.toPlainText() == original_hex
    assert window.hex_viewer_dock.windowTitle() == original_title
    assert window.editor_manager.has_unsaved_changes()
    assert window.text_viewer.toPlainText() == "originalX"
    assert path.read_bytes() == before
    assert errors
    assert window.editor_manager.save_file() is True
    assert _hex_bytes(window) == _reopen(path) == b"originalX"


@pytest.mark.parametrize("failure", ["exception", "none"])
@pytest.mark.parametrize("physical", [False, True], ids=["image", "physical-worker"])
def test_gui_readback_failure_clears_stale_hex_after_confirmed_save(
    editor, monkeypatch, failure, physical
):
    window, path, errors = editor
    _open(editor)
    if physical:
        window.controller.driver.driver_category = "physical"

    def fail_read(_path):
        if failure == "exception":
            raise OSError("injected readback failure")
        return None

    monkeypatch.setattr(window.controller, "read_file", fail_read)
    assert window.editor_manager.save_file() is True
    assert _reopen(path) == b"originalX"
    assert not window.editor_manager.has_unsaved_changes()
    assert window.text_viewer.toPlainText() == "originalX"
    assert window.hex_viewer.toPlainText() == ""
    assert window.editor_manager.current_hex_file_path is None
    assert errors and "saved" in str(errors).lower()
