"""Check MITS sector ordering against the original Lifeboat BIOS, not a round trip.

BIOS.ASM: xlate, rTrkSec, altSkew, and T0DATA/T6DATA:
https://deramp.com/downloads/altair/software/8_inch_floppy/CPM/CPM%202.2/Lifeboat%20CPM/BIOS.ASM
The oracle below uses raw offsets and directory bytes only.
"""

import copy
import hashlib
from collections import defaultdict
from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.mits_dsk import MITSDSKDriver
from fatfloppy.core.filesystems.formats.cpm_formats import CPM_FORMATS

IMAGE = Path(__file__).parents[1] / "resources/mits/lifeboat_cpm22_8inch.dsk"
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
PROFILE = CPM_FORMATS["cpm_8_mits_dsk_308k"]


def physical_sector(track, logical):
    sector = XLATE[logical] - 1
    return sector if track < 6 else (sector * 17) % 32


def record(raw, absolute):
    track, logical = divmod(absolute, 32)
    start = (track * 32 + physical_sector(track, logical)) * 137
    start += 3 if track < 6 else 7
    return raw[start : start + 128]


def raw_files(raw):
    directory = b"".join(record(raw, 64 + i) for i in range(16))
    groups = defaultdict(list)
    for index in range(64):
        entry = directory[index * 32 : (index + 1) * 32]
        if entry[0] > 15:
            continue
        stem = bytes(b & 127 for b in entry[1:9]).decode("ascii").rstrip()
        ext = bytes(b & 127 for b in entry[9:12]).decode("ascii").rstrip()
        groups[(entry[0], stem + ("." + ext if ext else ""))].append(entry)
    result = {}
    for key, entries in groups.items():
        data = bytearray()
        for entry in sorted(entries, key=lambda e: (e[14] & 63) * 32 + (e[12] & 31)):
            allocation = b"".join(
                record(raw, 64 + block * 16 + i)
                for block in entry[16:]
                if block
                for i in range(16)
            )
            # The Lifeboat BIOS uses EXM=0 with 2 KiB byte allocations.
            data.extend(allocation[: entry[15] * 128])
        result[key] = bytes(data)
    return result


def presentation(data, name):
    # Isolate sector ordering from the separately tested raw/text API contract.
    if name.rpartition(".")[2] in {"ASM", "PRN", "BAS", "TXT", "DOC", "HEX"}:
        return bytes(b & 127 for b in data).rstrip(b"\x1a")
    return data


def test_every_lifeboat_file_matches_original_bios_order():
    raw = IMAGE.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "88bfb1e09c585e45b3b1c50a2776ff96f5cd33117aac02cbbab2bc09e1bea18a"
    )
    expected = raw_files(raw)
    # Independently matches the published read-me.txt, byte for byte.
    readme = expected[(0, "READ-ME.DOC")].rstrip(b"\x1a")
    assert len(readme) == 1806
    assert hashlib.sha256(readme).hexdigest() == (
        "69ba3202232c431a9e0338e01e47312bfbaf16675ce169e4c3eecfd747f99312"
    )
    controller = DiskController()
    try:
        assert controller.open_disk(str(IMAGE))
        assert {item["name"] for item in controller.list_directory("/")} == {
            name for user, name in expected
        }
        assert len(expected) == 25
        assert {
            key: presentation(controller.read_file(f"/U{key[0]}:{key[1]}"), key[1])
            for key in expected
        } == {key: presentation(data, key[1]) for key, data in expected.items()}
    finally:
        controller.close_disk()
    assert IMAGE.read_bytes() == raw


@pytest.mark.parametrize("track", [0, 2, 5, 6, 7, 76])
def test_profile_reads_and_writes_all_sector_positions(tmp_path, track):
    path = tmp_path / "sectors.dsk"
    path.write_bytes(IMAGE.read_bytes())
    driver = MITSDSKDriver(str(path))
    driver.set_physical_format(PROFILE.physical_format)
    # The existing driver normalizes the image's trailing emulator padding.
    original = bytes(driver.image_data)
    assert [driver.read_sector(track, 0, s) for s in range(32)] == [
        record(original, track * 32 + s) for s in range(32)
    ]
    for logical in range(32):
        driver.write_sector(track, 0, logical, bytes([logical]) * 128)
    driver.flush()
    raw = path.read_bytes()
    assert raw[: track * 32 * 137] == original[: track * 32 * 137]
    assert raw[(track + 1) * 32 * 137 :] == original[(track + 1) * 32 * 137 :]
    assert [record(raw, track * 32 + s) for s in range(32)] == [
        bytes([s]) * 128 for s in range(32)
    ]


def test_sector_cache_and_pending_writes_keep_physical_identity(tmp_path):
    path = tmp_path / "cache.dsk"
    path.write_bytes(IMAGE.read_bytes())
    driver = MITSDSKDriver(str(path))
    native = copy.deepcopy(PROFILE.physical_format)
    for track in native.track_formats:
        track.sector_translation_table = list(range(1, 33))
    driver.set_physical_format(PROFILE.physical_format)
    driver.read_sector(6, 0, 1)
    driver.write_sector(6, 0, 1, b"Z" * 128)
    driver.set_physical_format(native)
    assert driver.read_sector(6, 0, physical_sector(6, 1)) == b"Z" * 128
    driver.flush()
    assert record(path.read_bytes(), 6 * 32 + 1) == b"Z" * 128


@pytest.mark.parametrize("name", ["NEW.BIN", "MOVCPM.COM"])
def test_filesystem_writes_are_readable_by_original_bios(tmp_path, name):
    path = tmp_path / "write.dsk"
    original = IMAGE.read_bytes()
    path.write_bytes(original)
    before = raw_files(original)
    # Cross the 16 KiB extent boundary, using distinctive record contents.
    payload = b"".join(bytes([index]) * 128 for index in range(160))
    controller = DiskController()
    try:
        assert controller.open_disk(str(path))
        assert controller.write_file("/" + name, payload)
    finally:
        controller.close_disk()
    expected = {**before, (0, name): payload}
    assert raw_files(path.read_bytes()) == expected
