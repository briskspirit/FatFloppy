"""Export the inspected bytes without rereading media or overwriting the image."""

import os
from types import SimpleNamespace

import pytest

from fatfloppy.core.sectors import DecodedSector, SectorInfo
from fatfloppy.gui.extraction import Extraction


def sector(data=bytes(128), *, size=128, flags=()):
    info = SectorInfo(42, 1, 0, 3, 9, size, frozenset(flags))
    return DecodedSector(info, data)


@pytest.mark.parametrize("existing", [False, True])
def test_save_exact_inspected_bytes_without_media_access(tmp_path, existing):
    payload = bytes(range(256)) * 2 + bytes(512)
    target = tmp_path / "sector.bin"
    if existing:
        target.write_bytes(b"old contents")
    # No filesystem, driver I/O methods or reread callback are available.
    transfer = Extraction(SimpleNamespace(driver=SimpleNamespace()))
    transfer.save_sector_copy(
        sector(payload, size=1024, flags={"deleted", "compressed"}), target
    )
    assert target.read_bytes() == payload


@pytest.mark.parametrize(
    "inspected",
    [
        sector(None),
        sector(b"", size=0),
        sector(bytes(127)),
        sector(bytes(129)),
        sector(flags={"missing"}),
        sector(flags={"truncated"}),
        sector(flags={"unreadable"}),
    ],
)
def test_unavailable_or_incomplete_data_is_never_published(tmp_path, inspected):
    target = tmp_path / "sector.bin"
    target.write_bytes(b"keep this")
    with pytest.raises(ValueError):
        Extraction(None).save_sector_copy(inspected, target)
    assert target.read_bytes() == b"keep this"


def test_damaged_payload_can_only_be_saved_to_a_new_file(tmp_path):
    transfer = Extraction(None)
    target = tmp_path / "sector.bin"
    data = b"\xff" * 128
    transfer.save_sector_copy(sector(data, flags={"damaged"}), target)
    with pytest.raises(FileExistsError):
        transfer.save_sector_copy(sector(flags={"damaged"}), target)
    assert target.read_bytes() == data


@pytest.mark.parametrize("alias", ["same", "symlink", "hardlink"])
def test_sector_export_protects_mounted_image_and_aliases(tmp_path, alias):
    mounted = tmp_path / "source.img"
    mounted.write_bytes(b"original image")
    target = tmp_path / "out.bin"
    if alias == "hardlink":
        os.link(mounted, target)
    elif alias == "symlink":
        target.symlink_to(mounted.name)
    else:
        target = mounted
    controller = SimpleNamespace(driver=SimpleNamespace(file_path=mounted))
    with pytest.raises(ValueError, match="open disk image"):
        Extraction(controller).save_sector_copy(sector(), target)
    assert mounted.read_bytes() == b"original image"
    assert target.samefile(mounted)


@pytest.mark.parametrize("exists", [False, True])
def test_sector_export_refuses_unrelated_and_dangling_symlinks(tmp_path, exists):
    original = tmp_path / "other.bin"
    if exists:
        original.write_bytes(b"keep this")
    target = tmp_path / "out.bin"
    target.symlink_to(original.name)
    with pytest.raises(FileExistsError):
        Extraction(None).save_sector_copy(sector(), target)
    assert target.is_symlink()
    assert original.exists() == exists
    if exists:
        assert original.read_bytes() == b"keep this"


def test_host_write_failure_leaves_the_original_and_no_staging_file(
    tmp_path, monkeypatch
):
    target = tmp_path / "sector.bin"
    target.write_bytes(b"keep this")

    def fail_sync(_fd):
        raise OSError("storage failure")

    monkeypatch.setattr(os, "fsync", fail_sync)
    with pytest.raises(OSError, match="storage failure"):
        Extraction(None).save_sector_copy(sector(), target)
    assert target.read_bytes() == b"keep this"
    assert list(tmp_path.iterdir()) == [target]
