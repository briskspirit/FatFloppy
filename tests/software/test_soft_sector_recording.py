"""A physical write must use a complete, unambiguous snapshot of the image."""

from dataclasses import replace
from pathlib import Path
from struct import pack, pack_into

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.greaseweazle import supports_physical_profile
from fatfloppy.core.filesystem_registry import FilesystemRegistry
from fatfloppy.core.soft_sector_recording import (
    soft_sector_image_format,
    soft_sector_image_recording,
)

from .imd_fixtures import _td0_crc, encode_imd, fat160_tracks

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


@pytest.mark.parametrize(
    "source, profile",
    [
        ("imd_720k.imd", "ibm_3.5_720k"),
        ("CPM/disk17.imd", "cpm_8_ssdd_imsai_mixed"),
        ("TD0/cpm22dri.td0", "cpm_8_sssd_250k_interleave6"),
        ("TD0/ALTS8CPM.TD0", "cpm_8_sssd_250k_interleave6"),
        ("TD0/mbc775.td0", PROFILE),
    ],
)
def test_archived_images_preserve_recorded_addresses_and_payloads(source, profile):
    c = DiskController()
    assert c.open_disk(str(Path(__file__).parents[1] / "resources" / source))
    assert soft_sector_image_format(c) == profile
    rec = soft_sector_image_recording(c)
    assert rec.profile_name == profile
    for track in rec.tracks:
        for index, sector_id in enumerate(track.sector_ids):
            pos = (track.cylinder, track.head, index)
            assert c.disk.read_sector(*pos, strict=True) == track.data[index]
            assert c.driver.describe_sector(*pos).sector_id == sector_id


def _open_archive(path, data):
    path.write_bytes(data)
    c = DiskController()
    assert c.open_disk(str(path), format_info={"format_name": "ibm_5.25_160k"})
    assert c.read_file("/KEEP.TXT") == b"stable keep"
    return c


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "empty",
        "flags",
        "order",
        "duplicate",
        "mode",
        "missing",
        "damaged",
        "cylinder",
        "head",
        "size",
        "extra",
        "gap",
    ],
)
def test_imd_review_uses_actual_records_even_with_manual_geometry(tmp_path, fault):
    tracks = fat160_tracks()
    if fault == "head":
        tracks[-1]["head_map"] = [0] * 7 + [1]
    elif fault == "size":
        tracks[-1]["payloads"][0] = bytes(256)
    elif fault == "order":
        tracks[-1]["ids"][:2] = [2, 1]
    elif fault == "duplicate":
        tracks[-1]["ids"][1] = 1
    elif fault == "extra":
        tracks.append(tracks[-1])
    elif fault == "gap":
        tracks.pop()
    raw = bytearray(encode_imd(tracks))
    start = len(raw) - 5 - 8 - 8 * 513
    if fault == "flags":
        raw[start + 2] = 2
    elif fault == "empty":
        raw.extend([5, 40, 0, 0, 2])
    elif fault == "mode":
        raw[start] = 3
    elif fault == "cylinder":
        raw[start + 2] = 0x80
        raw[start + 13 : start + 13] = bytes([39] * 7 + [38])
    elif fault == "damaged":
        raw[-513] = 5
    elif fault == "missing":
        raw[-513:] = bytes([0])
    elif fault == "none":
        raw[start + 13 : start + 13 + 513] = b"\x04A"
    path = tmp_path / "test.imd"
    c = _open_archive(path, raw)
    if fault == "none":
        track = soft_sector_image_recording(c).tracks[-1]
        assert track.marks_by_id()[1] == 0xF8
        assert track.payloads_by_id()[1] == b"A" * 512
    else:
        assert soft_sector_image_format(c) is None
        with pytest.raises(ValueError):
            soft_sector_image_recording(c)
    if fault == "empty":
        c.close_disk()
        path.write_bytes(encode_imd(fat160_tracks()))
        assert c.open_disk(str(path))
        assert soft_sector_image_format(c) == "ibm_5.25_160k"


