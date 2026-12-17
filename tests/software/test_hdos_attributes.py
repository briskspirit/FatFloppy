"""Protect HDOS W files and carry file flags across replacement."""

import pytest

from fatfloppy.core.controller import DiskController


@pytest.fixture
def marked_image(tmp_path):
    controller = DiskController()
    image = tmp_path / "flags.img"

    def make(flags):
        assert controller.format_disk_media("hdos_5.25_100k", file_path=str(image))
        assert controller.write_file("/NOTE.TXT", b"original")
        assert controller.write_file("/NEIGHBR.TXT", b"keep")
        controller.close_disk()
        raw = bytearray(image.read_bytes())
        slot = raw.index(b"NOTE    TXT")
        raw[slot + 14] = flags
        raw[slot + 19 : slot + 21] = b"\x21\x14"
        image.write_bytes(raw)
        assert controller.open_disk(str(image))
        return controller, image, slot

    yield make
    controller.close_disk()


@pytest.mark.parametrize("operation", ["write", "empty", "staged", "delete"])
def test_write_protected_file_is_unchanged(marked_image, operation):
    controller, image, _ = marked_image(0xF0)
    before = image.read_bytes()
    with pytest.raises(PermissionError, match="write-protected"):
        if operation == "delete":
            controller.filesystem.delete("/NOTE.TXT")
        elif operation == "staged":
            controller.save_file_to_image("/NOTE.TXT", b"new")
        else:
            controller.write_file("/NOTE.TXT", b"" if operation == "empty" else b"new")
    controller.close_disk()
    assert image.read_bytes() == before


@pytest.mark.parametrize("flags", [0x80, 0xCF, 0xD0])
def test_edit_keeps_flags_and_creation_date_and_respects_contiguity(
    marked_image, flags
):
    controller, image, slot = marked_image(flags)
    assert controller.save_file_to_image("/NOTE.TXT", b"n" * 1024)
    controller.close_disk()
    raw = image.read_bytes()
    assert raw[slot + 14] == flags
    assert raw[slot + 19 : slot + 21] == b"\x21\x14"
    if flags & 0x10:
        assert raw[slot + 17] == raw[slot + 16] + 1
    assert controller.open_disk(str(image))
    assert controller.read_file("/NOTE.TXT") == b"n" * 1024
    assert controller.read_file("/NEIGHBR.TXT") == b"keep"


def test_contiguous_edit_refuses_scattered_space_before_writing(marked_image):
    controller, image, _ = marked_image(0x10)
    free, _ = controller.get_free_space()
    assert controller.write_file("/FILL.BIN", bytes(free - 512))
    before = image.read_bytes()
    with pytest.raises(OSError, match="contiguous"):
        controller.write_file("/NOTE.TXT", b"n" * 1024)
    controller.close_disk()
    assert image.read_bytes() == before
