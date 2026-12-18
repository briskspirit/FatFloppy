"""Match RT-11 stored offsets to physical RX and logical-view sectors."""

import pytest

from fatfloppy.core.controller import DiskController


@pytest.mark.parametrize(
    "profile,sector_size",
    [
        ("rt11_rx01", 128),
        ("rt11_rx02", 256),
        ("rt11_rx50", 512),
        ("rt11_logical_494", 512),
    ],
)
def test_block_spans_include_padding_and_preserve_skew(tmp_path, profile, sector_size):
    controller = DiskController()
    image = tmp_path / "rt11.img"
    try:
        assert controller.format_disk_media(profile, file_path=str(image))
        # Distinct 128-byte fragments reveal changes in sector order even
        # within a single 512-byte block. End in the middle of a block.
        payload = b"".join(bytes([n]) * 128 for n in range(65, 100)) + b"END"
        assert controller.write_file("/FILE.BIN", payload)
        raw = image.read_bytes()
        expected = payload.ljust(9 * 512, b"\0")
        fs = controller.filesystem
        spans = list(fs.iter_file_spans("/file.bin"))
        assert len(spans) == len(expected) // sector_size
        recovered = bytearray()
        for span in spans:
            assert span.role == "data"
            assert span.sector_offset == 0
            assert span.file_offset == len(recovered)
            assert span.length == sector_size
            sector = controller.disk.inspect_sector(span.lba).data
            start = span.lba * sector_size
            assert sector == raw[start : start + sector_size]
            recovered.extend(sector)
        assert recovered == controller.read_stored_file("/FILE.BIN") == expected
        if profile.startswith("rt11_rx"):
            assert [s.lba for s in spans] != sorted(s.lba for s in spans)
        with pytest.raises(FileNotFoundError):
            list(fs.iter_file_spans("/MISSING.BIN"))
        assert image.read_bytes() == raw
    finally:
        controller.close_disk()
