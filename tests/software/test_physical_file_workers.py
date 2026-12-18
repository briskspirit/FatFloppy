"""Exercise file actions on the physical branch using disposable images only."""

import os
import threading
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QSettings, Qt, QTimer
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QInputDialog,
    QMessageBox,
    QTreeWidgetItem,
)

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.main_window import FileBrowserApp
from fatfloppy.gui.managers.file_manager import FileManager
from fatfloppy.gui.models import FileSystemNode

from .greaseweazle_board import SimulatedBoard


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch, request):
    def settings(*_args):
        return QSettings(str(tmp_path / "local.ini"), QSettings.Format.IniFormat)

    monkeypatch.setattr(QtCore, "QSettings", settings)
    monkeypatch.setattr("fatfloppy.gui.managers.settings_manager.QSettings", settings)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(_args))
    monkeypatch.setattr(QMessageBox, "critical", lambda *_args: warnings.append(_args))
    w = FileBrowserApp()
    w.controller = DiskController()
    assert w.controller.format_disk_media(
        getattr(request, "param", "ibm_5.25_160k"), file_path=str(tmp_path / "test.img")
    )
    monkeypatch.setattr(w.controller.driver, "driver_category", "physical")
    yield w, warnings
    w.editor_manager.text_editor_modified = False
    w.controller.close_disk()
    w.controller = None
    w.close()
    w.deleteLater()
    app.processEvents()


@pytest.mark.parametrize(
    "window,expected",
    [("ibm_5.25_160k", b"text\x1a"), ("cpm_8_sssd_250k", b"text")],
    indirect=["window"],
)
def test_preview_never_probes_the_drive_for_encoding(window, monkeypatch, expected):
    w, warnings = window
    fs = w.controller.filesystem
    probe = Mock(wraps=fs.get_display_info)
    monkeypatch.setattr(fs, "get_display_info", probe)

    assert w.editor_manager._text_payload(b"text\x1a") == expected
    w.editor_manager._display_in_viewers("/NOTE.TXT", "NOTE.TXT", b"text")
    assert w.text_viewer.toPlainText() == "text"
    probe.assert_not_called()
    assert not warnings


def test_drag_out_reads_selection_in_one_worker_before_starting_native_drag(
    window, tmp_path, monkeypatch
):
    w, warnings = window
    tree = w.file_list
    destination = tmp_path / "drag"
    destination.mkdir()
    tree._temp_extraction_dir = str(destination)
    with QtCore.QSignalBlocker(tree):
        for name in ("FIRST.TXT", "MISSING.TXT", "LAST.TXT"):
            item = QTreeWidgetItem(tree, [name])
            item.node = FileSystemNode(name)
            item.setSelected(True)

    gui_thread = threading.get_ident()
    event_processed = threading.Event()
    reads = []
    drags = []

    def read(path):
        reads.append((path, threading.get_ident()))
        if threading.get_ident() == gui_thread or not event_processed.wait(2):
            raise OSError("event loop blocked during physical read")
        if path == "/MISSING.TXT":
            raise OSError("sector read failed")
        return path.encode(), False

    monkeypatch.setattr(w.controller.filesystem, "read_file_with_status", read)
    drag = Mock()
    drag.exec.side_effect = lambda _: drags.append(threading.get_ident())
    monkeypatch.setattr("fatfloppy.gui.file_browser.QDrag", lambda _: drag)
    runner = Mock(wraps=w._run_threaded_operation)
    monkeypatch.setattr(w, "_run_threaded_operation", runner)
    QTimer.singleShot(0, event_processed.set)
    tree.startDrag(Qt.DropAction.CopyAction)

    runner.assert_called_once()
    assert len(reads) == 3 and all(thread != gui_thread for _, thread in reads)
    assert drags == [gui_thread]
    urls = drag.setMimeData.call_args.args[0].urls()
    assert {Path(url.toLocalFile()).read_bytes() for url in urls} == {
        b"/FIRST.TXT",
        b"/LAST.TXT",
    }
    assert "sector read failed" in w.statusBar().currentMessage()
    assert not warnings


