"""Typed 8.3 names must stay addressable under the on-disk representation."""

from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController


@pytest.fixture
def disk(tmp_path):
    image = tmp_path / "typed.img"
    controller = DiskController()
    assert controller.format_disk_media("ibm_5.25_160k", file_path=str(image))
    try:
        yield controller, image
    finally:
        controller.close_disk()


@pytest.mark.parametrize(
    "name",
    [
        "漢字.TXT",
        "README.漢",
        "naïve.txt",
        "STRASSEß",
        "ß.TXT",
        "a.b.c",
        "F\x00OO",
        "A\x7fB",
        "NOTE.TXT ",
        ".",
        "..",
    ],
)
def test_unsupported_typed_names_fail_before_allocating(disk, name, monkeypatch):
    controller, image = disk
    before = image.read_bytes()
    writes = []
    monkeypatch.setattr(
        controller.disk, "write_sector", lambda *args: writes.append(args)
    )
    with pytest.raises(ValueError):
        controller.filesystem.write_file("/" + name, b"payload")
    if "." not in name or name in (".", ".."):
        with pytest.raises(ValueError):
            controller.filesystem.create_directory("/" + name)
    assert writes == []
    assert image.read_bytes() == before


def test_cp437_names_can_be_created_read_and_deleted_after_reopen(disk):
    controller, image = disk
    assert controller.create_directory("/café")
    assert controller.write_file("/café/£7.bin", b"payload")
    controller.close_disk()
    assert controller.open_disk(str(image))
    assert [e["name"] for e in controller.list_directory("/CAFÉ")] == ["£7.BIN"]
    assert controller.read_file("/CAFÉ/£7.BIN") == b"payload"
    assert controller.delete_item_recursive("/CAFÉ")
    assert controller.list_directory("/") == []


def test_extended_name_does_not_break_legacy_fat_detection(tmp_path):
    source = Path(__file__).parents[1] / "resources" / "dos86" / "86dos_110_scp.imd"
    image = tmp_path / "legacy.imd"
    image.write_bytes(source.read_bytes())
    controller = DiskController()
    try:
        assert controller.open_disk(str(image))
        original = controller.read_file("/COMMAND.COM")
        assert controller.write_file("/café.bin", b"new")
        controller.close_disk()
        assert controller.open_disk(str(image))
        assert controller.read_file("/CAFÉ.BIN") == b"new"
        assert controller.read_file("/COMMAND.COM") == original
    finally:
        controller.close_disk()


def test_existing_sharp_s_is_distinct_from_two_ascii_letters(disk):
    controller, image = disk
    assert controller.write_file("/A.TXT", b"sharp s")
    assert controller.write_file("/SS.TXT", b"double s")
    controller.close_disk()
    # CP437 E1 is a legitimate one-byte name on older disks.
    raw = image.read_bytes()
    assert raw.count(b"A       TXT") == 1
    image.write_bytes(raw.replace(b"A       TXT", b"\xe1       TXT"))
    assert controller.open_disk(str(image))
    assert controller.read_file("/ß.TXT") == b"sharp s"
    assert controller.read_file("/ss.txt") == b"double s"
    assert controller.get_file_allocation_units(
        "/ß.TXT"
    ) != controller.get_file_allocation_units("/SS.TXT")
    assert controller.write_file("/SS.TXT", b"new double s")
    assert controller.read_file("/ss.txt") == b"new double s"
    assert controller.read_file("/ß.TXT") == b"sharp s"
    assert controller.delete_item("/ss.txt")
    controller.close_disk()
    assert controller.open_disk(str(image))
    assert [row["name"] for row in controller.list_directory()] == ["ß.TXT"]
    assert controller.read_file("/ß.TXT") == b"sharp s"


def test_duplicate_dos_name_does_not_silently_pick_one_entry(disk):
    controller, image = disk
    assert controller.write_file("/A.TXT", b"one")
    assert controller.write_file("/B.TXT", b"two")
    controller.close_disk()
    raw = image.read_bytes().replace(b"B       TXT", b"a       TXT")
    image.write_bytes(raw)
    assert controller.open_disk(str(image))
    with pytest.raises(OSError, match="Ambiguous FAT"):
        controller.filesystem.read_file("/a.txt")
    with pytest.raises(OSError, match="Ambiguous FAT"):
        controller.write_file("/A.TXT", b"new")
    with pytest.raises(OSError, match="Ambiguous FAT"):
        controller.delete_item("/A.TXT")
    assert image.read_bytes() == raw
