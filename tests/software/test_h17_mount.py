"""Physical H17 filesystem evidence and controller operations."""

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.h17 import H17ImageDriver
from fatfloppy.core.filesystems.hdos_fs import HDOSFilesystem
from fatfloppy.core.h17_mount import (
    can_write_h17,
    confirmed_cpm,
    confirmed_hdos,
    detect_h17_capture,
)
from fatfloppy.core.h17_recording import H17Recording, h17_geometry
from fatfloppy.core.sectors import SectorMetadata

_RESOURCES = Path(__file__).parents[1] / "resources"
_HDOS = _RESOURCES / "HDOS" / "HDOS_2-0_TEST.h17disk"
_CPM = _RESOURCES / "cpm_h17" / "cpm22_h17_disk_1.h17disk"
_CPM_I = _RESOURCES / "cpm_h17" / "cpm22_h17_disk_i.h17disk"


def _payload(controller):
    return b"".join(
        controller.disk.inspect_sector(i).data
        for i in range(controller.physical_format.total_sectors)
    )


@pytest.mark.parametrize("source", [_CPM, _CPM_I])
def test_stock_h17_bios_confirms_cpm_skew_and_allocation(source, tmp_path):
    path = tmp_path / source.name
    path.write_bytes(source.read_bytes())
    c = DiskController()
    try:
        assert c.open_disk(str(path))
        data = _payload(c)
        assert confirmed_cpm(data, c.physical_format)
        assert not confirmed_hdos(data, c.physical_format)
        assert c.filesystem.dpb.skew == 4 and c.filesystem.dpb.cks == 16
        assert not c.filesystem.inferred_layouts and not c.write_block_reason
        prior = c.read_stored_file("/BIOS.SYS")
        assert prior
        # One stock distribution uses every available allocation block.
        assert c.delete_item("/ASM.COM")
        assert c.import_file("/", "NEW.TXT", b"x" * 128)
        assert c.open_disk(str(path))
        assert _payload(c)[:7680] == data[:7680]
        assert c.read_stored_file("/BIOS.SYS") == prior
        assert c.read_stored_file("/NEW.TXT") == b"x" * 128
    finally:
        c.close_disk()


def test_broken_translation_and_user_file_copy_cannot_confirm_bios(tmp_path):
    path = tmp_path / _CPM.name
    path.write_bytes(_CPM.read_bytes())
    c = DiskController()
    try:
        assert c.open_disk(str(path))
        # Offset 6908 begins the translation in this stock disk's boot area.
        # Other copies of the same DPB and translation remain in its files.
        sector = bytearray(c.driver.read_sector(2, 0, 6))
        sector[6908 % 256] ^= 1
        c.driver.write_sector(2, 0, 6, bytes(sector))
        c.flush()
        assert c.open_disk(str(path))
        assert not confirmed_cpm(_payload(c), c.physical_format)
        assert len(c.filesystem.inferred_layouts) > 1 and c.write_block_reason
    finally:
        c.close_disk()


def test_hdos_label_confirms_recording_even_for_volume_zero():
    c = DiskController()
    try:
        assert c.open_disk(str(_HDOS))
        data = bytearray(_payload(c))
        assert data[9 * 256] == 0
        assert confirmed_hdos(data, c.physical_format)
        assert not confirmed_cpm(data, c.physical_format)
        for offset in (7, 10, 12, 14, 16, 79):
            bad = data.copy()
            bad[9 * 256 + offset] ^= 1
            assert not confirmed_hdos(bad, c.physical_format)
    finally:
        c.close_disk()


def _recording(source):
    return H17Recording.from_driver(H17ImageDriver(str(source)))


def _double_sided(tmp_path, tracks):
    profile = "hdos_5.25_200k_dssd" if tracks == 40 else "hdos_5.25_400k_dssd"
    base = tmp_path / "base.img"
    c = DiskController()
    assert c.format_disk_media(profile, file_path=str(base))
    assert c.write_file("/KEEP.TXT", b"preserve")
    c.close_disk()
    data = bytearray(base.read_bytes())
    # Complete the HDOS 3.02 geometry fields omitted by the image formatter.
    struct.pack_into(
        "<BHHHB",
        data,
        9 * 256 + 9,
        0x30,
        10,
        tracks * 20,
        256,
        1 if tracks == 40 else 3,
    )
    data[9 * 256 + 79] = 10
    return H17Recording(
        f"h17.{tracks}.ds",
        bytes(data),
        bytes(20) + b"\x01" * (tracks * 20 - 20),
        bytes(range(10)) * (tracks * 2),
        bytes(i // 20 for i in range(tracks * 20)),
    )


@pytest.mark.parametrize("tracks", [40, 80])
def test_h17_hdos_detects_both_sides_of_image_and_capture(tmp_path, tracks):
    recording = _double_sided(tmp_path, tracks)
    path = tmp_path / "two.h17disk"
    recording.save(path)
    c = DiskController()
    assert c.open_disk(str(path))
    assert c.filesystem.filesystem_type == "HDOS"
    assert c.read_file("/KEEP.TXT").startswith(b"preserve")
    c.close_disk()

    geometry = h17_geometry(recording.format)

    def read(cylinder, head, sector):
        pos = ((2 * cylinder + head) * 10 + sector) * 256
        return recording.data[pos : pos + 256]

    drive = SimpleNamespace(
        driver_category="physical",
        h17_format=recording.format,
        physical_format=geometry,
        image_data=recording.data,
        h17_order=recording.order,
        h17_tracks=recording.tracks,
        h17_volumes=recording.volumes,
        get_recorded_sector_size=lambda *_: 256,
        describe_sector=lambda _c, _h, s: SectorMetadata(s),
        read_sector=read,
    )
    disk = Disk(drive)
    _, config, detected = detect_h17_capture(disk, drive)
    assert detected == geometry
    filesystem = HDOSFilesystem(disk, config)
    assert can_write_h17(drive, filesystem)
    assert filesystem.read_file("/KEEP.TXT").startswith(b"preserve")
    drive.h17_volumes = bytes(len(recording.volumes))
    assert not can_write_h17(drive, filesystem)
