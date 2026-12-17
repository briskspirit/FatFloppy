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
