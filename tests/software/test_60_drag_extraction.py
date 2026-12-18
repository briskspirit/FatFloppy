"""Extraction treats disk names as opaque and confines writes to the host folder."""

import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import QApplication, QFileDialog, QMainWindow, QTreeWidgetItem

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.file_browser import DragDropTreeWidget
from fatfloppy.gui.main_window import FileBrowserApp
from fatfloppy.gui.managers.file_manager import FileManager
from fatfloppy.gui.models import FileSystemNode


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def browser(app, tmp_path, monkeypatch):
    del app  # Keep QApplication alive for the widget lifetime.
    parent = QMainWindow()
    parent.current_path = "/"
    parent.logger = logging.getLogger(__name__)
    # Deliberately use the real window's join: extraction must not delegate
    # opaque source names to its normalizing navigation helper.
    parent._build_full_path = lambda name: FileBrowserApp._build_full_path(parent, name)
    tree = DragDropTreeWidget(parent)
    parent.file_list = tree
    destination = tmp_path / "drag-output"
    destination.mkdir()
    tree._temp_extraction_dir = str(destination)
    drag = MagicMock()
    monkeypatch.setattr("fatfloppy.gui.file_browser.QDrag", lambda *_: drag)
    yield parent, tree, destination, drag
    tree._cleanup_temp_dir()
    parent.close()


@pytest.fixture
def cbm_controller(tmp_path):
    controller = DiskController()
    assert controller.format_disk_media(
        "cbm_1541_d64", file_path=str(tmp_path / "disk.d64"), disk_type="CBM"
    )
    yield controller
    controller.close_disk()


def select_nodes(tree, nodes):
    tree.setSelectionMode(tree.SelectionMode.ExtendedSelection)
    for name, is_dir in nodes:
        item = QTreeWidgetItem(tree, [name])
        item.node = FileSystemNode(name, is_dir=is_dir)
        item.setSelected(True)


def manager_for(parent):
    manager = FileManager.__new__(FileManager)
    QObject.__init__(manager)
    manager.parent = parent
    manager.logger = parent.logger
    return manager


def test_drag_cbm_names_preserves_host_sentinel_and_each_payload(
    browser, cbm_controller, tmp_path, monkeypatch
):
    parent, tree, destination, drag = browser
    parent.controller = cbm_controller
    payloads = {
        "../HOST": b"literal parent-style CBM name",
        "/ABS": b"literal leading slash CBM name",
        "COPY/ALL": b"slash CBM name",
        "COPY:ALL": b"colon CBM name",
    }
    for name, payload in payloads.items():
        assert cbm_controller.write_file("/" + name, payload)
    assert cbm_controller.write_file("/HOST", b"different disk entry")
    sentinel = tmp_path / "HOST"
    sentinel.write_bytes(b"valuable host data")
    select_nodes(tree, [(name, False) for name in payloads])
    write_bytes = Path.write_bytes

    def confined_write(path, data):
        # Even a regressed implementation must never write beyond pytest's temp
        # tree while exercising absolute disk names.
        assert tmp_path.resolve() in path.resolve().parents
        return write_bytes(path, data)

    monkeypatch.setattr(Path, "write_bytes", confined_write)

    tree.startDrag(Qt.DropAction.CopyAction)

    assert sentinel.read_bytes() == b"valuable host data"
    assert {path.read_bytes() for path in destination.iterdir()} == set(
        payloads.values()
    )
    assert {path.name for path in destination.iterdir()} == {
        "_HOST",
        "_ABS",
        "COPY_ALL",
        "COPY_ALL (2)",
    }
    urls = drag.setMimeData.call_args.args[0].urls()
    assert len(urls) == len(payloads)
    assert all(
        Path(url.toLocalFile()).resolve().parent == destination.resolve()
        for url in urls
    )


@pytest.mark.parametrize("multiple", [False, True], ids=["single", "multiple"])
def test_menu_extraction_preserves_literal_cbm_source(
    browser, cbm_controller, tmp_path, monkeypatch, multiple
):
    parent, tree, _destination, _drag = browser
    parent.controller = cbm_controller
    assert cbm_controller.write_file("/../HOST", b"selected literal name")
    assert cbm_controller.write_file("/HOST", b"different disk entry")
    select_nodes(tree, [("../HOST", False)] + ([("HOST", False)] if multiple else []))
    output = tmp_path / "menu-output"
    output.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(output))
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *_: (str(output / "selected"), "")
    )

    manager_for(parent).extract_selected_items()

    selected = output / ("_HOST" if multiple else "selected")
    assert selected.read_bytes() == b"selected literal name"
    if multiple:
        assert (output / "HOST").read_bytes() == b"different disk entry"


