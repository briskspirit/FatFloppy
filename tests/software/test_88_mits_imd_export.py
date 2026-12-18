"""Fresh IMD detection must retain the filesystem's complete sector layout.

The Lifeboat oracle uses raw 137-byte offsets and the published BIOS xlate /
rTrkSec / altSkew routines, independent of either application driver:
https://deramp.com/downloads/altair/software/8_inch_floppy/CPM/CPM%202.2/Lifeboat%20CPM/BIOS.ASM
"""

from collections import defaultdict
from copy import deepcopy
from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.filesystems.formats.cpm_formats import CPM_FORMATS

RESOURCES = Path(__file__).parents[1] / "resources"
LIFEBOAT = RESOURCES / "mits/lifeboat_cpm22_8inch.dsk"
XLATE = (
    1,
    9,
    17,
    25,
    3,
    11,
    19,
    27,
    5,
    13,
    21,
    29,
    7,
    15,
    23,
    31,
    2,
    10,
    18,
    26,
    4,
    12,
    20,
    28,
    6,
    14,
    22,
    30,
    8,
    16,
    24,
    32,
)


def _lifeboat_files(raw):
    def record(absolute):
        track, logical = divmod(absolute, 32)
        sector = XLATE[logical] - 1
        if track >= 6:
            sector = sector * 17 % 32
        offset = (track * 32 + sector) * 137 + (3 if track < 6 else 7)
        return raw[offset : offset + 128]

    directory = b"".join(record(64 + index) for index in range(16))
    entries = defaultdict(list)
    for offset in range(0, len(directory), 32):
        entry = directory[offset : offset + 32]
        if entry[0] > 15:
            continue
        name = bytes(b & 127 for b in entry[1:9]).decode("ascii").rstrip()
        ext = bytes(b & 127 for b in entry[9:12]).decode("ascii").rstrip()
        entries[f"/U{entry[0]}:{name}" + (f".{ext}" if ext else "")].append(entry)
    result = {}
    for name, extents in entries.items():
        result[name] = b"".join(
            b"".join(
                record(64 + block * 16 + index)
                for block in entry[16:]
                if block
                for index in range(16)
            )[: entry[15] * 128]
            for entry in sorted(extents, key=lambda e: (e[14] & 63) * 32 + (e[12] & 31))
        )
    return result


def _imd_records(raw):
    """Decode exported fixed-size IMD records without application mapping code."""
    offset = raw.index(b"\x1a") + 1
    records = {}
    while offset < len(raw):
        _mode, cylinder, head, count, size_code = raw[offset : offset + 5]
        offset += 5
        ids = raw[offset : offset + count]
        offset += count
        assert not head & 0xC0 and size_code != 255
        size = 128 << size_code
        for sector_id in ids:
            kind = raw[offset]
            offset += 1
            assert kind in (1, 2)
            stored_size = size if kind == 1 else 1
            data = raw[offset : offset + stored_size]
            offset += stored_size
            records[cylinder, head, sector_id] = data if kind == 1 else data * size
    return records


def _snapshot(controller):
    result = {}
    pending = ["/"]
    while pending:
        parent = pending.pop()
        for entry in controller.list_directory(parent):
            if entry["name"] in (".", ".."):
                continue
            path = entry.get("path") or parent.rstrip("/") + "/" + entry["name"]
            if entry["is_dir"]:
                pending.append(path)
            else:
                result[path] = controller.read_file(path)
    return result


