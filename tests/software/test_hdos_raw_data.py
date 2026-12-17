"""Sector-exact HDOS reads are independent of the text display heuristic."""

import pytest

from fatfloppy.core.controller import DiskController


@pytest.mark.parametrize(
    "path,payload",
    [
        ("/BINARY.BIN", b"A" * 240 + bytes(16)),
        ("/TEXT.TXT", b"letter\r\n"),
        ("/MULTI.DAT", b"A" * 743 + bytes(25)),
        ("/ZERO.BIN", bytes(256)),
        ("/EMPTY.BIN", b""),
    ],
    ids=["printable-binary", "text", "several-groups", "all-zero", "empty"],
)
def test_raw_read_preserves_all_stored_bytes_after_reopen(tmp_path, path, payload):
    image = tmp_path / "raw.img"
    controller = DiskController()
    try:
        assert controller.format_disk_media("hdos_5.25_100k", file_path=str(image))
        assert controller.write_file(path, payload)
        controller.close_disk()
        assert controller.open_disk(str(image))
        fs = controller.filesystem
        (entry,) = fs.list_directory("/")
        raw = fs.read_file_raw(path)
        assert len(raw) == entry.size
        assert raw == payload + bytes((-len(payload)) % 256)
        if path == "/TEXT.TXT":
            assert fs.read_file(path) == payload
    finally:
        controller.close_disk()
