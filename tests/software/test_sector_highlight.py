"""Sector search highlights must not change the inspected bytes or editor state."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication

from fatfloppy.core.sectors import DecodedSector, SectorInfo
from fatfloppy.gui.sector_inspector import SectorInspector, sector_dump


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def inspector(app):
    dock = SectorInspector(None)
    dock.resize(460, 210)
    dock.show()
    app.processEvents()
    yield dock
    dock.close()
    dock.deleteLater()
    app.processEvents()


def display(inspector, data):
    info = SectorInfo(0, 0, 0, 0, 1, len(data) if data is not None else 512)
    inspector.display(DecodedSector(info, data), "Test", 1)


def hits(inspector):
    return [hit.cursor.selectedText() for hit in inspector.dump.extraSelections()]


@pytest.mark.parametrize(
    "offset,length,expected",
    [
        (0, 1, ["41", "A"]),
        (6, 4, ["47 48", "GH", "30 31", "01"]),
        (7, 11, ["48", "H", "30 31 32 33 34 35 36 37", "01234567", "00 FF", ".."]),
        (16, 80, ["00 FF 7E", "..~"]),
        (18, 1, ["7E", "~"]),
    ],
)
def test_hex_and_ascii_have_matching_byte_ranges(inspector, offset, length, expected):
    data = b"ABCDEFGH01234567\x00\xff~"
    display(inspector, data)
    inspector.highlight(offset, length)
    assert hits(inspector) == expected
    assert inspector.dump.toPlainText() == sector_dump(data)
    assert inspector.dump.isReadOnly()
    assert not inspector.dump.textCursor().hasSelection()
    assert not inspector.dump.document().isModified()


@pytest.mark.parametrize("offset,length", [(4, 0), (4, -1), (-1, 1), (8, 1)])
def test_nonmatching_range_clears_previous_selection(inspector, offset, length):
    display(inspector, b"01234567")
    inspector.highlight(1, 2)
    assert hits(inspector) == ["31 32", "12"]
    inspector.highlight(offset, length)
    assert not hits(inspector)


def test_display_clear_and_manual_selection_remove_old_highlights(inspector):
    display(inspector, b"old")
    inspector.highlight(0, 2)
    display(inspector, b"new")
    assert not hits(inspector)
    inspector.highlight(1, 2)
    assert hits(inspector) == ["65 77", "ew"]
    inspector.dump.selectAll()
    assert not hits(inspector)
    assert inspector.dump.textCursor().hasSelection()
    inspector.highlight(0, 1)
    assert hits(inspector) == ["6E", "n"]
    inspector.clear()
    inspector.highlight(0, 1)
    assert not hits(inspector)
    display(inspector, None)
    inspector.highlight(0, 1)
    assert not hits(inspector)


@pytest.mark.parametrize(
    "background,foreground", [("#17427a", "#ffffff"), ("#bedbff", "#172132")]
)
def test_highlights_use_the_paired_palette_colors(inspector, background, foreground):
    palette = inspector.dump.palette()
    palette.setColor(QPalette.ColorRole.Highlight, QColor(background))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(foreground))
    inspector.dump.setPalette(palette)
    display(inspector, b"visible")
    inspector.highlight(2, 3)
    assert hits(inspector) == ["73 69 62", "sib"]
    for hit in inspector.dump.extraSelections():
        assert hit.format.foreground().color() == QColor(foreground)
        assert hit.format.background().color() == QColor(background)


def test_scrolls_to_the_first_matching_hex_byte_in_both_directions(inspector, app):
    display(inspector, bytes(range(256)) * 16)
    app.processEvents()
    for offset in (3307, 10):
        inspector.highlight(offset, 512)
        app.processEvents()
        cursor = inspector.dump.textCursor()
        assert cursor.blockNumber() == offset // 8
        assert cursor.positionInBlock() == 6 + 3 * (offset % 8)
        assert (
            inspector.dump.viewport()
            .rect()
            .contains(inspector.dump.cursorRect().center())
        )


def test_reveal_all_rows_of_a_short_match_in_both_directions(inspector, app):
    inspector.resize(560, 300)
    display(inspector, bytes(range(256)) * 4)
    app.processEvents()
    dump = inspector.dump
    for offset in (0x2F6, 0x106, 0x3E7):
        if offset == 0x3E7:
            # A new caption takes space from the dump at the point of navigation.
            inspector.location.setText("file range\nsector range")
            inspector.location.show()
        inspector.highlight(offset, 16)
        app.processEvents()
        assert dump.textCursor().blockNumber() == offset // 8
        for hit in dump.extraSelections():
            rect = dump.cursorRect(hit.cursor)
            assert rect.top() >= 0
            assert rect.bottom() < dump.viewport().height()
