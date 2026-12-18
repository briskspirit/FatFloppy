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
    assert not ctrl.driver.read_only and ctrl.write_block_reason is None
    assert not ctrl.driver.supports_in_place_formatting
    with pytest.raises(ValueError, match="BASIC"):
        ctrl.write_file(chess.path, b"change")
    with pytest.raises(PermissionError, match="staged"):
        fs.write_file("/GO", b"change")
    with pytest.raises(PermissionError, match="staged"):
        fs.delete("/GO")
    with pytest.raises(PermissionError):
        ctrl.driver.write_sector(0, 0, 0, bytes(bps))
    with pytest.raises(OSError):
        ctrl.export_disk(str(tmp_path / "changed.imd"), "IMD")
    copy = tmp_path / "copy.nsi"
    assert ctrl.export_disk(str(copy), "IMG")
    assert ctrl.write_block_reason is None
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
    assert ctrl.driver.read_only and "share sectors" in ctrl.write_block_reason
    with pytest.raises(PermissionError):
        ctrl.write_file("/OTHER", b"blocked")
    with pytest.raises(PermissionError):
        ctrl.delete_item("/GO")
    assert path.read_bytes() == raw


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


@pytest.mark.parametrize(
    "bps,sides,suffix,start,bit",
    [(256, 1, ".NSI", 5, 0), (512, 1, ".img", 5, 128), (512, 2, ".dsk", 351, 128)],
)
def test_create_replace_and_delete(ctrl, tmp_path, bps, sides, suffix, start, bit):
    path = tmp_path / ("edit" + suffix)
    expected = image(bps, sides)
    path.write_bytes(expected)
    assert ctrl.open_disk(str(path))
    free, total = ctrl.filesystem.get_free_space()
    # DOS CR appends by default. If the last file occupies the disk's
    # final sector, use a contiguous gap instead. Reuse a deleted slot.
    data = b"A" * (bps + 37)
    assert ctrl.import_file("/", "Log/1980", data)
    expected[32:48] = slot(b"Log/1980", start, 2, bit)
    expected[start * bps : (start + 2) * bps] = data.ljust(2 * bps, b"\0")
    assert path.read_bytes() == expected
    assert ctrl.filesystem.get_free_space() == (free - 2 * bps, total)
    assert ctrl.read_stored_file("/Log/1980") == data.ljust(2 * bps, b"\0")
    ctrl.close_disk()
    assert ctrl.open_disk(str(path))
    assert ctrl.get_file_allocation_units("/Log/1980") == [start, start + 1]
    assert ctrl.save_file_to_image("/Log/1980", b"hello")
    expected[32:48] = slot(b"Log/1980", start, 1, bit)
    expected[start * bps : (start + 1) * bps] = b"hello".ljust(bps, b"\0")
    assert path.read_bytes() == expected
    assert ctrl.filesystem.get_free_space() == (free - bps, total)
    assert ctrl.delete_item_recursive("/Log/1980")
    expected[32:48] = b" " * 16
    assert path.read_bytes() == expected  # A deletion leaves both old sectors intact.
    assert ctrl.filesystem.get_free_space() == (free, total)
    ctrl.close_disk()
    assert ctrl.open_disk(str(path))
    assert {f.name for f in ctrl.filesystem.list_directory("/")} == {"CHESS/SD", "GO"}


def test_go_relocation_and_basic_side_boundary(ctrl, tmp_path):
    path = tmp_path / "programs.nsi"
    expected = image(sides=2)
    expected[48:64] = slot(b"GO", 4, 1, 129, b"\0\x20\xa1")
    expected[64:80] = slot(b"NEXT", 5, 1, 128)
    expected[4 * 512 : 6 * 512] = b"X" * 1024
    path.write_bytes(expected)
    assert ctrl.open_disk(str(path))
    assert ctrl.write_file("/GO", b"G" * 1024)
    expected[48:64] = slot(b"GO", 351, 2, 129, b"\0\x20\xa1")
    expected[351 * 512 : 353 * 512] = b"G" * 1024
    assert path.read_bytes() == expected
    assert ctrl.get_file_allocation_units("/GO") == [351, 352]
    assert ctrl.filesystem.list_directory("/")[0].attributes == "GO 2000H"
    chess = b"side one".ljust(512) + b"side two".ljust(512)
    assert ctrl.save_file_to_image("/CHESS/SD", chess)
    expected[349 * 512 : 351 * 512] = chess
    assert path.read_bytes() == expected
    assert ctrl.read_stored_file("/CHESS/SD") == chess
    with pytest.raises(ValueError, match="16-bit"):
        ctrl.write_file("/GO", bytes(0xE001))
    assert path.read_bytes() == expected


