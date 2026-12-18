"""H17 inspection distinguishes capture status from the logical payload address."""

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.h17 import H17ImageDriver

from .h17_fixtures import make_draft


def _open(tmp_path, image):
    path = tmp_path / "inspect.h17disk"
    path.write_bytes(image)
    driver = H17ImageDriver(str(path))
    disk = Disk(driver)
    disk.set_geometry(driver.physical_format)
    return disk


def test_draft_status_excludes_record_length_and_gap(tmp_path):
    raw, offsets = make_draft()
    image = bytearray(raw)
    # First record starts with 0x12, file position, status, length, gap.
    record = image.index(b"\x12\x00\x00\x01\x5e")
    image[record + 2] = 0x20
    disk = _open(tmp_path, image)
    assert disk.driver.get_sector_status(0, 0, 0) == 0x20
    assert disk.driver.get_sector_status(0, 0, 1) == 0
