"""HDOS file spans use stored sectors, including padding but excluding group slack."""

from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController


@pytest.fixture
def controller():
    disk = DiskController()
    yield disk
    disk.close_disk()


def assert_stored_bytes(controller, path):
    spans = list(controller.filesystem.iter_file_spans(path))
    recovered = bytearray()
    for span in spans:
        assert span.sector_offset == 0
        assert span.length == 256
        if span.role == "slack":
            assert span.file_offset is None
            continue
        assert span.role == "data"
        assert span.file_offset == len(recovered)
        recovered.extend(controller.disk.inspect_sector(span.lba).data)
    assert recovered == controller.read_stored_file(path)
    return spans


@pytest.mark.parametrize("extension", ["h8d", "h17disk"])
def test_hdos_images_preserve_sector_order(controller, extension):
    image = (
        Path(__file__).parents[1] / "resources" / "HDOS" / f"HDOS_2-0_TEST.{extension}"
    )
    assert controller.open_disk(str(image))
    spans = assert_stored_bytes(controller, "/asm.abs")
    assert spans[-1].role == "slack"
    assert spans[-1].lba == spans[-2].lba + 1


def test_fragmented_file_distinguishes_stored_padding_and_unused_sector(
    controller, tmp_path
):
    image = tmp_path / "hdos.img"
    assert controller.format_disk_media("hdos_5.25_100k", file_path=str(image))
    assert controller.write_file("/FILE.TXT", b"start")
    assert controller.write_file("/OTHER.BIN", b"other")
    payload = b"A" * 512 + b"end"
    assert controller.write_file("/FILE.TXT", payload)
    assert controller.write_file("/EMPTY.BIN", b"")
    before = image.read_bytes()
    spans = assert_stored_bytes(controller, "/FILE.TXT")
    assert [s.file_offset for s in spans] == [0, 256, 512, None]
    assert spans[2].lba > spans[1].lba + 1
    assert spans[-1].role == "slack"
    assert controller.read_file("/FILE.TXT") == payload
    assert controller.read_stored_file("/FILE.TXT") == payload.ljust(768, b"\0")
    assert assert_stored_bytes(controller, "/EMPTY.BIN") == []
    assert image.read_bytes() == before


def test_damaged_hdos_chain_has_no_invented_file_positions(controller, tmp_path):
    image = tmp_path / "broken.img"
    assert controller.format_disk_media("hdos_5.25_100k", file_path=str(image))
    assert controller.write_file("/BROKEN.BIN", b"X" * 768)
    fs = controller.filesystem
    first, _ = fs.get_file_allocation_units("/BROKEN.BIN")
    fs._grt[first] = first
    assert fs.read_file_raw("/BROKEN.BIN") == b"X" * 512
    with pytest.raises(OSError, match="group chain"):
        list(fs.iter_file_spans("/BROKEN.BIN"))
