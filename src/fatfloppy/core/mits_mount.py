"""Filesystem identification for captured MITS Altair hard-sector disks."""

from .mits_cpm import bios_mits_config
from .mits_recording import FRAME_SIZE, MITS_FORMATS, MITSRecording, mits_profile


def is_mits_drive(driver) -> bool:
    return (
        getattr(driver, "driver_category", None) == "physical"
        and getattr(driver, "mits_format", None) in MITS_FORMATS
    )


def detect_mits_capture(disk, driver):
    """Expose the same native or CP/M sectors as the corresponding DSK."""
    from .filesystems.altair_fs import AltairFilesystem
    from .filesystems.cpm_fs import CPMFilesystem

    recording = MITSRecording.from_driver(driver)
    geometry = driver.physical_format
    disk.set_geometry(geometry)
    profile = mits_profile(recording.format, driver.native_framing)
    fs_type = AltairFilesystem if driver.native_framing else CPMFilesystem
    config = bios_mits_config(disk, profile) or profile.filesystem_config
    filesystem = fs_type(disk, config=config)
    config = None
    if filesystem.get_validity_score() >= filesystem.validity_threshold:
        config = filesystem.get_specific_config()
    # Keep the mechanism's measured rate and speed even for named profiles.
    return None, config, geometry


def can_write_mits(driver, filesystem) -> bool:
    if (
        not is_mits_drive(driver)
        or not filesystem
        or filesystem.disk.driver is not driver
        or filesystem.disk.physical_format != driver.physical_format
    ):
        return False
    try:
        return valid_mits_catalog(MITSRecording.from_driver(driver), filesystem)
    except (ValueError, OSError):
        return False


def valid_mits_catalog(recording: MITSRecording, filesystem) -> bool:
    """A file edit also requires all unused slots and allocation metadata."""
    from .filesystems.altair_fs import AltairFilesystem

    recording.validate_for_write()
    return (
        isinstance(filesystem, AltairFilesystem)
        and filesystem.disk.driver.native_framing
        and not filesystem.write_block_reason
    )


def validate_mits_edit(
    original: MITSRecording, edited: MITSRecording, filesystem
) -> None:
    """Check the independently reopened catalog before any physical write."""
    if edited.format != original.format or not valid_mits_catalog(edited, filesystem):
        raise OSError("Could not validate the edited Altair allocation map")
    driver = filesystem.disk.driver
    reserved = driver.system_tracks * MITS_FORMATS[original.format][1] * FRAME_SIZE
    if edited.data[:reserved] != original.data[:reserved]:
        raise OSError("Altair system tracks changed during editing")
