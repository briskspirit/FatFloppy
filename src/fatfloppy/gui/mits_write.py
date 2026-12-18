"""Review native Altair DSK frames before writing to hard-sectored media."""

from pathlib import Path

from ..core.mits_recording import mits_image_format, mits_image_recording
from .dialogs import MITS_RECORDINGS, mits_media_hint
from .hard_sector_write import HardSectorWriteDialog, write_hard_sector_floppy


class MITSWriteDialog(HardSectorWriteDialog):
    family = "MITS Altair"
    driver_option = "mits_format"
    recordings = MITS_RECORDINGS
    image_recording = staticmethod(mits_image_format)
    snapshot = staticmethod(mits_image_recording)
    media_hint = staticmethod(mits_media_hint)

    @staticmethod
    def drive_size(recording):
        return "8" if recording == "mits.8" else "5.25"

    @staticmethod
    def recording_bytes(_controller, recording):
        # The filesystem view has 128-byte payloads. The extra nine bytes
        # per sector, including file links and checksums, are also written.
        return len(recording.data)

    @staticmethod
    def review_details(controller, recording):
        size = Path(controller.driver.file_path).stat().st_size
        extra = size - len(recording.data)
        notes = ["All 137 bytes of each sector will be written."]
        if extra:
            notes.append(f"The {extra} trailing emulator bytes stay in the image.")
        filler = recording.filler_count
        if filler:
            notes.append(
                f"Slots with unchecked fill data will be copied as recorded ({filler:,})."
            )
        return " ".join(notes)

    @staticmethod
    def write_disk(driver, data):
        driver.write_mits_disk(data, confirm_overwrite=True)


def write_mits_floppy(window) -> None:
    write_hard_sector_floppy(window, MITSWriteDialog)
