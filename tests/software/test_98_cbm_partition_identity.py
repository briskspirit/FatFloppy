"""D81 partition paths must never replace the identity of a selected root file."""

import os
from pathlib import Path
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QItemSelectionModel, Qt
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.main_window import FileBrowserApp

ROOT_DATA = b"root file selected by its literal name"
INNER_DATA = b"unrelated file inside the partition"
EDITED = b"edited selected root file"


def make_shadow(tmp_path):
    image = tmp_path / "shadow.d81"
    c = DiskController()
    assert c.format_disk_media("cbm_1581_d81", file_path=str(image), disk_type="CBM")
    assert c.write_file("/A/B", ROOT_DATA)
    # Creating the supported partition is the trigger; both entries and their
    # separate allocations remain healthy. No damaged metadata is required.
    assert c.create_directory("/A")
    assert c.write_file("/A/B", INNER_DATA)
    assert c.filesystem.check()
    raw = image.read_bytes()
    offset = (39 * 40 + 3) * 256
    assert raw[offset + 5 : offset + 21].rstrip(b"\xa0") == b"A/B"
    root_unit = (raw[offset + 3] - 1) * 40 + raw[offset + 4]
    return c, image, root_unit


def entry_path(c, directory, name):
    entry = next(e for e in c.list_directory(directory) if e["name"] == name)
    return entry.get("path") or directory.rstrip("/") + "/" + name


def test_listing_identity_survives_partition_creation_and_fresh_reopen(tmp_path):
    c, image, root_unit = make_shadow(tmp_path)
    try:
        root = entry_path(c, "/", "A/B")
        inner = entry_path(c, "/A", "B")
        assert c.read_file(root) == ROOT_DATA
        assert c.read_file(inner) == INNER_DATA
        assert root != inner
        assert c.get_file_allocation_units(root) == [root_unit]
        assert c.get_file_allocation_units(inner) != [root_unit]
        c.close_disk()
        assert c.open_disk(str(image))
        assert entry_path(c, "/", "A/B") == root
        assert entry_path(c, "/A", "B") == inner
        assert c.read_file(root) == ROOT_DATA
    finally:
        c.close_disk()


@pytest.mark.parametrize("operation", ["save", "delete"])
@pytest.mark.parametrize("target", ["root", "inner"])
def test_public_mutations_target_only_the_listed_entry(tmp_path, operation, target):
    c, image, _ = make_shadow(tmp_path)
    paths = {"root": entry_path(c, "/", "A/B"), "inner": entry_path(c, "/A", "B")}
    other = "inner" if target == "root" else "root"
    try:
        if operation == "save":
            assert c.save_file_to_image(paths[target], EDITED)
        else:
            assert c.delete_item_recursive(paths[target])
        c.close_disk()
        assert c.open_disk(str(image))
        assert c.read_file(paths[other]) == (
            INNER_DATA if other == "inner" else ROOT_DATA
        )
        if operation == "save":
            assert c.read_file(paths[target]) == EDITED
        else:
            assert c.read_file(paths[target]) is None
        assert c.filesystem.check()
    finally:
        c.close_disk()


@pytest.mark.parametrize("name", ["A/B", "/A/B", "../B", "A//B", "~7eCBM"])
def test_opaque_names_have_stable_operation_addresses(tmp_path, name):
    c = DiskController()
    image = tmp_path / "opaque.d81"
    try:
        assert c.format_disk_media(
            "cbm_1581_d81", file_path=str(image), disk_type="CBM"
        )
        assert c.write_file("/" + name, ROOT_DATA)
        before = entry_path(c, "/", name)
        assert c.create_directory("/A")
        assert c.write_file("/A/B", INNER_DATA)
        after = entry_path(c, "/", name)
        assert before == after
        assert c.read_file(after) == ROOT_DATA
        assert c.save_file_to_image(after, EDITED)
        assert c.read_file(after) == EDITED
        assert c.read_file("/A/B") == INNER_DATA
    finally:
        c.close_disk()