def test_names_and_deleting_last_entry(ctrl, tmp_path):
    path = tmp_path / "names.nsi"
    raw = image()
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    fs = ctrl.filesystem
    assert fs.delete_block_reason(["/GO", "/GO"]) is None
    assert "at least one file" in fs.delete_block_reason(["/CHESS/SD", "/GO"])
    assert "not found" in fs.delete_block_reason(["/GO", "/go"])
    assert fs.suggest_import_name("5.2", set()) == "5.2~1"
    assert fs.suggest_import_name("Two words.txt", set()) == "Two_word"
    for name in ("", " ", "Two keys", "A,B", "\0", "AB\x7f", "é", "ABCDEFGHI"):
        with pytest.raises(ValueError, match="ASCII"):
            ctrl.write_file("/" + name, b"x")
    for name in ("GO", "CHESS/SD", "<*>", "5.2"):
        with pytest.raises(FileExistsError):
            ctrl.import_file("/", name, b"collision")
    with pytest.raises(ValueError, match="at least one byte"):
        ctrl.write_file("/GO", b"")
    with pytest.raises(FileNotFoundError):
        ctrl.delete_item("/go")
    assert path.read_bytes() == raw

    assert ctrl.import_file("/", "go", b"lowercase")
    assert ctrl.read_stored_file("/go") == b"lowercase".ljust(512, b"\0")
    assert ctrl.read_stored_file("/GO") == bytes(512)
    assert ctrl.delete_item("/go")
    assert ctrl.delete_item("/CHESS/SD")
    previous = path.read_bytes()
    with pytest.raises(PermissionError, match="at least one file"):
        ctrl.delete_item("/GO")
    assert path.read_bytes() == previous


@pytest.mark.parametrize("label", [b"PASNS:", b"TSS/C", b"5.2", b"GO", b"A\0B"])
def test_compatibility_and_ambiguous_labels(ctrl, tmp_path, label):
    path = tmp_path / "foreign.nsi"
    raw = image()
    raw[:16] = slot(label, 0, 4, 128)
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    assert ctrl.driver.read_only and ctrl.filesystem.read_only
    assert ctrl.read_stored_file("/GO") == bytes(512)
    with pytest.raises(PermissionError):
        ctrl.delete_item("/GO")
    assert path.read_bytes() == raw


@pytest.mark.parametrize(
    "boot,start,length",
    [(b"DOS", 4, 10), (b"BOOT", 4, 1), (b"DOSAB", 5, 11), (b"SPC4.DOS", 4, 10)],
)
def test_bootstrap_protection(ctrl, tmp_path, boot, start, length):
    path = tmp_path / "boot.nsi"
    raw = image(256)
    raw[48:64] = slot(boot, start, length, 0)
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    target = "/" + boot.decode("ascii")
    assert ctrl.filesystem.file_write_block_reason(target)
    assert "bootstrap" in ctrl.filesystem.delete_block_reason(["/CHESS/SD", target])
    with pytest.raises(PermissionError, match="bootstrap"):
        ctrl.write_file(target, b"change")
    with pytest.raises(PermissionError, match="bootstrap"):
        ctrl.delete_item(target)
    assert path.read_bytes() == raw
    assert ctrl.import_file("/", "NOTES", b"abc")
    assert ctrl.read_stored_file(target) == bytes(length * 256)


def test_uncataloged_leading_data_never_used_as_gap(ctrl, tmp_path):
    path = tmp_path / "uncataloged.nsi"
    raw = image()
    raw[48:64] = slot(b"WIDE", 14, 334, 128)
    raw[4 * 512 + 10 : 4 * 512 + 22] = bytes.fromhex("c33520 c3b029 c30029 c32729")
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    assert ctrl.filesystem.get_free_space()[0] == 0
    assert ctrl.filesystem.get_disk_map_layout()["get_sector_type"](4) == "system"
    with pytest.raises(OSError, match="contiguous"):
        ctrl.import_file("/", "DANGER", b"x")
    with pytest.raises(PermissionError, match="reserved boot area"):
        ctrl.delete_item("/WIDE")
    assert path.read_bytes() == raw
    assert ctrl.write_file("/WIDE", b"shorter")
    assert ctrl.get_file_allocation_units("/WIDE") == [14]
    assert ctrl.filesystem.get_free_space()[0] == 333 * 512


