"""Hard-sector controller and filesystem safety on full MITS frame captures."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.image_verification import inventory
from fatfloppy.core.mits_recording import (
    MITSRecording,
    mits_image_recording,
    mits_profile,
)

from .test_altair_fs import AltairDisk

RESOURCES = Path(__file__).parents[1] / "resources/mits"
MINI = "cpm22at11_mini_5inch.dsk"
LIFE = "lifeboat_cpm22_8inch.dsk"


@pytest.fixture
def mount(monkeypatch):
    """Use exactly the driver's normal capture installer without a USB connection."""
    controller = DiskController()

    def open_capture(recording, *, writable=False):
        def initialize(driver):
            if driver.initialized:
                return
            driver.initialized = True
            driver.usb = SimpleNamespace(major=1, minor=6)
            driver.install_mits_capture(recording)
            driver.measured_rpm = driver.physical_format.rpm
            driver.write_block_reason = "Unverified MITS filesystem"

        monkeypatch.setattr(GreaseweazleDriver, "initialize", initialize)
        assert controller.open_disk(
            "test",
            "physical",
            drive_size="5.25" if recording.format == "mits.mini" else "8",
            mits_format=recording.format,
            allow_physical_writes=writable,
        ), controller.last_open_error
        return controller

    yield open_capture
    controller.close_disk()


@pytest.mark.parametrize("name", [LIFE, MINI, "synthetic_altair_mini.dsk"])
def test_physical_mits_matches_disk_image_and_preserves_every_frame(
    mount, name, tmp_path
):
    reference = DiskController()
    try:
        assert reference.open_disk(str(RESOURCES / name))
        recording = mits_image_recording(reference)
        c = mount(recording)
        assert c.write_block_reason
        assert c.filesystem and c.filesystem.disk.driver is c.driver
        assert inventory(c.filesystem) == inventory(reference.filesystem)
        for lba in range(reference.physical_format.total_sectors):
            assert (
                reference.disk.inspect_sector(lba).data
                == c.disk.inspect_sector(lba).data
            )
        with pytest.raises(PermissionError):
            c.write_file("/TEST", b"forbidden")
        with pytest.raises(ValueError, match="override"):
            c.set_format(mits_profile(recording.format, c.driver.native_framing))
        with pytest.raises(ValueError, match="override"):
            c.set_geometry(replace(c.physical_format, rpm=123))
        target = tmp_path / "capture.dsk"
        with pytest.raises(ValueError, match="dsk"):
            c.export_disk(str(target), "IMG")
        assert c.export_disk(str(target), "MITS_DSK")
        assert c.driver.driver_type == "MITS_DSK"
        assert target.read_bytes() == recording.data
        assert inventory(c.filesystem) == inventory(reference.filesystem)
    finally:
        reference.close_disk()


@pytest.mark.parametrize("mini", [True, False])
def test_bad_native_slot_is_inspectable_and_copied_literally(mount, mini, tmp_path):
    disk = AltairDisk(mini)
    lba = 7 * disk.spt + 1
    disk.raw[137 * lba + 4] ^= 1
    original = MITSRecording("mits.mini" if mini else "mits.8", bytes(disk.raw))
    c = mount(original, writable=True)
    assert c.write_block_reason
    assert c.disk.inspect_sector(lba).info.flags
    target = tmp_path / "save.dsk"
    target.write_bytes(b"old")
    assert not c.export_disk(str(target), "MITS_DSK", is_cancelled=lambda: True)
    assert target.read_bytes() == b"old"
    assert c.export_disk(str(target), "MITS_DSK")
    assert target.read_bytes() == original.data
    assert c.disk.inspect_sector(lba).info.flags


def test_options_reject_mixed_recordings_and_profiles():
    c = DiskController()
    for extra in (
        {"h17_format": "h17.40.ss"},
        {"northstar_format": "northstar.fm.ss"},
        {"format_info": {"name": "bogus"}},
    ):
        assert not c.open_disk(
            "test", "physical", drive_size="5.25", mits_format="mits.mini", **extra
        )
        assert "hard-sector recording" in c.last_open_error
