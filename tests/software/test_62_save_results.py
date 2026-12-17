"""Editor transitions require confirmed persistence from real Qt workers."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6 import QtCore  # noqa: E402
from PyQt6.QtCore import QSettings, QThread  # noqa: E402
from PyQt6.QtGui import QCloseEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from fatfloppy.core.controller import DiskController  # noqa: E402
from fatfloppy.gui.main_window import FileBrowserApp  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def editor_window(qapp, tmp_path, monkeypatch):
    # Keep all QSettings reads/writes in the disposable test directory.
    def settings(*_args):
        return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)

    monkeypatch.setattr(QtCore, "QSettings", settings)
    monkeypatch.setattr("fatfloppy.gui.managers.settings_manager.QSettings", settings)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(_args))
    monkeypatch.setattr(QMessageBox, "critical", lambda *_args: warnings.append(_args))
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Save
    )
    window = FileBrowserApp()
    controller = DiskController()
    path = tmp_path / "edit.img"
    assert controller.format_disk_media("ibm_5.25_160k", file_path=str(path))
    controller.write_file("/NOTE.TXT", b"original")
    window.controller = controller
    window.editor_manager._load_text_editor("/NOTE.TXT", "NOTE.TXT", b"original")
    yield window, path, warnings
    window.editor_manager.text_editor_modified = False
    controller.close_disk()
    window.controller = None
    window.close()
    window.deleteLater()
    qapp.processEvents()


def edit(window):
    window.text_viewer.setPlainText("valuable unsaved edit")
    assert window.editor_manager.has_unsaved_changes()
    assert window.save_button.isEnabled()


@pytest.mark.parametrize("category", ["raw", "physical"])
@pytest.mark.parametrize("failure", ["exception", "false", "none"])
@pytest.mark.parametrize("action", ["save", "close"])
def test_gui_failed_save_keeps_edits_and_rejects_close(
    editor_window, monkeypatch, category, failure, action
):
    window, path, warnings = editor_window
    controller = window.controller
    controller.driver.driver_category = category
    before = path.read_bytes()
    threads = []
    saved = []
    window.editor_manager.save_complete.connect(saved.append)

    def fail_write(_path, _data):
        threads.append(QThread.currentThread())
        if failure == "exception":
            raise OSError("simulated write failure; no hardware accessed")
        return False if failure == "false" else None

    monkeypatch.setattr(controller, "write_file", fail_write)
    edit(window)
    if action == "save":
        assert window.save_file() is False
    else:
        event = QCloseEvent()
        window.closeEvent(event)
        assert not event.isAccepted()
    assert len(threads) == 1
    assert (threads[0] != QApplication.instance().thread()) == (category == "physical")
    assert window.controller is controller
    assert window.editor_manager.has_unsaved_changes()
    assert window.editor_manager.current_file_path == "/NOTE.TXT"
    assert window.editor_manager.original_text_content == "original"
    assert window.text_viewer.toPlainText() == "valuable unsaved edit"
    assert window.save_button.isEnabled() and window.discard_button.isEnabled()
    assert saved == []
    assert warnings
    assert controller.read_file("/NOTE.TXT") == b"original"
    assert path.read_bytes() == before


@pytest.mark.parametrize("category", ["raw", "physical"])
def test_gui_successful_save_returns_true_after_persistence(
    editor_window, monkeypatch, category
):
    window, _path, warnings = editor_window
    controller = window.controller
    controller.driver.driver_category = category
    original_write = controller.write_file
    threads = []
    saved = []
    window.editor_manager.save_complete.connect(saved.append)

    def write(path, data):
        threads.append(QThread.currentThread())
        return original_write(path, data)

    monkeypatch.setattr(controller, "write_file", write)
    edit(window)
    assert window.save_file() is True
    assert len(threads) == 1
    assert (threads[0] != QApplication.instance().thread()) == (category == "physical")
    assert controller.read_file("/NOTE.TXT") == b"valuable unsaved edit"
    assert not window.editor_manager.has_unsaved_changes()
    assert not window.save_button.isEnabled()
    assert saved == ["valuable unsaved edit"]
    assert warnings == []


@pytest.mark.parametrize("category", ["raw", "physical"])
def test_gui_file_manager_returns_completed_save_result(editor_window, category):
    window, _path, _warnings = editor_window
    window.controller.driver.driver_category = category
    saved = []
    assert (
        window.file_manager.save_file(
            "/NOTE.TXT", b"persisted", "persisted", saved.append
        )
        is True
    )
    assert saved == ["persisted"]
    assert window.controller.read_file("/NOTE.TXT") == b"persisted"


def test_gui_failed_threaded_save_can_be_retried_before_close(
    editor_window, monkeypatch
):
    window, path, _warnings = editor_window
    controller = window.controller
    controller.driver.driver_category = "physical"
    original_write = controller.write_file
    calls = []

    def retryable_write(path, data):
        calls.append(QThread.currentThread())
        if len(calls) == 1:
            raise OSError("temporary write failure")
        return original_write(path, data)

    monkeypatch.setattr(controller, "write_file", retryable_write)
    edit(window)
    first = QCloseEvent()
    window.closeEvent(first)
    assert not first.isAccepted()
    assert window.editor_manager.has_unsaved_changes()
    retry = QCloseEvent()
    window.closeEvent(retry)
    assert retry.isAccepted()
    assert len(calls) == 2
    assert not window.editor_manager.has_unsaved_changes()
    verifier = DiskController()
    assert verifier.open_disk(str(path))
    assert verifier.read_file("/NOTE.TXT") == b"valuable unsaved edit"
    verifier.close_disk()


def test_gui_unmodified_editor_closes_without_writing(editor_window, monkeypatch):
    window, path, _warnings = editor_window
    before = path.read_bytes()

    def unexpected_write(*_args):
        pytest.fail("unchanged content should not be written")

    monkeypatch.setattr(window.controller, "write_file", unexpected_write)
    assert window.save_file() is True
    event = QCloseEvent()
    window.closeEvent(event)
    assert event.isAccepted()
    assert path.read_bytes() == before


@pytest.mark.parametrize("discard", [False, True])
def test_delete_resolves_edits_and_invalidates_only_on_success(
    editor_window, monkeypatch, discard
):
    window, _, _errors = editor_window
    window.refresh_filesystem_ui()
    window.file_list.setCurrentItem(window.file_list.topLevelItem(0))
    window.view_file_content()
    edit(window)
    answers = iter(
        [
            QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Discard
            if discard
            else QMessageBox.StandardButton.Cancel,
        ]
    )
    monkeypatch.setattr(QMessageBox, "question", lambda *_: next(answers))
    window.delete_selected_items()
    if not discard:
        assert window.controller.read_file("/NOTE.TXT") == b"original"
        assert window.editor_manager.has_unsaved_changes()
        return
    assert window.editor_manager.current_file_path is None
    assert window.editor_manager.current_hex_file_path is None
    assert not window.save_button.isEnabled()
    assert window.controller.import_file("/", "NOTE.TXT", b"new")
    window.save_file()
    assert window.controller.read_file("/NOTE.TXT") == b"new"


def test_editor_refuses_changed_file_and_keeps_buffer(editor_window):
    window, _, warnings = editor_window
    edit(window)
    assert window.controller.save_file_to_image("/NOTE.TXT", b"someone else")
    assert not window.save_file()
    assert warnings
    assert window.editor_manager.has_unsaved_changes()
    assert window.controller.read_file("/NOTE.TXT") == b"someone else"


@pytest.mark.parametrize("fail", [False, True])
def test_escape_during_non_cancelable_job_waits_for_callback(editor_window, fail):
    from threading import Event

    from PyQt6.QtTest import QTest

    from fatfloppy.gui.progress_dialog import ProgressDialog

    window, _path, _warnings = editor_window
    release = Event()
    results = []

    def dismiss():
        progress = window.findChild(ProgressDialog)
        QTest.keyClick(progress, QtCore.Qt.Key.Key_Escape)
        results.append(progress.isVisible())
        QtCore.QTimer.singleShot(5, release.set)

    def job():
        if not release.wait(2):
            raise TimeoutError("GUI event loop blocked")
        if fail:
            raise OSError("expected failure")
        return "success"

    QtCore.QTimer.singleShot(5, dismiss)
    window._run_threaded_operation(
        job,
        "Test job",
        on_success=results.append,
        on_error=lambda e: results.append(str(e)),
    )
    assert results == [True, "expected failure" if fail else "success"]


@pytest.mark.parametrize("locked", [False, True])
def test_media_identity_actions_and_editor_share_mount_policy(editor_window, locked):
    window, path, _warnings = editor_window
    c = window.controller
    c.driver.read_only = locked
    window.refresh_filesystem_ui()
    assert path.name in window.media_label.text()
    assert "FAT12" in window.media_label.text()
    assert ("Read-only" in window.access_label.text()) == locked
    assert all(action.isEnabled() for action in window.read_actions)
    assert all(action.isEnabled() != locked for action in window.write_actions)
    assert window.file_list.acceptDrops() != locked
    window.file_list.setCurrentItem(window.file_list.topLevelItem(0))
    window.view_file_content()
    assert window.text_viewer.isReadOnly() == locked
    if locked:
        window.text_viewer.setPlainText("changed")
        assert not window.save_button.isEnabled()
        assert c.read_file("/NOTE.TXT") == b"original"


def test_raw_image_profile_override_is_explicit_and_cancel_safe(
    editor_window, tmp_path, monkeypatch
):
    import random

    from PyQt6.QtWidgets import QInputDialog

    w, _, _ = editor_window
    profile = "cpm_8_sssd_250k_sequential"
    path = tmp_path / "ambiguous.img"
    c = DiskController()
    assert c.format_disk_media(profile, file_path=str(path))
    payload = random.Random(1217).randbytes(32768)
    assert c.save_file_to_image("/TEST.BIN", payload)
    c.close_disk()
    w.disk_manager.open_disk_image_by_path(str(path))
    mounted = w.controller
    assert w.choose_profile_action.isEnabled()
    assert "uncertain" in w.access_label.text()
    assert not w.write_actions[0].isEnabled()
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_: ("", False))
    w.choose_profile_action.trigger()
    assert w.controller is mounted
    label = next(
        label for label in w.disk_manager.profile_choices() if profile in label
    )
    monkeypatch.setattr(QInputDialog, "getItem", lambda *_: (label, True))
    w.choose_profile_action.trigger()
    assert w.controller is not mounted
    assert w.controller.detect_format()[0] == profile
    assert w.controller.read_file("/TEST.BIN") == payload
    assert w.write_actions[0].isEnabled()
    assert profile in w.media_label.text()


def test_compact_browser_keeps_filename_and_controls_visible(editor_window):
    window, _path, _warnings = editor_window
    window.refresh_filesystem_ui()
    window.resize(1024, 720)
    window.show()
    QApplication.processEvents()
    assert window.height() <= 720
    assert window.width() <= 1024
    assert window.file_list.columnWidth(0) >= 150
    assert window.media_label.width() >= 150
    assert window.file_list.isColumnHidden(2)
    window.columns_menu.actions()[1].trigger()
    assert not window.file_list.isColumnHidden(2)


@pytest.mark.parametrize("dark", [True, False])
def test_disk_map_has_contrasting_text_in_both_themes(editor_window, dark):
    from PyQt6.QtGui import QPalette

    from fatfloppy.gui.themes import get_dark_theme, get_light_theme

    window, _path, _warnings = editor_window
    window.setStyleSheet(get_dark_theme() if dark else get_light_theme())
    window.show()
    QApplication.processEvents()
    ink = window.palette().color(QPalette.ColorRole.WindowText).lightness()
    background = window.disk_map_view.palette().base().color().lightness()
    assert abs(ink - background) > 125


def test_keyboard_navigation_and_save_follow_the_active_editor(editor_window):
    from PyQt6.QtGui import QKeySequence
    from PyQt6.QtTest import QTest

    w, _path, _warnings = editor_window
    assert w.controller.create_directory("/SUB")
    w.refresh_filesystem_ui()
    w.show()
    w.file_list.setFocus()
    QApplication.processEvents()

    def enter(name):
        row = w.file_list.findItems(name, QtCore.Qt.MatchFlag.MatchExactly)[0]
        w.file_list.setCurrentItem(row)
        QTest.keyClick(w.file_list, QtCore.Qt.Key.Key_Return)

    enter("SUB")
    assert w.current_path == "/SUB"
    QTest.keyClick(w.file_list, QtCore.Qt.Key.Key_Backspace)
    assert w.current_path == "/"
    enter("NOTE.TXT")
    edit(w)
    assert w.save_action.isEnabled()
    QTest.keySequence(w.text_viewer, QKeySequence(QKeySequence.StandardKey.Save))
    assert not w.save_action.isEnabled()
    assert w.controller.read_file("/NOTE.TXT") == b"valuable unsaved edit"


@pytest.mark.parametrize("fail", [False, True])
def test_save_as_verifies_in_worker_and_finishes_on_gui_thread(
    editor_window, monkeypatch, fail
):
    from unittest.mock import MagicMock

    w, source, warnings = editor_window
    dest = source.with_suffix(".imd")
    dialog = MagicMock()
    dialog.exec.return_value = True
    dialog.get_selection.return_value = (str(dest), "IMD")
    monkeypatch.setattr(
        "fatfloppy.gui.managers.disk_manager.SaveAsDialog", lambda *_: dialog
    )
    threads = []
    original = w.controller.export_disk

    def convert(*args, **kwargs):
        threads.append(QThread.currentThread())
        if fail:
            raise OSError("verification failed")
        return original(*args, **kwargs)

    monkeypatch.setattr(w.controller, "export_disk", convert)
    w.disk_manager.disk_opened.connect(
        lambda _: threads.append(QThread.currentThread())
    )
    w.save_as_disk_image()
    assert threads[0] != QApplication.instance().thread()
    if fail:
        assert not dest.exists() and warnings and len(threads) == 1
        assert w.controller.driver.file_path == str(source)
    else:
        assert threads[1] == QApplication.instance().thread()
        assert dest.name in w.media_label.text()
        assert w.controller.driver.file_path == str(dest)
        assert not warnings
    assert w.controller.read_file("/NOTE.TXT") == b"original"


@pytest.mark.parametrize(
    "kind,flags,protected",
    [
        ("FAT12", "RHS", True),
        ("CPM", "U0-R-S-A", True),
        ("HDOS", "SLWC", True),
        ("FAT12", "A", False),
        ("CPM", "U0-S-A", False),
        ("HDOS", "SLC", False),
        ("CBM", "PRG", False),
    ],
)
def test_protected_entry_on_writable_volume(
    editor_window, monkeypatch, kind, flags, protected
):
    window, _, _ = editor_window
    window.refresh_filesystem_ui()
    item = window.file_list.topLevelItem(0)
    window.file_list.setCurrentItem(item)
    monkeypatch.setattr(window.controller.filesystem, "filesystem_type", kind)
    if kind == "HDOS":
        # Simulate the full stored sector supplied by the HDOS reader.
        monkeypatch.setattr(
            window.controller,
            "read_stored_file",
            lambda _: b"original".ljust(256, b"\x00"),
        )
    item.node.attributes = flags
    window.view_file_content()
    assert window.text_viewer.isReadOnly() == protected
    assert ("write-protected" in window.text_viewer.toolTip()) == protected
    assert window.text_viewer.toPlainText() == "original"
    assert not window.save_button.isEnabled()


@pytest.mark.parametrize("target", ["fresh", "same", "hardlink", "symlink", "cancel"])
def test_rescue_pending_edits_after_another_session_saved(
    editor_window, monkeypatch, tmp_path, target
):
    from PyQt6.QtWidgets import QFileDialog

    window, path, warnings = editor_window
    assert not window.save_copy_action.isEnabled()
    window.text_viewer.setPlainText("first\nsecond")
    assert window.save_copy_action.isEnabled()
    window.controller.flush()
    other = DiskController()
    assert other.open_disk(str(path))
    assert other.save_file_to_image("/NOTE.TXT", b"newer data")
    other.close_disk()
    assert not window.save_file()
    assert "Save Edited File to Computer" in warnings[-1][-1]
    warnings.clear()
    unchanged = path.read_bytes()
    out = tmp_path / "rescued.txt"
    if target == "hardlink":
        os.link(path, out)
    elif target == "symlink":
        out.symlink_to(path)
    elif target == "same":
        out = path
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *_args: ("" if target == "cancel" else str(out), ""),
    )
    window.save_copy_action.trigger()
    assert path.read_bytes() == unchanged
    assert window.editor_manager.has_unsaved_changes()
    assert window.save_action.isEnabled()
    if target == "fresh":
        assert out.read_bytes() == b"first\r\nsecond"
        assert not warnings
    elif target == "cancel":
        assert not out.exists()
        assert not warnings
    else:
        assert "open disk image" in warnings[-1][-1]


def test_image_batch_transfers_finish_on_gui_thread(
    editor_window, monkeypatch, tmp_path
):
    from PyQt6.QtWidgets import QFileDialog

    from fatfloppy.gui.extraction import Extraction

    window, _, warnings = editor_window
    window.refresh_filesystem_ui()
    folder = tmp_path / "DOCS"
    folder.mkdir()
    (folder / "FIRST.TXT").write_bytes(b"one")
    (folder / "NEXT.TXT").write_bytes(b"two")
    operations, finished = [], []
    window.file_manager.operation_complete.connect(
        lambda _msg: finished.append(QThread.currentThread())
    )

    def capture(original):
        def run(*args, **kwargs):
            operations.append(QThread.currentThread())
            return original(*args, **kwargs)

        return run

    monkeypatch.setattr(
        window.controller,
        "import_directory",
        capture(window.controller.import_directory),
    )
    monkeypatch.setattr(Extraction, "run", capture(Extraction.run))
    window.file_manager.import_multiple_paths([str(folder)], "/")
    destination = tmp_path / "out"
    destination.mkdir()
    monkeypatch.setattr(
        QFileDialog, "getExistingDirectory", lambda *_args: str(destination)
    )
    window.file_list.selectAll()
    window.extract_selected_items()
    assert not warnings
    assert (destination / "DOCS" / "FIRST.TXT").read_bytes() == b"one"
    assert (destination / "DOCS" / "NEXT.TXT").read_bytes() == b"two"
    assert (destination / "NOTE.TXT").read_bytes() == b"original"
    ui_thread = QApplication.instance().thread()
    assert len(operations) == 2 and all(thread != ui_thread for thread in operations)
    assert finished == [ui_thread, ui_thread]


def test_transfer_error_remains_visible_after_dialog(editor_window):
    window, _, warnings = editor_window
    window.file_manager.operation_complete.emit("Previous copy succeeded")
    message = "1 copied, 0 partial, 0 skipped, 1 failed.\nBAD.TXT could not be read"
    window.file_manager.error_occurred.emit("Extraction incomplete", message)
    assert warnings[-1][-1] == message
    assert window.statusBar().currentMessage() == (
        "Extraction incomplete — 1 copied, 0 partial, 0 skipped, 1 failed."
    )
