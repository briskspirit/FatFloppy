"""File operations through the browser on disposable hard-sector images."""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QFileDialog, QInputDialog, QMessageBox

from fatfloppy.gui.hex_viewer import format_hex_dump

from .sector_fixtures import make_sector_window  # noqa: F401
from .test_61_editor_transitions import select_file
from .test_altair_fs import AltairDisk, entry
from .test_northstar_cpm import _image
from .test_nsdos_fs import image, slot
from .test_s100_write_safety import NATIVE


@pytest.fixture
def browser(sector_window, monkeypatch):
    messages = []
    for method in ("warning", "critical", "information"):
        monkeypatch.setattr(
            QMessageBox,
            method,
            lambda _, title, message, *_args: (
                messages.append((title, message)) or QMessageBox.StandardButton.Ok
            ),
        )
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes
    )
    return sector_window, messages


def open_image(w, path):
    assert w.controller.open_disk(str(path))
    w._on_disk_opened(str(path))
    assert not w.controller.write_block_reason
    assert w.file_list.acceptDrops()
    assert not w.new_folder_action.isEnabled()


@pytest.mark.parametrize("kind", ["ALTAIR", "SSSD", "SSDD", "CPM"])
def test_text_edit_preserves_padding_across_multiple_saves(browser, tmp_path, kind):
    w, messages = browser
    path = tmp_path / ("work.dsk" if kind == "ALTAIR" else "work.nsi")
    sector_size = {"SSSD": 256, "SSDD": 512, "CPM": 128, "ALTAIR": 1}[kind]
    padding = b"\x1a" if kind == "CPM" else b"\0"
    if kind == "ALTAIR":
        path.write_bytes(NATIVE[kind].read_bytes())
    elif kind == "CPM":
        path.write_bytes(_image(0x90)[0])
    else:
        path.write_bytes(image(sector_size))
    open_image(w, path)
    name = "NOTE.TXT" if kind == "CPM" else "NOTE/1"
    source = b"first\rsecond\r"
    if kind == "CPM":
        source = source.ljust(128, padding)
    assert w.controller.import_file("/", name, source)
    w.refresh_filesystem_ui()
    address = select_file(w, name).node.path
    w.view_file_content()
    assert not w.text_viewer.isReadOnly(), w.text_viewer.toolTip()
    assert w.text_viewer.toPlainText() == "first\nsecond\n"
    for text in ("x" * 519 + "\ntest", "short\n"):
        w.text_viewer.setPlainText(text)
        assert w.save_button.isEnabled()
        QTest.mouseClick(w.save_button, Qt.MouseButton.LeftButton)
        assert not w.editor_manager.has_unsaved_changes(), messages
        raw = text.replace("\n", "\r").encode()
        raw += padding * (-len(raw) % sector_size)
        assert w.controller.read_stored_file(address) == raw
        assert w.hex_viewer.toPlainText() == format_hex_dump(raw)
        assert w._selected_map_path() == address
    assert w.controller.open_disk(str(path))
    assert w.controller.read_stored_file(address) == raw


@pytest.mark.parametrize("kind", NATIVE)
def test_add_and_delete_preserve_other_case(browser, tmp_path, monkeypatch, kind):
    w, messages = browser
    path = tmp_path / NATIVE[kind].name
    path.write_bytes(NATIVE[kind].read_bytes())
    open_image(w, path)
    original = w.controller.read_file("/HELLO")
    host = tmp_path / "hello"
    host.write_bytes(b"new text")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(host), ""))
    answers = iter([("hello", True), ("", False)])
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_kw: next(answers))
    w.write_actions[0].trigger()
    assert w.controller.read_file("/hello").startswith(b"new text"), messages
    select_file(w, "hello")
    assert w.delete_action.isEnabled()
    w.delete_action.trigger()
    assert "hello" not in w.controller.filesystem.catalog.files
    assert w.controller.read_file("/HELLO") == original


