"""Write through DiskController and check actual Altair records, including slack."""

import pytest

from fatfloppy.core.controller import DiskController

from .test_altair_fs import AltairDisk, entry
from .test_mits_native_driver import boot


def frame_at(image, spt, track, sector):
    slot = sector ^ 16 if spt == 32 and sector % 2 else sector
    start = 137 * (track * spt + slot)
    raw = image[start : start + 137]
    assert raw[:2] == bytes([128 + track, sector])
    assert raw[4] == sum(raw[2:4] + raw[5:135]) % 256
    assert raw[135:] == b"\xff\x56"
    return raw


@pytest.mark.parametrize("reserved", [0, 6, 12])
def test_sequential_directory_boundary_preserves_frames(tmp_path, reserved):
    d = AltairDisk(mini=reserved != 6)
    if reserved == 12:
        for track in range(reserved):
            for sector in range(d.spt):
                d.put(track, sector, boot(track))
    # Fill the first seven slots. Both the end marker and unused slots
    # may contain stale data. Even the directory's link bytes can be junk.
    slots = bytearray()
    for i in range(7):
        slots.extend(entry(f"F{i}".encode(), 15 + i, 0))
        d.frame(15 + i, 0, i + 1, data=bytes([i]))
    slots.extend(b"\xff" + bytes(range(1, 16)))
    d.frame(d.directory, 0, data=slots, link=(52, 60), length=242)
    d.frame(d.directory, 1, data=b"x" * 128)
    pad = bytes(range(96 if reserved == 6 else 80))
    d.raw.extend(pad)
    c = d.mount(tmp_path)
    path = tmp_path / "source.dsk"
    assert not c.write_block_reason and not c.driver.read_only
    assert not c.driver.supports_in_place_formatting
    with pytest.raises(PermissionError):
        c.driver.write_sector(15, 0, 0, bytes(128))
    with pytest.raises(PermissionError):
        c.driver.initialize_new_image()
    before = c.filesystem.get_free_space()[0]
    payload = bytes(range(256)) * 4 + b"A\0\x1a"
    assert c.import_file("/", "SSM I/O", payload)
    after = path.read_bytes()
    assert after[-len(pad) :] == pad and len(after) == len(d.raw)
    assert c.filesystem.get_free_space()[0] == before - 2048
    directory = frame_at(after, d.spt, d.directory, 0)
    assert directory[3] == 242 and directory[5:7] == bytes([52, 60])
    assert directory[7:119] == slots[:112]
    assert directory[119:127] == b"SSM I/O "
    assert directory[129] == 2 and directory[130:135] == slots[-5:]
    assert frame_at(after, d.spt, d.directory, 1)[7:135] == b"\xff" + b"x" * 127
    t, s = directory[127:129]
    changed = {(d.directory, 0), (d.directory, 1)}
    for index in range(9):
        assert t >= reserved and t != d.directory
        if reserved == 6:
            assert t > 70
        assert s % 8 == index % 8
        changed.add((t, s))
        frame = frame_at(after, d.spt, t, s)
        part = payload[128 * index : 128 * (index + 1)]
        assert frame[2] == 8 and frame[3] == len(part)
        assert frame[7 : 7 + len(part)] == part
        t, s = frame[5:7]
    assert (t, s) == (0, 0)
    for t in range(77 if d.spt == 32 else 35):
        for s in range(d.spt):
            if (t, s) in changed:
                continue
            slot = s ^ 16 if d.spt == 32 and s % 2 else s
            off = 137 * (t * d.spt + slot)
            assert after[off : off + 137] == d.raw[off : off + 137]
    c.close_disk()
    reopened = DiskController()
    assert reopened.open_disk(str(path))
    assert reopened.read_stored_file("/SSM I/O") == payload
    assert reopened.save_file_to_image("/SSM I/O", b"x" * 128)
    assert reopened.filesystem.get_free_space()[0] == before - 1024
    assert reopened.read_stored_file("/SSM I/O") == b"x" * 128
    assert reopened.delete_item_recursive("/SSM I/O")
    assert reopened.filesystem.get_free_space()[0] == before
    with pytest.raises(FileNotFoundError):
        reopened.delete_item("/SSM I/O")
    raw = path.read_bytes()
    t, s = directory[127:129]
    first = frame_at(raw, d.spt, t, s)
    assert first[2] == 0 and first[7:135] == b"x" * 128
    assert frame_at(raw, d.spt, d.directory, 0)[119] == 0
    assert reopened.import_file("/", "NEXT", b"")
    raw = path.read_bytes()
    directory = frame_at(raw, d.spt, d.directory, 0)
    assert directory[119:127] == b"NEXT    "
    first = frame_at(raw, d.spt, *directory[127:129])
    assert first[2:4] == b"\x08\0" and first[5:7] == b"\0\0"
    assert reopened.read_stored_file("/NEXT") == b""
    assert reopened.filesystem.get_free_space()[0] == before - 1024
    reopened.close_disk()


@pytest.mark.parametrize("mini", [False, True])
def test_exact_size_save_preserves_short_records_skips_and_slack(tmp_path, mini):
    d = AltairDisk(mini)
    d.frame(d.directory, 0, data=entry(b"LINKED", 15, 0) + b"\xff")
    d.frame(15, 0, 1, b"one and slack", (15, 3), length=3)
    d.frame(15, 1, 9, b"old file in skipped sector")
    d.frame(15, 3, 1, b"empty record", (15, 5), length=0)
    d.frame(15, 5, 1, b"23 slack", (19, 8), length=2)
    d.frame(19, 8, 1, b"45 tail", length=2)
    c = d.mount(tmp_path)
    path = tmp_path / "source.dsk"
    assert c.read_stored_file("/LINKED") == b"one2345"
    assert c.save_file_to_image("/LINKED", b"one2345")
    assert path.read_bytes() == d.raw
    assert c.write_file("/LINKED", b"ABCDEF!")
    d.frame(15, 0, 1, b"ABC and slack", (15, 3), length=3)
    d.frame(15, 5, 1, b"DE slack", (19, 8), length=2)
    d.frame(19, 8, 1, b"F! tail", length=2)
    assert path.read_bytes() == d.raw
    assert c.read_stored_file("/LINKED") == b"ABCDEF!"