def test_physical_import_prompts_on_gui_and_resolves_collisions_in_worker(
    window, tmp_path, monkeypatch
):
    w, warnings = window
    c = w.controller
    manager = FileManager(w)
    host = tmp_path / "note.txt"
    host.write_bytes(b"new")
    assert c.write_file("/NOTE.TXT", b"original")

    gui_thread = threading.get_ident()
    prompts, checks, completed = [], [], []
    answers = iter(["NOTE.TXT", "OTHER.TXT"])
    original = c.filesystem.resolve_import_path

    def prompt(_parent, _title, label, **_kwargs):
        prompts.append((threading.get_ident(), label))
        return next(answers), True

    def resolve(parent, name):
        checks.append((threading.get_ident(), name))
        return original(parent, name)

    monkeypatch.setattr(QInputDialog, "getText", prompt)
    monkeypatch.setattr(c.filesystem, "resolve_import_path", resolve)
    manager.operation_complete.connect(
        lambda _: completed.append(threading.get_ident())
    )
    manager.import_multiple_paths([str(host)], "/", auto_name=False)

    assert [thread for thread, _ in prompts] == [gui_thread, gui_thread]
    assert "exists" in prompts[-1][1]
    assert [name for _, name in checks] == ["NOTE.TXT", "OTHER.TXT"]
    assert all(thread != gui_thread for thread, _ in checks)
    assert completed == [gui_thread]
    assert c.read_file("/NOTE.TXT") == b"original"
    assert c.read_file("/OTHER.TXT") == b"new"
    assert not warnings


@pytest.mark.parametrize("read_error", [False, True])
def test_physical_batch_plans_all_names_once_in_the_import_worker(
    window, tmp_path, monkeypatch, read_error
):
    w, warnings = window
    c = w.controller
    manager = FileManager(w)
    sources = [tmp_path / f"item{i}.txt" for i in range(3)]
    for source in sources:
        source.write_bytes(source.name.encode())
    gui_thread = threading.get_ident()
    listings, writes = [], []
    original_list, original_write = c.list_directory_strict, c.import_file

    def listing(path):
        listings.append(threading.get_ident())
        if read_error:
            raise OSError("destination is unreadable")
        return original_list(path)

    def write(*args):
        writes.append(threading.get_ident())
        return original_write(*args)

    monkeypatch.setattr(c, "list_directory", listing)
    monkeypatch.setattr(c, "list_directory_strict", listing)
    monkeypatch.setattr(c, "import_file", write)
    manager.import_multiple_paths([str(path) for path in sources], "/")

    assert len(listings) == 1 and listings[0] != gui_thread
    if read_error:
        assert writes == []
        assert len(warnings) == 1 and "destination is unreadable" in warnings[0][-1]
    else:
        assert writes == listings * len(sources)
        assert not warnings
        for source in sources:
            assert c.read_file("/" + source.name.upper()) == source.read_bytes()


def _mount_simulated_board(c, tmp_path, monkeypatch):
    geometry = c.physical_format
    c.close_disk()
    board = SimulatedBoard(monkeypatch, geometry, (tmp_path / "test.img").read_bytes())
    assert c.open_disk(None, "physical", allow_physical_writes=True)
    return board


@pytest.mark.parametrize("window", ["ibm_3.5_720k"], indirect=True)
@pytest.mark.parametrize("action", ["save", "create", "add"])
def test_physical_write_protection_reports_cause_and_preserves_edits(
    window, tmp_path, monkeypatch, action
):
    w, warnings = window
    c = w.controller
    assert c.write_file("/NOTE.TXT", b"original")
    board = _mount_simulated_board(c, tmp_path, monkeypatch)
    w.refresh_filesystem_ui()
    prompt = Mock(return_value=("NEW", True))
    monkeypatch.setattr(QInputDialog, "getText", prompt)
    board.write_protected = True
    try:
        if action == "create":
            w.create_directory()
        elif action == "add":
            source = tmp_path / "new.txt"
            source.write_bytes(b"new")
            w.file_list.process_dropped_files([str(source)])
            prompt.assert_called_once()
        else:
            (item,) = w.file_list.findItems("NOTE.TXT", Qt.MatchFlag.MatchExactly)
            w.file_list.setCurrentItem(item)
            w.view_file_content()
            w.text_viewer.setPlainText("unsaved")
            assert not w.save_file()
            assert w.editor_manager.has_unsaved_changes()
            assert w.text_viewer.toPlainText() == "unsaved"
        assert c.driver.dirty and not board.writes
        assert len(warnings) == 1
        message = warnings[0][-1]
        assert "pending writes" in message and "Write Protected" in message
    finally:
        board.write_protected = False


