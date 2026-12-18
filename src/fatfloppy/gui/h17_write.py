"""Review the source of Heathkit sector headers before writing a floppy."""

from ..core import h17_recording
from .dialogs import H17_RECORDINGS
from .hard_sector_write import HardSectorWriteDialog, write_hard_sector_floppy


class H17WriteDialog(HardSectorWriteDialog):
    family = "Heathkit H17"
    driver_option = "h17_format"
    recordings = H17_RECORDINGS

    @staticmethod
    def track_pitch(recording):
        tracks, _ = h17_recording.H17_FORMATS[recording]
        return 96 if tracks == 80 else 48

    @staticmethod
    def image_recording(controller):
        return h17_recording.h17_image_format(controller)

    @staticmethod
    def snapshot(controller):
        return h17_recording.h17_image_recording(controller)

    @staticmethod
    def review_details(controller, recording):
        if getattr(controller.driver, "has_recorded_headers", False):
            return "The recorded sector order, track numbers and volume numbers will be preserved."

        _, heads = h17_recording.H17_FORMATS[recording.format]
        generated = "FatFloppy will generate sector headers in ID order 0–9. "
        if heads == 2:
            generated += (
                "Even track numbers go on the bottom side, odd numbers on the top. "
            )
        else:
            generated += "The track number matches the cylinder number. "
        if getattr(controller.filesystem, "filesystem_type", None) == "HDOS":
            volume = recording.volumes[10]
            return generated + (
                f"Track 0 (the first 10 sectors) uses volume 0. Other tracks use HDOS volume {volume}."
            )
        return generated + "All sectors use CP/M volume 0."

    @staticmethod
    def write_disk(driver, data):
        driver.write_h17_disk(data, confirm_overwrite=True)


def write_h17_floppy(window) -> None:
    write_hard_sector_floppy(window, H17WriteDialog)