def test_lifeboat_export_fresh_open_matches_bios_and_physical_payloads(tmp_path):
    original = LIFEBOAT.read_bytes()
    source = tmp_path / LIFEBOAT.name
    source.write_bytes(original)
    target = tmp_path / "lifeboat.imd"
    expected = _lifeboat_files(original)
    assert len(expected) == 25
    controller = DiskController()
    try:
        assert controller.open_disk(str(source))
        assert {name: controller.read_file(name) for name in expected} == expected
        assert controller.export_disk(str(target), "IMD")
        assert {name: controller.read_file(name) for name in expected} == expected
    finally:
        controller.close_disk()

    # Export serialization itself must preserve every physical-ID payload.
    assert _imd_records(target.read_bytes()) == {
        (track, 0, sector + 1): original[
            (track * 32 + sector) * 137 + (3 if track < 6 else 7) : (
                track * 32 + sector
            )
            * 137
            + (3 if track < 6 else 7)
            + 128
        ]
        for track in range(77)
        for sector in range(32)
    }
    fresh = DiskController()
    try:
        assert fresh.open_disk(str(target))
        assert {name: fresh.read_file(name) for name in expected} == expected
        # Lifeboat BIOS.ASM mitsDrv reserves tracks 0 and 1. The remaining
        # 75 tracks hold 150 blocks, including block 0 for the directory.
        assert fresh.active_filesystem_config.dsm == 149
        assert fresh.active_filesystem_config.al0 == 0x80
        assert fresh.active_filesystem_config.cks == 16
        assert fresh.active_filesystem_config.skew == 1
    finally:
        fresh.close_disk()
    assert LIFEBOAT.read_bytes() == original


def test_same_geometry_without_boot_translation_keeps_ascending_id_layout(tmp_path):
    """A plausible directory is insufficient to claim the MITS BIOS mapping."""
    profile = deepcopy(CPM_FORMATS["cpm_8_mits_dsk_308k"])
    for track in profile.physical_format.track_formats:
        track.sector_translation_table = list(range(1, 33))
    path = tmp_path / "ordinary.imd"
    expected = bytes((i // 128 + i % 128) % 256 for i in range(8192))
    controller = DiskController()
    fresh = DiskController()
    try:
        controller.known_formats["ordinary"] = profile
        assert controller._format_new_image(str(path), "ordinary", "", "IMD")
        controller.write_file("/EXAMPLE.BIN", expected)
        controller.close_disk()
        assert fresh.open_disk(str(path))
        assert fresh.read_file("/EXAMPLE.BIN") == expected
        assert fresh.physical_format.get_track_format(
            6, 0
        ).sector_translation_table == (list(range(1, 33)))
    finally:
        controller.close_disk()
        fresh.close_disk()


@pytest.mark.parametrize("target_type", ["IMG", "IMD"])
@pytest.mark.parametrize(
    "relative",
    [
        "mits/lifeboat_cpm22_8inch.dsk",
        "mits/cpm22at11_mini_5inch.dsk",
        "CPM/disk17.imd",
        "cpm_extra/cpm85_z100.imd",
        "cpm_extra/kaypro2_cpm22.imd",
        "HDOS/HDOS_2-0_TEST.h17disk",
        "cpm_h17/cpm22_h17_disk_i.h17disk",
        "dec_rainbow/msdos205_rainbow_400k.imd",
        "TD0/ALTS8CPM.TD0",
    ],
)
def test_cross_container_export_fresh_detection_preserves_files(
    tmp_path, relative, target_type
):
    original = (RESOURCES / relative).read_bytes()
    source = tmp_path / Path(relative).name
    source.write_bytes(original)
    target = tmp_path / ("export." + target_type.lower())
    controller = DiskController()
    fresh = DiskController()
    try:
        assert controller.open_disk(str(source))
        expected = _snapshot(controller)
        assert expected
        assert controller.export_disk(str(target), target_type)
        assert _snapshot(controller) == expected
        controller.close_disk()
        assert fresh.open_disk(str(target))
        assert _snapshot(fresh) == expected
    finally:
        controller.close_disk()
        fresh.close_disk()
    assert (RESOURCES / relative).read_bytes() == original


@pytest.mark.parametrize(
    "profile",
    [
        "cpm_8_sssd_250k_interleave4",
        "cpm_8_sssd_250k_interleave6",
        "cpm_8_sssd_250k_sequential",
        "cpm_8_mits_altair_308k_mits_split",
        "cpm_8_mits_dsk_308k",
    ],
)
def test_blank_imd_retains_cp_m_logical_layout_through_fresh_open(tmp_path, profile):
    import random

    path = tmp_path / "new.imd"
    c = DiskController()
    assert c.format_disk_media(profile, file_path=str(path), disk_type="IMD")
    expected = random.Random(101).randbytes(32768)
    assert c.save_file_to_image("/SAMPLE.BIN", expected)
    c.close_disk()
    fresh = DiskController()
    assert fresh.open_disk(str(path))
    assert fresh.read_file("/SAMPLE.BIN") == expected
    fresh.close_disk()
