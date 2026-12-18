"""Physical H17 filesystem evidence and controller operations."""

from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.h17_mount import confirmed_cpm, confirmed_hdos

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
