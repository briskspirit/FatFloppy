"""End-to-end Find navigation and invalidation with the real Qt worker."""

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QFileDialog, QMessageBox

from fatfloppy.gui.search_dialog import CONTENTS, DISK, NAMES

from .sector_fixtures import make_sector_window  # noqa: F401


def find(w, scope, query, encoding="ASCII"):
    w.search.action.trigger()
    dialog = w.search
    assert dialog.isVisible()
    dialog.scope.setCurrentText(scope)
    dialog.encoding.setCurrentText(encoding)
    dialog.query.setText(query)
    QTest.keyClick(dialog.query, Qt.Key.Key_Return)
    return dialog


def test_find_name_moves_to_nested_row_and_cycles(sector_window):
    w = sector_window
    assert w.controller.create_directory("/DIR")
    assert w.controller.write_file("/DIR/OTHER.TXT", b"second")
    w.refresh_filesystem_ui()
    dialog = find(w, NAMES, "*.txt")
    assert dialog.results.topLevelItemCount() == 2
    dialog.reveal.click()
    assert not dialog.isVisible() and w._selected_map_path() == "/FIRST.TXT"
    dialog.forward.trigger()
    assert w.current_path == "/DIR" and w._selected_map_path() == "/DIR/OTHER.TXT"
    dialog.backward.trigger()
    assert w.current_path == "/" and w._selected_map_path() == "/FIRST.TXT"


def test_literal_dot_files_are_visible_searchable_and_extractable(
    sector_window, tmp_path, monkeypatch
):
    from .test_nsdos_fs import image, slot

    w = sector_window
    raw = image(bps=256)
    raw[48:64] = slot(b".", 4, 1, 5)
    raw[64:80] = slot(b"..", 5, 1, 5)
    raw[1024:1536] = b"A" * 256 + b"B" * 256
    path = tmp_path / "dots.nsi"
    path.write_bytes(raw)
    w.disk_manager.open_disk_image_by_path(str(path))
    dialog = find(w, NAMES, ".")
    assert dialog.results.topLevelItemCount() == 2
    dialog.navigate()
    assert w._selected_map_path() == "/."
    dialog.forward.trigger()
    assert w._selected_map_path() == "/.."

    # The host needs two distinct safe names even when both reduce to _unnamed_.
    w.file_list.topLevelItem(0).setSelected(True)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(tmp_path))
    w.extract_selected_items()
    assert (tmp_path / "_unnamed_").read_bytes() == b"A" * 256
    assert (tmp_path / "_unnamed_ (2)").read_bytes() == b"B" * 256


def test_find_split_file_highlights_each_part_and_clears_after_change(sector_window):
    w = sector_window
    source = Path(w.controller.driver.file_path)
    before = source.read_bytes()
    dialog = find(w, CONTENTS, "SAMPLE")
    assert "1 match" in dialog.status.text()
    hit = dialog.results.topLevelItem(0)
    assert hit.childCount() == 1 and hit.text(1) == "0x1FF"
    lba = before.index(b"sample") // 512
    dialog.navigate()
    assert w._selected_map_path() == "/SECOND.BIN"
    assert w.disk_map.selected_lba == lba
    inspector = w.sectors.inspector
    assert "1 of 6 bytes highlighted at 0x1FF" in w.statusBar().currentMessage()
    assert [sel.cursor.selectedText() for sel in inspector.dump.extraSelections()] == [
        "73",
        "s",
    ]
    dialog.open_find()
    dialog.results.setCurrentItem(hit.child(0))
    dialog.navigate()
    assert w.disk_map.selected_lba == lba + 1
    assert "5 of 6 bytes highlighted at 0x0" in w.statusBar().currentMessage()
    assert [sel.cursor.selectedText() for sel in inspector.dump.extraSelections()] == [
        "61 6D 70 6C 65",
        "ample",
    ]
    assert source.read_bytes() == before
    w.refresh_filesystem_ui()
    assert dialog.results.topLevelItemCount() == 0
    assert not dialog.forward.isEnabled() and not dialog.reveal.isEnabled()


def test_disk_search_without_filesystem_and_invalid_hex(sector_window, monkeypatch):
    w = sector_window
    monkeypatch.setattr(w.controller, "filesystem", None)
    w.refresh_filesystem_ui()
    assert w.search.scope.currentText() == DISK
    dialog = find(w, DISK, "7X", "Hex")
    assert "hex" in dialog.status.text() and not dialog.reveal.isEnabled()
    dialog = find(w, DISK, "73 ?? 6D 70 6C 65", "Hex")
    assert dialog.results.topLevelItemCount() == 1
    dialog.navigate()
    assert w.sectors.inspector.sector.data.endswith(b"s")
    assert w.sectors.inspector.dump.extraSelections()
    w.reset_ui()
    assert not dialog.action.isEnabled()
    assert not dialog.results.topLevelItemCount()


def test_cancel_editor_decision_never_jumps_to_matching_file(
    sector_window, monkeypatch
):
    w = sector_window
    locations = w.sectors.locations
    assert locations.show_entry(locations.lookup().entries["/FIRST.TXT"])
    w.editor_manager._load_text_editor(
        "/FIRST.TXT", "FIRST.TXT", w.controller.read_file("/FIRST.TXT")
    )
    w.text_viewer.setPlainText("unsaved")
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Cancel
    )
    dialog = find(w, CONTENTS, "sample")
    dialog.navigate()
    assert dialog.isVisible() and w._selected_map_path() == "/FIRST.TXT"
    assert w.disk_map.selected_lba is None and w.text_viewer.toPlainText() == "unsaved"


