"""Logical head bytes in optional IMD maps are archive IDs, not head flags."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.imd import IMDImageDriver

from .imd_fixtures import decode_imd, encode_imd, fat160_tracks


@pytest.mark.parametrize(
    "head_map", [[0, 1, 0], [2, 7, 255], list(range(128)), list(range(128, 256))]
)
@pytest.mark.parametrize("physical_head", [0, 1])
def test_unrelated_write_retains_every_logical_head_id_byte(
    tmp_path, head_map, physical_head
):
    payloads = [bytes([i]) * 128 for i in range(len(head_map))]
    tracks = [
        {
            "cylinder": 0,
            "head": physical_head,
            "ids": list(range(1, len(head_map) + 1)),
            "head_map": head_map,
            "payloads": payloads,
        },
        {"cylinder": 1, "head": physical_head, "ids": [1], "payloads": [b"K" * 128]},
    ]
    source = tmp_path / "heads.imd"
    original = encode_imd(tracks)
    source.write_bytes(original)
    driver = IMDImageDriver(str(source))
    assert [
        driver.read_sector(0, physical_head, i) for i in range(len(head_map))
    ] == payloads
    driver.write_sector(1, physical_head, 0, b"X" * 128)
    driver.flush()
    saved = decode_imd(source.read_bytes())
    assert saved[0] == decode_imd(original)[0]
    assert saved[1]["payloads"] == [b"X" * 128]
    reopened = IMDImageDriver(str(source))
    assert reopened.tracks[(0, physical_head)].sector_head_map == dict(
        zip(tracks[0]["ids"], head_map)
    )


@pytest.mark.parametrize(
    "head_map", [None, [0, 1, 0, 1, 0, 1, 0, 1], [2, 7, 255, 0, 0, 0, 0, 0]]
)
def test_file_save_preserves_unallocated_track_head_map(tmp_path, head_map):
    tracks = fat160_tracks()
    if head_map is not None:
        tracks[-1]["head_map"] = head_map
    source = tmp_path / "fat.imd"
    original = encode_imd(tracks)
    source.write_bytes(original)
    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        assert controller.read_file("KEEP.TXT") == b"stable keep"
        assert controller.export_disk(str(tmp_path / "copy.imd"), "IMD")
        assert (tmp_path / "copy.imd").read_bytes() == original
        assert controller.open_disk(str(source))
        assert controller.save_file_to_image("KEEP.TXT", b"updated keep")
        assert decode_imd(source.read_bytes())[-1] == decode_imd(original)[-1]
        assert controller.read_file("KEEP.TXT") == b"updated keep"
    finally:
        controller.close_disk()
    reopened = DiskController()
    try:
        assert reopened.open_disk(str(source))
        assert reopened.read_file("KEEP.TXT") == b"updated keep"
        assert decode_imd(source.read_bytes())[-1]["head_map"] == head_map
    finally:
        reopened.close_disk()
