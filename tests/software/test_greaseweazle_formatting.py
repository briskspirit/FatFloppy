"""Replacing old track layouts requires an explicit, bounded format operation."""

import pytest

from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.core.filesystem_registry import FilesystemRegistry

from .greaseweazle_media import MemoryDrive
from .physical_backend import make_driver


def test_only_scoped_full_track_format_can_replace_other_geometry(monkeypatch):
    profiles = FilesystemRegistry.get_all_formats()
    drive = MemoryDrive(monkeypatch, profiles["ibm_3.5_800k"].physical_format)
    driver = gw.GreaseweazleDriver()
    driver.set_physical_format(profiles["ibm_3.5_720k"].physical_format)
    driver.initialize()
    driver.verify_writes = False
    driver.write_block_reason = "unrecognized layout"
    with driver.formatting():
        for i in range(9):
            driver.write_sector(0, 0, i, bytes([i]) * 512)
        driver.flush()
    assert drive.writes[0, 0] == 1
    assert drive.reads[0, 0] == 2  # RPM measurement and mandatory verification
    assert not driver.dirty
    with pytest.raises(PermissionError, match="unrecognized"):
        driver.write_sector(0, 0, 0, bytes(512))


def test_format_cannot_write_filler_or_bypass_preread_on_partial_track(monkeypatch):
    driver = make_driver(monkeypatch)
    driver.usb.read_track.side_effect = OSError("blank track")
    with pytest.raises(OSError, match="blank track"), driver.formatting():
        driver.write_sector(0, 0, 0, bytes(128))
        driver.flush()
    driver.usb.write_track.assert_not_called()
    assert driver.dirty
    with pytest.raises(OSError, match="pending"), driver.formatting():
        pytest.fail("pending changes must stay separate")


def test_format_cannot_override_read_only(monkeypatch):
    driver = make_driver(monkeypatch)
    driver.read_only = True
    with pytest.raises(PermissionError, match="read-only"), driver.formatting():
        pytest.fail("the lock must remain in force")
    driver.usb.write_track.assert_not_called()
