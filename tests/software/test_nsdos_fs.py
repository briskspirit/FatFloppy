"""Build controller-order North Star images independently of the reader."""

import struct

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.img import IMGImageDriver
from fatfloppy.core.ownership import Entry, OwnershipIndex
from fatfloppy.core.search import search_contents
from fatfloppy.core.search_pattern import BytePattern


def slot(name, start, length, kind, extra=b"   "):
    return struct.pack("<8sHHB3s", name.ljust(8, b" "), start, length, kind, extra)


def image(bps=512, sides=1):
    raw = bytearray(350 * sides * bps)
    raw[: 4 * bps] = b" " * (4 * bps)
    bit = 128 if bps == 512 else 0
    raw[:16] = slot(b"<*>", 0, 4, bit)
    raw[16:32] = slot(b"5.2", 0, 0, bit)
    raw[32:48] = b" " * 8 + b"\xff" * 8
    raw[48:64] = slot(b"GO", 4, 1, bit + 1, b"\x00\x20 ")
    # Last slot, including the extra directory entries at double density.
    start = 349 if sides == 2 else 348
    raw[4 * bps - 16 : 4 * bps] = slot(b"CHESS/SD", start, 2, bit + 2, b"\1  ")
    raw[start * bps : (start + 2) * bps] = (
        b"First".ljust(bps - 1) + b"AB" + b"Second".ljust(bps - 1, b"\0")
    )
    return raw


@pytest.fixture
def ctrl():
    c = DiskController()
    yield c
    c.close_disk()


@pytest.mark.parametrize(
    "bps,sides,suffix,density",
    [(256, 1, ".NSI", "sssd"), (512, 1, ".dsk", "ssdd"), (512, 2, ".img", "dsdd")],
)
def test_native_northstar(ctrl, tmp_path, bps, sides, suffix, density):
    path = tmp_path / ("Horizon" + suffix)
    raw = image(bps, sides)
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    assert ctrl.detect_format()[0] == "nsdos_5.25_" + density
    fs = ctrl.filesystem
    assert fs.check()
    go, chess = fs.list_directory("/")
    assert go.attributes == "GO 2000H"
    assert chess.path == "/CHESS/SD" and chess.attributes == "BASIC"
    assert fs.display_name(chess.path) == "CHESS/SD"
    assert fs.suggest_host_name(chess.name) == "CHESS_SD"
    assert fs.get_display_info()["Labels / aliases"] == "<*> 5.2"
    start = 349 if sides == 2 else 348
    assert chess.size == 2 * bps
    assert ctrl.read_stored_file(chess.path) == raw[start * bps : (start + 2) * bps]
    assert fs.get_free_space() == (len(raw) - 7 * bps, len(raw))
    assert ctrl.get_file_allocation_units(chess.path) == [start, start + 1]
    classify = fs.get_disk_map_layout()["get_sector_type"]
    assert (
        classify(3) == "directory" and classify(4) == "file" and classify(5) == "free"
    )
    index = OwnershipIndex(fs, [Entry(chess.path, chess.name, "/", size=chess.size)])
    [match] = search_contents(ctrl.disk, index, BytePattern(b"AB")).matches
    assert [part.lba for part in match.parts] == [start, start + 1]
    assert ctrl.disk.inspect_sector(0).info.sector_id == 0
    assert "side 1" in ctrl.disk.inspect_sector(349).info.detail
    if sides == 2:
        assert (
            "side 2 · physical cylinder 34" in ctrl.disk.inspect_sector(350).info.detail
        )
        assert (
            "side 2 · physical cylinder 0" in ctrl.disk.inspect_sector(699).info.detail
        )
    assert ctrl.driver.read_only and ctrl.write_block_reason
    assert not ctrl.driver.supports_in_place_formatting
    with pytest.raises(PermissionError):
        ctrl.write_file(chess.path, b"change")
    with pytest.raises(PermissionError):
        ctrl.driver.write_sector(0, 0, 0, bytes(bps))
    with pytest.raises(OSError):
        ctrl.export_disk(str(tmp_path / "changed.imd"), "IMD")
    copy = tmp_path / "copy.nsi"
    assert ctrl.export_disk(str(copy), "IMG")
    assert ctrl.write_block_reason
    assert path.read_bytes() == copy.read_bytes() == raw


def test_aliases_and_real_file_named_format(ctrl, tmp_path):
    raw = image()
    raw[80:96] = slot(b"FORMAT", 4, 1, 0x90)
    path = tmp_path / "Names.NSI"
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    fs = ctrl.filesystem
    assert fs.get_display_info()["Shared sectors"] == "1"
    assert fs.get_free_space() == (len(raw) - 7 * 512, len(raw))
    idx = OwnershipIndex(
        fs, [Entry(f.path, f.name, "/") for f in fs.list_directory("/")]
    )
    assert {e.name for e, _ in idx.owners(4)} == {"GO", "FORMAT"}


@pytest.mark.parametrize(
    "entry",
    [
        slot(b"OVER", 349, 2, 129),
        slot(b"DIR", 3, 3, 129),
        slot(b"GO", 6, 1, 129),
        slot(b"DENSITY", 6, 1, 1),
        slot(bytes(8), 7, 1, 129),
        slot(b"TWO WORD", 6, 1, 129),
        slot(b"A,B", 7, 1, 129),
        slot(b"FORMAT", 0, 0, 0x90),
        slot(b"DOUBLE-D", 0, 0, 0xB0),
    ],
)
def test_invalid_directory_is_sector_only(ctrl, tmp_path, entry):
    path = tmp_path / "bad.nsi"
    raw = image()
    raw[80:96] = entry
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    assert ctrl.filesystem is None and ctrl.write_block_reason
    assert ctrl.disk.inspect_sector(0).data == raw[:512]


def test_lifeboat_boot_alias_is_not_a_native_user_file(ctrl, tmp_path):
    path = tmp_path / "boot.nsi"
    raw = bytearray(358400)
    raw[:2048] = b" " * 2048
    raw[:16] = slot(b"CPM", 4, 16, 129, b"\0@ ")
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    assert ctrl.filesystem is None and ctrl.write_block_reason


@pytest.mark.parametrize("length", [1, 89_599, 179_201, 358_399])
def test_invalid_nsi_sizes_are_not_writable_generic_media(ctrl, tmp_path, length):
    path = tmp_path / "truncated.NSI"
    path.write_bytes(image(sides=2)[:length])
    assert not ctrl.open_disk(str(path))
    assert path.stat().st_size == length


def test_nsi_cannot_be_created_or_flushed_as_generic_img(ctrl, tmp_path):
    path = tmp_path / "staged.nsi"
    geometry = ctrl.get_format_by_name("ibm_5.25_360k").physical_format
    assert ".nsi" not in IMGImageDriver.creation_extensions(geometry)
    driver = IMGImageDriver(str(path), image_data=bytes(89600))
    driver.set_physical_format(geometry)
    with pytest.raises(PermissionError):
        driver.initialize_new_image(geometry)
    with pytest.raises(PermissionError):
        driver.flush()
    assert not path.exists()


def test_high_bit_name_preserves_other_north_star_files(ctrl, tmp_path):
    raw = image()
    raw[80:96] = slot(b'"\xa4"', 9, 1, 130)
    path = tmp_path / "name.nsi"
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    assert ctrl.read_stored_file('/"‹A4›"') == bytes(512)
    assert ctrl.read_stored_file("/CHESS/SD") == raw[-1024:]