@pytest.fixture(scope="module")
def td0():
    header = b"TD" + bytes([0, 0, 21, 0, 1, 0, 0, 1])
    raw = bytearray(header + pack("<H", _td0_crc(header)))
    for track in fat160_tracks():
        cyl = track["cylinder"]
        hdr = bytes([8, cyl, 0])
        raw.extend(hdr + bytes([_td0_crc(hdr) & 255]))
        for sid, data in enumerate(track["payloads"], 1):
            raw.extend([cyl, 0, sid, 2, 0, _td0_crc(data) & 255])
            raw.extend(pack("<HB", 513, 0) + data)
    return bytes(raw) + b"\xff"


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "rate",
        "comment",
        "allocation",
        "track_crc",
        "flags",
        "empty",
        "split",
        "cylinder",
        "head",
        "extra",
        "short",
        "crc",
        "missing",
        "damaged",
        "duplicate",
        "unknown_flag",
    ],
)
def test_td0_recovery_tolerances_never_authorize_a_write(tmp_path, td0, fault):
    raw = bytearray(td0)
    sector = len(raw) - 1 - 521
    track = sector - 7 * 521 - 4
    if fault == "rate":
        raw[5] = 7
        pack_into("<H", raw, 10, _td0_crc(raw[:10]))
    elif fault == "comment":
        raw[7] = 0x80
        pack_into("<H", raw, 10, _td0_crc(raw[:10]))
        comment = bytes([1, 0, 98, 0, 1, 0, 0, 0, 65])
        raw[12:12] = pack("<H", _td0_crc(comment) ^ 1) + comment
    elif fault == "allocation":
        raw[8] = 1
        pack_into("<H", raw, 10, _td0_crc(raw[:10]))
    elif fault == "track_crc":
        raw[track + 3] ^= 1
    elif fault == "flags":
        raw[track + 2] = 2
        raw[track + 3] = _td0_crc(raw[track : track + 3]) & 255
    elif fault == "empty":
        extra = bytes([0, 40, 0])
        raw[-1:-1] = extra + bytes([_td0_crc(extra) & 255])
    elif fault == "split":
        raw[track] = 7
        raw[track + 3] = _td0_crc(raw[track : track + 3]) & 255
        extra = bytes([1, 39, 0])
        raw[sector:sector] = extra + bytes([_td0_crc(extra) & 255])
    elif fault == "cylinder":
        raw[sector] -= 1
    elif fault == "head":
        raw[sector + 1] = 1
    elif fault in ("extra", "short"):
        # Decoded data and CRC still agree after the recovery reader's
        # truncation or padding. Only the original size reveals the fault.
        delta = 1 if fault == "extra" else -1
        raw[sector + 6 : -1] = pack("<HB", 513 + delta, 0) + bytes(512 + delta)
    elif fault == "crc":
        raw[sector + 5] ^= 1
    elif fault == "missing":
        raw[sector + 4] = 0x20
        del raw[sector + 6 : -1]
    else:
        raw[sector + 4] = {"none": 4, "damaged": 2, "duplicate": 1, "unknown_flag": 64}[
            fault
        ]
    path = tmp_path / "test.td0"
    c = _open_archive(path, raw)
    if fault == "none":
        track = soft_sector_image_recording(c).tracks[-1]
        assert track.marks_by_id()[8] == 0xF8
        assert track.payloads_by_id()[8] == bytes(512)
    else:
        assert soft_sector_image_format(c) is None
        with pytest.raises(ValueError):
            soft_sector_image_recording(c)
    if fault == "track_crc":
        c.close_disk()
        path.write_bytes(td0)
        assert c.open_disk(str(path))
        assert soft_sector_image_format(c) == "ibm_5.25_160k"


@pytest.mark.parametrize(
    "image,profile",
    [
        ("msdos125_compaq_320k.img", "ibm_5.25_320k"),
        ("pcdos100_160k.img", "ibm_5.25_160k"),
    ],
)
def test_early_dos_needs_explicit_geometry_and_both_fats(tmp_path, image, profile):
    path = tmp_path / "unnamed.img"
    original = (
        Path(__file__).parents[1] / "resources/nobpb_fat12" / image
    ).read_bytes()
    path.write_bytes(original)
    c = DiskController()
    assert c.open_disk(str(path))
    assert soft_sector_image_format(c) is None
    c.close_disk()
    assert c.open_disk(str(path), format_info={"format_name": profile})
    rec = soft_sector_image_recording(c)
    assert rec.early_dos and rec.profile_name == profile
    assert b"".join(data for t in rec.tracks for data in t.data) == original
    first = rec.tracks[0]
    erased = replace(
        first, data=(first.data[0],) + (b"\xff" * 512,) * 2 + first.data[3:]
    )
    with pytest.raises(ValueError, match="FAT copies"):
        replace(rec, tracks=(erased, *rec.tracks[1:])).validate_for_write()
    c.driver.image_data[1024] ^= 0x01
    assert soft_sector_image_format(c) is None
    c.driver.image_data[512] ^= 0x01
    assert soft_sector_image_format(c) is None
    c.close_disk()
    assert c.open_disk(str(path))
    assert soft_sector_image_format(c) is None
    c.close_disk()
