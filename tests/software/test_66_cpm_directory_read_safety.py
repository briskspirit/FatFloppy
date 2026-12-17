"""Partial CP/M directories are for browsing, not mutations or transfers."""

from unittest.mock import patch

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.image_verification import inventory
from fatfloppy.gui.extraction import Extraction, Output


@pytest.fixture
def populated_cpm(tmp_path):
    controller = DiskController()
    profile_name = "cpm_8_sssd_250k"
    profile = controller.get_format_by_name(profile_name)
    image = tmp_path / "directory.img"
    image.write_bytes(bytes(profile.physical_format.total_bytes))
    assert controller.open_disk(
        str(image), disk_type="IMG", format_info={"format_name": profile_name}
    )
    assert controller.format_disk_media(profile_name)
    fs = controller.filesystem
    fs.write_file("/VISIBLE.BIN", b"V" * 1024)
    for index in range(3):
        fs.write_file(f"/EMPTY{index}.BIN", b"")
    fs.write_file("/KEEP.BIN", b"K" * 1024)
    for index in range(3):
        fs.delete(f"/EMPTY{index}.BIN")
    assert [entry.name for entry in fs.list_directory("/")] == [
        "VISIBLE.BIN",
        "KEEP.BIN",
    ]
    yield controller, image
    controller.close_disk()


@pytest.fixture
def cpm_image(populated_cpm):
    controller, image = populated_cpm
    return controller.filesystem, image


@pytest.mark.parametrize("operation", ["create", "replace", "delete"])
@pytest.mark.parametrize("fault", ["read_error", "short_sector"])
@pytest.mark.parametrize("cache_partial", [False, True])
def test_incomplete_directory_rejects_mutation(
    cpm_image, operation, fault, cache_partial
):
    fs, image = cpm_image
    before = image.read_bytes()
    original_read = fs._read_logical_sector

    def failing_read(track, sector):
        if (track, sector) == (fs.dpb.off, 1):
            if fault == "short_sector":
                return original_read(track, sector)[:32]
            raise OSError("Injected unreadable directory sector")
        return original_read(track, sector)

    fs._cached_directory = None
    with patch.object(fs, "_read_logical_sector", side_effect=failing_read):
        if cache_partial:
            assert "VISIBLE.BIN" in [entry.name for entry in fs.list_directory("/")]
        with pytest.raises(OSError, match="directory"):
            if operation == "delete":
                fs.delete("/VISIBLE.BIN")
            else:
                target = "/NEW.BIN" if operation == "create" else "/VISIBLE.BIN"
                fs.write_file(target, b"N" * 2048)

    fs.disk.flush()
    assert image.read_bytes() == before
    fs._cached_directory = None
    assert [entry.name for entry in fs.list_directory("/")] == [
        "VISIBLE.BIN",
        "KEEP.BIN",
    ]
    assert fs.read_file("/VISIBLE.BIN") == b"V" * 1024
    assert fs.read_file("/KEEP.BIN") == b"K" * 1024


def test_recovered_directory_prefix_remains_readable(cpm_image):
    fs, image = cpm_image
    before = image.read_bytes()
    original_read = fs._read_logical_sector

    def failing_read(track, sector):
        if (track, sector) == (fs.dpb.off, 1):
            raise OSError("Injected unreadable directory sector")
        return original_read(track, sector)

    fs._cached_directory = None
    with patch.object(fs, "_read_logical_sector", side_effect=failing_read):
        assert [entry.name for entry in fs.list_directory("/")] == ["VISIBLE.BIN"]
        assert fs.read_file("/VISIBLE.BIN") == b"V" * 1024
    assert image.read_bytes() == before