def test_full_mini_uses_zero_zero_only_as_first_pointer(tmp_path):
    c = AltairDisk(True).mount(tmp_path)
    path = tmp_path / "source.dsk"
    size = 34 * 16 * 128
    data = bytes(range(256)) * (size // 256)
    assert c.import_file("/", "BIG", data[:-1024])
    assert c.save_file_to_image("/BIG", data)
    full = path.read_bytes()
    assert frame_at(full, 16, 34, 0)[15:17] == b"\0\0"
    assert c.filesystem.get_free_space()[0] == 0
    assert c.read_stored_file("/BIG") == data
    with pytest.raises(OSError, match="free"):
        c.save_file_to_image("/BIG", data + b"!")
    with pytest.raises(OSError, match="free"):
        c.import_file("/", "X", b"")
    assert path.read_bytes() == full
    assert c.read_stored_file("/BIG") == data
    assert c.write_file("/BIG", data[::-1])
    assert c.read_stored_file("/BIG") == data[::-1]
    assert c.delete_item("/BIG")
    assert c.filesystem.get_free_space()[0] == size


def test_directory_reserves_last_slot_and_uses_file_number_255(tmp_path):
    d = AltairDisk()
    directory = bytearray()
    for i in range(254):
        track, group = divmod(i, 4)
        directory.extend(entry(str(i).encode(), track + 6, group * 8))
        d.frame(track + 6, group * 8, i + 1, b"x")
    directory.extend(b"\xff" + bytes(31))
    for s in range(32):
        d.frame(70, s, data=directory[s * 128 : (s + 1) * 128])
    c = d.mount(tmp_path)
    assert c.write_file("/LAST", b"255")
    path = tmp_path / "source.dsk"
    full = path.read_bytes()
    last = frame_at(full, 32, 70, 31)
    assert last[119] == 255
    assert frame_at(full, 32, *last[111:113])[2] == 255
    with pytest.raises(OSError, match="directory is full"):
        c.import_file("/", "ONE MORE", b"!")
    assert path.read_bytes() == full
    assert c.delete_item("/0")
    assert c.import_file("/", "REUSED", b"first")
    assert c.read_stored_file("/LAST") == b"255"


def test_targets_are_exact_and_existing_binary_names_survive(tmp_path):
    d = AltairDisk(True)
    d.frame(34, 0, data=entry(b"X\x80", 20, 0) + b"\xff")
    d.frame(20, 0, 1, b"a")
    c = d.mount(tmp_path)
    assert c.save_file_to_image("/X‹80›", b"b")
    assert (
        frame_at((tmp_path / "source.dsk").read_bytes(), 16, 34, 0)[7:15]
        == b"X\x80      "
    )
    assert c.import_file("/", "XY", b"1")
    assert c.import_file("/", "xy", b"2")
    with pytest.raises(FileExistsError):
        c.import_file("/", "XY", b"3")
    with pytest.raises(FileNotFoundError):
        c.delete_item("/Xy")
    for name in ("", "123456789", "X\x01", "ñ", "xyz "):
        with pytest.raises(ValueError, match="Altair names"):
            c.import_file("/", name, b"bad")
    assert c.read_stored_file("/XY") == b"1"
    assert c.read_stored_file("/xy") == b"2"
    assert c.delete_item("/X‹80›")
    assert [f["name"] for f in c.list_directory_strict()] == ["XY", "xy"]


@pytest.mark.parametrize("fault", ["boot", "free", "orphan", "slack"])
def test_unverified_data_blocks_all_writes(tmp_path, fault):
    d = AltairDisk()
    d.frame(70, 0, data=entry(b"GOOD", 6, 0) + b"\xff")
    d.frame(6, 0, 1, b"safe")
    if fault == "orphan":
        d.frame(7, 0, 99, b"lost")
    else:
        track = {"boot": 5, "free": 7, "slack": 6}[fault]
        d.raw[(track * 32 + 4) * 137 + 9] ^= 1
    c = d.mount(tmp_path)
    assert c.read_stored_file("/GOOD") == b"safe"
    assert c.write_block_reason and c.driver.read_only
    with pytest.raises(PermissionError):
        c.import_file("/", "NEW", b"!")
    with pytest.raises(PermissionError):
        c.delete_item("/GOOD")
    assert (tmp_path / "source.dsk").read_bytes() == d.raw


def test_mini_rejects_a_payload_that_would_change_framing(tmp_path):
    d = AltairDisk(True)
    d.frame(34, 0, data=entry(b"FIRST", 0, 0) + b"\xff")
    d.frame(0, 0, 1, b"safe")
    c = d.mount(tmp_path)
    # With owner 1 and count 128, this makes the same records pass
    # CP/M boot checksums: the link contributes twice via the data sum.
    payload = b"".join(
        bytes(124) + bytes((255, 0, -2 * link % 256, 0))
        for link in (1, 2, 3, 4, 5, 6, 7, 0)
    )
    with pytest.raises(ValueError, match="different framing"):
        c.save_file_to_image("/FIRST", payload)
    assert (tmp_path / "source.dsk").read_bytes() == d.raw
    assert c.read_stored_file("/FIRST") == b"safe"
    assert c.save_file_to_image("/FIRST", b"still usable")