@pytest.mark.parametrize("directory", ["/", "/A"])
def test_empty_archive_name_keeps_recovery_read_delete_and_save_validation(
    tmp_path, directory
):
    c, image, _ = make_shadow(tmp_path)
    c.close_disk()
    raw = bytearray(image.read_bytes())
    root_offset = (39 * 40 + 3) * 256
    offset = root_offset
    if directory == "/A":
        partition_track = raw[root_offset + 32 + 3]
        offset = ((partition_track - 1) * 40 + 3) * 256
    raw[offset + 5 : offset + 21] = b"\xa0" * 16
    image.write_bytes(raw)
    try:
        assert c.open_disk(str(image))
        path = entry_path(c, directory, "")
        assert c.read_file(path) == (ROOT_DATA if directory == "/" else INNER_DATA)
        assert c.get_file_allocation_units(path)
        with pytest.raises(ValueError):
            c.save_file_to_image(path, EDITED)
        assert image.read_bytes() == raw
        assert c.delete_item_recursive(path)
        c.close_disk()
        assert c.open_disk(str(image))
        assert "" not in {entry["name"] for entry in c.list_directory(directory)}
        other_dir, other_name = ("/A", "B") if directory == "/" else ("/", "A/B")
        assert c.read_file(entry_path(c, other_dir, other_name)) == (
            INNER_DATA if directory == "/" else ROOT_DATA
        )
    finally:
        c.close_disk()


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    settings_type = QtCore.QSettings
    settings = settings_type(
        str(tmp_path / "settings.ini"), settings_type.Format.IniFormat
    )
    monkeypatch.setattr(QtCore, "QSettings", lambda *_: settings)
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.QSettings", lambda *_: settings
    )
    for method in ("warning", "critical", "information"):
        monkeypatch.setattr(
            QMessageBox, method, lambda *_: QMessageBox.StandardButton.Ok
        )
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    c, image, root_unit = make_shadow(tmp_path)
    w = FileBrowserApp()
    w.controller = c
    w.refresh_filesystem_ui()
    w.test_image = image
    w.test_root_unit = root_unit
    yield w
    w.editor_manager.text_editor_modified = False
    if w.controller:
        w.controller.close_disk()
    w.controller = None
    w.close()
    w.deleteLater()
    app.processEvents()


def select(w, name):
    item = next(
        w.file_list.topLevelItem(i)
        for i in range(w.file_list.topLevelItemCount())
        if w.file_list.topLevelItem(i).node.name == name
    )
    w.file_list.setCurrentItem(
        item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
    )
    assert len(w.file_list.selectedItems()) == 1
    return w.file_list.selectedItems()[0]


def test_gui_selected_root_maps_and_views_its_own_bytes(window):
    w = window
    item = select(w, "A/B")
    assert w.disk_manager.selected_file_units == [w.test_root_unit]
    w._on_file_double_clicked(item, 0)
    assert w.text_viewer.toPlainText() == ROOT_DATA.decode()
    assert "A/B" in w.text_viewer_dock.windowTitle()
    assert "A/B" in w.hex_viewer_dock.windowTitle()
    tips = [item.toolTip() for item in w.disk_map.scene.items()]
    assert any("Selected File: A/B" in tip for tip in tips)
    assert not any("~CBM" in tip for tip in tips)


@pytest.mark.parametrize("physical", [False, True], ids=["image", "simulated-physical"])
def test_gui_save_preserves_selection_and_readable_prompts(
    window, monkeypatch, physical
):
    w = window
    if physical:
        monkeypatch.setattr(w.controller.driver, "driver_category", "physical")
        monkeypatch.setattr(
            "fatfloppy.core.drivers.greaseweazle.open_board",
            lambda *_: pytest.fail("No USB"),
        )
    progress = []
    run = w._run_threaded_operation

    def capture(operation, title, **kwargs):
        progress.append(title)
        return run(operation, title, **kwargs)

    monkeypatch.setattr(w, "_run_threaded_operation", capture)
    select(w, "A/B")
    w.view_file_content()
    w.text_viewer.setPlainText(EDITED.decode())
    prompts = []

    def cancel(_parent, _title, message, *_args):
        prompts.append(message)
        return QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(QMessageBox, "question", cancel)
    assert not w.editor_manager.confirm_pending_changes()
    assert prompts == ["Do you want to save changes to A/B?"]
    notifications = []
    w.file_manager.operation_complete.connect(notifications.append)
    assert w.editor_manager.save_file()
    assert notifications == ["Saved changes to A/B"]
    assert [i.node.name for i in w.file_list.selectedItems()] == ["A/B"]
    assert w.controller.read_file(entry_path(w.controller, "/", "A/B")) == EDITED
    assert w.controller.read_file("/A/B") == INNER_DATA
    assert "A/B" in w.hex_viewer_dock.windowTitle()
    assert all("~CBM" not in title for title in progress)
    if physical:
        assert "Reading folders and disk allocation" in progress
        assert [title for title in progress if "A/B" in title] == [
            "Reading A/B",
            "Saving A/B",
            "Reading saved A/B",
        ]
    w.text_viewer.setPlainText("discard this change")
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    w.editor_manager.discard_changes()
    assert w.statusBar().currentMessage() == "Changes to A/B discarded."


