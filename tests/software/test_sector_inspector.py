"""Opening sector bytes should never replace an edit or silently read hardware."""

from pathlib import Path
from unittest.mock import Mock

from PyQt6.QtCore import Qt, QThread
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from fatfloppy.core.sectors import SectorMetadata
from fatfloppy.gui.sector_inspector import sector_dump

from .sector_fixtures import make_sector_window  # noqa: F401


def test_exact_dump_with_partial_ascii_row():
    assert sector_dump(b"01234567\x00\xff~") == (
        "0000  30 31 32 33 34 35 36 37  01234567\n0008  00 FF 7E                 ..~"
    )


def test_inspection_preserves_file_edit_and_crosses_sides(sector_window):
    w = sector_window
    source = Path(w.controller.driver.file_path)
    before = source.read_bytes()
    dock = w.sectors.inspector
    assert dock.isHidden()
    w.editor_manager._load_text_editor("/FIRST.TXT", "FIRST.TXT", b"Text")
    w.text_viewer.setPlainText("important changes")
    w.sectors.jump(8)
    QTest.keyClick(w.disk_map.view, Qt.Key.Key_Return)
    assert dock.isVisible() and dock.dump.isReadOnly()
    assert dock.sector.data == before[8 * 512 : 9 * 512]
    assert dock.dump.toPlainText() == sector_dump(dock.sector.data)
    dock.next.trigger()
    assert w.disk_manager.current_head == 1 and w.disk_map.selected_lba == 9
    assert dock.sector.info.lba == 9
    dock.previous.trigger()
    assert dock.sector.info.lba == 8 and w.disk_manager.current_head == 0
    w.sectors.inspect(0)
    assert not dock.previous.isEnabled()
    w.sectors.inspect(w.controller.physical_format.sector_count - 1)
    assert not dock.next.isEnabled()
    assert w.text_viewer.toPlainText() == "important changes"
    assert w.editor_manager.has_unsaved_changes()
    assert source.read_bytes() == before
    w.reset_ui(confirm_changes=False)
    assert dock.sector is None and not dock.dump.toPlainText()


def test_missing_and_failed_reads_clear_bytes_and_refresh_invalidates(
    sector_window, monkeypatch
):
    w = sector_window
    w.sectors.inspect(0)
    inspector = w.sectors.inspector
    assert inspector.dump.toPlainText()
    driver = w.controller.driver
    with monkeypatch.context() as patch:
        patch.setattr(
            driver,
            "describe_sector",
            lambda *_: SectorMetadata(flags=frozenset({"missing"})),
        )
        read = Mock(side_effect=OSError("lost media"))
        patch.setattr(driver, "read_sector", read)
        w.sectors.inspect(1)
        assert "missing" in inspector.health.text()
        assert not inspector.dump.toPlainText()
        read.assert_not_called()
    with monkeypatch.context() as patch:
        patch.setattr(driver, "read_sector", read)
        w.sectors.inspect(2)
        assert "lost media" in inspector.health.text()
        assert not inspector.dump.toPlainText()
        read.assert_called_once()
    w.sectors.inspect(3)
    w.refresh_filesystem_ui()
    assert inspector.sector is None and not inspector.dump.toPlainText()


def test_drive_read_requires_activation_and_runs_off_ui_thread(
    sector_window, monkeypatch
):
    w = sector_window
    driver = w.controller.driver
    monkeypatch.setattr(driver, "driver_category", "physical")
    calls = []

    def read(*_):
        calls.append(QThread.currentThread())
        return bytes(512)

    monkeypatch.setattr(driver, "read_sector", read)
    w.sectors.jump(0)
    assert not calls
    w.sectors.inspect_current()
    w.sectors.jump(1)
    assert w.sectors.inspector.sector is None
    assert len(calls) == 1 and calls[0] != QApplication.instance().thread()
    w.sectors.inspect_current()
    assert len(calls) == 2


def test_copy_hex_includes_every_byte_in_order(sector_window, monkeypatch):
    clipboard = Mock()
    monkeypatch.setattr(QApplication, "clipboard", lambda: clipboard)
    w = sector_window
    action = w.sectors.inspector.copy
    assert not action.isEnabled()
    w.sectors._apply_to_sector(0, action)
    content = Path(w.controller.driver.file_path).read_bytes()[:512]
    clipboard.setText.assert_called_once_with(content.hex(" ").upper())
    w.sectors.clear()
    assert not action.isEnabled()


def test_export_from_map_uses_the_visible_sector_and_protects_image(
    sector_window, monkeypatch, tmp_path
):
    from PyQt6.QtWidgets import QFileDialog, QMessageBox

    w = sector_window
    source = Path(w.controller.driver.file_path)
    before = source.read_bytes()
    target = tmp_path / "copy.bin"
    choices = iter([str(target), str(source), ""])
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (next(choices), ""))
    warn = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warn)
    action = w.sectors.inspector.export
    assert not action.isEnabled()
    w.sectors._apply_to_sector(1, action)
    assert target.read_bytes() == before[512:1024]
    action.trigger()
    action.trigger()
    assert warn.call_count == 1
    assert source.read_bytes() == before


def test_reopen_from_dock_menu_exports_new_selection(
    sector_window, monkeypatch, tmp_path
):
    from PyQt6.QtWidgets import QFileDialog

    w = sector_window
    dock = w.sectors.inspector
    w.sectors.inspect(0)
    dock.close()
    w.disk_map.view.select_sector(36, notify=True)
    assert dock.sector is None
    assert not dock.copy.isEnabled() and not dock.export.isEnabled()
    dock.toggleViewAction().trigger()
    assert dock.sector.info.lba == 36
    assert dock.copy.isEnabled() and dock.export.isEnabled()
    target = tmp_path / "reopened.bin"
    choose = Mock(return_value=(str(target), ""))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose)
    dock.export.trigger()
    assert choose.call_args.args[2] == "sector-36.bin"
    data = Path(w.controller.driver.file_path).read_bytes()
    assert target.read_bytes() == data[36 * 512 : 37 * 512] != data[:512]


def test_reopen_drive_inspector_requires_explicit_read(sector_window, monkeypatch):
    w = sector_window
    dock = w.sectors.inspector
    w.sectors.inspect(0)
    dock.close()
    monkeypatch.setattr(w.controller.driver, "driver_category", "physical")
    read = Mock(wraps=w.controller.disk.inspect_sector)
    monkeypatch.setattr(w.controller.disk, "inspect_sector", read)
    w.sectors.jump(1)
    dock.toggleViewAction().trigger()
    read.assert_not_called()
    assert "LBA 1 " in dock.address.text() and "Inspect" in dock.health.text()
    assert not dock.copy.isEnabled() and not dock.export.isEnabled()
    w.sectors.inspect_current()
    read.assert_called_once_with(1)
    assert dock.export.isEnabled()