def test_save_during_navigation_invalidates_old_result(sector_window, monkeypatch):
    w = sector_window
    locations = w.sectors.locations
    assert locations.show_entry(locations.lookup().entries["/FIRST.TXT"])
    w.editor_manager._load_text_editor(
        "/FIRST.TXT", "FIRST.TXT", w.controller.read_file("/FIRST.TXT")
    )
    w.text_viewer.setPlainText("changed")
    notices = []
    for method in ("information", "warning", "critical"):
        monkeypatch.setattr(QMessageBox, method, lambda *args: notices.append(args[1:]))
    monkeypatch.setattr(
        QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Save
    )
    dialog = find(w, CONTENTS, "sample")
    dialog.navigate()
    assert not dialog.results.topLevelItemCount() and not dialog.reveal.isEnabled(), (
        notices
    )
    assert w.disk_map.selected_lba is None
    assert w.controller.read_file("/FIRST.TXT") == b"changed"


def test_find_next_does_not_shadow_file_list_view_shortcut(sector_window):
    dialog = sector_window.search
    assert dialog.forward.shortcut().toString() == "Ctrl+G"
    assert dialog.forward.shortcut() != sector_window.sectors.go_action.shortcut()
    assert dialog.backward.shortcut().toString() == "Ctrl+Shift+G"


def test_petscii_preview_preserves_trailing_padding_bytes(sector_window):
    dialog = sector_window.search
    dialog.encoding.setCurrentText("PETSCII")
    assert dialog._preview(b"A\xa0\xa0") == "A~a0~a0"
    assert dialog._preview(b"\xa0") == "~a0"


def test_collapsed_match_reports_damage_in_later_parts(sector_window):
    from fatfloppy.core.search import Match, MatchPart, SearchReport

    dialog = sector_window.search
    dialog.scope.setCurrentText(DISK)
    hit = Match(
        None, (MatchPart(312, 510, 2), MatchPart(313, 0, 1, True)), preview=b"XYZ"
    )
    dialog._populate(SearchReport([hit], unavailable=1))
    row = dialog.results.topLevelItem(0)
    assert not row.isExpanded()
    assert row.text(2) == "LBA 312 + 0x1FE · damaged part 2"
    assert "part 2 (LBA 313)" in row.toolTip(2)
    assert row.text(3) == "XYZ" and not row.target[1].damaged
    assert row.child(0).text(2) == "LBA 313 + 0x0 · damaged"
    assert row.child(0).text(3) == "1 byte"
    assert "1 unavailable read ·" in dialog.status.text()


def test_return_opens_current_name_instead_of_restarting_find(sector_window):
    w = sector_window
    dialog = find(w, NAMES, "*")
    second = dialog.results.topLevelItem(1)
    dialog.results.setCurrentItem(second)
    dialog.results.setFocus()
    QTest.keyClick(dialog.results, Qt.Key.Key_Return)
    assert not dialog.isVisible()
    assert w._selected_map_path() == second.target[0].path


def test_keypad_enter_opens_focused_child_of_split_hit(sector_window):
    w = sector_window
    dialog = find(w, CONTENTS, "sample")
    hit = dialog.results.topLevelItem(0)
    hit.setExpanded(True)
    child = hit.child(0)
    dialog.results.setCurrentItem(child)
    dialog.results.setFocus()
    QTest.keyClick(dialog.results, Qt.Key.Key_Enter, Qt.KeyboardModifier.KeypadModifier)
    assert not dialog.isVisible()
    assert w.disk_map.selected_lba == child.target[1].lba


def test_narrow_find_keeps_query_wide_and_reflows_back(sector_window):
    from PyQt6.QtWidgets import QApplication

    dialog = sector_window.search
    dialog.open_find()
    dialog.resize(490, 290)
    dialog.scope.setCurrentText(CONTENTS)
    dialog.encoding.setCurrentText("Hex")
    dialog.query.setText("FC FD FE FF 00 01 ?? 03")
    QApplication.processEvents()
    assert dialog.query.width() >= dialog.query.sizeHint().width()
    assert dialog.query.geometry().top() > dialog.encoding.geometry().bottom()
    assert not dialog.query.geometry().intersects(dialog.find.geometry())
    dialog.resize(960, 410)
    QApplication.processEvents()
    assert dialog.query.geometry().center().y() in range(
        dialog.encoding.y(), dialog.encoding.geometry().bottom() + 1
    )
    assert dialog.query.text() == "FC FD FE FF 00 01 ?? 03"


def test_compact_inspector_keeps_six_complete_rows_after_wrapping(sector_window):
    from PyQt6.QtWidgets import QApplication

    w = sector_window
    w.resize(880, 555)
    dialog = find(w, CONTENTS, "sample")
    dialog.navigate()
    inspector = w.sectors.inspector
    inspector.location.setText("File range\nSector range")
    QApplication.processEvents()
    dump = inspector.dump
    assert dump.horizontalScrollBar().maximum() == 0
    assert (
        dump.viewport().visibleRegion().boundingRect().height()
        >= 6 * dump.cursorRect().height()
    )
