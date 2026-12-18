"""The mount's file identity must cover the bytes read by the driver."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.base_driver import DiskIODriver
from fatfloppy.core.drivers.img import IMGImageDriver

from .greaseweazle_media import MemoryDrive


@pytest.mark.parametrize("disk_type", ["auto", "IMG"])
@pytest.mark.parametrize("change", ["replace", "remove"])
def test_open_refuses_stale_buffer_and_retries_cleanly(
    tmp_path, monkeypatch, disk_type, change
):
    path = tmp_path / "shared.img"
    first = DiskController()
    assert first.format_disk_media("ibm_5.25_160k", file_path=str(path))
    original_validate = IMGImageDriver.validate_state_for_opening

    def interleave(reader):
        result = original_validate(reader)
        # The driver has validated its buffer but the mount is not complete.
        if change == "replace":
            assert first.save_file_to_image("/WINNER.TXT", b"other session")
        else:
            path.unlink()
        return result

    second = DiskController()
    with monkeypatch.context() as m:
        m.setattr(IMGImageDriver, "validate_state_for_opening", interleave)
        assert not second.open_disk(str(path), disk_type)
    assert second.driver is None and second.disk is None and second.filesystem is None
    first.close_disk()
    second.close_disk()
    if change == "remove":
        assert not path.exists()
        return

    assert second.open_disk(str(path), disk_type)
    assert second.save_file_to_image("/NEW.TXT", b"my session")
    second.close_disk()
    assert first.open_disk(str(path))
    assert first.read_file("/WINNER.TXT") == b"other session"
    assert first.read_file("/NEW.TXT") == b"my session"
    first.close_disk()


def test_device_name_is_never_checked_as_an_image_path(monkeypatch):
    c = DiskController()
    profile = c.known_formats["ibm_3.5_720k"]
    drive = MemoryDrive(monkeypatch, profile.physical_format)
    monkeypatch.setattr(
        DiskIODriver,
        "_version",
        staticmethod(lambda _: pytest.fail("unexpected image stat on a device")),
    )
    assert c.open_disk("COM3", "physical", format_info={"format_name": profile.name})
    assert c.driver.read_only and not drive.writes
    c.close_disk()
