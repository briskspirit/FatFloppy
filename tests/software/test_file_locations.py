"""Bidirectional map navigation reuses the browser's exact selection rules."""

from unittest.mock import Mock

from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox

from fatfloppy.core.ownership import Entry
from fatfloppy.gui.file_locations import browser_entries
from fatfloppy.gui.models import FileSystemNode
from fatfloppy.gui.search_dialog import CONTENTS

from .sector_fixtures import make_sector_window  # noqa: F401
from .test_find_window import find
from .test_wbak_spans import RESOURCES


def test_opaque_paths_are_distinct_from_labels_and_parent_directories():
    root = FileSystemNode("root", is_dir=True)
    folder = FileSystemNode("PART", is_dir=True, path="/hidden")
    root.appendChild(folder)
    folder.appendChild(FileSystemNode("A/B", path="/opaque"))
    folder.appendChild(FileSystemNode("A/B", path="/other"))
    assert list(browser_entries(root)) == [
        Entry("/hidden", "PART", "/", True),
        Entry("/opaque", "A/B", "/PART"),
        Entry("/other", "A/B", "/PART"),
    ]


def test_round_trip_to_nested_name_and_back_after_reallocation(sector_window):
    w = sector_window
    c = w.controller
    assert c.create_directory("/DEMO")
    assert c.write_file("/DEMO/FIRST.TXT", b"inside")
    w.refresh_filesystem_ui()
    locations = w.sectors.locations
    assert locations.index is None
    locations.show_on_disk("/DEMO/FIRST.TXT")
    dock = w.sectors.inspector
    assert dock.sector.data.startswith(b"inside")
    assert "/DEMO/FIRST.TXT" in dock.location.text() and dock.owner.isVisible()
    index = locations.index
    lba = dock.sector.info.lba
    assert len(index.owners(lba)) == 2  # payload + tail slack
    dock.owner.trigger()
    assert w.current_path == "/DEMO"
    assert w._selected_map_path() == "/DEMO/FIRST.TXT"
    assert w.disk_map.view._sectors[lba].brush().color().name() == "#00ff00"
    assert c.write_file("/DEMO/FIRST.TXT", b"other" * 400)
    w.refresh_filesystem_ui(preserve_path="/DEMO")
    assert locations.index is None and dock.sector is None
    locations.show_on_disk("/DEMO/FIRST.TXT")
    assert locations.index is not index
    assert dock.sector.data.startswith(b"other")


def test_show_owner_honours_canceled_selection(sector_window, monkeypatch):
    w = sector_window
    w.file_list.setCurrentItem(w.file_list.topLevelItem(0))
    old = w._selected_map_path()
    other = "/SECOND.BIN" if old == "/FIRST.TXT" else "/FIRST.TXT"
    w.editor_manager._load_text_editor(old, old[1:], b"old")
    w.text_viewer.setPlainText("unsaved")
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Cancel
    )
    w.sectors.locations.show_on_disk(other)
    w.sectors.inspector.owner.trigger()
    assert w._selected_map_path() == old
    assert w.text_viewer.toPlainText() == "unsaved"
    assert w.editor_manager.has_unsaved_changes()


def test_no_per_sector_rescan_or_background_drive_lookup(sector_window, monkeypatch):
    w = sector_window
    c = w.controller
    spy = Mock(wraps=c.filesystem.iter_file_spans)
    monkeypatch.setattr(c.filesystem, "iter_file_spans", spy)
    w.sectors.jump(0)
    assert not spy.call_count
    w.sectors.inspect(0)
    assert spy.call_count == 2
    w.sectors.inspect(1)
    assert spy.call_count == 2
    w.sectors.locations.reset()
    monkeypatch.setattr(c.driver, "driver_category", "physical")
    assert w.sectors.locations.owners(0) == {}
    assert spy.call_count == 2


def test_unknown_layout_inspection_needs_no_filesystem(sector_window, monkeypatch):
    w = sector_window
    monkeypatch.setattr(w.controller, "filesystem", None)
    w.refresh_filesystem_ui()
    w.sectors.inspect(3)
    assert len(w.sectors.inspector.sector.data) == 512
    assert not w.sectors.inspector.owner.isVisible()


def test_apollo_sector_with_two_ranges_keeps_one_action_and_focuses_hit(sector_window):
    w = sector_window
    w.disk_manager.open_disk_image_by_path(str(RESOURCES / "disk2.img"))
    w.sectors.inspect(18)
    inspector = w.sectors.inspector
    first = "file 0x377C–0x3A1F · sector 0x6–0x2A9"
    second = "file 0x3A20–0x3B23 · sector 0x2F6–0x3F9"
    for label in (first, second):
        assert label in inspector.location.text()
        assert label in inspector.location.toolTip()
    menu = QMenu(w)
    w.sectors.locations.add_actions(menu, 18)
    assert [action.text() for action in menu.actions()] == [
        "Show /sys5/etc/cron in Files"
    ]

    dialog = find(w, CONTENTS, "02 00 01 08 01 0E 01 1C 01 10 01 20 02 18 01 0A", "Hex")
    assert dialog.results.topLevelItemCount() == 1
    dialog.navigate()
    assert w._selected_map_path() == "/sys5/etc/cron"
    assert second in inspector.location.text()
    assert first not in inspector.location.text()
    assert first in inspector.location.toolTip()
    assert second in inspector.location.toolTip()

    # A raw disk hit in the gap between frames is not part of the file.
    w.sectors.locations.reveal_range(18, 0x2AA, 1, None)
    assert "No file mapped" in inspector.location.text()
    w.sectors.locations.reveal_range(18, 0x2A9, 1, None)
    assert first in inspector.location.text()
    assert second not in inspector.location.text()


def test_apollo_show_on_disk_marks_payload_after_header(sector_window):
    w = sector_window
    w.disk_manager.open_disk_image_by_path(str(RESOURCES / "disk8.img"))
    locations = w.sectors.locations
    path = next(
        path for path in locations.lookup().entries if path.endswith("/cleanup_v1.0")
    )
    locations.show_on_disk(path)
    QApplication.processEvents()
    inspector = w.sectors.inspector
    assert inspector.sector.info.lba == 39
    dump = inspector.dump
    assert dump.textCursor().blockNumber() == 0x2EA // 8
    assert dump.viewport().rect().contains(dump.cursorRect().center())
    selected = b"".join(
        bytes.fromhex(sel.cursor.selectedText()) for sel in dump.extraSelections()[::2]
    )
    assert selected == inspector.sector.data[0x2EA:0x3FA]
    assert "272 bytes highlighted at 0x2EA" in w.statusBar().currentMessage()
