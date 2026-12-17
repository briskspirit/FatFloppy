"""Text editing is enabled only when the displayed text preserves source bytes."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6 import QtCore  # noqa: E402
from PyQt6.QtCore import QSettings  # noqa: E402
from PyQt6.QtGui import QTextCursor  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from fatfloppy.core.controller import DiskController  # noqa: E402
from fatfloppy.gui.hex_viewer import format_hex_dump  # noqa: E402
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


def _open(editor, payload, *, cpm=False):
    window, path, _errors = editor
    profile = "cpm_8_sssd_250k" if cpm else "ibm_5.25_160k"
    assert window.controller.format_disk_media(profile, file_path=str(path))
    # BIN keeps these tests independent of any extension-based CP/M text reading.
    assert window.controller.write_file("/NOTE.BIN", payload)
    raw = window.controller.read_file("/NOTE.BIN")
    window.editor_manager._display_in_viewers("/NOTE.BIN", "NOTE.BIN", raw)
    return raw


def _append(window, text="X"):
    window.text_viewer.moveCursor(QTextCursor.MoveOperation.End)
    window.text_viewer.insertPlainText(text)


def _reopen(path):
    controller = DiskController()
    assert controller.open_disk(str(path))
    try:
        return controller.read_file("/NOTE.BIN")
    finally:
        controller.close_disk()


@pytest.mark.parametrize(
    "payload,cpm,reason",
    [
        (b"HELLO \xf7orld.\r\n" + b" " * 114, True, "high-bit"),
        (b"KEEP \xff HERE\r\n", False, "display"),
        (b"ONE\r\nTWO\nTHREE\r", False, "line ending"),
    ],
    ids=["cpm-high-bit", "qt-nbsp", "mixed-line-endings"],
)
def test_gui_lossy_text_preview_is_read_only(editor, payload, cpm, reason):
    window, path, errors = editor
    original = _open(editor, payload, cpm=cpm)
    image_before = path.read_bytes()

    assert window.text_viewer.isReadOnly()
    assert "read-only" in window.text_viewer_dock.windowTitle()
    assert reason in window.text_viewer.toolTip().lower()
    assert window.editor_manager.original_text_content is None
    assert not window.save_button.isEnabled()
    # A programmatic change must not accidentally arm a read-only preview.
    window.text_viewer.setPlainText("must never replace the source")
    assert not window.editor_manager.has_unsaved_changes()
    assert window.editor_manager.save_file() is True
    assert window.controller.read_file("/NOTE.BIN") == original
    assert path.read_bytes() == image_before
    assert errors == []


@pytest.mark.parametrize("ending", [b"\r\n", b"\n", b"\r"])
@pytest.mark.parametrize("cpm", [False, True], ids=["fat", "cpm"])
def test_gui_reversible_text_preserves_endings_and_undo(editor, ending, cpm):
    window, path, errors = editor
    payload = ending.join([b"ONE", b"TWO", b""])
    raw = _open(editor, payload, cpm=cpm)
    assert not window.text_viewer.isReadOnly()
    assert window.text_viewer.toPlainText() == "ONE\nTWO\n"
    _append(window)
    assert window.editor_manager.has_unsaved_changes()
    window.text_viewer.undo()
    assert not window.editor_manager.has_unsaved_changes()
    assert window.controller.read_file("/NOTE.BIN") == raw
    _append(window)
    assert window.editor_manager.save_file() is True
    expected = payload + b"X"
    if cpm:
        expected = expected.ljust(128, b"\x1a")
    assert _reopen(path) == expected
    assert not window.editor_manager.has_unsaved_changes()
    assert errors == []


@pytest.mark.parametrize("cpm", [False, True], ids=["fat", "cpm"])
def test_gui_unencodable_edit_keeps_dirty_buffer_and_original_bytes(editor, cpm):
    window, path, errors = editor
    original = _open(editor, b"original", cpm=cpm)
    before = path.read_bytes()
    saved = []
    window.editor_manager.save_complete.connect(saved.append)
    window.text_viewer.setPlainText("valuable \u20ac")

    assert window.editor_manager.save_file() is False
    assert window.text_viewer.toPlainText() == "valuable \u20ac"
    assert window.editor_manager.has_unsaved_changes()
    assert window.save_button.isEnabled()
    assert saved == []
    assert errors
    assert window.controller.read_file("/NOTE.BIN") == original
    assert path.read_bytes() == before


def test_gui_cpm_padding_does_not_hide_text_or_grow_each_save(editor):
    window, path, errors = editor
    _open(editor, b"hello", cpm=True)
    assert not window.text_viewer.isReadOnly()
    assert window.text_viewer.toPlainText() == "hello"
    for appended in ("!", "?"):
        _append(window, appended)
        assert window.editor_manager.save_file() is True
    assert _reopen(path) == b"hello!?".ljust(128, b"\x1a")
    assert errors == []


@pytest.mark.parametrize(
    "payload",
    [b"caf\x82 and pi \xe3\r\n", b"before\x00middle\x07after\r\n"],
    ids=["cp437-characters", "reversible-controls"],
)
def test_gui_reversible_non_ascii_and_controls_survive_edit(editor, payload):
    window, path, errors = editor
    _open(editor, payload)
    assert not window.text_viewer.isReadOnly()
    _append(window)
    assert window.editor_manager.save_file() is True
    assert _reopen(path) == payload + b"X"
    assert errors == []


@pytest.mark.parametrize("initial_length", [126, 128])
def test_gui_cpm_padding_follows_record_boundary_after_edits(editor, initial_length):
    window, path, errors = editor
    payload = b"A" * initial_length
    _open(editor, payload, cpm=True)
    assert not window.text_viewer.isReadOnly()
    for length in range(initial_length + 1, initial_length + 4):
        _append(window, "A")
        assert window.editor_manager.save_file() is True
        expected = (b"A" * length).ljust(((length + 127) // 128) * 128, b"\x1a")
        assert _reopen(path) == expected
    assert errors == []


@pytest.mark.parametrize("cpm", [False, True], ids=["fat", "cpm"])
def test_gui_inserted_nbsp_is_tracked_and_encoded_without_normalization(editor, cpm):
    window, path, errors = editor
    original = _open(editor, b"new text", cpm=cpm)
    before = path.read_bytes()
    cursor = window.text_viewer.textCursor()
    cursor.setPosition(3)
    cursor.setPosition(4, QTextCursor.MoveMode.KeepAnchor)
    cursor.insertText("\u00a0")

    # Qt's plain-text accessor hides this real edit by turning NBSP into space.
    assert window.text_viewer.toPlainText() == "new text"
    assert window.text_viewer.document().toRawText() == "new\u00a0text"
    assert window.editor_manager.has_unsaved_changes()
    window.text_viewer.undo()
    assert not window.editor_manager.has_unsaved_changes()
    window.text_viewer.redo()
    assert window.editor_manager.has_unsaved_changes()

    if cpm:
        assert window.editor_manager.save_file() is False
        assert window.editor_manager.has_unsaved_changes()
        assert window.text_viewer.document().toRawText() == "new\u00a0text"
        assert window.controller.read_file("/NOTE.BIN") == original
        assert path.read_bytes() == before
        assert errors
    else:
        assert window.editor_manager.save_file() is True
        assert _reopen(path) == b"new\xfftext"
        assert not window.editor_manager.has_unsaved_changes()
        window.text_viewer.undo()
        assert window.editor_manager.has_unsaved_changes()
        window.text_viewer.redo()
        assert not window.editor_manager.has_unsaved_changes()
        assert errors == []


def _open_hdos(editor, payload):
    window, path, _errors = editor
    controller = window.controller
    assert controller.format_disk_media("hdos_5.25_100k", file_path=str(path))
    assert controller.import_file("/", "NOTE.TXT", payload)
    window.refresh_filesystem_ui()
    item = next(
        window.file_list.topLevelItem(i)
        for i in range(window.file_list.topLevelItemCount())
        if window.file_list.topLevelItem(i).text(0) == "NOTE.TXT"
    )
    window.file_list.setCurrentItem(item)
    window.view_file_content()


@pytest.mark.parametrize("length", [10, 246, 255, 256])
def test_hdos_text_edits_preserve_sector_padding_and_raw_views(editor, length):
    window, path, errors = editor
    payload = b"A" * (length - 2) + b"\r\n"
    _open_hdos(editor, payload)
    assert not window.text_viewer.isReadOnly()
    assert window.text_viewer.toPlainText() == "A" * (length - 2) + "\n"
    assert window.hex_viewer.toPlainText() == format_hex_dump(
        payload.ljust(256, b"\x00")
    )

    for byte in (b"X", b"Y"):
        _append(window, byte.decode())
        assert window.editor_manager.save_file()
        payload += byte
        raw = payload.ljust(((len(payload) + 255) // 256) * 256, b"\x00")
        assert window.controller.read_stored_file("/NOTE.TXT") == raw
        assert window.hex_viewer.toPlainText() == format_hex_dump(raw)
        window.view_file_content()
        assert not window.text_viewer.isReadOnly()
        assert window.text_viewer.toPlainText().endswith(byte.decode())

    extracted = path.with_name("extracted.txt")
    window.file_manager._extract_file("/NOTE.TXT", str(extracted))
    assert extracted.read_bytes() == raw
    assert errors == []


@pytest.mark.parametrize(
    "payload", [bytes(256), b"hello" + bytes(507), b"one\r\ntwo\n"]
)
def test_hdos_nonreversible_preview_is_read_only(editor, payload):
    window, path, errors = editor
    _open_hdos(editor, payload)
    before = path.read_bytes()
    raw = payload.ljust(256, b"\x00")
    assert window.text_viewer.isReadOnly()
    assert window.hex_viewer.toPlainText() == format_hex_dump(raw)
    window.text_viewer.setPlainText("not an edit")
    assert not window.editor_manager.has_unsaved_changes()
    assert path.read_bytes() == before
    assert errors == []


def test_hdos_preserves_embedded_nuls_and_nonzero_suffix(editor):
    window, _path, errors = editor
    payload = b"before\x00middle and after   \x1a"
    _open_hdos(editor, payload)
    assert not window.text_viewer.isReadOnly()
    assert window.text_viewer.toPlainText() == payload.decode()
    _append(window)
    assert window.editor_manager.save_file()
    assert window.controller.read_stored_file("/NOTE.TXT") == (payload + b"X").ljust(
        256, b"\x00"
    )
    assert errors == []


def test_hdos_short_raw_sector_is_read_only(editor):
    window, _path, errors = editor
    _open_hdos(editor, b"hello")
    window.editor_manager._display_in_viewers("/NOTE.TXT", "NOTE.TXT", b"hello")
    assert window.text_viewer.isReadOnly()
    assert window.hex_viewer.toPlainText() == format_hex_dump(b"hello")
    assert errors == []
