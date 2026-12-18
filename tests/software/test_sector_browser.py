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
