"""HDOS must reconcile live file owners before trusting allocation metadata."""

import struct

import pytest

from fatfloppy.core.controller import DiskController


def _open(image):
    controller = DiskController()
    assert controller.open_disk(
        str(image), disk_type="IMG", format_info={"format_name": "hdos_5.25_100k"}
    )
    return controller


def _image(tmp_path, corruption):
    image = tmp_path / "ownership.h8d"
    creator = DiskController()
    profile = creator.get_format_by_name("hdos_5.25_100k")
    image.write_bytes(bytes(profile.physical_format.total_bytes))
    creator = _open(image)
    assert creator.format_disk_media(profile.name)
    assert creator.write_file("/FIRST.BIN", b"A" * 512)
    assert creator.write_file("/SECOND.BIN", b"B" * 512)
    creator.close_disk()
    raw = bytearray(image.read_bytes())
    directory = struct.unpack_from("<H", raw, 9 * 256 + 3)[0] * 256
    grt = struct.unpack_from("<H", raw, 9 * 256 + 5)[0] * 256
    first_group = raw[directory + 16]
    if corruption == "shared":
        raw[directory + 23 + 16 : directory + 23 + 19] = raw[
            directory + 16 : directory + 19
        ]
    elif corruption == "free_owned":
        old_free = raw[grt]
        raw[grt] = first_group
        raw[grt + first_group] = old_free
    elif corruption in ("free_directory", "free_rgt", "free_boot"):
        lba = {"free_directory": directory // 256, "free_rgt": 10, "free_boot": 2}[
            corruption
        ]
        group = (lba - 2) // 2 + 1
        raw[grt + group] = raw[grt]
        raw[grt] = group
    elif corruption == "locked":
        raw[10 * 256 + raw[grt]] = 0xFF
    elif corruption == "file_directory":
        raw[directory + 16] = (directory // 256 - 2) // 2 + 1
        raw[directory + 17] = raw[directory + 16]
    image.write_bytes(raw)
    return _open(image), image


@pytest.mark.parametrize("operation", ["create", "replace", "delete"])
@pytest.mark.parametrize(
    "corruption",
    [
        "shared",
        "free_owned",
        "free_directory",
        "free_rgt",
        "free_boot",
        "locked",
        "file_directory",
    ],
)
def test_ambiguous_allocations_refuse_mutation_and_preserve_image(
    tmp_path, operation, corruption
):
    controller, image = _image(tmp_path, corruption)
    fs = controller.filesystem
    before = image.read_bytes()
    listing = fs.list_directory("/")
    contents = {entry.name: fs.read_file("/" + entry.name) for entry in listing}
    with pytest.raises(OSError, match="allocation"):
        if operation == "delete":
            fs.delete("/FIRST.BIN")
        else:
            name = "/NEW.BIN" if operation == "create" else "/FIRST.BIN"
            fs.write_file(name, b"N" * 512)
    fs.disk.flush()
    assert image.read_bytes() == before
    assert fs.list_directory("/") == listing
    assert {entry.name: fs.read_file("/" + entry.name) for entry in listing} == contents
    controller.close_disk()


@pytest.mark.parametrize("operation", ["create", "replace", "delete"])
def test_unread_directory_tail_prevents_using_a_cached_prefix(
    tmp_path, monkeypatch, operation
):
    controller, image = _image(tmp_path, None)
    fs = controller.filesystem
    fs.list_directory("/")
    original = fs._read_lba
    first_directory = fs.label.dir_start_block
    # Make the first directory page full of unused slots rather than ending it,
    # then link a second page whose read fails. The target remains on page one.
    raw = bytearray(image.read_bytes())
    first = first_directory * 256
    raw[first + 46 : first + 506] = b"\xff" * 460
    struct.pack_into("<H", raw, first + 510, 200)
    image.write_bytes(raw)
    controller.close_disk()
    controller = _open(image)
    fs = controller.filesystem
    original = fs._read_lba

    def read(lba):
        if lba == 200:
            raise OSError("unreadable directory tail")
        return original(lba)

    monkeypatch.setattr(fs, "_read_lba", read)
    before = image.read_bytes()
    with pytest.raises(OSError, match="directory"):
        if operation == "delete":
            fs.delete("/FIRST.BIN")
        else:
            name = "/NEW.BIN" if operation == "create" else "/FIRST.BIN"
            fs.write_file(name, b"N" * 512)
    fs.disk.flush()
    assert image.read_bytes() == before
    controller.close_disk()


def test_healthy_replacement_delete_and_reuse_keep_other_file(tmp_path):
    controller, image = _image(tmp_path, None)
    fs = controller.filesystem
    other = fs.read_file("/SECOND.BIN")
    fs.write_file("/FIRST.BIN", b"N" * 1536)
    assert fs.read_file("/FIRST.BIN") == b"N" * 1536
    fs.delete("/FIRST.BIN")
    fs.write_file("/NEW.BIN", b"C" * 512)
    assert sorted((entry.name, entry.size) for entry in fs.list_directory("/")) == [
        ("NEW.BIN", 512),
        ("SECOND.BIN", 512),
    ]
    assert fs.read_file("/SECOND.BIN") == other
    assert image.exists()
    controller.close_disk()


@pytest.mark.parametrize("overlap", ["grt", "directory_page"])
def test_overlapping_metadata_sectors_refuse_even_an_empty_write(
    tmp_path, monkeypatch, overlap
):
    controller, image = _image(tmp_path, None)
    controller.close_disk()
    raw = bytearray(image.read_bytes())
    directory = struct.unpack_from("<H", raw, 9 * 256 + 3)[0]
    grt = struct.unpack_from("<H", raw, 9 * 256 + 5)[0]
    if overlap == "grt":
        struct.pack_into("<H", raw, 9 * 256 + 3, grt)
        raw[grt * 256 : (grt + 2) * 256] = bytes(512)
    else:
        raw[directory * 256 : (directory + 3) * 256] = bytes(768)
        struct.pack_into("<H", raw, directory * 256 + 510, directory + 1)
        raw[grt * 256] = 0
    image.write_bytes(raw)
    controller = _open(image)
    fs = controller.filesystem
    before = image.read_bytes()
    writes = []
    original = fs._write_lba

    def write(lba, data):
        writes.append(lba)
        return original(lba, data)

    monkeypatch.setattr(fs, "_write_lba", write)
    with pytest.raises(OSError, match="overlap"):
        fs.write_file("/EMPTY.TXT", b"")
    assert writes == []
    fs.disk.flush()
    assert image.read_bytes() == before
    controller.close_disk()


def test_partial_listing_cannot_hide_an_import_conflict(tmp_path, monkeypatch):
    controller, image = _image(tmp_path, None)
    try:
        fs = controller.filesystem
        before = image.read_bytes()
        fs.list_directory("/")
        fs._init_completed = False
        original = fs._read_lba

        def read(lba):
            if lba == fs.label.dir_start_block:
                raise OSError("temporary directory failure")
            return original(lba)

        with monkeypatch.context() as patch:
            patch.setattr(fs, "_read_lba", read)
            assert controller.list_directory() == []
            with pytest.raises(OSError, match="directory"):
                controller.list_directory_strict()
            with pytest.raises(OSError, match="directory"):
                fs.resolve_import_path("/", "SECOND.BIN")

        # The recovery cache is still empty after the read fault clears.
        # A create-only import must check the disk again before replacement.
        assert controller.list_directory() == []
        with pytest.raises(FileExistsError, match="second.bin"):
            controller.import_file("/", "second.bin", b"replacement")
        assert image.read_bytes() == before
        assert [entry["name"] for entry in controller.list_directory_strict()] == [
            "FIRST.BIN",
            "SECOND.BIN",
        ]
        assert controller.import_file("/", "NEW.BIN", b"new")
        assert controller.read_file("/SECOND.BIN") == b"B" * 512
        assert controller.read_file("/NEW.BIN").startswith(b"new")
    finally:
        controller.close_disk()
