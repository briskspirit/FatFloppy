"""Opening a file should only format hex rows a user asks to see."""

import os
from unittest.mock import Mock

import pytest
from PyQt6.QtCore import QItemSelectionModel, Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDockWidget, QMainWindow, QPlainTextEdit

from fatfloppy.gui import hex_viewer


@pytest.fixture
def docks(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    window.resize(400, 320)
    text = QDockWidget("Text", window)
    text.setWidget(QPlainTextEdit())
    preview = QDockWidget("Hex", window)
    viewer = hex_viewer.HexViewer(preview)
    preview.setWidget(viewer)
    for dock in (text, preview):
        window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    window.tabifyDockWidget(text, preview)
    text.raise_()
    window.show()
    app.processEvents()
    offsets = []
    original = hex_viewer.format_hex_line

    def trace(content, offset):
        offsets.append(offset)
        return original(content, offset)

    monkeypatch.setattr(hex_viewer, "format_hex_line", trace)
    yield viewer, text, preview, offsets
    window.close()
    window.deleteLater()
    app.processEvents()


def _settle():
    # Zero-delay timer, layout, then viewport paint.
    for _ in range(3):
        QApplication.processEvents()


def test_hidden_hex_view_never_formats_a_superseded_preview(docks):
    viewer, text, preview, offsets = docks
    viewer.set_bytes(b"X" * 1024**2)
    _settle()
    assert offsets == []
    viewer.set_bytes(b"updated")
    _settle()
    assert offsets == []
    preview.raise_()
    _settle()
    assert offsets == [0]
    assert viewer.currentWidget().isReadOnly()
    assert "75 70 64 61 74 65 64" in viewer.toPlainText()
    text.raise_()
    preview.raise_()
    _settle()
    assert offsets == [0]


def test_loading_text_from_hex_tab_cancels_hidden_formatting(docks):
    viewer, text, preview, offsets = docks
    preview.raise_()
    _settle()
    viewer.set_bytes(b"first")
    text.raise_()
    _settle()
    assert offsets == []
    preview.raise_()
    viewer.clear()
    _settle()
    assert viewer.toPlainText() == ""
    assert offsets == []


def test_large_hex_renders_only_visible_rows_and_scrolls_to_last_byte(docks):
    viewer, _text, preview, offsets = docks
    content = bytes(range(256)) * 4096 + b"end"
    viewer.set_bytes(content)
    preview.raise_()
    _settle()
    assert 0 < len(offsets) < 200
    table = viewer.currentWidget()
    rows = table.model()
    assert rows.rowCount() == 65537
    assert rows.data(rows.index(0)).startswith("00000000  00 01 02 03")
    assert table.horizontalScrollBar().maximum() > 0
    table.scrollToBottom()
    _settle()
    assert 1024**2 in offsets
    assert len(offsets) < 400
    assert rows.data(rows.index(65536)) == "00100000  65 6E 64".ljust(60) + "end".ljust(
        16
    )
    viewer.clear()
    assert rows.rowCount() == 0
    assert viewer.toPlainText() == ""


def test_large_hex_copy_and_explicit_full_dump_are_exact(docks, monkeypatch):
    viewer, _text, preview, _offsets = docks
    content = bytes(range(256)) * 256 + b"last"
    viewer.set_bytes(content)
    preview.raise_()
    _settle()
    table = viewer.currentWidget()
    model = table.model()
    selection = table.selectionModel()
    for row in (4096, 0):
        selection.select(model.index(row), QItemSelectionModel.SelectionFlag.Select)
    clipboard = Mock()
    monkeypatch.setattr(QApplication, "clipboard", lambda: clipboard)
    table.setFocus()
    QTest.keySequence(table, QKeySequence(QKeySequence.StandardKey.Copy))
    _settle()
    lines = viewer.toPlainText().splitlines()
    assert len(lines) == 4097
    assert bytes.fromhex(" ".join(line[10:58] for line in lines)) == content
    clipboard.setText.assert_called_once_with(lines[0] + "\n" + lines[-1])
