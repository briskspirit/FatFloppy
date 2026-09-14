"""CBM mutation must preserve every live owner of a sector on damaged disks."""

import pytest

from fatfloppy.core.disk import Disk
from fatfloppy.core.drivers.cbm_image import CBMImageDriver
from fatfloppy.core.filesystems.cbm_fs import CBMFilesystem
from fatfloppy.core.filesystems.formats.cbm_formats import CBM_FORMATS


def fresh_fs(tmp_path, variant="1541"):
    profile = CBM_FORMATS[
        f"cbm_{variant}_d{ {'1541': '64', '1571': '71', '1581': '81'}[variant] }"
    ]
    path = tmp_path / "disk.img"
    driver = CBMImageDriver(str(path))
    driver.initialize_new_image(profile.physical_format)
    disk = Disk(driver)
    disk.set_geometry(driver.physical_format)
    fs = CBMFilesystem(disk)
    fs.format_fs(profile, volume_label="OWNERS")
    return fs


def patch_entry(fs, name, offset, data):
    t, s, slot, _entry = fs._find_entry(name)
    sector = bytearray(fs._read_ts(t, s))
    sector[32 * slot + offset : 32 * slot + offset + len(data)] = data
    fs._write_ts(t, s, bytes(sector))
    fs.disk.flush()


def disk_bytes(fs):
    return b"".join(
        fs._read_ts(t, s)
        for t in range(1, fs.layout.tracks + 1)
        for s in range(fs.layout.spt(t))
    )


def crosslinked_fs(tmp_path, variant):
    fs = fresh_fs(tmp_path, variant)
    fs.write_file("/ALPHA", b"original shared data")
    fs.write_file("/BETA", b"old beta data")
    alpha = fs._find_entry("/ALPHA")[3]
    patch_entry(fs, "/BETA", 3, alpha[3:5])
    return fs


@pytest.mark.parametrize("variant", ["1541", "1571", "1581"])
def test_check_rejects_shared_file_chain(tmp_path, variant):
    fs = crosslinked_fs(tmp_path, variant)
    assert fs.read_file("/BETA") == b"original shared data"
    assert fs.check() is False


@pytest.mark.parametrize("variant", ["1541", "1571", "1581"])
@pytest.mark.parametrize("operation", ["delete", "replace", "create"])
def test_crosslink_blocks_mutation_without_changing_either_file(
    tmp_path, variant, operation
):
    fs = crosslinked_fs(tmp_path, variant)
    before = disk_bytes(fs)
    with pytest.raises(ValueError, match="[Cc]ross.link|[Ss]hared|[Oo]wner"):
        if operation == "delete":
            fs.delete("/ALPHA")
        else:
            fs.write_file("/ALPHA" if operation == "replace" else "/GAMMA", b"new data")
    assert disk_bytes(fs) == before
    fs.disk.flush()
    reopened = CBMFilesystem(fs.disk)
    assert [entry.name for entry in reopened.list_directory("/")] == ["ALPHA", "BETA"]
    assert (
        reopened.read_file("/ALPHA")
        == reopened.read_file("/BETA")
        == b"original shared data"
    )


@pytest.mark.parametrize("variant", ["1541", "1571", "1581"])
def test_rel_side_sectors_cannot_be_freed_through_another_entry(tmp_path, variant):
    fs = fresh_fs(tmp_path, variant)
    fs.write_file("/RECORDS,r:20", b"R" * 80)
    fs.write_file("/ALIAS", b"alias")
    rel = fs._find_entry("/RECORDS")[3]
    # Both ordinary side sectors and the D81 super side sector are owners.
    patch_entry(fs, "/ALIAS", 3, rel[0x15:0x17])
    before = disk_bytes(fs)
    assert fs.check() is False
    with pytest.raises(ValueError):
        fs.delete("/ALIAS")
    assert disk_bytes(fs) == before
    assert fs.read_file("/RECORDS") == b"R" * 80


def test_directory_sector_cannot_be_freed_as_file_data(tmp_path):
    fs = fresh_fs(tmp_path)
    fs.write_file("/ALIAS", b"alias")
    patch_entry(fs, "/ALIAS", 3, bytes([fs.layout.dir_track, fs.layout.dir_sector]))
    before = disk_bytes(fs)
    assert fs.check() is False
    with pytest.raises(ValueError):
        fs.delete("/ALIAS")
    assert disk_bytes(fs) == before


@pytest.mark.parametrize("operation", ["delete", "replace", "create_partition"])
def test_root_file_cannot_share_a_partition_range(tmp_path, operation):
    fs = fresh_fs(tmp_path, "1581")
    fs.create_directory("/SUB")
    fs.write_file("/SUB/INNER", b"inner file")
    fs.write_file("/ROOT", b"root file")
    sub = fs._sub_fs(fs._find_entry("/SUB")[3])
    patch_entry(fs, "/ROOT", 3, sub._find_entry("/INNER")[3][3:5])
    before = disk_bytes(fs)
    assert fs.check() is False
    with pytest.raises(ValueError):
        if operation == "delete":
            fs.delete_recursive("/SUB")
        elif operation == "replace":
            fs.write_file("/SUB/INNER", b"replacement")
        else:
            fs.create_directory("/NEW")
    assert disk_bytes(fs) == before
    assert fs.read_file("/SUB/INNER") == fs.read_file("/ROOT") == b"inner file"


def test_overlapping_partitions_cannot_be_deleted(tmp_path):
    fs = fresh_fs(tmp_path, "1581")
    fs.create_directory("/FIRST")
    fs.create_directory("/SECOND")
    patch_entry(fs, "/SECOND", 3, fs._find_entry("/FIRST")[3][3:5])
    before = disk_bytes(fs)
    assert fs.check() is False
    with pytest.raises(ValueError):
        fs.delete_recursive("/FIRST")
    assert disk_bytes(fs) == before


@pytest.mark.parametrize("component", ["data", "directory"])
def test_partition_ownership_cannot_escape_its_boundary(tmp_path, component):
    fs = fresh_fs(tmp_path, "1581")
    fs.create_directory("/SUB")
    fs.write_file("/SUB/INNER", b"inner file")
    fs.write_file("/ROOT", b"root file")
    sub = fs._sub_fs(fs._find_entry("/SUB")[3])
    root_ts = fs._find_entry("/ROOT")[3][3:5]
    if component == "data":
        patch_entry(sub, "/INNER", 3, root_ts)
    else:
        dt, ds = sub.layout.dir_track, sub.layout.dir_sector
        sector = bytearray(sub._read_ts(dt, ds))
        sector[:2] = root_ts
        sub._write_ts(dt, ds, bytes(sector))
    before = disk_bytes(fs)
    assert fs.check() is False
    with pytest.raises(ValueError):
        fs.delete("/SUB/INNER")
    assert disk_bytes(fs) == before
    assert fs.read_file("/ROOT") == b"root file"


def test_orphans_warn_but_do_not_prohibit_healthy_mutations(tmp_path):
    fs = fresh_fs(tmp_path)
    fs._bam.set_allocated(1, 0)
    fs._bam.flush()
    fs.write_file("/KEEP", b"keep")
    assert fs.check() is True
    fs.delete("/KEEP")
    assert fs.list_directory("/") == []
    assert fs.check() is True
    assert not fs._bam.is_free(1, 0)
