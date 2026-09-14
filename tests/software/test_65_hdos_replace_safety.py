"""HDOS replacement preflight must preserve data when validation fails."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.filesystems.hdos_fs import DIR_ENTRIES_PER_BLOCK


@pytest.fixture
def hdos_image(tmp_path):
    controller = DiskController()
    profile_name = "hdos_5.25_100k"
    profile = controller.get_format_by_name(profile_name)
    image = tmp_path / "replacement.h8d"
    image.write_bytes(bytes(profile.physical_format.total_bytes))
    assert controller.open_disk(
        str(image), disk_type="IMG", format_info={"format_name": profile_name}
    )
    assert controller.format_disk_media(profile_name)
    yield controller.filesystem, image
    controller.close_disk()


def _snapshot(fs, image):
    fs.disk.flush()
    return (
        image.read_bytes(),
        fs.list_directory("/"),
        fs.get_free_space(),
        bytes(fs._grt),
    )


def test_oversized_replacement_preserves_original_and_all_metadata(hdos_image):
    fs, image = hdos_image
    fs.write_file("/KEEP.TXT", b"Original irreplaceable contents")
    fs.write_file("/OTHER.TXT", b"Unrelated file")
    before = _snapshot(fs, image)

    with pytest.raises(OSError, match="Not enough free space"):
        fs.write_file("/KEEP.TXT", bytes(image.stat().st_size * 2))

    assert _snapshot(fs, image) == before
    assert fs.read_file("/KEEP.TXT") == b"Original irreplaceable contents"
    assert fs.read_file("/OTHER.TXT") == b"Unrelated file"


def test_full_directory_failure_preserves_image_and_allocation(hdos_image):
    fs, image = hdos_image
    for index in range(DIR_ENTRIES_PER_BLOCK):
        fs.write_file(f"/EMPTY{index}.TXT", b"")
    before = _snapshot(fs, image)

    with pytest.raises(OSError, match="directory"):
        fs.write_file("/NEW.BIN", b"N" * 1024)

    assert _snapshot(fs, image) == before


def test_replacement_reuses_directory_slot_when_directory_is_full(hdos_image):
    fs, image = hdos_image
    fs.write_file("/KEEP.TXT", b"Old content")
    for index in range(DIR_ENTRIES_PER_BLOCK - 1):
        fs.write_file(f"/EMPTY{index}.TXT", b"")
    names = [entry.name for entry in fs.list_directory("/")]

    fs.write_file("/KEEP.TXT", b"New content" * 100)

    assert [entry.name for entry in fs.list_directory("/")] == names
    assert fs.read_file("/KEEP.TXT") == b"New content" * 100
    assert image.exists()


@pytest.mark.parametrize("replacement", [b"R" * 1024, b"short", b""])
def test_replacement_can_reclaim_old_groups_on_a_full_disk(hdos_image, replacement):
    fs, image = hdos_image
    initial_free = fs.get_free_space()[0]
    fs.write_file("/KEEP.BIN", b"K" * 1024)
    fs.write_file("/FILL.BIN", b"F" * fs.get_free_space()[0])
    assert fs.get_free_space()[0] == 0
    filler = fs.read_file("/FILL.BIN")
    assert len(filler) == initial_free - 1024

    fs.write_file("/KEEP.BIN", replacement)

    assert sorted(entry.name for entry in fs.list_directory("/")) == [
        "FILL.BIN",
        "KEEP.BIN",
    ]
    assert fs.read_file("/KEEP.BIN") == replacement
    assert fs.read_file("/FILL.BIN") == filler
    expected_free = 1024 - ((len(replacement) + 511) // 512) * 512
    assert fs.get_free_space()[0] == expected_free
    assert image.exists()


def test_corrupt_free_chain_replacement_preserves_original(hdos_image):
    fs, image = hdos_image
    fs.write_file("/KEEP.TXT", b"Original")
    fs._initialize()
    grt = bytearray(fs._grt)
    grt[grt[0]] = grt[0]
    fs._write_lba(fs.label.grt_start_block, bytes(grt))
    fs._init_completed = False
    before = _snapshot(fs, image)

    with pytest.raises(OSError, match="Corrupt GRT free chain"):
        fs.write_file("/KEEP.TXT", b"R" * 2048)

    assert _snapshot(fs, image) == before
    assert fs.read_file("/KEEP.TXT") == b"Original"
