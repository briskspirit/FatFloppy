"""
MITS Altair 5.25" minifloppy CP/M disk (35 tracks x 16 sectors x 137 bytes).

The Altair minifloppy uses the same 137-byte hard-sector framing as the 8"
disk but a smaller geometry (35x16) that the MITS driver previously rejected
(it hardcoded the 77x32 8" geometry and required the 8" file size). The driver
now derives its geometry from the file size and de-frames the mini, and the
detector's config-less CP/M scan infers the layout. Uses a real public-domain
Altair mini CP/M image.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "src"))

from fatfloppy.core.controller import DiskController  # noqa: E402
from fatfloppy.core.filesystems.cpm_fs import CPMFilesystem  # noqa: E402

RES = Path(__file__).parent.parent / "resources" / "mits"

MINI_FILES = {
    "ACOPY.COM",
    "AFORMAT.COM",
    "ASM.COM",
    "COPY.COM",
    "DDT.COM",
    "DUMP.COM",
    "IOBYTE.TXT",
    "LOAD.COM",
    "LS.COM",
    "MOVCPM5.COM",
    "PCGET.COM",
    "PCPUT.COM",
    "PIP.COM",
    "STAT.COM",
    "SYSGEN.COM",
}


def test_mits_mini_cpm_detects_and_reads():
    path = RES / "cpm22at11_mini_5inch.dsk"
    if not path.exists():
        pytest.skip(f"resource missing: {path}")

    controller = DiskController()
    assert controller.open_disk(str(path), disk_type="MITS_DSK"), "failed to open"
    assert isinstance(controller.filesystem, CPMFilesystem), (
        f"not detected as CP/M (got {type(controller.filesystem).__name__})"
    )

    listing = {item["name"] for item in controller.list_directory("/")}
    assert listing == MINI_FILES, f"listing {sorted(listing)} != expected"

    # Content checks pin the de-framing + skew: STAT.COM carries DRI's copyright
    # banner, and IOBYTE.TXT is plain text.
    stat = controller.read_file("/STAT.COM")
    assert stat is not None and b"Copyri" in stat[:32], "STAT.COM looks wrong"
    iobyte = controller.read_file("/IOBYTE.TXT")
    assert iobyte is not None and iobyte.lstrip().startswith(b"CON device"), (
        "IOBYTE.TXT looks wrong"
    )
    for name in listing:
        assert controller.read_file("/" + name) is not None, f"could not read {name}"
    controller.close_disk()


@pytest.mark.parametrize("extended", [False, True])
def test_mini_frame_detection_preserves_system_bytes_and_data_offsets(
    tmp_path, extended
):
    from fatfloppy.core.disk import Disk
    from fatfloppy.core.drivers.mits_dsk import MITSDSKDriver
    from fatfloppy.core.filesystems.formats.cpm_formats import CPM_FORMATS

    geometry = CPM_FORMATS["cpm_5.25_mits_mini_70k"].physical_format
    path = tmp_path / "mini.dsk"
    if extended:
        path.write_bytes((RES / "cpm22at11_mini_5inch.dsk").read_bytes())
    else:
        driver = MITSDSKDriver(str(path))
        driver.initialize_new_image(geometry)
        driver.flush()
    raw = path.read_bytes()
    disk = Disk(MITSDSKDriver(str(path)))
    disk.set_geometry(geometry)
    for track in (1, 2, 3, 4):
        offset = 3 if track < (4 if extended else 2) else 7
        for index in range(16):
            lba = track * 16 + index
            start = lba * 137 + offset
            result = disk.inspect_sector(lba)
            assert not result.info.flags
            assert result.data == raw[start : start + 128]
    replacement = bytes(range(128))
    disk.write_sector(3, 0, 5, replacement)
    disk.flush()
    start = (3 * 16 + 5) * 137 + (3 if extended else 7)
    assert path.read_bytes()[start : start + 128] == replacement
    reopened = Disk(MITSDSKDriver(str(path)))
    reopened.set_geometry(geometry)
    assert reopened.inspect_sector(3 * 16 + 5).data == replacement
    assert not reopened.sector_info(3 * 16 + 5).flags
