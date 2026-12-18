"""CP/M stored-record spans across users, packed extents and sector sizes."""

from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.img import IMGImageDriver
from fatfloppy.core.filesystems.cpm_fs import CPMDiskParameterBlock, CPMFilesystem
from fatfloppy.core.ownership import FileSpan
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat


@pytest.fixture
def controller():
    disk = DiskController()
    yield disk
    disk.close_disk()


def assert_stored_bytes(controller, path):
    spans = list(controller.filesystem.iter_file_spans(path))
    recovered = bytearray()
    for span in spans:
        if span.role == "slack":
            assert span.file_offset is None
            continue
        assert span.role == "data"
        assert len(recovered) == span.file_offset
        sector = controller.disk.inspect_sector(span.lba).data
        start = span.sector_offset
        assert start + span.length <= len(sector)
        recovered.extend(sector[start : start + span.length])
    assert recovered == controller.read_stored_file(path)
    return spans


@pytest.mark.parametrize(
    "profile,first_lbas",
    [
        ("cpm_5.25_mits_mini_70k", [65, 67]),  # software skew
        ("cpm_5.25_100k", [38]),  # hardware interleave belongs to the driver
        ("cpm_8_sssd_250k_interleave6", [68, 69]),
        ("cpm_8_ssdd_imsai_mixed", [60]),  # track 0 uses half-sized sectors
    ],
)
def test_cp_m_paths_preserve_user_and_record_padding(
    controller, tmp_path, profile, first_lbas
):
    image = tmp_path / "disk.img"
    assert controller.format_disk_media(profile, file_path=str(image))
    assert controller.write_file("/U5:SAME.BIN", b"A" * 129)
    # Additional physical extents, distinct record payloads and a final SUB pad.
    payload = b"".join(bytes([n]) * 128 for n in range(193)) + b"end"
    assert controller.write_file("/U2:SAME.BIN", payload)
    assert controller.write_file("/EMPTY.BIN", b"")
    before = image.read_bytes()
    small = assert_stored_bytes(controller, "/U5:SAME.BIN")
    assert [s.lba for s in small if s.role == "data"] == first_lbas
    large = assert_stored_bytes(controller, "/u2:same.bin")
    assert {s.lba for s in large}.isdisjoint(s.lba for s in small)
    assert controller.read_stored_file("/SAME.BIN") == payload + b"\x1a" * 125
    assert assert_stored_bytes(controller, "/SAME.BIN") == large
    assert assert_stored_bytes(controller, "/EMPTY.BIN") == []
    assert image.read_bytes() == before


def test_packed_zenith_extents_clip_the_last_sector(controller):
    image = Path(__file__).parents[1] / "resources/cpm_extra/cpm85_z100.imd"
    assert controller.open_disk(str(image))
    spans = assert_stored_bytes(controller, "/U0:FORMAT.ASM")
    # The raw directory lists blocks 64..99 after 8192 reserved bytes,
    # with two full 32 KiB extents followed by 49 records.
    assert spans[0] == FileSpan(272, 0, 512, 0)
    assert spans[140] == FileSpan(412, 0, 128, 71680)
    assert spans[141] == FileSpan(412, 128, 384, None, "slack")
    assert spans[-1] == FileSpan(415, 0, 512, None, "slack")


def test_allocation_block_may_share_a_sector_with_the_directory(tmp_path):
    geometry = PhysicalFormat(
        30,
        1,
        300,
        False,
        2048,
        [TrackFormat(0, 29, 0, 0, 4, "FM", 250, bytes_per_sector=2048)],
    )
    dpb = CPMDiskParameterBlock(
        spt=64,
        bsh=3,
        blm=7,
        exm=0,
        dsm=231,
        drm=31,
        off=1,
        al0=0x80,
    )
    raw = bytearray(geometry.total_bytes)
    raw[8192:9216] = b"\xe5" * 1024
    entry = bytearray(32)
    entry[1:12] = b"TEST    TXT"
    entry[15] = entry[16] = 1
    raw[8192:8224] = entry
    raw[9216:9344] = b"Z" * 128
    image = tmp_path / "shared.img"
    image.write_bytes(raw)
    disk = Disk(IMGImageDriver(str(image)))
    disk.set_geometry(geometry)
    fs = CPMFilesystem(disk, dpb)
    assert list(fs.iter_file_spans("/U0:TEST.TXT")) == [
        FileSpan(4, 1024, 128, 0),
        FileSpan(4, 1152, 896, None, "slack"),
    ]
    assert disk.inspect_sector(4).data[1024:1152] == fs.read_file("/TEST.TXT")


@pytest.mark.parametrize("fault", ["gap", "pointer", "out_of_range", "sector_size"])
def test_inconsistent_extent_has_no_invented_offsets(
    controller, tmp_path, fault, monkeypatch
):
    image = tmp_path / "damaged.img"
    assert controller.format_disk_media("cpm_5.25_100k", file_path=str(image))
    assert controller.write_file("/FILE.BIN", b"A" * 4096)
    fs = controller.filesystem
    entry = fs.list_directory("/")[0].extra_data[0]
    if fault == "gap":
        entry.ex = 1
    elif fault == "pointer":
        entry.blks[0] = 0
    elif fault == "sector_size":
        # A track descriptor can change after the initial DPB validation.
        monkeypatch.setattr(
            controller.physical_format.track_formats[0], "bytes_per_sector", 300
        )
    else:
        entry.blks[0] = fs.dpb.dsm + 1
    with pytest.raises(OSError, match="CP/M"):
        list(fs.iter_file_spans("/FILE.BIN"))
