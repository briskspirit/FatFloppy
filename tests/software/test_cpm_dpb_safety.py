"""Independent CP/M geometry, extent and allocation checks."""

import hashlib
from dataclasses import replace
from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.img import IMGImageDriver
from fatfloppy.core.filesystems.cpm_fs import CPMDirectoryEntry, CPMFilesystem
from fatfloppy.core.format_profile import FormatProfile
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat


def _geometry(cylinders=80):
    return PhysicalFormat(
        cylinders=cylinders,
        heads=2,
        rpm=300,
        heads_inverted=False,
        bytes_per_sector=512,
        track_formats=[TrackFormat(0, cylinders - 1, 0, 1, 9, "MFM", 250, 1, 512)],
    )


def _open(path, geometry, config=None):
    disk = Disk(IMGImageDriver(str(path)))
    disk.set_geometry(geometry)
    return CPMFilesystem(disk, config)


@pytest.mark.parametrize(
    "cylinders,params,bsh,dsm,exm",
    [
        (28, {}, 3, 242, 0),  # sixteen 1 KiB blocks per entry
        (40, {}, 4, 174, 1),  # sixteen 2 KiB blocks per entry
        (80, {}, 4, 354, 0),  # eight 2 KiB blocks per entry
        (80, {"bsh": 5}, 5, 176, 3),
        (160, {"bsh": 5}, 5, 356, 1),
    ],
)
def test_default_layout_fits_the_allocation_vector(cylinders, params, bsh, dsm, exm):
    dpb = CPMFilesystem.create_config_from_params(params, _geometry(cylinders))
    assert (dpb.bsh, dpb.dsm, dpb.exm) == (bsh, dsm, exm)
    assert (dpb.exm + 1) * 16384 == dpb.block_size * (16 if dsm <= 255 else 8)


def test_custom_720k_retains_every_record_across_reopen(tmp_path, monkeypatch):
    controller = DiskController()
    profile = controller.create_custom_profile(
        {
            "base_profile_name": "cpm_5.25_100k",
            "cylinders": 80,
            "heads": 2,
            "sectors_per_track": 9,
            "bytes_per_sector": 512,
            "interleave": 1,
            "encoding": "MFM",
        }
    )
    monkeypatch.setitem(controller.known_formats, profile.name, profile)
    path = tmp_path / "custom.img"
    data = b"".join(bytes([i]) * 128 for i in range(129))
    try:
        assert controller.format_disk_media(profile.name, file_path=str(path))
        assert controller.save_file_to_image("/BIG.BIN", data)
        assert controller.read_file("/BIG.BIN") == data
    finally:
        controller.close_disk()
    raw = path.read_bytes()
    directory = 2 * 9 * 512
    assert raw[directory + 15] == 128
    assert raw[directory + 16 : directory + 32] == bytes.fromhex(
        "01 00 02 00 03 00 04 00 05 00 06 00 07 00 08 00"
    )
    assert raw[directory + 44 : directory + 50] == bytes([1, 0, 0, 1, 9, 0])
    assert raw[directory + 2048 : directory + 2048 + len(data)] == data
    assert (
        _open(path, _geometry(), profile.filesystem_config).read_file("/BIG.BIN")
        == data
    )


@pytest.mark.parametrize(
    "params",
    [
        {"bsh": 3},  # only eight pointers for sixteen required 1 KiB blocks
        {"bsh": 2},
        {"bsh": 8},
        {"blm": 7},
        {"exm": 1},
        {"bsh": 5, "exm": 2},
        {"off": -1},
        {"off": 160},
        {"spt": 72},
        {"dsm": 355},
        {"drm": 2047},
    ],
)
def test_custom_layout_rejects_impossible_parameters(params):
    assert CPMFilesystem.create_config_from_params(params, _geometry()) is None


def test_impossible_dpb_cannot_score_or_clear_a_disk(tmp_path):
    geometry = _geometry()
    path = tmp_path / "unsafe.img"
    before = b"Q" * 9216 + b"\xe5" * (geometry.total_bytes - 9216)
    path.write_bytes(before)
    dpb = CPMFilesystem.create_config_from_params({}, geometry)
    unsafe = replace(dpb, bsh=3, blm=7, dsm=710)
    fs = _open(path, geometry, unsafe)
    assert fs.get_validity_score() == 0
    with pytest.raises(ValueError, match="DPB"):
        fs.format_fs(FormatProfile("unsafe", "unsafe", geometry, unsafe))
    with pytest.raises(OSError):
        fs.write_file("/TEST.BIN", b"A" * 16384)
    fs.disk.flush()
    assert path.read_bytes() == before


