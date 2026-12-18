"""Unsaved editor decisions precede any destructive browser transition."""

import os
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QItemSelectionModel, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.main_window import FileBrowserApp


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    del app
    settings_type = QtCore.QSettings
    isolated_settings = settings_type(
        str(tmp_path / "settings.ini"), settings_type.Format.IniFormat
    )
    monkeypatch.setattr(QtCore, "QSettings", lambda *_: isolated_settings)
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.QSettings",
        lambda *_: isolated_settings,
    )
    monkeypatch.setattr(
        QMessageBox, "critical", lambda *_: QMessageBox.StandardButton.Ok
    )
    monkeypatch.setattr(
        QMessageBox, "information", lambda *_: QMessageBox.StandardButton.Ok
    )
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *_: QMessageBox.StandardButton.Cancel
    )
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Cancel
    )
    controller = DiskController()
    assert controller.format_disk_media(
        "ibm_5.25_160k", file_path=str(tmp_path / "first.img"), disk_type="IMG"
    )
    assert controller.write_file("/NOTE.TXT", b"original")
    assert controller.write_file("/TWO.TXT", b"second file")
    assert controller.create_directory("/SUB")
    w = FileBrowserApp()
    w.controller = controller
    w.refresh_filesystem_ui()
    select_file(w, "NOTE.TXT")
    w.view_file_content()
    w.text_viewer.setPlainText("unsaved valuable edit")
    assert w.editor_manager.has_unsaved_changes()
    yield w
    w.editor_manager.text_editor_modified = False
    if w.controller:
        w.controller.close_disk()
    w.controller = None
    controller.close_disk()
    w.close()


def select_file(window, name):
    item = next(
        window.file_list.topLevelItem(i)
        for i in range(window.file_list.topLevelItemCount())
        if window.file_list.topLevelItem(i).node.name == name
    )
    window.file_list.setCurrentItem(
        item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
    )
    return item


def snapshot(window):
    return (
        window.controller,
        window.root_node,
        window.current_node,
        window.current_path,
        [item.node.name for item in window.file_list.selectedItems()],
        window.editor_manager.current_file_path,
        window.editor_manager.current_hex_file_path,
        window.text_viewer.toPlainText(),
        window.hex_viewer.toPlainText(),
        window.editor_manager.has_unsaved_changes(),
        window.file_list.currentItem().node.name
        if window.file_list.currentItem()
        else None,
        window.tree_widget.currentItem().node.name
        if window.tree_widget.currentItem()
        else None,
        [item.node.name for item in window.tree_widget.selectedItems()],
    )


@pytest.mark.parametrize(
    "action",
    [
        "open",
        "view",
        "reset",
        "selection",
        "selection-key",
        "directory",
        "navigate",
        "create",
        "physical",
        "save-as",
        "restart",
    ],
)
def test_cancel_preserves_disk_editor_and_selection(
    window, tmp_path, monkeypatch, action
):
    w = window
    second = DiskController()
    second_path = tmp_path / "second.img"
    assert second.format_disk_media(
        "ibm_5.25_160k", file_path=str(second_path), disk_type="IMG"
    )
    second.close_disk()
    prompts = []

    def reply(_parent, title, *_args):
        if title == "Unsaved Changes":
            prompts.append(title)
            if action == "directory":
                # A real modal prompt runs a nested event loop.
                QApplication.processEvents()
            return QMessageBox.StandardButton.Cancel
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", reply)
    monkeypatch.setattr(QMessageBox, "warning", reply)
    created_path = tmp_path / "created.img"
    dialog = MagicMock()
    dialog.exec.return_value = True
    dialog.get_selection.return_value = (
        str(created_path),
        {"profile_name": "ibm_5.25_160k"},
        "",
        "IMG",
    )
    monkeypatch.setattr("fatfloppy.gui.dialogs.CreateImageDialog", lambda *_: dialog)
    physical_dialog = MagicMock()
    physical_dialog.exec.return_value = True
    physical_dialog.get_selection.return_value = ("A", "3.5", {})
    monkeypatch.setattr(
        "fatfloppy.gui.dialogs.DriveSelectionDialog", lambda *_: physical_dialog
    )
    worker = MagicMock()
    monkeypatch.setattr(w, "_run_threaded_operation", worker)
    save_dialog = MagicMock()
    save_dialog.exec.return_value = True
    save_dialog.get_selection.return_value = (str(tmp_path / "export.img"), "IMG")
    monkeypatch.setattr(
        "fatfloppy.gui.managers.disk_manager.SaveAsDialog", lambda *_: save_dialog
    )
    export = MagicMock(return_value=True)
    monkeypatch.setattr(w.controller, "export_disk", export)
    quit_app = MagicMock()
    restart = MagicMock()
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.QApplication.quit", quit_app
    )
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.subprocess.Popen", restart
    )
    before = snapshot(w)

    if action == "open":
        w.disk_manager.open_disk_image_by_path(str(second_path))
    elif action == "view":
        w.view_file_content()
    elif action == "reset":
        w.reset_ui()
    elif action == "selection":
        select_file(w, "TWO.TXT")
    elif action == "selection-key":
        QTest.keyClick(w.file_list, Qt.Key.Key_Down)
    elif action == "directory":
        for key in (Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_Down):
            QTest.keyClick(w.tree_widget, key)
        QApplication.processEvents()
    elif action == "navigate":
        w._navigate_to_path("/SUB")
    elif action == "create":
        w.create_disk_image()
    elif action == "physical":
        w.open_physical_floppy()
    elif action == "save-as":
        w.save_as_disk_image()
    else:
        w.settings_manager.reset_layout()

    assert snapshot(w) == before
    assert prompts == ["Unsaved Changes"]
    assert not created_path.exists()
    worker.assert_not_called()
    export.assert_not_called()
    quit_app.assert_not_called()
    restart.assert_not_called()
    assert w.controller.read_file("/NOTE.TXT") == b"original"


