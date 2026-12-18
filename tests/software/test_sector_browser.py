"""The sector cursor and the accepted file selection are independent."""

from .sector_fixtures import make_sector_window  # noqa: F401


def test_cursor_tracks_head_and_clears_on_close(sector_window):
    w = sector_window
    w.file_list.setCurrentItem(w.file_list.topLevelItem(0))
    selected = w.disk_manager.selected_file_path
    w.disk_map.select_sector(0)
    w.disk_map.view.sectorSelected.emit(0)
    assert "LBA 0 " in w.statusBar().currentMessage()
    assert "ID 1 " in w.statusBar().currentMessage()
    w.draw_disk_map()
    assert w.disk_map.selected_lba == 0
    w.toggle_head()
    assert w.disk_map.selected_lba is None
    assert w.statusBar().currentMessage() == ""
    assert w.disk_manager.selected_file_path == selected and selected
    w.disk_map.select_sector(9)
    assert w.reset_ui()
    assert w.disk_map.selected_lba is None


def test_go_to_reveals_the_other_side_and_preserves_edits(sector_window, monkeypatch):
    from fatfloppy.gui.sector_address import SectorAddressDialog

    w = sector_window
    w.editor_manager._load_text_editor("/FIRST.TXT", "FIRST.TXT", b"hello")
    w.text_viewer.setPlainText("unsaved draft")

    def accept(dialog):
        dialog.lba.setValue(9)
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(SectorAddressDialog, "exec", accept)
    w.sectors.go_action.trigger()
    assert w.disk_manager.current_head == 1
    assert w.disk_map.selected_lba == 9
    assert "C0 H1" in w.statusBar().currentMessage()
    assert w.text_viewer.toPlainText() == "unsaved draft"
    assert w.editor_manager.has_unsaved_changes()
    w.sectors.jump(0)
    assert w.disk_map.selected_lba == 0 and w.disk_manager.current_head == 0
    w.reset_ui(confirm_changes=False)
    assert not w.sectors.go_action.isEnabled()


def test_toolbar_zoom_keeps_addresses_and_resets_on_close(sector_window):
    w = sector_window
    w.sectors.jump(9)
    smaller, larger, fit = w.sectors.zoom_actions
    scale = w.disk_map.view.transform
    larger.trigger()
    assert scale().m11() > 1 and w.disk_map.selected_lba == 9
    smaller.trigger()
    assert scale().m11() == 1
    larger.trigger()
    fit.trigger()
    assert scale().m11() == 1 and w.disk_map.selected_lba == 9
    larger.trigger()
    w.reset_ui()
    assert scale().m11() == 1 and not larger.isEnabled()


def test_map_zoom_keys_are_local_to_the_map(sector_window):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    w = sector_window
    w.sectors.jump(2)
    view = w.disk_map.view
    QTest.keyClick(view, Qt.Key.Key_Plus, Qt.KeyboardModifier.ShiftModifier)
    zoom = view.transform().m11()
    assert zoom > 1
    QTest.keyClick(view, Qt.Key.Key_Equal)
    assert view.transform().m11() > zoom
    QTest.keyClick(view, Qt.Key.Key_Minus)
    assert view.transform().m11() == zoom
    w.search.open_find()
    QTest.keyClicks(w.search.query, "+=-")
    QTest.keyClick(w.search.query, Qt.Key.Key_Home)
    assert w.search.query.text() == "+=-"
    assert view.transform().m11() == zoom
    w.search.hide()
    view.setFocus()
    QTest.keyClick(view, Qt.Key.Key_Home)
    assert view.transform().m11() == 1 and view.selected_lba == 2


def test_go_to_and_inspect_default_to_visible_side_then_cursor(
    sector_window, monkeypatch
):
    from fatfloppy.gui.sector_address import SectorAddressDialog

    w = sector_window
    initial = []

    def cancel(dialog):
        initial.append((dialog.lba.value(), dialog.head.value()))
        return dialog.DialogCode.Rejected

    monkeypatch.setattr(SectorAddressDialog, "exec", cancel)
    w.toggle_head()
    w.sectors.go_action.trigger()
    assert w.disk_map.selected_lba is None
    w.sectors.inspect_action.trigger()
    assert w.sectors.inspector.sector.info.lba == 9
    w.sectors.jump(14)
    w.sectors.go_action.trigger()
    w.sectors.jump(0)
    w.sectors.go_action.trigger()
    assert initial == [(9, 1), (14, 1), (0, 0)]
