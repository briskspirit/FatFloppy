"""Mount complete North Star captures using the same checks as NSI files."""

from .northstar import NORTHSTAR_FORMATS, northstar_geometry


def is_northstar_drive(driver) -> bool:
    return (
        getattr(driver, "driver_category", None) == "physical"
        and getattr(driver, "northstar_format", None) in NORTHSTAR_FORMATS
    )


def _complete_capture(driver) -> bool:
    if not is_northstar_drive(driver):
        return False
    size = NORTHSTAR_FORMATS[driver.northstar_format]
    return len(
        driver.image_data
    ) == size and driver.physical_format == northstar_geometry(size)


def capture_bytes(driver) -> bytes:
    """Require the complete recording selected at open, including its side count."""
    if not _complete_capture(driver):
        raise OSError("Incomplete North Star capture. Reopen the disk.")
    return bytes(driver.image_data)


def detect_capture(driver, profiles):
    """Probe the captured bytes without applying image probe geometries to a drive."""
    from .disk import Disk
    from .drivers.detectors.img_detector import IMGFormatDetector
    from .drivers.img import IMGImageDriver

    mirror = IMGImageDriver("capture.nsi", image_data=capture_bytes(driver))
    disk = Disk(mirror)
    disk.set_geometry(driver.physical_format)
    detector = IMGFormatDetector(disk, mirror, profiles)
    name, config, geometry = detector.detect()
    if (
        name in profiles
        and geometry == driver.physical_format
        and profiles[name].get_filesystem_type() in ("CPM", "NSDOS")
        and not getattr(mirror, "layout_candidates", ())
    ):
        return name, config, geometry
    # A fully readable disk need not contain either supported filesystem.
    # Keep its hardware geometry for inspection and exact sector export.
    return None, None, driver.physical_format


def can_write_northstar(driver, filesystem) -> bool:
    """Check the final filesystem separately from the drive's write opt-in."""
    return (
        _complete_capture(driver)
        and getattr(filesystem, "filesystem_type", None) in ("CPM", "NSDOS")
        and filesystem.disk.driver is driver
        and filesystem.disk.physical_format == driver.physical_format
        and filesystem.read_only is False
    )
