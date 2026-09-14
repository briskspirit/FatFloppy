"""CP/M user-area identity survives listing, selection and every GUI operation."""

import os
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QItemSelectionModel, Qt
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.main_window import FileBrowserApp

PROFILE = "cpm_5.25_100k"
PAYLOADS = {0: b"A" * 128, 1: b"B" * 128}


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def make_window(app, tmp_path, monkeypatch):
    del app
    settings_type = QtCore.QSettings
    settings = settings_type(
        str(tmp_path / "settings.ini"), settings_type.Format.IniFormat
    )
    monkeypatch.setattr(QtCore, "QSettings", lambda *_: settings)
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.QSettings", lambda *_: settings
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
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    windows = []

    def create(users=(0, 1)):
        controller = DiskController()
        image = tmp_path / f"users-{len(windows)}.img"
        assert controller.format_disk_media(
            PROFILE, file_path=str(image), disk_type="IMG"
        )
        for user in users:
            assert controller.write_file(f"/U{user}:SAME.BIN", PAYLOADS[user])
        window = FileBrowserApp()
        window.controller = controller
        window.refresh_filesystem_ui()
        windows.append(window)
        return window

    yield create
    for window in windows:
        window.editor_manager.text_editor_modified = False
        window.file_list._cleanup_temp_dir()
        window.close()
        window.deleteLater()
    QApplication.processEvents()


def row_for(window, user):
    return next(
        window.file_list.topLevelItem(index)
        for index in range(window.file_list.topLevelItemCount())
        if f"U{user}" in window.file_list.topLevelItem(index).node.attributes.split()
    )


def select_user(window, user):
    item = row_for(window, user)
    window.file_list.setCurrentItem(
        item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
    )
    return item


def listed_contents(controller):
    return {
        entry["attributes"]: controller.read_file(f"/{entry['attributes']}:SAME.BIN")
        for entry in controller.list_directory("/")
    }


def test_listed_addresses_identify_each_user_without_changing_display_names(
    make_window,
):
    w = make_window()
    infos = w.controller.filesystem.list_directory("/")
    assert [info.name for info in infos] == ["SAME.BIN", "SAME.BIN"]
    assert {getattr(info, "path", None) for info in infos} == {
        "/U0:SAME.BIN",
        "/U1:SAME.BIN",
    }
    entries = w.controller.list_directory("/")
    assert {
        entry["path"]: w.controller.read_file(entry["path"]) for entry in entries
    } == {"/U0:SAME.BIN": PAYLOADS[0], "/U1:SAME.BIN": PAYLOADS[1]}
    # Keep the documented unqualified read lookup for existing API consumers.
    assert w.controller.read_file("/SAME.BIN") == PAYLOADS[0]


@pytest.mark.parametrize("user", [0, 1])
def test_selection_view_refresh_and_map_keep_one_user_identity(make_window, user):
    w = make_window()
    item = select_user(w, user)
    assert w.file_list.selectedItems() == [item]
    w._on_file_double_clicked(item, 0)
    expected_path = f"/U{user}:SAME.BIN"
    assert w.text_viewer.toPlainText() == PAYLOADS[user].decode()
    assert w.editor_manager.current_file_path == expected_path
    assert w.editor_manager.current_hex_file_path == expected_path
    assert w.disk_manager.selected_file_path == expected_path
    assert w.disk_manager.selected_file_units == w.controller.get_file_allocation_units(
        expected_path
    )
    assert w.disk_manager.selected_file_units
    assert w.disk_manager.selected_file_units != w.controller.get_file_allocation_units(
        f"/U{1 - user}:SAME.BIN"
    )
    w.text_viewer.setPlainText("unsaved change")
    w.refresh_filesystem_ui(w.current_path)
    assert w.file_list.selectedItems() == [row_for(w, user)]
    assert w.text_viewer.toPlainText() == "unsaved change"
    assert w.editor_manager.current_file_path == expected_path


def test_cancel_selection_restores_user_identity_not_both_same_named_rows(
    make_window, monkeypatch
):
    w = make_window()
    select_user(w, 1)
    w.view_file_content()
    w.text_viewer.setPlainText("unsaved U1 changes")
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Cancel
    )

    select_user(w, 0)

    assert w.file_list.selectedItems() == [row_for(w, 1)]
    assert w.file_list.currentItem() is row_for(w, 1)
    assert w.editor_manager.current_file_path == "/U1:SAME.BIN"
    assert w.text_viewer.toPlainText() == "unsaved U1 changes"


@pytest.mark.parametrize("users,user", [((0, 1), 0), ((0, 1), 1), ((1,), 1)])
def test_editor_save_updates_only_the_selected_user(make_window, users, user):
    w = make_window(users)
    select_user(w, user)
    w.view_file_content()
    replacement = b"edited correct user ".ljust(128, b"X")
    w.text_viewer.setPlainText(replacement.decode())

    assert w.editor_manager.save_file()

    expected = {
        f"U{number}": replacement if number == user else PAYLOADS[number]
        for number in users
    }
    assert listed_contents(w.controller) == expected
    assert w.editor_manager.current_file_path == f"/U{user}:SAME.BIN"
    assert w.file_list.selectedItems() == [row_for(w, user)]
    image = w.controller.driver.file_path
    other = DiskController()
    try:
        assert other.open_disk(str(image), "IMG", format_info={"format_name": PROFILE})
        assert listed_contents(other) == expected
    finally:
        other.close_disk()


@pytest.mark.parametrize("users,user", [((0, 1), 0), ((0, 1), 1), ((1,), 1)])
def test_delete_removes_only_selected_user(make_window, users, user):
    w = make_window(users)
    select_user(w, user)

    w.delete_selected_items()

    assert listed_contents(w.controller) == {
        f"U{number}": PAYLOADS[number] for number in users if number != user
    }


@pytest.mark.parametrize(
    "method,multiple",
    [("menu", False), ("menu", True), ("drag", False), ("drag", True)],
)
def test_extraction_uses_user_addresses_and_readable_host_names(
    make_window, tmp_path, monkeypatch, method, multiple
):
    w = make_window()
    select_user(w, 1)
    if multiple:
        row_for(w, 0).setSelected(True)
    output = tmp_path / "extracted"
    output.mkdir()
    drag = MagicMock()
    monkeypatch.setattr("fatfloppy.gui.file_browser.QDrag", lambda *_: drag)
    suggested = []

    def save_path(_parent, _title, name):
        suggested.append(name)
        return str(output / name), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", save_path)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(output))
    if method == "menu":
        w.extract_selected_items()
        if not multiple:
            assert suggested == ["SAME.BIN"]
    else:
        w.file_list._temp_extraction_dir = str(output)
        w.file_list.startDrag(Qt.DropAction.CopyAction)
        assert len(drag.setMimeData.call_args.args[0].urls()) == (2 if multiple else 1)
    assert {path.read_bytes() for path in output.iterdir()} == (
        set(PAYLOADS.values()) if multiple else {PAYLOADS[1]}
    )
    assert {path.name for path in output.iterdir()} == (
        {"SAME.BIN", "SAME.BIN (2)"} if multiple else {"SAME.BIN"}
    )
