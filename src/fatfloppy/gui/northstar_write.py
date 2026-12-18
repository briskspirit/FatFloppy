"""Write a mounted North Star image to a separate, explicitly chosen drive."""

from typing import Optional

from ..core.northstar import NORTHSTAR_FORMATS, is_northstar, northstar_geometry
from .dialogs import NORTHSTAR_RECORDINGS
from .hard_sector_write import HardSectorWriteDialog, write_hard_sector_floppy


def image_recording(controller) -> Optional[str]:
    """Require a complete controller-order IMG, never a size-only match."""
    driver = getattr(controller, "driver", None)
    geometry = getattr(controller, "physical_format", None)
    if (
        getattr(driver, "driver_type", None) != "IMG"
        or not driver.file_path
        or not is_northstar(geometry)
    ):
        return None
    for key, size in NORTHSTAR_FORMATS.items():
        if len(driver.image_data) == size and geometry == northstar_geometry(size):
            return key
    return None


class NorthStarWriteDialog(HardSectorWriteDialog):
    family = "North Star"
    driver_option = "northstar_format"
    recordings = NORTHSTAR_RECORDINGS
    image_recording = staticmethod(image_recording)

    @staticmethod
    def track_pitch(_recording):
        return 48

    @staticmethod
    def snapshot(controller):
        return bytes(controller.driver.image_bytes())

    @staticmethod
    def write_disk(driver, data):
        driver.write_northstar_disk(data, confirm_overwrite=True)


def write_northstar_floppy(window) -> None:
    write_hard_sector_floppy(window, NorthStarWriteDialog)
