"""CP/M mutations must not reclaim blocks with conflicting owners."""

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.img import IMGImageDriver
from fatfloppy.core.filesystems.cpm_fs import CPMDiskParameterBlock, CPMFilesystem
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat


def _image(tmp_path, pointers):
    physical = PhysicalFormat(
        cylinders=33,
        heads=1,
        rpm=360,
        heads_inverted=False,
        bytes_per_sector=128,
        track_formats=[TrackFormat(0, 32, 0, 0, 32, "FM", 250, 1, 128)],
    )
    dpb = CPMDiskParameterBlock(
        spt=32,
        bsh=3,
        blm=7,
        exm=0,
        dsm=127,
        drm=63,
        al0=0xC0,
        off=1,
    )
    raw = bytearray(physical.total_bytes)
    raw[4096:6144] = b"\xe5" * 2048
    for slot, blocks in enumerate(pointers):
        entry = bytearray(32)
        entry[1:12] = (f"FILE{slot}".ljust(8) + "BIN").encode("ascii")
        entry[15] = len(blocks)
        entry[16 : 16 + len(blocks)] = bytes(blocks)
        raw[4096 + slot * 32 : 4096 + (slot + 1) * 32] = entry
    raw[6144:6272] = b"A" * 128
    raw[7168:7296] = b"B" * 128
    image = tmp_path / "ownership.img"
    image.write_bytes(raw)
    disk = Disk(IMGImageDriver(str(image)))
    disk.set_geometry(physical)
    fs = CPMFilesystem(disk, dpb)
    assert fs.get_validity_score() >= fs.validity_threshold
    return fs, image


@pytest.mark.parametrize("operation", ["create", "replace", "delete"])
@pytest.mark.parametrize("pointers", [[[2], [2]], [[2, 2]], [[1, 2, 3, 4, 5]]])
def test_conflicting_allocations_block_mutation_without_changing_bytes(
    tmp_path, operation, pointers
):
    fs, image = _image(tmp_path, pointers)
    before = image.read_bytes()
    listing = fs.list_directory("/")
    contents = [fs.read_file("/" + item.name) for item in listing]

    with pytest.raises(OSError, match="allocation"):
        if operation == "delete":
            fs.delete("/FILE0.BIN")
        else:
            name = "/NEW.BIN" if operation == "create" else "/FILE0.BIN"
            fs.write_file(name, b"N" * 128)

    fs.disk.flush()
    assert image.read_bytes() == before
    assert fs.list_directory("/") == listing
    assert [fs.read_file("/" + item.name) for item in listing] == contents


def test_healthy_replacement_and_deletion_preserve_other_owners(tmp_path):
    fs, image = _image(tmp_path, [[2], [3]])
    other = fs.read_file("/FILE1.BIN")
    fs.write_file("/FILE0.BIN", b"N" * 2048)
    assert fs.read_file("/FILE0.BIN") == b"N" * 2048
    assert fs.read_file("/FILE1.BIN") == other
    fs.delete("/FILE0.BIN")
    assert [(item.name, item.size) for item in fs.list_directory("/")] == [
        ("FILE1.BIN", 128)
    ]
    assert fs.read_file("/FILE1.BIN") == other
    assert image.exists()


@pytest.mark.parametrize("operation", ["create", "replace", "delete"])
def test_out_of_range_pointer_is_not_reclaimed(tmp_path, operation):
    # Four valid pointers keep the permissive recognition score above its
    # threshold. Recognition must not authorize writing the invalid fifth.
    fs, image = _image(tmp_path, [[2, 3, 4, 5, 128]])
    before = image.read_bytes()
    with pytest.raises(OSError, match="allocation"):
        if operation == "delete":
            fs.delete("/FILE0.BIN")
        else:
            name = "/NEW.BIN" if operation == "create" else "/FILE0.BIN"
            fs.write_file(name, b"N" * 128)
    fs.disk.flush()
    assert image.read_bytes() == before
