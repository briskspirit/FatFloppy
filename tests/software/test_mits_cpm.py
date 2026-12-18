"""CP/M allocation parameters observed in the Altair BIOS, independent of filenames."""

from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.mits_cpm import bios_mits_config
from fatfloppy.core.mits_recording import mits_profile

RESOURCES = Path(__file__).parents[1] / "resources/mits"
MINI = "cpm22at11_mini_5inch.dsk"
LIFE = "lifeboat_cpm22_8inch.dsk"


def _patch(raw, offset, data):
    """Patch physical-order boot payloads, recomputing the system checksum."""
    for i, byte in enumerate(data):
        slot, pos = divmod(offset + i, 128)
        base = slot * 137
        raw[base + 3 + pos] = byte
        raw[base + 132] = (sum(raw[base + 3 : base + 131]) + 1 - raw[base + 2]) % 256


@pytest.mark.parametrize(
    "name,fmt,dsm,cks,xlat",
    [(LIFE, "mits.8", 149, 16, 6441), (MINI, "mits.mini", 61, 8, 7611)],
)
def test_stock_dpb_and_xlat_in_reserved_area_only(tmp_path, name, fmt, dsm, cks, xlat):
    source = tmp_path / "test.dsk"
    raw = bytearray((RESOURCES / name).read_bytes())
    source.write_bytes(raw)
    c = DiskController()
    profile = mits_profile(fmt, False)
    try:
        assert c.open_disk(str(source))
        config = bios_mits_config(c.disk, profile)
        assert config == c.filesystem.dpb
        assert (config.dsm, config.al0, config.cks) == (dsm, 0x80, cks)
        assert config.directory_blocks == 1
        assert c.filesystem.has_consistent_file_allocations(bios_confirmed=True)
        c.close_disk()
        # Leave an identical BIOS string in a user file while breaking XLATE.
        _patch(raw, xlat, b"\x02")
        source.write_bytes(raw)
        assert c.open_disk(str(source))
        assert bios_mits_config(c.disk, profile) is None
        assert c.filesystem.dpb == profile.filesystem_config
    finally:
        c.close_disk()


def test_altair_tarbell_reserves_both_al0_blocks(tmp_path):
    """2.2AT shares a directory size with Lifeboat, but also reserves block 1."""
    source = tmp_path / "alternate.dsk"
    raw = bytearray((RESOURCES / LIFE).read_bytes())
    xlat = bytes([i + j for i in (1, 3, 5, 7, 2, 4, 6, 8) for j in (0, 8, 16, 24)])
    _patch(raw, 6364, b"\0")
    _patch(
        raw, 7647, bytes.fromhex("20 00 04 0f 00 95 00 3f 00 c0 00 10 00 02 00") + xlat
    )
    # Empty 64-entry directory in 16 physical records, permitting allocation.
    for slot in xlat[:16]:
        _patch(raw, (64 + slot - 1) * 128, b"\xe5" * 128)
    source.write_bytes(raw)
    c = DiskController()
    try:
        assert c.open_disk(str(source))
        dpb = c.filesystem.dpb
        assert dpb.al0 == 0xC0 and dpb.directory_blocks == 2 and dpb.dsm == 149
        assert c.write_file("/TEST.ASM", b"x" * 128)
        assert c.open_disk(str(source))
        assert c.filesystem.dpb == dpb
        assert c.read_stored_file("/TEST.ASM") == b"x" * 128
        assert source.read_bytes()[64 * 137 + 3 + 16] == 2
    finally:
        c.close_disk()
