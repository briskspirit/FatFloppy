"""Forty-track media read at twice the seek pitch on 5.25-inch drives."""

from unittest.mock import Mock

import pytest

from fatfloppy.core.driver_factory import DriverFactory
from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.core.filesystem_registry import FilesystemRegistry

from .greaseweazle_media import MemoryDrive


def double_step_driver():
    return DriverFactory.create("physical", None, drive_size="5.25", double_step=True)


@pytest.mark.parametrize("rpm", [300, 360])
def test_scan_and_fixed_decoder_keep_recorded_addresses(monkeypatch, rpm):
    pf = FilesystemRegistry.get_all_formats()["ibm_5.25_360k"].physical_format
    drive = MemoryDrive(monkeypatch, pf)
    # Present track 39 on physical cylinder 78 at the drive's spindle speed.
    for c, h in ((0, 0), (39, 1)):
        track = drive.make_track(c, h)
        track.time_per_rev = 60 / rpm
        drive.install(track)
    drive.flux[78, 1] = drive.flux.pop((39, 1))
    driver = double_step_driver()
    driver.set_physical_format(pf)
    scan = driver.scan_track(39, 1)
    assert driver.measured_rpm == rpm
    assert gw.ScannedLayout.from_track(scan, 39, 1).matches(pf, 39, 1)
    assert driver.read_sector(39, 1, 8) == bytes([9]) * 512
    assert drive.reads == {(0, 0): 1, (78, 1): 2}
    assert not drive.writes


def test_double_step_blocks_all_write_paths(monkeypatch):
    connect = Mock(side_effect=AssertionError("hardware forbidden"))
    monkeypatch.setattr(gw.util, "usb_open", connect)
    driver = double_step_driver()
    driver.read_only = False
    assert driver.read_only and not driver.supports_in_place_formatting
    with pytest.raises(PermissionError):
        driver.write_sector(0, 0, 0, bytes(512))
    with pytest.raises(PermissionError), driver.formatting():
        pytest.fail("double-step formatting must not be allowed")
    driver.dirty_tracks.add((0, 0))
    with pytest.raises(PermissionError):
        driver.flush()
    connect.assert_not_called()


def test_double_step_limits_before_seek(monkeypatch):
    connect = Mock(side_effect=AssertionError("hardware forbidden"))
    monkeypatch.setattr(gw.util, "usb_open", connect)
    with pytest.raises(ValueError, match="5.25"):
        gw.GreaseweazleDriver(drive_size="3.5", double_step=True)
    driver = double_step_driver()
    profiles = FilesystemRegistry.get_all_formats()
    for name in ("ibm_5.25_1.2m", "dec_rainbow_400k"):
        assert not driver.prepare_for_format_application({"format_name": name})[0]
        with pytest.raises(ValueError, match="40 cylinders"):
            driver.set_physical_format(profiles[name].physical_format)
    with pytest.raises(ValueError, match="cylinder"):
        driver.scan_track(40, 0)
    connect.assert_not_called()