def test_gui_delete_root_preserves_inner_and_uses_readable_confirmation(
    window, monkeypatch
):
    w = window
    select(w, "A/B")
    messages = []

    def yes(_parent, _title, message, *_args):
        messages.append(message)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", yes)
    w.delete_selected_items()
    assert messages == ["Are you sure you want to delete 'A/B'?"]
    w.controller.close_disk()
    assert w.controller.open_disk(str(w.test_image))
    assert {e["name"] for e in w.controller.list_directory("/")} == {"A"}
    assert w.controller.read_file("/A/B") == INNER_DATA


@pytest.mark.parametrize("method", ["menu", "drag", "recursive"])
def test_gui_extraction_uses_exact_sources_and_readable_host_names(
    window, tmp_path, monkeypatch, method
):
    w = window
    output = tmp_path / "output"
    output.mkdir()
    notifications = []
    w.file_manager.operation_complete.connect(notifications.append)
    select(w, "A/B")
    if method == "menu":
        suggested = []

        def destination(_parent, _title, name):
            suggested.append(name)
            return str(output / name), ""

        monkeypatch.setattr(QFileDialog, "getSaveFileName", destination)
        w.extract_selected_items()
        assert suggested == ["A_B"]
        assert (output / "A_B").read_bytes() == ROOT_DATA
        assert notifications[0] == "Extracted A/B to A_B"
    elif method == "drag":
        drag = MagicMock()
        monkeypatch.setattr("fatfloppy.gui.file_browser.QDrag", lambda *_: drag)
        w.file_list._temp_extraction_dir = str(output)
        w.file_list.startDrag(Qt.DropAction.CopyAction)
        urls = drag.setMimeData.call_args.args[0].urls()
        assert len(urls) == 1
        assert Path(urls[0].toLocalFile()).name == "A_B"
        assert (output / "A_B").read_bytes() == ROOT_DATA
    else:
        w.file_manager._extract_directory("/", str(output))
        assert {
            p.relative_to(output).as_posix(): p.read_bytes()
            for p in output.rglob("*")
            if p.is_file()
        } == {"A_B": ROOT_DATA, "A/B": INNER_DATA}


def test_gui_partition_navigation_import_and_child_save_keep_root_identity(
    window, tmp_path
):
    w = window
    item = select(w, "A")
    w._on_file_double_clicked(item, 0)
    assert w.current_path == "/A"
    select(w, "B")
    w.view_file_content()
    assert w.text_viewer.toPlainText() == INNER_DATA.decode()
    w.text_viewer.setPlainText(EDITED.decode())
    assert w.editor_manager.save_file()
    local = tmp_path / "new.txt"
    local.write_bytes(b"imported partition file")
    w.file_manager.import_multiple_paths([str(local)], w.current_path, auto_name=True)
    assert w.controller.read_file("/A/NEW.TXT") == b"imported partition file"
    assert w.controller.read_file("/A/B") == EDITED
    assert w.controller.read_file(entry_path(w.controller, "/", "A/B")) == ROOT_DATA
    assert w._navigate_to_path("/")
    assert w.controller.filesystem.check()


def test_find_distinguishes_literal_slashes_from_partition_paths(window):
    w = window
    w.show()
    w.search.open_find()
    w.search.query.setText("B")
    w.search.find.click()
    results = w.search.results
    assert results.topLevelItemCount() == 2
    rows = {results.topLevelItem(i).text(0): results.topLevelItem(i) for i in range(2)}
    assert set(rows) == {"A/B  (in /)", "/A/B"}
    for label, data in (("A/B  (in /)", ROOT_DATA), ("/A/B", INNER_DATA)):
        w.search.open_find()
        row = rows[label]
        assert row.toolTip(0) == label
        results.setCurrentItem(row)
        w.search.reveal.click()
        assert w.controller.read_file(w._selected_map_path()) == data
        w.sectors.locations.show_on_disk(w._selected_map_path())
        assert label in w.sectors.inspector.location.text()
