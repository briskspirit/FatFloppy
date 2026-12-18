"""Keep the map cursor independent of the file editor and file selection."""

from fatfloppy.core.sectors import SectorInfo


def describe_address(info: SectorInfo) -> str:
    return (
        f"LBA {info.lba}  ·  C{info.cylinder} H{info.head}  ·  Index {info.index}"
        f"  ·  ID {info.sector_id}  ·  {info.size:,} bytes"
    )


class SectorBrowser:
    def __init__(self, window):
        self.window = window
        self.map = window.disk_map
        self.map.view.sectorSelected.connect(self.selected)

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