@pytest.mark.parametrize("method", ["drag", "menu"])
def test_recursive_extraction_sanitizes_each_level_and_preserves_source_names(
    browser, tmp_path, method
):
    parent, tree, destination, drag = browser
    listings = {
        "/SAFE": [
            {"name": ".", "is_dir": True},
            {"name": "..", "is_dir": True},
            {"name": ".", "is_dir": False},
            {"name": "..", "is_dir": False},
            {"name": "../HOST", "is_dir": False},
            {"name": "..\\HOST", "is_dir": False},
            {"name": "../ESCAPE", "is_dir": True},
        ],
        "/SAFE/../ESCAPE": [
            {"name": "COPY/ALL", "is_dir": False},
            {"name": "COPY:ALL", "is_dir": False},
        ],
    }
    contents = {
        "/SAFE/.": b"literal single dot file",
        "/SAFE/..": b"literal double dot file",
        "/SAFE/../HOST": b"literal slash child",
        "/SAFE/..\\HOST": b"literal backslash child",
        "/SAFE/../ESCAPE/COPY/ALL": b"nested slash child",
        "/SAFE/../ESCAPE/COPY:ALL": b"nested colon child",
    }
    parent.controller = SimpleNamespace(
        filesystem=None,
        driver=SimpleNamespace(driver_category="image"),
        list_directory=MagicMock(side_effect=listings.__getitem__),
        read_file=MagicMock(side_effect=contents.__getitem__),
    )
    sentinel = tmp_path / "HOST"
    sentinel.write_bytes(b"valuable host data")
    if method == "drag":
        select_nodes(tree, [("SAFE", True)])
        tree.startDrag(Qt.DropAction.CopyAction)
        assert drag.setMimeData.call_count == 1
    else:
        manager_for(parent)._extract_directory("/SAFE", str(destination / "SAFE"))

    assert sentinel.read_bytes() == b"valuable host data"
    outputs = {
        path.relative_to(destination).as_posix(): path.read_bytes()
        for path in destination.rglob("*")
        if path.is_file()
    }
    assert outputs == {
        "SAFE/_unnamed_": b"literal single dot file",
        "SAFE/_unnamed_ (2)": b"literal double dot file",
        "SAFE/_HOST": b"literal slash child",
        "SAFE/_HOST (2)": b"literal backslash child",
        "SAFE/_ESCAPE/COPY_ALL": b"nested slash child",
        "SAFE/_ESCAPE/COPY_ALL (2)": b"nested colon child",
    }
    assert {call.args[0] for call in parent.controller.read_file.call_args_list} == set(
        contents
    )


@pytest.mark.parametrize("nested", [False, True], ids=["top-level", "nested"])
def test_drag_rejects_symlink_escape_without_overwriting_target(
    browser, tmp_path, nested
):
    parent, tree, destination, drag = browser
    parent.controller = SimpleNamespace(
        filesystem=None,
        list_directory=lambda _path: [{"name": "HOST", "is_dir": False}],
        read_file=lambda _path: b"must not overwrite host data",
    )
    sentinel = tmp_path / "HOST"
    sentinel.write_bytes(b"valuable host data")
    base = destination
    if nested:
        base = destination / "SAFE"
        base.mkdir()
    (base / "HOST").symlink_to(sentinel)
    select_nodes(tree, [("SAFE", True)] if nested else [("HOST", False)])

    tree.startDrag(Qt.DropAction.CopyAction)

    assert sentinel.read_bytes() == b"valuable host data"
    drag.setMimeData.assert_not_called()


def test_drag_keeps_case_and_file_directory_collisions_separate(browser):
    parent, tree, destination, drag = browser
    contents = {
        "/README": b"upper case file",
        "/Readme": b"mixed case file",
        "/COPY/ALL": b"top-level file",
        "/COPY:ALL/README": b"inside colliding directory",
        "/COPY:ALL/Readme": b"nested case collision",
    }
    parent.controller = SimpleNamespace(
        filesystem=None,
        read_file=contents.__getitem__,
        list_directory=lambda _path: [
            {"name": "README", "is_dir": False},
            {"name": "Readme", "is_dir": False},
        ],
    )
    select_nodes(
        tree,
        [("README", False), ("Readme", False), ("COPY/ALL", False), ("COPY:ALL", True)],
    )

    tree.startDrag(Qt.DropAction.CopyAction)

    assert len(drag.setMimeData.call_args.args[0].urls()) == 4
    outputs = {
        path.relative_to(destination).as_posix(): path.read_bytes()
        for path in destination.rglob("*")
        if path.is_file()
    }
    assert outputs == {
        "README": b"upper case file",
        "Readme (2)": b"mixed case file",
        "COPY_ALL": b"top-level file",
        "COPY_ALL (2)/README": b"inside colliding directory",
        "COPY_ALL (2)/Readme (2)": b"nested case collision",
    }