@pytest.mark.parametrize("cylinders,count", [(28, 16), (80, 8)])
def test_directory_serializer_cannot_discard_excess_pointers(
    tmp_path, cylinders, count
):
    geometry = _geometry(cylinders)
    path = tmp_path / "pointers.img"
    path.write_bytes(bytes(geometry.total_bytes))
    dpb = CPMFilesystem.create_config_from_params({}, geometry)
    fs = _open(path, geometry, dpb)
    entry = CPMDirectoryEntry(name="BIG", ext="BIN", blks=list(range(2, 3 + count)))
    with pytest.raises(ValueError, match="pointer"):
        fs._format_entry_to_bytes(entry)


def test_zenith_z100_infers_packed_extents(tmp_path):
    fixture = Path(__file__).parents[1] / "resources/cpm_extra/cpm85_z100.imd"
    path = tmp_path / "z100.imd"
    path.write_bytes(fixture.read_bytes())
    # Independently expanded IMD sectors in ascending CHS order. OFFSET=8192.
    # FORMAT.ASM spans blocks 64–99 (EX 1/3/4, RC 128/128/49), plus slack.
    expected = {
        "BACKUP.COM": (
            22272,
            "5c63bc834584471d34793ee0986356e286e341d53a93f0fcdeddb9aebc1489a6",
        ),
        "CONFIGUR.COM": (
            34816,
            "1c155951f6d4f88dde197f2f1dee1c95be64006507731a6e6de926c4f597e7d0",
        ),
        "FORMAT.ASM": (
            71808,
            "827b974c5a1dbf86ad9e15161292d36a2dcf1c4f8d7e5545d0d3ab8058f67d72",
        ),
        "RESTORE.COM": (
            20992,
            "787887236a98bbeb75c52dcadbb3e341e735e0da8bd83f7dcaa64adcb4804931",
        ),
    }
    controller = DiskController()
    try:
        assert controller.open_disk(str(path))
        assert controller.filesystem.dpb.exm == 1
        sizes = {item["name"]: item["size"] for item in controller.list_directory()}
        for name, (size, digest) in expected.items():
            data = controller.read_file("/" + name)
            assert sizes[name] == len(data) == size
            assert hashlib.sha256(data).hexdigest() == digest
    finally:
        controller.close_disk()


def _raw_720(path, *, rc=128):
    """A 2 KiB layout with 128 slots and a single 16 KiB file."""
    raw = bytearray(80 * 2 * 9 * 512)
    raw[9216:13312] = b"\xe5" * 4096
    entry = bytearray(32)
    entry[1:12] = b"BIG     BIN"
    entry[15] = rc
    entry[16:] = bytes.fromhex("02 00 03 00 04 00 05 00 06 00 07 00 08 00 09 00")
    raw[9216:9248] = entry
    raw[13312:29696] = b"".join(bytes([i]) * 128 for i in range(128))
    path.write_bytes(raw)
    return raw


@pytest.mark.parametrize("rc,pointers", [(129, 8), (128, 7), (1, 0)])
def test_extent_must_fit_actual_allocated_blocks(tmp_path, rc, pointers):
    path = tmp_path / "short.img"
    raw = _raw_720(path, rc=rc)
    raw[9232 + pointers * 2 : 9248] = bytes((8 - pointers) * 2)
    path.write_bytes(raw)
    dpb = CPMFilesystem.create_config_from_params({"drm": 127}, _geometry())
    fs = _open(path, _geometry(), dpb)
    assert fs.get_validity_score() < fs.validity_threshold
    with pytest.raises(OSError):
        fs.write_file("/NEW.BIN", b"X" * 2048)
    assert path.read_bytes() == raw


