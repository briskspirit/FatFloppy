"""Sector updates keep archival IMD metadata byte for byte."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.imd import IMDImageDriver

ARCHIVE_HEADER = b"IMD 1.17:  4/01/1980 11:37:04\r\nCaf\x82  \r\n\r\n\x1a"


@pytest.mark.parametrize(
    "header",
    [ARCHIVE_HEADER, b"IMD no colon\r\n\x1a", b"IMD 1.18: " + b" " * 9000 + b"\x1a"],
    ids=["timestamp-cp437", "no-colon", "long-header"],
)
def test_archive_header_survives_multiple_sector_edits(tmp_path, header):
    path = tmp_path / "archive.imd"
    track = bytes([0, 0, 0, 2, 0, 1, 2, 2, 0xE5, 2, 0xE5])
    path.write_bytes(header + track)
    driver = IMDImageDriver(str(path))
    for sector, data in enumerate([bytes(range(128)), b"A" * 128]):
        driver.write_sector(0, 0, sector, data)
        driver.flush()
        assert path.read_bytes().startswith(header + track[:7])
        assert IMDImageDriver(str(path)).read_sector(0, 0, sector) == data


def test_explicit_imd_comment_edit_is_not_replaced_by_original(tmp_path):
    path = tmp_path / "comment.imd"
    path.write_bytes(ARCHIVE_HEADER + bytes([0, 0, 0, 1, 0, 1, 2, 0xE5]))
    driver = IMDImageDriver(str(path))
    assert driver.comment == "Café"
    driver.comment = "München"
    driver.write_sector(0, 0, 0, b"A" * 128)
    driver.flush()
    assert IMDImageDriver(str(path)).comment == "München"


def test_staged_file_save_retains_raw_imd_header(tmp_path):
    path = tmp_path / "save.imd"
    controller = DiskController()
    try:
        assert controller.format_disk_media(
            "ibm_5.25_160k", file_path=str(path), disk_type="IMD"
        )
    finally:
        controller.close_disk()
    body = path.read_bytes().split(b"\x1a", 1)[1]
    path.write_bytes(ARCHIVE_HEADER + body)
    try:
        assert controller.open_disk(str(path))
        assert controller.save_file_to_image("/NOTE.TXT", b"successful save")
    finally:
        controller.close_disk()
    assert path.read_bytes().startswith(ARCHIVE_HEADER)
    try:
        assert controller.open_disk(str(path))
        assert controller.read_file("/NOTE.TXT") == b"successful save"
    finally:
        controller.close_disk()


def test_edited_header_cannot_terminate_early(tmp_path):
    path = tmp_path / "invalid.imd"
    before = ARCHIVE_HEADER + bytes([0, 0, 0, 1, 0, 1, 2, 0xE5])
    path.write_bytes(before)
    driver = IMDImageDriver(str(path))
    driver.comment = "early\x1aend"
    driver.write_sector(0, 0, 0, b"A" * 128)
    with pytest.raises(ValueError, match="terminator"):
        driver.flush()
    assert path.read_bytes() == before