@pytest.mark.parametrize("choice", ["Save", "Discard"])
@pytest.mark.parametrize(
    "action", ["view", "selection", "directory", "open-same-image"]
)
def test_approved_transition_performs_requested_save_or_discard(
    window, monkeypatch, choice, action
):
    w = window
    prompts = []

    def reply(*_args):
        prompts.append(choice)
        return getattr(QMessageBox.StandardButton, choice)

    monkeypatch.setattr(QMessageBox, "question", reply)
    monkeypatch.setattr(QMessageBox, "warning", reply)
    old_path = str(w.controller.driver.file_path)
    if action == "view":
        w.view_file_content()
    elif action == "selection":
        select_file(w, "TWO.TXT")
    elif action == "directory":
        QTest.keyClick(w.tree_widget, Qt.Key.Key_Down)
        QApplication.processEvents()
    else:
        w.disk_manager.open_disk_image_by_path(old_path)

    assert prompts == [choice]
    expected = b"unsaved valuable edit" if choice == "Save" else b"original"
    assert w.controller.read_file("/NOTE.TXT") == expected
    assert not w.editor_manager.has_unsaved_changes()
    if action == "view":
        assert w.text_viewer.toPlainText() == expected.decode()
        assert w.editor_manager.current_file_path == "/NOTE.TXT"
    elif action == "selection":
        assert [item.node.name for item in w.file_list.selectedItems()] == ["TWO.TXT"]
        assert w.text_viewer.toPlainText() == ""
    elif action == "directory":
        assert w.current_path == "/SUB"
        assert w.tree_widget.currentItem().node is w.current_node
        assert w.file_list.topLevelItemCount() == 0
        assert w.text_viewer.toPlainText() == ""
    else:
        assert w.text_viewer.toPlainText() == ""


def test_directory_navigation_runs_once_per_change(window, monkeypatch):
    w = window
    w.text_viewer.setPlainText("original")
    w.show()
    w.refresh_filesystem_ui()
    QApplication.processEvents()
    tree = w.tree_widget
    tree.setFocus()
    assert tree.currentItem().node is w.current_node
    navigate = MagicMock(wraps=w._navigate_to_path)
    monkeypatch.setattr(w, "_navigate_to_path", navigate)

    QTest.keyClick(tree, Qt.Key.Key_Down)
    QApplication.processEvents()
    QTest.keyClick(tree, Qt.Key.Key_Return)
    QApplication.processEvents()
    assert w.current_path == "/SUB"
    navigate.assert_called_once_with("/SUB")
    navigate.reset_mock()

    root = tree.topLevelItem(0)
    QTest.mouseClick(
        tree.viewport(),
        Qt.MouseButton.LeftButton,
        pos=tree.visualItemRect(root).center(),
    )
    QApplication.processEvents()
    assert w.current_path == "/"
    navigate.assert_called_once_with("/")
    navigate.reset_mock()

    w._navigate_to_path("/SUB")
    QApplication.processEvents()
    assert tree.currentItem().node is w.current_node
    navigate.assert_called_once_with("/SUB")


