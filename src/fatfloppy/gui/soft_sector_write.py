"""Review the drive, recording and destructive overwrite before spinning up."""

from ..core.filesystem_registry import FilesystemRegistry
from ..core.soft_sector_recording import (
    soft_sector_image_format,
    soft_sector_image_recording,
)
from .floppy_write import FloppyWriteDialog, write_floppy


class SoftSectorWriteDialog(FloppyWriteDialog):
    family = "Soft-Sector"
    image_recording = staticmethod(soft_sector_image_format)
    snapshot = staticmethod(soft_sector_image_recording)

    @staticmethod
    def drive_size(recording):
        return FilesystemRegistry.get_all_formats()[recording].media_sizes[0]

    @classmethod
    def label_and_layout(cls, recording):
        profile = FilesystemRegistry.get_all_formats()[recording]
        geometry = profile.physical_format
        label = f'{cls.drive_size(recording)}" · {geometry.total_bytes // 1024:,} KiB'
        heads = "single-sided" if geometry.heads == 1 else "double-sided"
        return label, f"{geometry.cylinders} cylinders, {heads}, {geometry.rpm} RPM"

    @staticmethod
    def media_hint(_recording):
        return "Use a soft-sectored DD floppy in a 40-track, 48 TPI drive. Double stepping is read-only."

    def _update_access_hint(self):
        self.access_hint.setText(
            "Use an expendable disk. A failed write may leave it partially overwritten."
        )

    @classmethod
    def review_details(cls, _controller, recording):
        _, layout = cls.label_and_layout(recording.profile_name)
        notes = f"{layout}. {cls.media_hint(recording.profile_name)}"
        return notes

    @staticmethod
    def write_disk(driver, data):
        driver.write_soft_sector_disk(data, confirm_overwrite=True)


def write_soft_sector_floppy(window) -> None:
    write_floppy(window, SoftSectorWriteDialog)
