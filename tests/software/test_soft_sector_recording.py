"""A physical write must use a complete, unambiguous snapshot of the image."""

from dataclasses import replace

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.soft_sector_recording import (
    soft_sector_image_format,
    soft_sector_image_recording,
)

PROFILE = "ibm_5.25_360k"


@pytest.fixture
def mounted(tmp_path):
    path = tmp_path / "source.img"
    controller = DiskController()
    assert controller.format_disk_media(PROFILE, file_path=str(path))
    assert controller.save_file_to_image("/HELLO.TXT", b"hello")
    controller.close_disk()
    raw = bytearray(path.read_bytes())
    raw[128:144] = b"boot code intact"
    raw[-512:] = b"Z" * 512
    path.write_bytes(raw)
    assert controller.open_disk(str(path))
    return controller


def test_360k_snapshot_preserves_boot_data_and_unused_space(mounted):
    driver = mounted.driver
    assert soft_sector_image_format(mounted) == PROFILE
    recording = soft_sector_image_recording(mounted)
    assert recording.profile_name == PROFILE
    assert recording.drive_size == "5.25"
    assert recording.physical_format == mounted.physical_format
    assert len(recording.tracks) == 80
    for i, track in enumerate(recording.tracks):
        assert (track.cylinder, track.head) == divmod(i, 2)
        assert track.sector_ids == tuple(range(1, 10))
        assert track.marks_by_id() == dict.fromkeys(range(1, 10), 0xFB)
        offset = i * 9 * 512
        assert b"".join(track.data) == driver.image_data[offset : offset + 9 * 512]
    # Mutating the source, encoder dictionaries or returned geometry is harmless.
    driver.image_data[:] = b""
    recording.physical_format.track_formats.clear()
    recording.tracks[0].payloads_by_id().clear()
    recording.tracks[0].marks_by_id().clear()
    recording.validate_for_write()
    assert recording.tracks[0].payloads_by_id()[1][128:144] == b"boot code intact"
    assert recording.tracks[-1].payloads_by_id()[9] == b"Z" * 512


@pytest.mark.parametrize(
    "fault", ["dirty", "short", "extra", "unknown", "wrong_geometry", "bpb", "closed"]
)
def test_never_guess_a_raw_recording_from_size_alone(mounted, fault):
    driver = mounted.driver
    if fault == "dirty":
        driver.write_sector(0, 0, 1, b"X" * 512)
    elif fault == "short":
        driver.image_data.pop()
    elif fault == "extra":
        driver.image_data.append(0)
    elif fault == "unknown":
        mounted._cached_format_name = None
    elif fault == "wrong_geometry":
        mounted.set_geometry(mounted.known_formats["ibm_3.5_360k"].physical_format)
    elif fault == "bpb":
        driver.image_data[26:28] = b"\x01\x00"
    elif fault == "closed":
        mounted.close_disk()
    assert soft_sector_image_format(mounted) is None
    with pytest.raises(ValueError):
        soft_sector_image_recording(mounted)


def test_changed_source_requires_reopening_before_freezing(mounted):
    from pathlib import Path

    Path(mounted.driver.file_path).write_bytes(b"another disk")
    with pytest.raises(OSError, match="changed"):
        soft_sector_image_recording(mounted)


def test_direct_construction_cannot_bypass_track_validation(mounted):
    recording = soft_sector_image_recording(mounted)
    tracks = recording.tracks
    first = tracks[0]
    for invalid in (
        tracks[:-1],
        tracks + tracks[:1],
        list(tracks),
        (None, *tracks[1:]),
        (first, first, *tracks[2:]),
    ):
        with pytest.raises(ValueError):
            replace(recording, tracks=invalid).validate_for_write()
    for change in (
        {"cylinder": 1},
        {"head": 1},
        {"sector_ids": (1,) * 9},
        {"sector_ids": first.sector_ids[::-1]},
        {"marks": (0xFA,) * 9},
        {"marks": list(first.marks)},
        {"marks": first.marks[:-1]},
        {"data": first.data[:-1]},
        {"data": (bytes(512), *first.data[1:])},
        {"data": (*first.data[:-1], bytes(511))},
        {"data": (*first.data[:-1], bytearray(512))},
    ):
        invalid = (replace(first, **change), *tracks[1:])
        with pytest.raises(ValueError):
            replace(recording, tracks=invalid).validate_for_write()
    with pytest.raises(ValueError):
        replace(recording, profile_name="cbm_1541_d64").validate_for_write()
