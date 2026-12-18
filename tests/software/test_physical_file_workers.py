"""Exercise file actions on the physical branch using disposable images only."""

import os
import threading
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QSettings, Qt, QTimer
from PyQt6.QtWidgets import QApplication, QInputDialog, QMessageBox, QTreeWidgetItem

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.main_window import FileBrowserApp
from fatfloppy.gui.managers.file_manager import FileManager
from fatfloppy.gui.models import FileSystemNode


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