def test_shift_arrows_extend_and_shrink_from_the_moving_end(window):
    w = window
    w.text_viewer.setPlainText("original")
    files = w.file_list
    rows = [files.topLevelItem(i) for i in range(3)]
    files.setCurrentItem(rows[0])
    for key, end in [(Qt.Key.Key_Down, 1), (Qt.Key.Key_Down, 2), (Qt.Key.Key_Up, 1)]:
        QTest.keyClick(files, key, Qt.KeyboardModifier.ShiftModifier)
        assert files.currentItem() is rows[end]
        assert files.selectedItems() == rows[: end + 1]
        assert w._selected_file_paths == {
            "/" + item.node.name for item in rows[: end + 1]
        }


def test_refresh_retains_unsaved_editor_and_selected_row(window):
    before = snapshot(window)
    window.refresh_filesystem_ui(window.current_path)
    after = snapshot(window)
    # Refreshed model nodes have new identities; all user state is retained.
    assert after[0] is before[0]
    assert after[3:] == before[3:]


def test_failed_physical_open_preserves_old_disk_and_unsaved_edit(window, monkeypatch):
    w = window
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Discard
    )
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *_: QMessageBox.StandardButton.Discard
    )
    dialog = MagicMock()
    dialog.exec.return_value = True
    dialog.get_selection.return_value = ("A", "3.5", {})
    monkeypatch.setattr("fatfloppy.gui.dialogs.DriveSelectionDialog", lambda *_: dialog)

    def failed_worker(_operation, _title, on_error, **_kwargs):
        on_error(OSError("simulated device unavailable; no hardware accessed"))

    monkeypatch.setattr(w, "_run_threaded_operation", failed_worker)
    before = snapshot(w)
    w.open_physical_floppy()
    assert snapshot(w) == before


@pytest.mark.parametrize("action", ["open", "view", "reset", "selection", "navigate"])
def test_failed_save_refuses_transition(window, monkeypatch, action):
    w = window
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Save
    )
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *_: QMessageBox.StandardButton.Save
    )
    save = MagicMock(return_value=False)
    monkeypatch.setattr(w.editor_manager, "save_file", save)
    before = snapshot(w)
    if action == "open":
        w.disk_manager.open_disk_image_by_path(str(w.controller.driver.file_path))
    elif action == "view":
        w.view_file_content()
    elif action == "reset":
        w.reset_ui()
    elif action == "selection":
        select_file(w, "TWO.TXT")
    else:
        w._navigate_to_path("/SUB")
    assert snapshot(w) == before
    save.assert_called_once()


@pytest.mark.parametrize("kind", ["image", "physical", "create"])
def test_successful_replacement_closes_old_controller_once(
    window, tmp_path, monkeypatch, kind
):
    w = window
    old_controller = w.controller
    old_controller.close_disk = MagicMock(wraps=old_controller.close_disk)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Discard
    )
    monkeypatch.setattr(
        QMessageBox, "warning", lambda *_: QMessageBox.StandardButton.Discard
    )
    if kind in ("image", "physical"):
        new_path = tmp_path / "replacement.img"
        new_controller = DiskController()
        assert new_controller.format_disk_media(
            "ibm_5.25_160k", file_path=str(new_path), disk_type="IMG"
        )
        assert new_controller.write_file("/NEW.TXT", b"replacement file")
        if kind == "image":
            new_controller.close_disk()
            w.disk_manager.open_disk_image_by_path(str(new_path))
        else:
            dialog = MagicMock()
            dialog.exec.return_value = True
            dialog.get_selection.return_value = ("A", "3.5", {})
            monkeypatch.setattr(
                "fatfloppy.gui.dialogs.DriveSelectionDialog", lambda *_: dialog
            )

            def run_operation(_operation, _title, on_success, **_kwargs):
                # Simulate successful physical detection using only a temp image.
                on_success(new_controller)

            monkeypatch.setattr(w, "_run_threaded_operation", run_operation)
            w.disk_manager.open_physical_floppy()
        assert w.controller.read_file("/NEW.TXT") == b"replacement file"
    else:
        dialog = MagicMock()
        dialog.exec.return_value = True
        dialog.get_selection.return_value = (
            str(tmp_path / "new.img"),
            {"profile_name": "ibm_5.25_160k"},
            "",
            "IMG",
        )
        monkeypatch.setattr(
            "fatfloppy.gui.dialogs.CreateImageDialog", lambda *_: dialog
        )
        w.disk_manager.create_disk_image()
        assert w.controller.list_directory("/") == []
    assert w.controller is not old_controller
    old_controller.close_disk.assert_called_once()
    assert old_controller.driver is None
    assert not w.editor_manager.has_unsaved_changes()
    assert w.text_viewer.toPlainText() == ""
