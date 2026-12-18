"""Keep the map cursor independent of the file editor and file selection."""

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog, QMenu, QMessageBox

from fatfloppy.core.sectors import SectorInfo

from .extraction import Extraction
from .file_locations import FileLocations
from .physical_io import lost_hard_sector_capture
from .sector_address import SectorAddressDialog
from .sector_inspector import SectorInspector


def describe_address(info: SectorInfo) -> str:
    return (
        f"LBA {info.lba}  ·  C{info.cylinder} H{info.head}  ·  Index {info.index}"
        f"  ·  ID {info.sector_id}  ·  {info.size:,} bytes"
    )


class SectorBrowser:
    def __init__(self, window, toolbar):
        self.window = window
        self.map = window.disk_map
        self.map.view.sectorSelected.connect(self.selected)
        self.go_action = window.view_menu.addAction("Go to Sector…")
        self.go_action.setShortcut("Ctrl+L")
        self.go_action.setIconText("Go to…")
        self.go_action.setToolTip("Go to a sector by LBA or logical position")
        self.go_action.triggered.connect(self.go_to_sector)
        toolbar.addAction(self.go_action)
        self.locations = FileLocations(window)
        self.inspector = SectorInspector(window)
        self.inspector.visibilityChanged.connect(self._inspector_visibility_changed)
        self._first_inspection = True
        self.inspector.owner.triggered.connect(self.locations.show_owners)
        self.inspect_action = window.view_menu.addAction("Inspect Sector")
        self.inspect_action.setShortcut("Ctrl+I")
        self.inspect_action.setIconText("Inspect")
        self.inspect_action.triggered.connect(self.inspect_current)
        toolbar.addAction(self.inspect_action)
        self.inspector.export.triggered.connect(self.export_sector)
        self.map.view.sectorActivated.connect(self.inspect)
        self.map.view.sectorContextRequested.connect(self.context_menu)
        self.inspector.previous.triggered.connect(lambda: self.step(-1))
        self.inspector.next.triggered.connect(lambda: self.step(1))
        toolbar.addSeparator()
        self.zoom_actions = []
        for label, hint, callback in (
            ("−", "Zoom out (−)", self.map.view.zoom_out),
            ("+", "Zoom in (+ or =)", self.map.view.zoom_in),
            ("Fit", "Fit disk to view (Home)", self.map.view.reset_zoom),
        ):
            action = toolbar.addAction(label)
            action.setToolTip(hint)
            action.triggered.connect(callback)
            self.zoom_actions.append(action)

    def update_actions(self):
        self.go_action.setEnabled(
            bool(
                self.disk
                and self.disk.physical_format
                and self.disk.physical_format.sector_count
            )
        )

        for action in (self.inspect_action, *self.zoom_actions):
            action.setEnabled(self.go_action.isEnabled())

    def go_to_sector(self):
        dialog = SectorAddressDialog(self.disk, self._current_lba(), self.window)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.jump(dialog.lba.value())
        dialog.deleteLater()

    def jump(self, lba: int):
        """Make an address visible, switching sides first if necessary."""
        _, head, _ = self.disk.physical_format.sector_chs(lba)
        self.window.disk_map_dock.show()
        self.window.disk_map_dock.raise_()
        if self.window.disk_manager.current_head != head:
            self.window.disk_manager.current_head = head
            self.window.draw_disk_map()
        self.map.select_sector(lba)
        self.map.view.setFocus()
        self.selected(lba)

    @property
    def disk(self):
        controller = self.window.controller
        if not controller or lost_hard_sector_capture(controller):
            return None
        return controller.disk

    def selected(self, lba: int):
        if lba < 0 or not self.disk:
            self.inspector.clear()
            self.window.statusBar().clearMessage()
            return
        info = self.disk.sector_info(lba)
        self.window.statusBar().showMessage(
            f"{describe_address(info)}  ·  {info.status}"
        )

        if not self.inspector.isVisible():
            # The dock menu can reopen the inspector without calling inspect().
            self.inspector.clear()
        elif self.disk.driver.driver_category == "physical":
            self.inspector.clear()
            self.inspector.address.setText(describe_address(info))
            self.inspector.health.setText(
                "Choose Inspect to read this sector from the drive."
            )
        else:
            self._read(lba)

    def _inspector_visibility_changed(self, visible):
        if (
            visible
            and self.map.selected_lba is not None
            and self.inspector.sector is None
        ):
            self.selected(self.map.selected_lba)

    def step(self, delta: int):
        if self.inspector.sector is not None:
            self.inspect(self.inspector.sector.info.lba + delta)

    def _current_lba(self) -> int:
        """Prefer the cursor, then the first available track on the visible side."""
        if self.map.selected_lba is not None:
            return self.map.selected_lba
        geometry = self.disk.physical_format
        head = self.window.disk_manager.current_head
        for cylinder in range(geometry.cylinders):
            try:
                return geometry.sector_lba(cylinder, head, 0)
            except ValueError:
                continue
        return 0

    def inspect_current(self):
        self.inspect(self._current_lba())

    def inspect(self, lba: int):
        self.window.disk_map_dock.show()
        self.window.disk_map_dock.raise_()
        if self.map.selected_lba != lba:
            self.jump(lba)
            if self.inspector.isVisible() and self.inspector.sector is not None:
                return
        before_show = self.inspector.sector
        self.inspector.show()
        self.inspector.raise_()
        if self._first_inspection and not self.inspector.isFloating():
            self._first_inspection = False
            files = self.window.file_list_dock
            if not self.window.restore_layout_action.isChecked():
                self.window.resizeDocks(
                    [files, self.inspector], [5, 4], Qt.Orientation.Vertical
                )
        # Showing the dock may already have read the image, even for a missing
        # sector. Only an explicit inspection should retry a failed read.
        if self.inspector.sector is before_show:
            self._read(lba)

    def _read(self, lba):
        sector = self.inspector.sector
        if sector is not None and sector.info.lba == lba and sector.data is not None:
            return
        self.inspector.clear()
        disk = self.disk
        count = disk.physical_format.sector_count

        def display(result):
            if self.disk is not disk or self.map.selected_lba != lba:
                return
            self.inspector.display(result, describe_address(result.info), count)
            self.locations.describe(self.inspector, lba)

        if disk.driver.driver_category == "physical":
            self.window._run_threaded_operation(
                lambda: disk.inspect_sector(lba), "Reading sector", on_success=display
            )
        else:
            display(disk.inspect_sector(lba))

    def export_sector(self):
        sector = self.inspector.sector
        if sector is None or sector.data is None:
            return
        title = "Export Sector"
        if "damaged" in sector.info.flags:
            title = "Export Damaged Sector to a New File"
        path, _ = QFileDialog.getSaveFileName(
            self.inspector,
            title,
            f"sector-{sector.info.lba}.bin",
            "Binary files (*.bin);;All files (*)",
        )
        if not path:
            return
        try:
            Extraction(self.window.controller).save_sector_copy(sector, Path(path))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self.inspector, "Sector Export Failed", str(exc))
        else:
            self.window.statusBar().showMessage(
                f"Exported {len(sector.data):,} bytes to {Path(path).name}", 5000
            )

    def _apply_to_sector(self, lba, action):
        self.inspect(lba)
        if action.isEnabled():
            action.trigger()

    def context_menu(self, lba, position):
        menu = QMenu(self.window)
        menu.addAction("Inspect Sector", lambda: self.inspect(lba))
        info = self.disk.sector_info(lba)
        menu.addAction(
            "Copy Address",
            lambda: QApplication.clipboard().setText(describe_address(info)),
        )
        menu.addAction(
            "Copy Hex", lambda: self._apply_to_sector(lba, self.inspector.copy)
        ).setEnabled(info.readable)
        menu.addAction(
            "Export Sector…", lambda: self._apply_to_sector(lba, self.inspector.export)
        ).setEnabled(info.readable)
        self.locations.add_actions(menu, lba)
        menu.addSeparator()
        menu.addAction(self.go_action)
        menu.exec(position)
        menu.deleteLater()

    def clear(self):
        self.map.select_sector(None)
        self.selected(-1)
