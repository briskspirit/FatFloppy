"""Direct writes must preserve a live chain until its replacement is verified."""

import pytest

from fatfloppy.core.controller import DiskController

ORIGINAL = b"orig" * 192
UPDATED = b"next" * 300


@pytest.fixture
def disk(tmp_path):
    controller = DiskController()
    image = tmp_path / "replace.img"
    assert controller.format_disk_media("ibm_5.25_160k", file_path=str(image))
    assert controller.write_file("/OLD.BIN", ORIGINAL)
    assert controller.write_file("/OTHER.BIN", b"keep")
    try:
        yield controller, image
    finally:
        controller.close_disk()


@pytest.mark.parametrize("failure", ["partial", "silent", "flush"])
def test_direct_data_failure_keeps_old_entry_and_chain(disk, monkeypatch, failure):
    controller, image = disk
    fs = controller.filesystem
    before = fs.get_free_space()
    write = fs._write_cluster_chain_data
    flush = fs.disk.flush

    def fail_write(clusters, data):
        if failure == "partial":
            write(clusters[:1], data[:512])
            raise OSError("short write")
        write(clusters, b"x" * len(data) if failure == "silent" else data)
        if failure == "flush":

            def fail_flush():
                raise OSError("flush failure")

            monkeypatch.setattr(fs.disk, "flush", fail_flush)

    monkeypatch.setattr(fs, "_write_cluster_chain_data", fail_write)
    with pytest.raises(OSError):
        controller.write_file("/OLD.BIN", UPDATED)
    monkeypatch.setattr(fs.disk, "flush", flush)
    assert fs.read_file("/OLD.BIN") == ORIGINAL
    assert fs.get_free_space() == before
    assert not fs.fat_dirty

    controller.close_disk()
    assert controller.open_disk(str(image))
    assert controller.read_file("/OLD.BIN") == ORIGINAL
    assert controller.read_file("/OTHER.BIN") == b"keep"
    assert controller.get_free_space() == before


@pytest.mark.parametrize("failure", ["lost_fat", "lost_directory", "directory_error"])
def test_failed_metadata_switch_preserves_old_chain(disk, monkeypatch, failure):
    controller, image = disk
    fs = controller.filesystem
    write = fs._write_bytes

    def fail_metadata(offset, data):
        if failure == "lost_fat" and offset == fs.fat_start_offset:
            return
        if failure != "lost_fat" and offset == fs.root_dir_start_offset:
            if failure == "directory_error":
                raise OSError("directory write failed")
            return
        write(offset, data)

    monkeypatch.setattr(fs, "_write_bytes", fail_metadata)
    with pytest.raises(OSError):
        controller.write_file("/OLD.BIN", UPDATED)
    controller.close_disk()
    assert controller.open_disk(str(image))
    assert controller.read_file("/OLD.BIN") == ORIGINAL
    assert controller.read_file("/OTHER.BIN") == b"keep"


def test_direct_replacement_needs_spare_clusters(disk):
    controller, image = disk
    free, _ = controller.get_free_space()
    assert controller.write_file("/FULL.BIN", b"F" * free)
    before = image.read_bytes()
    with pytest.raises(OSError, match="Not enough free space"):
        controller.write_file("/OLD.BIN", b"new")
    assert image.read_bytes() == before
    assert controller.read_file("/OLD.BIN") == ORIGINAL


@pytest.mark.parametrize(
    "payload", [b"", b"new", UPDATED], ids=["empty", "short", "long"]
)
def test_direct_replacement_switches_chains_then_reclaims_old_clusters(disk, payload):
    controller, image = disk
    fs = controller.filesystem
    old = set(fs.get_file_allocation_units("/OLD.BIN"))
    before = set(fs.get_allocated_units())
    assert controller.write_file("/OLD.BIN", payload)
    controller.close_disk()
    assert controller.open_disk(str(image))
    fs = controller.filesystem
    assert fs.read_file("/OLD.BIN") == payload
    assert fs.read_file("/OTHER.BIN") == b"keep"
    new = set(fs.get_file_allocation_units("/OLD.BIN"))
    assert old.isdisjoint(new)
    assert set(fs.get_allocated_units()) == (before - old) | new


def test_private_staging_copy_can_reuse_clusters_when_full(disk, monkeypatch):
    controller, _ = disk
    free, _ = controller.get_free_space()
    assert controller.write_file("/FULL.BIN", b"F" * free)
    monkeypatch.setattr(controller.filesystem, "_staged_image_write", True)
    assert controller.write_file("/OLD.BIN", b"new")
    assert controller.read_file("/OLD.BIN") == b"new"
    assert controller.read_file("/FULL.BIN") == b"F" * free


def _mark_old_entry(disk, flags):
    controller, image = disk
    controller.close_disk()
    raw = bytearray(image.read_bytes())
    slot = raw.index(b"OLD     BIN")
    raw[slot + 11] = flags
    # Preserve unknown metadata and the original DOS creation/access fields.
    raw[slot + 12 : slot + 22] = bytes(range(10))
    image.write_bytes(raw)
    assert controller.open_disk(str(image))
    return slot


@pytest.mark.parametrize("flags", [0, 0x06, 0x26])
@pytest.mark.parametrize("staged", [False, True])
def test_fat_replacement_keeps_existing_attributes_and_metadata(disk, flags, staged):
    controller, image = disk
    slot = _mark_old_entry(disk, flags)
    metadata = image.read_bytes()[slot : slot + 22]
    replace = controller.save_file_to_image if staged else controller.write_file
    assert replace("/old.bin", UPDATED)
    controller.close_disk()
    assert image.read_bytes()[slot : slot + 22] == metadata
    assert controller.open_disk(str(image))
    assert controller.read_file("/OLD.BIN") == UPDATED


@pytest.mark.parametrize("operation", ["write", "staged", "delete"])
def test_fat_read_only_protection_precedes_mutation(disk, operation):
    controller, image = disk
    _mark_old_entry(disk, 0x07)
    before = image.read_bytes()
    with pytest.raises(PermissionError, match="read-only"):
        if operation == "delete":
            controller.filesystem.delete("/OLD.BIN")
        elif operation == "staged":
            controller.save_file_to_image("/OLD.BIN", UPDATED)
        else:
            controller.write_file("/OLD.BIN", b"")
    controller.close_disk()
    assert image.read_bytes() == before