@pytest.mark.parametrize("start", [4, 14])
def test_boot_alias_keeps_the_first_file_at_its_address(ctrl, tmp_path, start):
    path = tmp_path / "boot-alias.nsi"
    raw = image()
    raw[16:32] = slot(b"LABEL", 4, 0, 128)
    raw[48:64] = slot(b"FIRST", start, 1, 128)
    raw[64:80] = slot(b"NEXT", start + 2, 1, 128)
    raw[4 * 512 : 5 * 512] = b"Boot data".ljust(512, b"\0")
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    fs = ctrl.filesystem
    assert fs.file_write_block_reason("/FIRST") is None
    assert fs.delete_block_reason(["/NEXT", "/CHESS/SD"]) is None
    assert "reserved boot area" in fs.delete_block_reason(["/NEXT", "/FIRST"])
    with pytest.raises(PermissionError, match="reserved boot area"):
        ctrl.delete_item("/FIRST")
    with pytest.raises(PermissionError, match="reserved boot area"):
        ctrl.write_file("/FIRST", b"x" * 1025)
    assert path.read_bytes() == raw
    assert ctrl.write_file("/FIRST", b"fits".ljust(513))
    assert ctrl.get_file_allocation_units("/FIRST") == [start, start + 1]
    ctrl.close_disk()
    assert ctrl.open_disk(str(path))
    assert ctrl.filesystem.get_free_space()[0] == (350 - start - 5) * 512
    assert ctrl.filesystem.delete_block_reason(["/FIRST"])


def test_deleted_first_file_releases_space(ctrl, tmp_path):
    path = tmp_path / "deleted.nsi"
    raw = image()
    raw[4 * 512 : 5 * 512] = b"Old text".ljust(512, b"\0")
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    assert ctrl.delete_item("/GO")
    assert ctrl.filesystem.get_free_space()[0] == (348 - 4) * 512
    assert ctrl.import_file("/", "NEW", b"reclaimed")
    assert ctrl.get_file_allocation_units("/NEW") == [4]


def test_fragmentation_and_reusing_own_sectors(ctrl, tmp_path):
    path = tmp_path / "fragmented.nsi"
    raw = image()
    raw[64:80] = slot(b"LARGE", 6, 341, 128)
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    assert ctrl.filesystem.get_free_space()[0] == 1024
    with pytest.raises(OSError, match="contiguous"):
        ctrl.import_file("/", "TWO", bytes(1024))
    assert path.read_bytes() == raw
    assert ctrl.write_file("/GO", b"x" * 1024)
    assert ctrl.get_file_allocation_units("/GO") == [4, 5]
    assert ctrl.filesystem.get_free_space()[0] == 512


def test_full_directory_can_replace_but_not_create(ctrl, tmp_path):
    path = tmp_path / "directory-full.nsi"
    raw = image()
    for i in range(127):
        raw[i * 16 : (i + 1) * 16] = slot(str(i).encode(), i + 4, 1, 128)
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    with pytest.raises(OSError, match="directory is full"):
        ctrl.write_file("/NEW", b"first")
    assert path.read_bytes() == raw
    assert ctrl.write_file("/126", bytes(513))
    assert ctrl.get_file_allocation_units("/126") == [130, 131]


def test_missing_sector_write_rolls_back_entire_edit(ctrl, tmp_path, monkeypatch):
    path = tmp_path / "rollback.nsi"
    raw = image()
    path.write_bytes(raw)
    assert ctrl.open_disk(str(path))
    driver = ctrl.driver
    real_write = IMGImageDriver.write_sector

    def lose_directory_write(self, cylinder, head, sector, data):
        if cylinder or head or sector >= 4:
            real_write(self, cylinder, head, sector, data)

    monkeypatch.setattr(IMGImageDriver, "write_sector", lose_directory_write)
    with pytest.raises(OSError, match="planned edit"):
        ctrl.write_file("/NEW", b"unpublished")
    assert ctrl.driver is driver and driver.image_data == raw
    assert path.read_bytes() == raw
    assert "NEW" not in ctrl.filesystem.catalog.files
