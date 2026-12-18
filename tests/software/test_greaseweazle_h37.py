"""A manual H37 selection must be corroborated by the disk's volume label."""

import struct

import pytest

from fatfloppy.core.controller import DiskController

from .greaseweazle_board import SimulatedBoard

NAMES = {40: "hdos_5.25_200k_dssd", 80: "hdos_5.25_400k_dssd"}


def _mount(monkeypatch, tmp_path, tracks, selected, *, confirmed=True, corrupt=None):
    image = tmp_path / "hdos.img"
    c = DiskController()
    assert c.format_disk_media(NAMES[tracks], file_path=str(image))
    assert c.write_file("/KEEP.TXT", b"preserve")
    geometry = c.physical_format
    c.close_disk()
    data = bytearray(image.read_bytes())
    label = memoryview(data)[9 * 256 : 10 * 256]
    if confirmed:
        # HDOS 3.02 Appendix 13-E. A double-sided, single-density H37 has
        # 800 or 1600 sectors. The generated image omits these label fields.
        struct.pack_into(
            "<BHHHB", label, 9, 0x30, 10, tracks * 20, 256, 1 if tracks == 40 else 3
        )
        label[79] = 10
    if corrupt is not None:
        offset, value = corrupt
        label[offset] = value
    board = SimulatedBoard(monkeypatch, geometry, bytes(data))
    assert c.open_disk(
        None,
        "physical",
        drive_size="5.25",
        format_info={"format_name": NAMES[selected]},
        allow_physical_writes=True,
    )
    # Label, RGT, directory and GRT are on low tracks. No end-of-disk
    # probe should be needed, even on an incorrectly selected 80-track drive.
    assert max(cylinder for cylinder, _ in board.reads) <= 7
    return c, board


@pytest.mark.parametrize("tracks, selected", [(40, 80), (80, 40)])
@pytest.mark.parametrize("confirmed", [False, True])
def test_wrong_manual_h37_selection_stays_read_only(
    monkeypatch, tmp_path, tracks, selected, confirmed
):
    c, board = _mount(monkeypatch, tmp_path, tracks, selected, confirmed=confirmed)
    assert "H37" in c.write_block_reason
    assert c.read_file("/KEEP.TXT").startswith(b"preserve")
    with pytest.raises(PermissionError, match="H37"):
        c.write_file("/KEEP.TXT", b"refuse")
    with pytest.raises(PermissionError, match="H37"):
        c.driver.write_sector(0, 0, 0, bytes(256))
    c.close_disk()
    assert not board.writes


@pytest.mark.parametrize(
    "corrupt",
    [
        (7, 8),  # Allocation group size
        (8, 2),  # Volume without a directory
        (10, 12),  # RGT at an unsupported position
        (12, 0),  # Volume size
        (15, 2),  # Physical sector size
        (16, 3),  # 96 TPI on a 40-track profile
        (16, 0),  # Single-sided
        (16, 5),  # Fixed medium
        (79, 16),  # Sectors per track
    ],
)
def test_inconsistent_h37_fields_cannot_authorize_writes(
    monkeypatch, tmp_path, corrupt
):
    c, board = _mount(monkeypatch, tmp_path, 40, 40, corrupt=corrupt)
    assert "H37" in c.write_block_reason
    c.close_disk()
    assert not board.writes


@pytest.mark.parametrize("tracks", [40, 80])
def test_confirmed_h37_label_allows_file_edits_but_not_label_reset(
    monkeypatch, tmp_path, tracks
):
    c, board = _mount(monkeypatch, tmp_path, tracks, tracks)
    reads = board.reads.copy()
    assert not c.write_block_reason
    assert not c.filesystem.h37_write_block_reason()
    assert board.reads == reads
    assert not c.format_disk_media(NAMES[tracks])
    assert not board.writes and not c.driver.dirty
    assert c.write_file("/KEEP.TXT", b"new contents")
    c.close_disk()
    assert board.writes
