"""Review the drive, recording and destructive overwrite before spinning up."""

from ..core.filesystem_registry import FilesystemRegistry
from ..core.soft_sector_recording import (
    DDAM,
    soft_sector_image_format,
    soft_sector_image_recording,
)
from .floppy_write import FloppyWriteDialog, write_floppy


class SoftSectorWriteDialog(FloppyWriteDialog):
    family = "Soft-Sector"
    image_recording = staticmethod(soft_sector_image_format)
    snapshot = staticmethod(soft_sector_image_recording)

    def __init__(self, recording, parent):
        super().__init__(recording, parent)
        profile = FilesystemRegistry.get_all_formats()[recording]
        geometry = profile.physical_format
        label, layout = self.label_and_layout(recording)
        self.format_combo.setItemText(
            self.format_combo.currentIndex(),
            f"{profile.get_filesystem_type()} · {label}",
        )
        self.format_combo.setToolTip(recording)
        self.recording_hint.setText(f"{layout}. {self.media_hint(recording)}")
        self.double_step.hide()
        if self.drive_size(recording) == "5.25":
            # A matching spindle speed cannot confirm physical track spacing.
            pitch = 48 if geometry.cylinders == 40 else 96
            self.allow_writes.setText(
                f"Overwrite the floppy in my {geometry.cylinders}-track, {pitch} TPI drive"
            )
        elif geometry.cylinders > 80:
            self.allow_writes.setText(
                f"Allow overwrite on a drive that can reach cylinder {geometry.cylinders - 1}"
            )
        self.adjustSize()

    @staticmethod
    def drive_size(recording):
        return FilesystemRegistry.get_all_formats()[recording].media_sizes[0]

    @classmethod
    def label_and_layout(cls, recording):
        profile = FilesystemRegistry.get_all_formats()[recording]
        geometry = profile.physical_format
        label = f'{cls.drive_size(recording)}" · {geometry.total_bytes // 1024:,} KiB'
        heads = "single-sided" if geometry.heads == 1 else "double-sided"
        modes = " + ".join(dict.fromkeys(t.encoding for t in geometry.track_formats))
        return (
            label,
            f"{geometry.cylinders} cylinders, {heads}, {modes}, {geometry.rpm} RPM",
        )

    @classmethod
    def media_hint(cls, recording):
        size = cls.drive_size(recording)
        geometry = FilesystemRegistry.get_all_formats()[recording].physical_format
        if size == "8":
            return "Use soft-sectored media and confirm the 8-inch adapter's density and write-current wiring."
        if size == "5.25":
            if geometry.cylinders == 40:
                return "Use a soft-sectored DD floppy in a 40-track, 48 TPI drive. Double stepping is read-only."
            density = "HD" if geometry.rpm == 360 else "DD"
            return f"Use a soft-sectored {density} floppy in an 80-track, 96 TPI drive."
        if geometry.cylinders > 80:
            return "This extended HD layout goes beyond 80 cylinders. Confirm the drive's travel limit first."
        rate = geometry.track_formats[0].rate
        density = {250: "DD", 500: "HD", 1000: "ED"}[rate]
        return f"Use a {density} floppy and a drive that supports {density} at {rate} kbit/s."

    def _update_access_hint(self):
        self.access_hint.setText(
            "Use an expendable disk. A failed write may leave it partially overwritten."
        )

    @classmethod
    def review_details(cls, controller, recording):
        _, layout = cls.label_and_layout(recording.profile_name)
        notes = [
            f"{recording.profile_name} · {layout}. {cls.media_hint(recording.profile_name)}"
        ]
        if recording.early_dos:
            notes.append(
                "Early DOS image without a BIOS parameter block. The original boot sector will be copied unchanged using your selected profile."
            )
        if controller.driver.driver_type in {"IMD", "TD0"}:
            deleted = sum(t.marks.count(DDAM) for t in recording.tracks)
            notes.append(
                f"Recreate {recording.physical_format.total_sectors:,} sectors with standard track gaps. Preserve {deleted:,} deleted data marks."
            )
        return "\n".join(notes)

    @staticmethod
    def write_disk(driver, data):
        driver.write_soft_sector_disk(data, confirm_overwrite=True)


def write_soft_sector_floppy(window) -> None:
    write_floppy(window, SoftSectorWriteDialog)
