"""Filesystem identification for captured MITS Altair hard-sector disks."""

from .mits_recording import MITS_FORMATS, MITSRecording, mits_profile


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
    filesystem = fs_type(disk, config=profile.filesystem_config)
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
        recording = MITSRecording.from_driver(driver)
        recording.validate_for_write()
        if driver.native_framing:
            return (
                filesystem.filesystem_type == "ALTAIR"
                and not filesystem.write_block_reason
            )
        return False
    except (ValueError, OSError):
        return False
