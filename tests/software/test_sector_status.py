"""Driver evidence for the sector inspector must not trigger media reads."""

from unittest.mock import Mock

import pytest

from fatfloppy.core.apollo_wbak import IMAGE_SIZE
from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers import greaseweazle as gw
from fatfloppy.core.drivers.apollo_floppy import ApolloFloppyDriver
from fatfloppy.core.drivers.cbm_image import CBMImageDriver
from fatfloppy.core.drivers.img import IMGImageDriver
from fatfloppy.core.drivers.mits_dsk import MITSDSKDriver
from fatfloppy.core.filesystems.formats.cpm_formats import CPM_FORMATS
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat


@pytest.mark.parametrize("code", [None, 0x00, 0x01, 0x05, 0xFF])
def test_cbm_error_byte_preserves_captured_data_across_zone_boundary(code):
    # D64 track 18 starts after 17 tracks of 21 sectors, then has 19.
    lba = 17 * 21 + 18
    raw = bytearray(683 * 256)
    raw[lba * 256] = 0xAD
    if code is not None:
        raw.extend(b"\x01" * 683)
        raw[683 * 256 + lba] = code
    driver = CBMImageDriver("unused.d64", image_data=raw)
    disk = Disk(driver)
    disk.set_geometry(driver.physical_format)
    result = disk.inspect_sector(lba)
    assert (result.info.cylinder, result.info.sector_id) == (17, 18)
    assert result.data == b"\xad" + bytes(255)
    assert result.info.flags == ({"damaged"} if code not in (None, 0, 1) else set())
    if code is not None:
        assert f"0x{code:02X}" in result.info.detail
    assert not disk.sector_info(lba + 1).flags


@pytest.mark.parametrize(
    "profile,track,index,slot",
    [
        ("cpm_8_mits_dsk_308k", 0, 16, 1),
        ("cpm_8_mits_dsk_308k", 6, 16, 17),
        ("cpm_5.25_mits_mini_70k", 1, 1, 1),
        ("cpm_5.25_mits_mini_70k", 3, 1, 1),
    ],
)
def test_mits_checksum_uses_selected_frame_and_respects_pending_writes(
    tmp_path, profile, track, index, slot
):
    geometry = CPM_FORMATS[profile].physical_format
    driver = MITSDSKDriver(str(tmp_path / "blank.dsk"))
    driver.initialize_new_image(geometry)
    disk = Disk(driver)
    disk.set_geometry(geometry)
    lba = geometry.sector_lba(track, 0, index)
    assert not disk.sector_info(lba).flags
    assert not driver.sector_cache
    # Byte 20 is in the payload for either kind of 137-byte frame.
    offset = (track * geometry.get_sectors_per_track(track, 0) + slot) * 137
    driver.image_data[offset + 20] ^= 1
    info = disk.sector_info(lba)
    assert info.sector_id == slot + 1
    assert info.flags == {"damaged"} and "checksum" in info.detail
    assert not disk.sector_info(lba - 1).flags
    assert not driver.sector_cache
    assert disk.inspect_sector(lba).data.count(1) == 1
    driver.write_sector(track, 0, index, b"Z" * 128)
    assert disk.sector_info(lba).flags == {"modified"}
    assert disk.inspect_sector(lba).data == b"Z" * 128
    driver.flush()
    assert not disk.sector_info(lba).flags


def test_img_partial_and_missing_follow_actual_interleave_and_sizes(monkeypatch):
    geometry = PhysicalFormat(
        2,
        1,
        300,
        False,
        128,
        [
            TrackFormat(0, 0, 0, 0, 1, "FM", 250),
            TrackFormat(
                1,
                1,
                0,
                0,
                3,
                "MFM",
                250,
                bytes_per_sector=256,
                sector_translation_table=[2, 1, 3],
            ),
        ],
    )
    driver = IMGImageDriver(
        "unused.img", image_data=bytes(128) + b"A" * 256 + b"B" * 10
    )
    disk = Disk(driver)
    disk.set_geometry(geometry)
    assert disk.inspect_sector(2).data == b"A" * 256
    blocked = Mock(side_effect=AssertionError("unexpected payload read"))
    monkeypatch.setattr(driver, "read_sector", blocked)
    assert disk.sector_info(1).flags == {"truncated"}
    assert disk.sector_info(3).flags == {"missing"}
    assert disk.inspect_sector(1).data is None
    assert disk.inspect_sector(3).data is None
    blocked.assert_not_called()


def test_apollo_sector_id_and_limit_are_fixed(tmp_path):
    image = tmp_path / "apollo.afd"
    image.write_bytes(b"APOLLO".ljust(IMAGE_SIZE, b"\x00"))
    driver = ApolloFloppyDriver(str(image))
    disk = Disk(driver)
    disk.set_geometry(
        PhysicalFormat(
            77,
            2,
            360,
            False,
            1024,
            [TrackFormat(0, 76, 0, 1, 9, "MFM", 500, id_start=1)],
        )
    )
    assert disk.sector_info(0).sector_id == 0
    assert disk.inspect_sector(0).data.startswith(b"APOLLO")
    assert disk.sector_info(8).flags == {"missing"}
    assert disk.inspect_sector(8).data is None


def test_physical_description_does_not_probe_drive_or_treat_uncached_as_missing(
    monkeypatch,
):
    monkeypatch.setattr(gw, "GREASEWEAZLE_AVAILABLE", True)
    driver = gw.GreaseweazleDriver()
    blocked = Mock(side_effect=AssertionError("hardware forbidden"))
    monkeypatch.setattr(driver, "initialize", blocked)
    driver.physical_format = PhysicalFormat(
        1,
        2,
        300,
        True,
        128,
        [
            TrackFormat(0, 0, 0, h, 3, "MFM", 250, id_start=1 + h * 8, interleave=2)
            for h in range(2)
        ],
    )
    disk = Disk(driver)
    disk.physical_format = driver.physical_format
    # Logical head 0 maps to drive side 1, whose IDs start at 9.
    # Interleave affects physical placement, not the IDAM number.
    info = disk.sector_info(1)
    assert info.sector_id == 10 and info.readable
    driver.dirty_sectors[0, 1] = {10: bytes(128)}
    assert disk.sector_info(1).flags == {"modified"}
    assert not disk.sector_info(4).flags
    blocked.assert_not_called()


@pytest.mark.parametrize("track,sector_id", [(0, 3), (1, 0)])
def test_raw_sector_cannot_alias_a_neighbouring_track(track, sector_id):
    geometry = PhysicalFormat(
        2,
        1,
        300,
        False,
        128,
        [
            TrackFormat(
                0, 1, 0, 0, 2, "FM", 250, sector_translation_table=[1, sector_id]
            ),
        ],
    )
    data = b"".join(bytes([n]) * 128 for n in range(4))
    driver = IMGImageDriver("unused.img", image_data=data)
    disk = Disk(driver)
    disk.set_geometry(geometry)
    bad = disk.inspect_sector(track * 2 + 1)
    assert bad.data is None and not bad.info.readable
    with pytest.raises(OSError):
        disk.write_sector(track, 0, 1, bytes(128))
    assert driver.image_data == data