@pytest.mark.parametrize("operation", ["replace", "delete"])
def test_directory_reread_failure_does_not_remove_old_entry(cpm_image, operation):
    fs, image = cpm_image
    before = image.read_bytes()
    original_read = fs._read_logical_sector
    target_sector_reads = 0

    def failing_reread(track, sector):
        nonlocal target_sector_reads
        if (track, sector) == (fs.dpb.off, 1):
            target_sector_reads += 1
            if target_sector_reads > 1:
                raise OSError("Injected directory reread failure")
        return original_read(track, sector)

    fs._cached_directory = None
    with (
        patch.object(fs, "_read_logical_sector", side_effect=failing_reread),
        pytest.raises(OSError, match="directory"),
    ):
        if operation == "delete":
            fs.delete("/KEEP.BIN")
        else:
            fs.write_file("/KEEP.BIN", b"N" * 1024)
    fs.disk.flush()
    assert image.read_bytes() == before
    fs._cached_directory = None
    assert fs.read_file("/KEEP.BIN") == b"K" * 1024


def test_import_cannot_replace_a_file_beyond_a_cached_directory_prefix(tmp_path):
    controller = DiskController()
    path = tmp_path / "partial.img"
    try:
        assert controller.format_disk_media("cpm_5.25_100k", file_path=str(path))
        for index in range(4):
            assert controller.write_file(f"/EMPTY{index}.BIN", b"")
        assert controller.write_file("/U1:KEEP.BIN", b"original")
        before = path.read_bytes()
        fs = controller.filesystem
        read = fs._read_logical_sector

        def transient_failure(track, sector):
            if (track, sector) == (fs.dpb.off, 1):
                raise OSError("temporary read failure")
            return read(track, sector)

        with patch.object(fs, "_read_logical_sector", transient_failure):
            assert len(controller.list_directory("/")) == 4
            with pytest.raises(OSError, match="directory"):
                fs.resolve_import_path("/", "U1:KEEP.BIN")

        # The failing read is gone, but a recovery listing is still cached.
        with pytest.raises(FileExistsError, match="KEEP.BIN"):
            controller.import_file("/", "u1:keep.bin", b"replacement")
        assert path.read_bytes() == before
        assert controller.import_file("/", "U0:KEEP.BIN", b"new")
        assert controller.read_file("/U0:KEEP.BIN").startswith(b"new")
        assert controller.read_file("/U1:KEEP.BIN").startswith(b"original")
    finally:
        controller.close_disk()


def test_transfer_rescans_after_a_partial_directory_read(populated_cpm, tmp_path):
    controller, image = populated_cpm
    before = image.read_bytes()
    fs = controller.filesystem
    read = fs._read_logical_sector

    def transient_failure(track, sector):
        if (track, sector) == (fs.dpb.off, 1):
            raise OSError("temporary read failure")
        return read(track, sector)

    folder = tmp_path / "recovered"
    output = Output("/", folder, True)
    fs._cached_directory = None
    with patch.object(fs, "_read_logical_sector", transient_failure):
        assert [entry["name"] for entry in controller.list_directory()] == [
            "VISIBLE.BIN"
        ]
        with pytest.raises(OSError, match="directory"):
            controller.list_directory_strict()
        with pytest.raises(OSError, match="directory"):
            inventory(fs)
        result = Extraction(controller).run([output])
        assert "0 copied, 0 partial, 0 skipped, 1 failed." in result.summary()
        assert not folder.exists()
        assert controller.read_file("/VISIBLE.BIN") == b"V" * 1024
        # A single readable prefix may be recovered to a new destination,
        # but subsequent extents may be hidden beyond the unreadable sector.
        target = tmp_path / "visible"
        result = Extraction(controller).run([Output("/U0:VISIBLE.BIN", target, False)])
        assert result.partial == ["/U0:VISIBLE.BIN"]
        assert target.read_bytes() == b"V" * 1024

    # A second transfer must include the previously unreadable entry.
    result = Extraction(controller).run([output])
    assert result.summary() == "2 copied, 0 partial, 0 skipped, 0 failed."
    assert (folder / "VISIBLE.BIN").read_bytes() == b"V" * 1024
    assert (folder / "KEEP.BIN").read_bytes() == b"K" * 1024
    assert image.read_bytes() == before
