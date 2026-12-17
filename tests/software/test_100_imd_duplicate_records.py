"""Ambiguous IMD archives remain readable and refuse destructive reserialization."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.imd import IMDImageDriver
from fatfloppy.core.filesystem_registry import FilesystemRegistry

from .imd_fixtures import decode_imd, encode_imd, fat160_tracks


def _small_tracks(duplicate):
    tracks = [
        {"cylinder": 0, "ids": [1, 2], "payloads": [b"K" * 128, b"L" * 128]},
        {
            "cylinder": 1,
            "ids": [1, 1, 2] if duplicate == "sector" else [1, 2, 3],
            "payloads": [b"A" * 128, b"B" * 128, b"C" * 128],
        },
    ]
    if duplicate == "track":
        tracks.append(
            {
                "cylinder": 1,
                "ids": [1, 2, 3],
                "payloads": [b"D" * 128, b"E" * 128, b"F" * 128],
            }
        )
    return tracks


@pytest.mark.parametrize("duplicate", ["sector", "track"])
def test_ambiguous_archive_refuses_even_unrelated_write_before_buffer_change(
    tmp_path, duplicate
):
    source = tmp_path / "archive.imd"
    raw = encode_imd(_small_tracks(duplicate))
    source.write_bytes(raw)
    driver = IMDImageDriver(str(source))
    assert driver.read_sector(0, 0, 0) == b"K" * 128
    # The existing recovery view keeps the last occurrence of an identity.
    assert (
        driver.read_sector(1, 0, 0) == (b"B" if duplicate == "sector" else b"D") * 128
    )
    with pytest.raises(OSError, match="[Dd]uplicate|[Aa]mbiguous"):
        driver.write_sector(0, 0, 0, b"X" * 128)
    assert not driver.dirty and not driver.modified_sector_data
    assert driver.read_sector(0, 0, 0) == b"K" * 128
    driver.flush()
    assert source.read_bytes() == raw


@pytest.mark.parametrize("duplicate", ["sector", "track"])
def test_ambiguous_archive_dirty_flush_preserves_source_and_pending_state(
    tmp_path, duplicate
):
    source = tmp_path / "archive.imd"
    raw = encode_imd(_small_tracks(duplicate))
    source.write_bytes(raw)
    driver = IMDImageDriver(str(source))
    # Staged saves also mark a clean image dirty to seed their candidate file.
    driver.dirty = True
    driver.modified_sector_data[(0, 0, 1)] = b"X" * 128
    tracks, image_data = driver.tracks, driver.image_data
    with pytest.raises(OSError, match="[Dd]uplicate|[Aa]mbiguous"):
        driver.flush()
    assert driver.dirty and driver.tracks is tracks and driver.image_data is image_data
    assert driver.modified_sector_data == {(0, 0, 1): b"X" * 128}
    assert driver.read_sector(0, 0, 0) == b"X" * 128
    assert source.read_bytes() == raw


@pytest.mark.parametrize("duplicate", ["sector", "track", None])
def test_staged_file_save_refuses_ambiguous_archive_but_clean_copy_is_exact(
    tmp_path, duplicate
):
    tracks = fat160_tracks()
    if duplicate == "sector":
        tracks[-1]["ids"][1] = 1
    elif duplicate == "track":
        archived_track = {**tracks[-1], "payloads": [b"R" * 512] * 8}
        tracks.append(archived_track)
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
        state = (controller.driver, controller.disk, controller.filesystem)
        if duplicate:
            assert "duplicate" in controller.write_block_reason
            with pytest.raises(PermissionError, match="duplicate"):
                controller.save_file_to_image("KEEP.TXT", b"updated keep")
            assert (controller.driver, controller.disk, controller.filesystem) == state
            assert not controller.driver.dirty
            assert controller.read_file("KEEP.TXT") == b"stable keep"
            assert source.read_bytes() == original
        else:
            assert controller.write_block_reason is None
            assert controller.save_file_to_image("KEEP.TXT", b"updated keep")
            assert decode_imd(source.read_bytes())[-1] == decode_imd(original)[-1]
            assert controller.read_file("KEEP.TXT") == b"updated keep"
        assert not list(tmp_path.glob(".fatfloppy-*"))
    finally:
        controller.close_disk()
    reopened = DiskController()
    try:
        assert reopened.open_disk(str(source))
        assert reopened.read_file("KEEP.TXT") == (
            b"stable keep" if duplicate else b"updated keep"
        )
    finally:
        reopened.close_disk()


@pytest.mark.parametrize("duplicate", ["sector", "track"])
def test_explicit_new_format_discards_ambiguity_and_allows_writes(tmp_path, duplicate):
    source = tmp_path / "archive.imd"
    source.write_bytes(encode_imd(_small_tracks(duplicate)))
    driver = IMDImageDriver(str(source))
    profile = FilesystemRegistry.get_all_formats()["ibm_5.25_160k"]
    driver.format_imd(profile)
    driver.write_sector(0, 0, 0, b"N" * 512)
    driver.flush()
    records = decode_imd(source.read_bytes())
    assert len(records) == 40
    assert records[0]["payloads"][0] == b"N" * 512
    assert all(track["ids"] == list(range(1, 9)) for track in records)


@pytest.mark.parametrize("duplicate", ["sector", "track"])
def test_recovery_geometry_cannot_export_a_lossy_conversion(tmp_path, duplicate):
    source = tmp_path / "duplicate.imd"
    raw = encode_imd(_small_tracks(duplicate))
    source.write_bytes(raw)
    target = tmp_path / "existing.img"
    target.write_bytes(b"must survive")
    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        with pytest.raises(OSError, match="[Dd]uplicate"):
            controller.export_disk(str(target), "IMG")
        assert target.read_bytes() == b"must survive"
        assert source.read_bytes() == raw
        assert controller.disk.read_sector(0, 0, 0) == b"K" * 128
    finally:
        controller.close_disk()


def test_repeated_capture_does_not_shift_following_tracks(tmp_path):
    tracks = _small_tracks("sector")
    tracks.append({"cylinder": 2, "ids": [1, 2], "payloads": [b"M" * 128, b"N" * 128]})
    source = tmp_path / "duplicate.imd"
    raw = encode_imd(tracks)
    source.write_bytes(raw)
    driver = IMDImageDriver(str(source))
    assert driver.tracks[1, 0].sector_num_map == [1, 1, 2]
    geometry = driver.physical_format
    assert geometry.total_sectors == 6
    assert geometry.lba_to_chs(4) == (2, 0, 0)
    assert driver.read_sector(1, 0, 1) == b"C" * 128
    assert driver.read_sector(*geometry.lba_to_chs(4)) == b"M" * 128
    assert source.read_bytes() == raw
