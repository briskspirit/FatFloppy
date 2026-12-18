"""Complete MITS hard-sector frames in physical slot order, without emulator padding."""

import copy
from dataclasses import dataclass
from pathlib import Path

from .physical_format import PhysicalFormat

MITS_FORMATS = {"mits.8": (77, 32), "mits.mini": (35, 16)}
FRAME_SIZE = 137

# Two archived Time Sharing BASIC media use FF fill with a trailing zero
# (TS BASIC 2-0 and TS FILES 2-0). Copy these slots literally only when
# the remaining sectors establish native framing. No file edits on fill.
_FILL = {b"\xff" * 137, b"\xff" * 136 + b"\0"}


def mits_profile(fmt, native):
    from .filesystems.altair_fs import AltairFilesystem
    from .filesystems.formats.cpm_formats import CPM_FORMATS

    if fmt not in MITS_FORMATS:
        raise ValueError("Unknown MITS Altair recording")
    mini = fmt == "mits.mini"
    if native:
        size = "5.25" if mini else "8"
        return AltairFilesystem.get_format_definitions()[f"altair_{size}_dos_basic"]
    return CPM_FORMATS["cpm_5.25_mits_mini_70k" if mini else "cpm_8_mits_dsk_308k"]


def mits_geometry(fmt: str, *, native: bool = True) -> PhysicalFormat:
    """Preserve the image sector order while describing the actual mechanism."""
    pf = copy.deepcopy(mits_profile(fmt, native).physical_format)
    if fmt == "mits.mini":
        pf.rpm = 300
        for track in pf.track_formats:
            track.rate = 125
    return pf


@dataclass(frozen=True)
class MITSRecording:
    """The exact 137 bytes from every slot, including links and checksums."""

    format: str
    data: bytes

    def __post_init__(self):
        if self.format not in MITS_FORMATS:
            raise ValueError("Unknown MITS Altair recording")
        tracks, spt = MITS_FORMATS[self.format]
        if (
            not isinstance(self.data, bytes)
            or len(self.data) != tracks * spt * FRAME_SIZE
        ):
            raise ValueError(
                "Incomplete MITS recording. Expected every 137-byte frame."
            )

    @classmethod
    def from_driver(cls, driver) -> "MITSRecording":
        if not getattr(driver, "image_data", None):
            raise OSError("Incomplete MITS capture. Reopen the disk.")
        recording = cls(driver.mits_format, driver.image_data)
        view = driver.mits_view
        if (
            not view
            or view.image_data != recording.data
            or view.dirty
            or view.modified_sectors
            or view.physical_format != driver.physical_format
            or driver.physical_format
            != mits_geometry(recording.format, native=view.native_framing)
        ):
            raise OSError("MITS recording changed. Reopen the disk.")
        return recording

    def view(self):
        """Use the image decoder for both native DOS and CP/M payload addressing."""
        from .drivers.mits_dsk import MITSDSKDriver

        view = MITSDSKDriver("", image_data=self.data)
        view.dirty = False
        view.set_physical_format(mits_geometry(self.format, native=view.native_framing))
        return view

    @property
    def filler_count(self):
        return sum(
            self.data[pos : pos + FRAME_SIZE] in _FILL
            for pos in range(0, len(self.data), FRAME_SIZE)
        )

    def validate_for_write(self) -> None:
        """Refuse silent repairs, incomplete addressing and arbitrary blank dumps."""
        view = self.view()
        tracks, spt = MITS_FORMATS[self.format]
        for t in range(tracks):
            for slot in range(spt):
                frame = view.read_frame(t, slot)
                if view.native_framing and frame in _FILL:
                    continue
                if view.native_framing:
                    # Native geometry indexes physical slots directly.
                    valid = not view.describe_sector(t, 0, slot).flags
                else:
                    # The Lifeboat BIOS (rTrk676) checks the address at byte
                    # one separately. That byte is outside the data checksum.
                    valid = view._validate_sector_checksum(
                        frame, t, system_tracks=view.system_tracks
                    )
                    if t >= view.system_tracks:
                        valid = valid and frame[1] == slot * 17 % spt
                if not valid or not frame[0] & 128:
                    raise ValueError(
                        f"Invalid MITS frame address or checksum at track {t}, slot {slot}"
                    )

    def save(self, path: Path) -> None:
        from .utils.atomic_io import atomic_write

        atomic_write(str(path), self.data)


def mits_image_format(controller):
    """A raw 128-byte payload dump lacks the bytes needed to record a disk."""
    d = controller.driver
    if (
        not d
        or getattr(d, "driver_type", None) != "MITS_DSK"
        or not getattr(d, "file_path", None)
        or d.dirty
    ):
        return None
    return next(
        (
            fmt
            for fmt, (n, spt) in MITS_FORMATS.items()
            if len(d.image_data) == n * spt * FRAME_SIZE
        ),
        None,
    )


def mits_image_recording(controller) -> MITSRecording:
    fmt = mits_image_format(controller)
    if not fmt:
        raise ValueError("Open a complete MITS DSK image first.")
    # The image driver separates the last 80/96 emulator bytes from full
    # sectors. Those bytes never reach the write head.
    recording = MITSRecording(fmt, bytes(controller.driver.image_data))
    recording.validate_for_write()
    return recording