@pytest.mark.parametrize("alias", ["source", "symlink", "hardlink", "existing"])
def test_extraction_preflights_whole_batch(
    browser, cbm_controller, tmp_path, monkeypatch, alias
):
    parent, tree, _, _ = browser
    parent.controller = cbm_controller
    source = Path(cbm_controller.driver.file_path)
    for name in ["FIRST", "DISK.D64" if alias == "source" else "ALIAS"]:
        assert cbm_controller.write_file("/" + name, b"replacement")
        select_nodes(tree, [(name, False)])
    cbm_controller.driver.flush()
    before = source.read_bytes()
    target = tmp_path / "ALIAS"
    if alias == "source":
        # Case-sensitive hosts need an exact match too.
        tree.topLevelItem(1).node.name = source.name
    elif alias == "symlink":
        target.symlink_to(source)
    elif alias == "hardlink":
        os.link(source, target)
    else:
        target.write_bytes(b"original")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    manager = manager_for(parent)
    failures, successes = [], []
    manager.error_occurred.connect(lambda _, msg: failures.append(msg))
    manager.operation_complete.connect(successes.append)
    manager.extract_selected_items()
    assert failures and not successes
    assert source.read_bytes() == before
    assert not (tmp_path / "FIRST").exists()
    if alias == "existing":
        assert target.read_bytes() == b"original"


def test_single_extract_even_confirmed_cannot_replace_source(
    browser, cbm_controller, monkeypatch
):
    parent, tree, _, _ = browser
    parent.controller = cbm_controller
    assert cbm_controller.write_file("/TEST", b"replacement")
    select_nodes(tree, [("TEST", False)])
    source = Path(cbm_controller.driver.file_path)
    before = source.read_bytes()
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(source), ""))
    manager = manager_for(parent)
    errors = []
    manager.error_occurred.connect(lambda _, msg: errors.append(msg))
    manager.extract_selected_items()
    assert "open disk image" in errors[0]
    assert source.read_bytes() == before


@pytest.mark.parametrize("failure", ["list", "read", "publish"])
def test_incomplete_extraction_reports_error(
    browser, cbm_controller, tmp_path, monkeypatch, failure
):
    parent, tree, _, _ = browser
    parent.controller = cbm_controller
    select_nodes(tree, [("DOCS", True)])
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))

    def fail(*_):
        raise OSError("injected")

    if failure == "list":
        monkeypatch.setattr(cbm_controller.filesystem, "list_directory", fail)
    else:
        monkeypatch.setattr(
            cbm_controller,
            "list_directory_strict",
            lambda _: [{"name": "DATA", "is_dir": False}],
        )
        monkeypatch.setattr(
            cbm_controller,
            "read_file",
            lambda _: None if failure == "read" else b"bytes",
        )
        monkeypatch.setattr(Path, "replace", fail)
    manager = manager_for(parent)
    errors, successes = [], []
    manager.error_occurred.connect(lambda _, msg: errors.append(msg))
    manager.operation_complete.connect(successes.append)
    manager.extract_selected_items()
    assert not successes and "1 failed" in errors[0]
    assert not list((tmp_path / "DOCS").glob("*"))


def test_repeated_folder_drag_isolated_until_cleanup(browser):
    parent, tree, _, drag = browser
    select_nodes(tree, [("DOCS", True)])
    folders = []
    for name in ("FIRST", "SECOND"):
        parent.controller = SimpleNamespace(
            filesystem=None,
            list_directory=lambda _, name=name: [{"name": name, "is_dir": False}],
            read_file=lambda path: path.encode(),
        )
        tree.startDrag(Qt.DropAction.CopyAction)
        folders.append(Path(drag.setMimeData.call_args.args[0].urls()[0].toLocalFile()))
    assert folders[0] != folders[1]
    assert [[p.name for p in folder.iterdir()] for folder in folders] == [
        ["FIRST"],
        ["SECOND"],
    ]
    tree._cleanup_temp_dir()
    assert all(not folder.exists() for folder in folders)
