"""Physical profile selection must account for observed sectors and the disk BPB."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.core.drivers.detectors.greaseweazle_detector import (
    GreaseweazleFormatDetector,
)

from .greaseweazle_media import MemoryDrive


@pytest.mark.parametrize(
    "name",
    [
        "ibm_3.5_1.44m",
        "ibm_3.5_1.68m",
        "ibm_3.5_1.72m",
        "ibm_3.5_720k",
        "ibm_3.5_800k",
        "ibm_5.25_360k",
        "ibm_5.25_1.2m",
    ],
)
def test_real_flux_selects_profile_and_retains_file(monkeypatch, tmp_path, name):
    source = DiskController()
    path = tmp_path / "disk.img"
    assert source.format_disk_media(name, file_path=str(path))
    assert source.write_file("/TEST.TXT", b"preserved")
    source.flush()

    pf = source.known_formats[name].physical_format
    drive = MemoryDrive(monkeypatch, pf, path.read_bytes())
    controller = DiskController()
    assert controller.open_disk(None, "physical", "A", name.split("_")[1])
    detected, bpb, geometry = controller.detect_format()
    assert detected == name
    assert geometry == pf == controller.driver.physical_format
    assert bpb.total_sectors == pf.total_sectors
    assert controller.driver.write_block_reason is None
    assert sum(drive.reads.values()) <= 10
    assert controller.read_file("/TEST.TXT") == b"preserved"
    assert not drive.writes


@pytest.mark.parametrize("mismatch", ["spt", "heads", "ids", "size", "clock", "rpm"])
def test_inconsistent_observations_never_select_or_write(monkeypatch, mismatch):
    profiles = DiskController().known_formats
    profile = profiles["ibm_3.5_720k"]
    pf = profile.physical_format
    drive = MemoryDrive(monkeypatch, pf)
    primary = drive.make_track(0, 0)
    secondary = drive.make_track(0, 1)
    data = bytearray(profile.filesystem_config.to_bytes())
    if mismatch == "spt":
        data[24] = 10
    elif mismatch == "heads":
        data[26] = 1
    elif mismatch == "ids":
        secondary.sectors[-1].idam.r = 1
    elif mismatch == "size":
        secondary.sectors[-1].idam.n = 1
    elif mismatch == "clock":
        primary.clock *= 2
    elif mismatch == "rpm":
        primary.time_per_rev = 60 / 360
    primary.sectors[0].dam.data = data
    driver = gw.GreaseweazleDriver()
    monkeypatch.setattr(driver, "scan_track", lambda _c, h: [primary, secondary][h])
    detector = GreaseweazleFormatDetector(Disk(driver), driver, profiles)
    assert detector.detect()[:2] == (None, None)
    assert driver.write_block_reason
    with pytest.raises(PermissionError):
        driver.write_sector(0, 0, 0, bytes(512))
    assert not drive.writes


def test_unconfirmed_layout_never_triggers_blind_fallback(monkeypatch):
    c = DiskController()
    drive = MemoryDrive(monkeypatch, c.known_formats["ibm_3.5_720k"].physical_format)
    monkeypatch.setattr(
        gw.GreaseweazleDriver,
        "scan_track",
        lambda *_: (_ for _ in ()).throw(OSError("unreadable")),
    )
    monkeypatch.setattr(
        "fatfloppy.core.controller.create_filesystem",
        lambda *_: pytest.fail("unexpected fallback"),
    )
    c.open_disk(None, "physical")
    assert c.filesystem is None and not drive.writes
    assert sum(drive.reads.values()) < 5
    c.close_disk()