@pytest.mark.parametrize("window", ["ibm_3.5_720k"], indirect=True)
@pytest.mark.parametrize("action", ["import", "delete"])
def test_failed_physical_flush_stops_batch_before_next_item(
    window, tmp_path, monkeypatch, action
):
    w, warnings = window
    c = w.controller
    sources = [tmp_path / name for name in ("FIRST.TXT", "NEXT.TXT", "LAST.TXT")]
    for source in sources:
        source.write_bytes(source.name.encode())
        if action == "delete":
            assert c.write_file("/" + source.name, source.read_bytes())
    board = _mount_simulated_board(c, tmp_path, monkeypatch)
    manager = w.file_manager
    statuses = []
    manager.operation_complete.connect(statuses.append)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    if action == "delete":
        with QtCore.QSignalBlocker(w.file_list):
            for source in sources:
                item = QTreeWidgetItem(w.file_list, [source.name])
                item.node = FileSystemNode(source.name)
                item.setSelected(True)
        w.editor_manager.current_file_path = "/LAST.TXT"
        operation = "delete_item_recursive"
    else:
        operation = "import_file"
    attempts = Mock(wraps=getattr(c, operation))
    monkeypatch.setattr(c, operation, attempts)
    board.write_protected = True
    try:
        if action == "delete":
            manager.delete_selected_items()
            assert w.editor_manager.current_file_path == "/LAST.TXT"
        else:
            manager.import_multiple_paths(list(map(str, sources)), "/")
        attempts.assert_called_once()
        assert c.driver.dirty and not board.writes
        assert len(warnings) == 1
        message = warnings[0][-1]
        assert "pending writes" in message and "Write Protected" in message
        assert "Skipped:\nNEXT.TXT\nLAST.TXT" in message
        assert len(statuses) == 1 and "1 failed, 2 skipped" in statuses[0]
    finally:
        board.write_protected = False


@pytest.mark.parametrize("window", ["ibm_3.5_720k"], indirect=True)
def test_file_actions_persist_through_flux_and_never_seek_on_gui(
    window, tmp_path, monkeypatch
):
    w, warnings = window
    c = w.controller
    board = _mount_simulated_board(c, tmp_path, monkeypatch)
    gui_thread = threading.get_ident()
    reads, writes = [], []
    board.before_read = lambda *_: reads.append(threading.get_ident())
    board.before_write = lambda *_: writes.append(threading.get_ident())
    monkeypatch.setattr(QMessageBox, "information", lambda *args: warnings.append(args))
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("GAMES", True))
    confirm = Mock(return_value=QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "question", confirm)

    def select(name):
        (item,) = w.file_list.findItems(name, Qt.MatchFlag.MatchExactly)
        # Qt can retain keyboard modifiers from an earlier shortcut test.
        flags = QtCore.QItemSelectionModel.SelectionFlag
        w.file_list.setCurrentItem(item, 0, flags.ClearAndSelect | flags.Rows)
        assert w.file_list.selectedItems() == [item]
        return item

    w.refresh_filesystem_ui()
    w.create_directory()
    w._on_file_double_clicked(select("GAMES"), 0)
    assert w.current_path == "/GAMES"
    note = tmp_path / "note.txt"
    note.write_bytes(b"one\r\ntwo")
    obsolete = tmp_path / "old.bin"
    obsolete.write_bytes(bytes(range(256)))
    w.file_list.process_dropped_files([str(note), str(obsolete)])
    w._on_file_double_clicked(select("NOTE.TXT"), 0)
    assert w.text_viewer.toPlainText() == "one\ntwo"
    assert not w.text_viewer.isReadOnly()
    w.text_viewer.setPlainText("one\ntwo\nthree")
    assert w.editor_manager.has_unsaved_changes()
    assert w.save_file()
    assert not w.editor_manager.has_unsaved_changes()

    output = tmp_path / "extracted.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(output), ""))
    w.extract_selected_items()
    assert output.read_bytes() == b"one\r\ntwo\r\nthree"
    select("OLD.BIN")
    w.delete_selected_items()
    confirm.assert_called_once()
    assert "'OLD.BIN'" in confirm.call_args.args[2]
    assert not w.file_list.findItems("OLD.BIN", Qt.MatchFlag.MatchExactly)
    assert not warnings

    c.close_disk()
    assert reads and writes and gui_thread not in reads + writes
    assert board.closed and not board.selected and not board.motor

    # A new mount has to decode the drive's written flux from scratch.
    board.before_read = board.before_write = None
    assert c.open_disk(None, "physical")
    assert c.read_file("/GAMES/NOTE.TXT") == output.read_bytes()
    assert "OLD.BIN" not in {e["name"] for e in c.list_directory("/GAMES")}