def test_nsdos_preview_and_protected_selection(browser, tmp_path):
    w, _ = browser
    raw = image()
    raw[48:64] = slot(b"DOS", 4, 1, 128)
    raw[2048:2560] = b"looks like text".ljust(512)
    path = tmp_path / "boot.nsi"
    path.write_bytes(raw)
    open_image(w, path)
    select_file(w, "DOS")
    w.view_file_content()
    assert not w.delete_action.isEnabled()
    assert w.text_viewer.isReadOnly()
    assert "bootstrap" in w.text_viewer.toolTip()
    select_file(w, "CHESS/SD")
    w.view_file_content()
    assert w.delete_action.isEnabled()
    assert w.text_viewer.isReadOnly()
    w.file_list.selectAll()
    assert not w.delete_action.isEnabled()
    assert path.read_bytes() == raw


def test_altair_random_records_stay_preview_only(browser, tmp_path):
    w, _ = browser
    disk = AltairDisk(True)
    disk.frame(disk.directory, 0, data=entry(b"RANDOM", 15, 0, 4) + b"\xff")
    for i in range(8):
        data = [b"\x0f", b""][i] if i < 2 else b"A" * 128
        disk.frame(
            15, i, 1, data, (15, i + 1) if i < 7 else (0, 0), length=1 if i < 2 else 128
        )
    path = tmp_path / "records.dsk"
    path.write_bytes(disk.raw)
    open_image(w, path)
    select_file(w, "RANDOM")
    w.view_file_content()
    assert w.text_viewer.isReadOnly()
    assert "fixed record" in w.text_viewer.toolTip()


@pytest.mark.parametrize("kind", ["NSDOS", "CPM", "ALTAIR"])
def test_replace_from_context_menu_preserves_file_identity(
    browser, tmp_path, monkeypatch, kind
):
    from PyQt6.QtWidgets import QMenu

    w, messages = browser
    path = tmp_path / ("native.dsk" if kind == "ALTAIR" else "native.nsi")
    if kind == "NSDOS":
        path.write_bytes(image())
        name = "CHESS/SD"
    elif kind == "CPM":
        path.write_bytes(_image(0xF0)[0])
        name = "SAMPLE.BIN"
    else:
        path.write_bytes(NATIVE[kind].read_bytes())
        name = "HELLO"
    open_image(w, path)
    item = select_file(w, name)
    address = item.node.path
    before = path.read_bytes()
    w.view_file_content()
    host = tmp_path / "replacement"
    payload = bytes(range(256)) * 4
    host.write_bytes(payload)
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(host), ""))
    choices = iter((QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes))
    monkeypatch.setattr(QMessageBox, "question", lambda *_: next(choices))

    def replace(menu, _position):
        action = next(a for a in menu.actions() if a.text() == "Replace from Computer…")
        assert action.isEnabled()
        action.trigger()

    monkeypatch.setattr(QMenu, "exec", replace)
    point = w.file_list.visualItemRect(item).center()
    w.file_list._show_context_menu(point)
    assert path.read_bytes() == before
    w.file_list._show_context_menu(point)
    assert w.controller.read_stored_file(address) == payload, messages
    assert w.hex_viewer.toPlainText() == format_hex_dump(payload)
    assert w._selected_map_path() == address
    if kind == "NSDOS":
        assert path.read_bytes()[:2048] == before[:2048]
    if kind == "CPM":
        assert address.startswith("/U3:")
    assert w.controller.open_disk(str(path))
    assert w.controller.read_stored_file(address) == payload


def test_replace_cannot_overwrite_pending_text_or_change_basic_size(
    browser, tmp_path, monkeypatch
):
    w, messages = browser
    path = tmp_path / "test.nsi"
    path.write_bytes(image())
    open_image(w, path)
    assert w.controller.import_file("/", "NOTES", b"text")
    w.refresh_filesystem_ui()
    before = path.read_bytes()
    item = select_file(w, "NOTES")
    w.view_file_content()
    w.text_viewer.setPlainText("pending")
    w.file_manager.replace_from_computer(item.node)
    assert "discard" in messages[-1][1]
    assert w.text_viewer.toPlainText() == "pending"
    w.editor_manager.discard_changes()
    item = select_file(w, "CHESS/SD")
    host = tmp_path / "wrong-size"
    host.write_bytes(b"changed")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(host), ""))
    w.file_manager.replace_from_computer(item.node)
    assert "exactly 1024" in messages[-1][1]
    assert path.read_bytes() == before