@pytest.mark.parametrize(
    "offset,replacement",
    [
        (12, 1),  # missing initial extent
        (15, 1),  # surplus pointers
        (15, 129),  # invalid record count
        (16, 0),  # hole in the allocation vector
        (30, 0),  # missing last block
    ],
)
@pytest.mark.parametrize("operation", ["write", "delete"])
def test_extent_consistency_rechecked_after_scoring(
    tmp_path, offset, replacement, operation
):
    path = tmp_path / "changed.img"
    before = _raw_720(path)
    dpb = CPMFilesystem.create_config_from_params({"drm": 127}, _geometry())
    fs = _open(path, _geometry(), dpb)
    assert fs.get_validity_score() >= fs.validity_threshold
    assert fs.read_file("/BIG.BIN") == before[13312:29696]
    before[9216 + offset] = replacement
    fs.disk.write_sector(1, 0, 0, bytes(before[9216:9728]))
    fs.disk.flush()
    fs.list_directory_strict("/")
    recovered, partial = fs.read_file_with_status("/BIG.BIN")
    assert partial
    assert recovered == fs.read_file("/BIG.BIN")
    with pytest.raises(OSError, match="allocation"):
        if operation == "write":
            fs.write_file("/NEW.BIN", b"X" * 2048)
        else:
            fs.delete("/BIG.BIN")
    fs.disk.flush()
    assert path.read_bytes() == before


def test_inferred_720k_requires_a_choice_before_mutation(tmp_path):
    path = tmp_path / "ambiguous.img"
    before = _raw_720(path)
    controller = DiskController()
    try:
        assert controller.open_disk(str(path))
        fs = controller.filesystem
        choices = fs.inferred_layouts
        assert len(choices) > 1
        assert choices[0] == fs.dpb
        assert (fs.dpb.bsh, fs.dpb.drm, fs.dpb.skew) == (4, 127, 1)
        assert all(candidate.bsh == 4 for candidate in choices)
        assert any(candidate.skew != 1 for candidate in choices)
        assert controller.list_directory()[0]["size"] == 16384
        assert controller.read_file("/BIG.BIN") == before[13312:29696]
        with pytest.raises(OSError, match="(?i)ambiguous"):
            controller.save_file_to_image("/NEW.BIN", b"X" * 2048)
        with pytest.raises(OSError, match="(?i)ambiguous"):
            fs.write_file("/BIG.BIN", b"X" * 2048)
        with pytest.raises(OSError, match="(?i)ambiguous"):
            fs.delete("/BIG.BIN")
    finally:
        controller.close_disk()
    assert path.read_bytes() == before

    selection = {"physical_format": _geometry(), "filesystem_config": choices[0]}
    try:
        assert controller.open_disk(str(path), format_info=selection)
        assert not controller.filesystem.inferred_layouts
        assert controller.save_file_to_image("/NEW.BIN", b"X" * 2048)
    finally:
        controller.close_disk()
    after = path.read_bytes()
    assert after[13312:29696] == before[13312:29696]
    assert after[29696:31744] == b"X" * 2048


def test_inferred_layouts_survive_detector_handoff(tmp_path):
    path = tmp_path / "handoff.img"
    before = _raw_720(path)
    fs = _open(path, _geometry())
    assert fs.get_validity_score() >= fs.validity_threshold
    rebuilt = _open(path, _geometry(), fs.get_specific_config())
    assert rebuilt.inferred_layouts == fs.inferred_layouts
    with pytest.raises(OSError, match="Ambiguous"):
        rebuilt.write_file("/NEW.BIN", b"X" * 2048)
    assert path.read_bytes() == before


def test_inference_collapses_identical_skew_permutations(tmp_path):
    # One sector per track means all six skew values address identical bytes.
    geometry = PhysicalFormat(
        cylinders=100,
        heads=1,
        rpm=300,
        heads_inverted=False,
        bytes_per_sector=1024,
        track_formats=[TrackFormat(0, 99, 0, 0, 1, "MFM", 250, 1, 1024)],
    )
    raw = bytearray(geometry.total_bytes)
    raw[2048:3072] = b"\xe5" * 1024
    raw[2048:2080] = b"\x00BIG     BIN" + bytes([0, 0, 0, 16, 1, 2]) + bytes(14)
    raw[3072:5120] = b"A" * 2048
    path = tmp_path / "unique.img"
    path.write_bytes(raw)
    fs = _open(path, geometry)
    assert fs.get_validity_score() >= fs.validity_threshold
    assert fs.inferred_layouts == (fs.dpb,)
    assert fs.read_file("/BIG.BIN") == b"A" * 2048
    fs.write_file("/NEW.BIN", b"N" * 128)
    assert fs.read_file("/NEW.BIN") == b"N" * 128


