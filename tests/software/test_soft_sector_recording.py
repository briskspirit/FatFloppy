"""A physical write must use a complete, unambiguous snapshot of the image."""

from dataclasses import replace
from pathlib import Path
from struct import pack_into

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.greaseweazle import supports_physical_profile
from fatfloppy.core.filesystem_registry import FilesystemRegistry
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


def _profiles():
    return sorted(
        {
            p.name
            for p in FilesystemRegistry.get_all_formats().values()
            if supports_physical_profile(p)
        }
    )


def _confirm_h37(raw, geometry):
    # HDOS 3.02 Appendix 13-E. Image-only formatting omits this extension.
    label = memoryview(raw)[9 * 256 : 10 * 256]
    flags = 1 if geometry.cylinders == 40 else 3
    pack_into("<BHHHB", label, 9, 0x30, 10, geometry.total_sectors, 256, flags)
    label[79] = 10


@pytest.mark.parametrize("name", _profiles())
def test_all_known_soft_profiles_keep_every_physical_payload(tmp_path, name):
    controller = DiskController()
    path = tmp_path / "source.img"
    assert controller.format_disk_media(name, file_path=str(path))
    assert controller.write_file("/HELLO.TXT", b"hello")
    geometry = controller.physical_format
    raw = bytearray(path.read_bytes())
    if name.startswith("hdos_5.25"):
        assert soft_sector_image_format(controller) is None
        _confirm_h37(raw, geometry)
    controller.close_disk()
    # Give the last track distinct payloads to expose any inverted mappings.
    tf = geometry.track_formats[-1]
    n = tf.bytes_per_sector
    raw[-n * tf.sectors_per_track :] = b"".join(
        bytes([i]) * n for i in range(1, tf.sectors_per_track + 1)
    )
    path.write_bytes(raw)
    assert controller.open_disk(str(path), format_info={"format_name": name})
    assert soft_sector_image_format(controller) == name
    recording = soft_sector_image_recording(controller)
    assert recording.physical_format == geometry
    assert recording.drive_size == controller.known_formats[name].media_sizes[0]
    restored = bytearray()
    for track in recording.tracks:
        sectors = track.payloads_by_id()
        for sector_id in sorted(sectors):
            restored.extend(sectors[sector_id])
    assert restored == raw
    last = recording.tracks[-1]
    assert tuple(d[0] for d in last.data) == last.sector_ids
    if name in ("ibm_3.5_1.68m", "ibm_3.5_1.72m"):
        assert last.sector_ids == tuple(range(1, 22))
        assert tf.rotational_interleave == 2
    if name == "cpm_8_ssdd_imsai_mixed":
        first = recording.tracks[0]
        assert first.sector_ids[:3] == (1, 7, 13)
        assert last.sector_ids[:3] == (1, 10, 19)
        assert len(first.data[0]) == 128 and len(last.data[0]) == 256


def test_ambiguous_cpm_requires_explicit_mapping():
    path = Path(__file__).parents[1] / "resources/CPM/disk1.img"
    c = DiskController()
    assert c.open_disk(str(path))
    assert len(c.driver.layout_candidates) > 1
    assert soft_sector_image_format(c) is None
    with pytest.raises(ValueError, match="CP/M layout"):
        soft_sector_image_recording(c)
    c.close_disk()
    assert c.open_disk(str(path), format_info={"format_name": "cpm_8_sssd_250k"})
    recording = soft_sector_image_recording(c)
    assert recording.profile_name == "cpm_8_sssd_250k_interleave6"
    assert recording.tracks[0].sector_ids[:3] == (1, 7, 13)


def test_inferred_pre_bpb_geometry_is_not_proof_of_sides_or_cylinders():
    path = Path(__file__).parents[1] / "resources/nobpb_fat12/msdos125_compaq_320k.img"
    c = DiskController()
    assert c.open_disk(str(path))
    assert c.filesystem.filesystem_type == "FAT12"
    assert soft_sector_image_format(c) is None


def test_h37_needs_exact_label_and_excludes_hard_sector_containers(tmp_path):
    c = DiskController()
    name = "hdos_5.25_200k_dssd"
    assert c.format_disk_media(name, file_path=str(tmp_path / "source.img"))
    _confirm_h37(c.driver.image_data, c.physical_format)
    assert soft_sector_image_format(c) == name
    c.driver.image_data[9 * 256 + 16] = 3
    assert soft_sector_image_format(c) is None
    c.driver.image_data[9 * 256 + 16] = 1
    c.driver.file_path = str(tmp_path / "disk.h8d")
    assert soft_sector_image_format(c) is None
