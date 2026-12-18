"""Physical MITS write sources retain 137-byte slots including file linkage."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.mits_recording import (
    MITSRecording,
    mits_geometry,
    mits_image_format,
    mits_image_recording,
)

from .test_altair_fs import AltairDisk

RESOURCES = Path(__file__).parents[1] / "resources/mits"


@pytest.mark.parametrize(
    "file,fmt,count",
    [
        ("synthetic_altair_mini.dsk", "mits.mini", 35 * 16),
        ("cpm22at11_mini_5inch.dsk", "mits.mini", 35 * 16),
        ("lifeboat_cpm22_8inch.dsk", "mits.8", 77 * 32),
    ],
)
def test_snapshot_in_physical_order_without_emulator_padding(
    tmp_path, file, fmt, count
):
    source = RESOURCES / file
    data = source.read_bytes()
    c = DiskController()
    assert c.open_disk(str(source))
    try:
        assert mits_image_format(c) == fmt
        recording = mits_image_recording(c)
        assert recording.data == data[: count * 137]
        view = recording.view()
        assert view.physical_format.rpm == (300 if fmt == "mits.mini" else 360)
        assert view.physical_format.track_formats[0].rate == (
            125 if fmt == "mits.mini" else 250
        )
        spt = 16 if fmt == "mits.mini" else 32
        for i in range(count):
            t, s = divmod(i, spt)
            assert view.read_frame(t, s) == data[i * 137 : i * 137 + 137]
            assert view.read_sector(t, 0, s) == c.driver.read_sector(t, 0, s)
        # A changed sector ID does not affect the data checksum.
        start = (count - 1) * 137
        c.driver.image_data[start + 1] ^= 1
        with pytest.raises(ValueError, match="address"):
            mits_image_recording(c)
    finally:
        c.close_disk()
    assert source.read_bytes() == data
    target = tmp_path / "capture.dsk"
    recording.save(target)
    assert target.read_bytes() == data[: count * 137]


@pytest.mark.parametrize("mini", [False, True])
def test_native_addressing_checksums_and_literal_filler(mini):
    disk = AltairDisk(mini)
    fmt = "mits.mini" if mini else "mits.8"
    original = MITSRecording(fmt, bytes(disk.raw))
    assert original.view().physical_format == mits_geometry(fmt)
    assert original.filler_count == 0
    original.validate_for_write()
    for bad in (
        original.data[:-1],
        original.data + b"\x00",
        bytes(len(disk.raw) // 137 * 128),
        disk.raw,
    ):
        with pytest.raises(ValueError):
            replace(original, data=bad)
    for index in (-137, -136, -133, -3, -2):
        corrupt = bytearray(disk.raw)
        corrupt[index] ^= 0x80
        with pytest.raises(ValueError, match="frame"):
            replace(original, data=bytes(corrupt)).validate_for_write()
    filler = b"\xff" * 136 + b"\0"
    mixed = replace(original, data=original.data[:-137] + filler)
    mixed.validate_for_write()
    assert mixed.filler_count == 1 and mixed.view().native_frame_error()
    with pytest.raises(ValueError):
        replace(original, data=filler * (len(disk.raw) // 137)).validate_for_write()


def test_reject_flat_payload_and_incomplete_or_stale_views():
    c = SimpleNamespace(
        driver=SimpleNamespace(
            driver_type="IMG", file_path="foreign.dsk", image_data=bytes(337568)
        )
    )
    assert mits_image_format(c) is None
    with pytest.raises(ValueError):
        mits_image_recording(c)
    recording = MITSRecording("mits.mini", bytes(AltairDisk(True).raw))
    view = recording.view()
    driver = SimpleNamespace(
        mits_format=recording.format,
        image_data=recording.data,
        mits_view=view,
        physical_format=view.physical_format,
    )
    assert MITSRecording.from_driver(driver) == recording
    view.image_data[-1] ^= 1
    with pytest.raises(OSError, match="changed"):
        MITSRecording.from_driver(driver)
    driver.image_data = b""
    with pytest.raises(OSError, match="Incomplete"):
        MITSRecording.from_driver(driver)


@pytest.mark.parametrize(
    "name,spt,system",
    [
        ("cpm_8_mits_dsk_308k", 32, 6),
        ("cpm_5.25_mits_mini_70k", 16, 4),
    ],
)
def test_formatted_cpm_image_can_be_written_with_bios_sector_ids(
    tmp_path, name, spt, system
):
    path = tmp_path / "new.dsk"
    c = DiskController()
    assert c.format_disk_media(name, file_path=str(path), disk_type="MITS_DSK")
    assert c.write_file("/NEW.BIN", bytes(range(256)) * 8)
    c.close_disk()
    assert c.open_disk(str(path))
    image = mits_image_recording(c)
    assert c.driver.system_tracks == system
    for pos in range(0, len(image.data), 137):
        t, slot = divmod(pos // 137, spt)
        frame = image.data[pos : pos + 137]
        assert frame[0] == t | 128
        if t < system:
            assert frame[1:3] == b"\0\x01"
            assert frame[131:133] == bytes((255, sum(frame[3:131]) % 256))
        else:
            assert frame[1] == (slot ^ 16 if spt == 32 and slot % 2 else slot)
            assert frame[135:] == b"\xff\0"
    assert c.read_stored_file("/NEW.BIN") == bytes(range(256)) * 8
    c.close_disk()


def test_lifeboat_directory_update_preserves_unused_system_frame_bytes(tmp_path):
    source = RESOURCES / "lifeboat_cpm22_8inch.dsk"
    path = tmp_path / "copy.dsk"
    original = source.read_bytes()
    path.write_bytes(original)
    c = DiskController()
    assert c.open_disk(str(path))
    assert c.import_file("/", "UNIT.BIN", b"*" * 1024)
    result = mits_image_recording(c)
    for pos in range(0, 6 * 32 * 137, 137):
        assert result.data[pos + 133 : pos + 137] == original[pos + 133 : pos + 137]
    c.close_disk()