@pytest.mark.parametrize("extension", [b"BIN", b"   "])
@pytest.mark.parametrize("size", [0, 128, 16384 + 128])
def test_replacement_preserves_cp_m_attributes_on_every_extent(
    tmp_path, extension, size
):
    path = tmp_path / "flags.img"
    raw = _raw_720(path)
    raw[9216] = 4
    raw[9225:9228] = extension
    for offset in (1, 6, 10, 11):
        raw[9216 + offset] |= 0x80
    path.write_bytes(raw)
    dpb = CPMFilesystem.create_config_from_params({"drm": 127}, _geometry())
    fs = _open(path, _geometry(), dpb)
    assert fs.list_directory("/")[0].attributes == "U4-S-A"
    name = "/U4:BIG.BIN" if extension == b"BIN" else "/U4:BIG"
    fs.write_file(name, b"A" * size)
    after = path.read_bytes()
    for offset in [9216, 9248] if size > 16384 else [9216]:
        assert after[offset : offset + 12] == raw[9216:9228]
    reopened = _open(path, _geometry(), dpb)
    assert reopened.list_directory("/")[0].attributes == "U4-S-A"
    assert reopened.read_file(name) == b"A" * size


@pytest.mark.parametrize("readonly_extent", [0, 1])
def test_read_only_file_rejects_deletion_and_replacement(tmp_path, readonly_extent):
    path = tmp_path / "protected.img"
    raw = _raw_720(path)
    raw[9248:9280] = b"\x00BIG     BIN" + bytes([1, 0, 0, 1, 10]) + bytes(15)
    for offset in (9, 10, 11):
        raw[9216 + 32 * readonly_extent + offset] |= 0x80
    path.write_bytes(raw)
    dpb = CPMFilesystem.create_config_from_params({"drm": 127}, _geometry())
    fs = _open(path, _geometry(), dpb)
    assert fs.list_directory("/")[0].attributes == "U0-R-S-A"
    with pytest.raises(PermissionError, match="read-only"):
        fs.write_file("/BIG.BIN", b"Z" * 128)
    with pytest.raises(PermissionError, match="read-only"):
        fs.delete("/BIG.BIN")
    fs.disk.flush()
    assert path.read_bytes() == raw


@pytest.mark.parametrize("variant", ["interleave4", "interleave6", "sequential"])
def test_raw_translation_requires_explicit_choice(tmp_path, variant):
    import random

    path = tmp_path / "raw.img"
    profile = f"cpm_8_sssd_250k_{variant}"
    c = DiskController()
    assert c.format_disk_media(profile, file_path=str(path))
    # Each payload leaves multiple plausible directory interpretations.
    expected = random.Random(123 if variant == "interleave4" else 1217).randbytes(32768)
    assert c.save_file_to_image("/TEST.BIN", expected)
    c.close_disk()
    before = path.read_bytes()
    assert c.open_disk(str(path))
    assert profile in c.driver.layout_candidates
    assert c.read_file("/TEST.BIN") == expected
    with pytest.raises(PermissionError, match="Ambiguous"):
        c.save_file_to_image("/OTHER", b"X")
    c.close_disk()
    assert path.read_bytes() == before
    assert c.open_disk(str(path), format_info={"format_name": profile})
    assert c.read_file("/TEST.BIN") == expected
    assert c.save_file_to_image("/OTHER", b"X")
    c.close_disk()


def test_same_container_copy_is_not_layout_confirmation(tmp_path):
    import random

    c = DiskController()
    src = tmp_path / "source.img"
    dst = tmp_path / "copy.img"
    assert c.format_disk_media("cpm_8_sssd_250k_sequential", file_path=str(src))
    assert c.save_file_to_image("/TEST.BIN", random.Random(1217).randbytes(32768))
    c.close_disk()
    assert c.open_disk(str(src))
    choices = c.driver.layout_candidates
    assert c.export_disk(str(dst), "IMG")
    assert c.driver.layout_candidates == choices
    with pytest.raises(PermissionError, match="Ambiguous"):
        c.delete_item("/TEST.BIN")
    c.close_disk()
    assert dst.read_bytes() == src.read_bytes()
