"""Keep the map cursor independent of the file editor and file selection."""

from PyQt6.QtWidgets import QDialog

from fatfloppy.core.sectors import SectorInfo

from .sector_address import SectorAddressDialog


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
        self.go_action.setShortcut("Ctrl+G")
        self.go_action.setIconText("Go to…")
        self.go_action.setToolTip("Go to a sector by LBA or logical position")
        self.go_action.triggered.connect(self.go_to_sector)
        toolbar.addAction(self.go_action)
        toolbar.addSeparator()
        self.zoom_actions = []
        for label, hint, callback in (
            ("−", "Zoom out", self.map.view.zoom_out),
            ("+", "Zoom in", self.map.view.zoom_in),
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

        for action in self.zoom_actions:
            action.setEnabled(self.go_action.isEnabled())

    def go_to_sector(self):
        dialog = SectorAddressDialog(self.disk, self.map.selected_lba or 0, self.window)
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
        return controller.disk if controller else None

    def selected(self, lba: int):
        if lba < 0 or not self.disk:
            self.window.statusBar().clearMessage()
            return
        info = self.disk.sector_info(lba)
        self.window.statusBar().showMessage(
            f"{describe_address(info)}  ·  {info.status}"
        )

    def clear(self):
        self.map.select_sector(None)
        self.selected(-1)
