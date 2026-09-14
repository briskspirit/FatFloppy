"""Recognize empty CP/M files without promoting malformed empty extents."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.img import IMGImageDriver
from fatfloppy.core.filesystems.cpm_fs import CPMDiskParameterBlock, CPMFilesystem
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat


def _entry(name=b"EMPTY   BIN", user=0, ex=0, s2=0, rc=0):
    entry = bytearray(32)
    entry[0] = user
    entry[1:12] = name
    entry[12] = ex
    entry[14] = s2
    entry[15] = rc
    return entry


def _raw_filesystem(tmp_path, entries, *, infer=False, zero_slots=0):
    # Independent on-disk layout: 1 reserved track, 128 2 KiB blocks,
    # 64 directory slots and 32 sequential 128-byte sectors per track.
    physical = PhysicalFormat(
        cylinders=65,
        heads=1,
        rpm=360,
        heads_inverted=False,
        bytes_per_sector=128,
        track_formats=[TrackFormat(0, 64, 0, 0, 32, "FM", 250, 1, 128)],
    )
    dpb = CPMDiskParameterBlock(
        spt=32, bsh=4, blm=15, exm=1, dsm=127, drm=63, al0=0x80, off=1
    )
    raw = bytearray(physical.total_bytes)
    raw[4096:6144] = b"\xe5" * 2048
    for index, entry in enumerate(entries):
        assert len(entry) == 32
        raw[4096 + index * 32 : 4096 + (index + 1) * 32] = entry
    raw[6144 - zero_slots * 32 : 6144] = bytes(zero_slots * 32)
    image = tmp_path / "empty.img"
    image.write_bytes(raw)
    disk = Disk(IMGImageDriver(str(image)))
    disk.set_geometry(physical)
    return CPMFilesystem(disk, None if infer else dpb), image


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("infer", [False, True], ids=["explicit-dpb", "inferred-dpb"])
def test_raw_empty_files_are_recognized_and_read(tmp_path, count, infer):
    entries = [_entry(f"EMPTY{i}  BIN".encode()) for i in range(count)]
    fs, image = _raw_filesystem(tmp_path, entries, infer=infer)
    before = image.read_bytes()

    assert fs.get_validity_score() >= fs.validity_threshold
    assert [(item.name, item.size) for item in fs.list_directory("/")] == [
        (f"EMPTY{i}.BIN", 0) for i in range(count)
    ]
    for i in range(count):
        assert fs.read_file(f"/EMPTY{i}.BIN") == b""
    assert image.read_bytes() == before


@pytest.mark.parametrize(
    "name,user",
    [(b"NOEXT      ", 15), (b"$EMPTY  BIN", 5), (b"EMPTY   \xc2\xc9\xce", 0)],
    ids=["no-extension-user15", "legal-punctuation-user5", "file-attributes"],
)
def test_empty_files_preserve_filename_and_user_compatibility(tmp_path, name, user):
    fs, _ = _raw_filesystem(tmp_path, [_entry(name, user=user)])

    assert fs.get_validity_score() >= fs.validity_threshold
    item = fs.list_directory("/")[0]
    assert item.size == 0
    assert fs.read_file(f"/U{user}:{item.name}") == b""


@pytest.mark.parametrize(
    "entry",
    [
        _entry(rc=1),
        _entry(ex=1),  # EXM=1: RC=0 still represents a preceding 16 KiB extent.
        _entry(s2=1),
        _entry(ex=32),
        _entry(s2=64),
        _entry(name=b"        BIN"),
        _entry(name=b"?       BIN"),
        _entry(name=b"EM PTY  BIN"),
        _entry(name=b"EMPTY\0  BIN"),
        _entry(user=0xFF),
    ],
    ids=[
        "missing-blocks",
        "later-ex",
        "later-s2",
        "reserved-ex",
        "reserved-s2",
        "blank-stem",
        "wildcard",
        "embedded-space",
        "nul-padding",
        "unknown-user",
    ],
)
@pytest.mark.parametrize("with_empty", [False, True], ids=["alone", "mixed"])
def test_malformed_entries_do_not_gain_empty_file_confidence(
    tmp_path, entry, with_empty
):
    entries = ([_entry(b"GOOD    BIN")] if with_empty else []) + [entry]
    fs, _ = _raw_filesystem(tmp_path, entries)

    assert fs.get_validity_score() < fs.validity_threshold


@pytest.mark.parametrize("zero_slots,accepted", [(1, True), (10, False), (63, False)])
def test_empty_file_recognition_preserves_wrong_skew_penalty(
    tmp_path, zero_slots, accepted
):
    fs, _ = _raw_filesystem(tmp_path, [_entry()], zero_slots=zero_slots)

    assert (fs.get_validity_score() >= fs.validity_threshold) is accepted


def test_inference_still_rejects_implausible_empty_filename(tmp_path):
    fs, _ = _raw_filesystem(tmp_path, [_entry(b"^s######v##")], infer=True)

    assert fs.get_validity_score() < fs.validity_threshold


@pytest.mark.parametrize("deleted", [False, True], ids=["formatted", "deleted"])
def test_empty_directory_requires_a_known_layout(tmp_path, deleted):
    entries = [_entry(user=0xE5, rc=5)] if deleted else []
    explicit, _ = _raw_filesystem(tmp_path, entries)
    assert explicit.get_validity_score() >= explicit.validity_threshold
    assert explicit.list_directory("/") == []

    inferred, _ = _raw_filesystem(tmp_path, entries, infer=True)
    assert inferred.get_validity_score() < inferred.validity_threshold


@pytest.mark.parametrize("operation", ["create-empty", "truncate", "delete-last"])
def test_controller_reopens_empty_file_lifecycle(tmp_path, operation):
    image = tmp_path / "lifecycle.img"
    controller = DiskController()
    try:
        assert controller.format_disk_media(
            format_name="cpm_5.25_100k", file_path=str(image), disk_type="IMG"
        )
        if operation != "create-empty":
            controller.write_file("/EMPTY.BIN", b"previous contents")
        if operation == "delete-last":
            controller.filesystem.delete("/EMPTY.BIN")
        else:
            controller.write_file("/EMPTY.BIN", b"")
        controller.flush()
    finally:
        controller.close_disk()

    verifier = DiskController()
    try:
        assert verifier.open_disk(str(image), disk_type="auto")
        assert isinstance(verifier.filesystem, CPMFilesystem)
        expected = [] if operation == "delete-last" else [("EMPTY.BIN", 0)]
        assert [
            (item["name"], item["size"]) for item in verifier.list_directory("/")
        ] == expected
        if expected:
            assert verifier.read_file("/EMPTY.BIN") == b""
        # Reopening also has to leave the filesystem usable for later writes.
        verifier.write_file("/NEXT.BIN", b"next")
        assert verifier.read_file("/NEXT.BIN")[:4] == b"next"
    finally:
        verifier.close_disk()
