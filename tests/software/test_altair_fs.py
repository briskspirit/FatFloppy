"""Synthetic hard sectors, built without the MITS writer or any original software."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.ownership import Entry, OwnershipIndex
from fatfloppy.core.search import search_contents
from fatfloppy.core.search_pattern import BytePattern


class AltairDisk:
    def __init__(self, mini=False):
        self.spt = 16 if mini else 32
        self.directory = 34 if mini else 70
        self.raw = bytearray((35 if mini else 77) * self.spt * 137)
        for track in range(35 if mini else 77):
            for sector in range(self.spt):
                if not mini and track < 6:
                    frame = bytearray(137)
                    frame[0] = track + 128
                    frame[2] = 96
                    frame[131] = 255
                    self.put(track, sector, frame)
                else:
                    self.frame(track, sector)
        self.frame(self.directory, 0, data=b"\xff")

    def put(self, track, sector, frame):
        # Odd logical sectors on 8" media swap the two half tracks.
        slot = sector ^ 16 if self.spt == 32 and sector % 2 else sector
        pos = (track * self.spt + slot) * 137
        self.raw[pos : pos + 137] = frame

    def frame(self, track, sector, file=0, data=b"", link=(0, 0), length=None):
        frame = bytearray(137)
        frame[:7] = bytes(
            [
                track + 128,
                sector,
                file,
                len(data) if length is None else length,
                0,
                *link,
            ]
        )
        frame[7 : 7 + len(data)] = data
        frame[4] = sum(frame[2:135]) & 255
        frame[135:] = b"\xff\x56"  # last byte unused
        self.put(track, sector, frame)

    def mount(self, folder):
        path = folder / "source.dsk"
        path.write_bytes(self.raw)
        ctrl = DiskController()
        assert ctrl.open_disk(str(path))
        assert ctrl.filesystem.filesystem_type == "ALTAIR"
        return ctrl


def entry(name, track, sector, mode=2):
    return name.ljust(8, b" ") + bytes([track, sector, mode]) + bytes(5)


@pytest.mark.parametrize("mini", [True, False])
def test_native_catalog_and_sector_order(tmp_path, mini):
    disk = AltairDisk(mini)
    t = 0 if mini else 71
    disk.frame(disk.directory, 0, data=bytes(128))
    disk.frame(
        disk.directory,
        1,
        data=entry(b"SSM I/O", t, 0) + b"\xff" + bytes(15) + entry(b"STALE", t, 8),
    )
    disk.frame(t, 0, 9, b"a" * 127 + b"B", (t, 1))
    disk.frame(t, 1, 9, b"C\0\x1aTAIL", length=3)
    disk.frame(t, 2, 0, b"stale")
    ctrl = disk.mount(tmp_path)
    fs = ctrl.filesystem
    assert fs.check()
    [item] = ctrl.list_directory_strict()
    assert item["name"] == "SSM I/O" and item["size"] == 131
    assert fs.display_name(item["path"]) == "SSM I/O"
    assert item["datetime"] == ""
    assert fs.read_file("/ssm i/o") == b"a" * 127 + b"BC\0\x1a"
    assert fs.suggest_host_name(item["name"]) == "SSM I_O"
    first = t * disk.spt
    second = first + (1 if mini else 17)
    units = ctrl.get_file_allocation_units(item["path"])
    assert len(units) == 8 and units[:2] == [first, second]
    assert fs.get_free_space() == (
        (34 * 16 - 8 if mini else 70 * 32 - 8) * 128,
        len(disk.raw) // 137 * 128,
    )
    classify = fs.get_disk_map_layout()["get_sector_type"]
    assert classify(first) == "file" and classify(first + 8) == "free"
    assert classify(disk.directory * disk.spt) == "directory"
    assert ctrl.disk.inspect_sector(second).data.startswith(b"C\0\x1aTAIL")
    index = OwnershipIndex(fs, [Entry(item["path"], item["name"], "/", size=131)])
    [match] = search_contents(ctrl.disk, index, BytePattern(b"BC")).matches
    assert [part.lba for part in match.parts] == [first, second]
    assert not search_contents(ctrl.disk, index, BytePattern(b"TAIL")).matches
    assert not search_contents(ctrl.disk, index, BytePattern(b"stale")).matches
    assert index.owners(first + 2)[0][1].role == "slack"
    assert not ctrl.write_block_reason
    with pytest.raises(PermissionError, match="staged"):
        fs.write_file("/SSM I/O", b"other")
    with pytest.raises(PermissionError, match="staged"):
        fs.delete("/SSM I/O")
    with pytest.raises((ValueError, OSError)):
        ctrl.export_disk(str(tmp_path / "stripped.img"), "IMG")
    assert not (tmp_path / "stripped.img").exists()
    copy = tmp_path / "exact.dsk"
    assert ctrl.export_disk(str(copy), "MITS_DSK")
    assert copy.read_bytes() == disk.raw
    ctrl.close_disk()
    assert (tmp_path / "source.dsk").read_bytes() == disk.raw


@pytest.mark.parametrize("mini", [True, False])
def test_random_indexes_and_allocation(tmp_path, mini):
    d = AltairDisk(mini)
    t = 29
    d.frame(d.directory, 0, data=entry(b"DATA", t, 8, 4) + b"\xff")
    data = bytearray()
    for i in range(16):
        track, sector = (t, 8 + i) if i < 8 else (20, i - 8)
        link = (20, 0) if i == 7 else ((0, 0) if i == 15 else (track, sector + 1))
        if i < 2:
            base = 0 if mini else 6
            buf = bytes([64 + t - base, 20 - base]) if not i else b""
            d.frame(track, sector, 1, buf, link, length=2)
        else:
            buf = bytes([i]) * 128
            d.frame(track, sector, 1, buf, link)
            data.extend(buf)
    ctrl = d.mount(tmp_path)
    assert ctrl.read_file("/DATA") == data
    units, indexes = ctrl.get_file_map_units("/DATA")
    assert len(units) == 14 and len(indexes) == 2
    assert (
        ctrl.filesystem.get_disk_map_layout()["get_sector_type"](indexes[0]) == "index"
    )
    path = tmp_path / "source.dsk"
    with pytest.raises(ValueError, match="exact-size"):
        ctrl.write_file("/DATA", b"too short")
    assert path.read_bytes() == d.raw
    replacement = bytes(data[::-1])
    assert ctrl.write_file("/DATA", replacement)
    assert ctrl.read_file("/DATA") == replacement
    assert ctrl.get_file_map_units("/DATA") == (units, indexes)
    raw = path.read_bytes()
    for lba in indexes:
        start = lba * 137
        assert raw[start : start + 137] == d.raw[start : start + 137]
    free = ctrl.filesystem.get_free_space()[0]
    assert ctrl.delete_item("/DATA")
    assert ctrl.filesystem.get_free_space()[0] == free + 2048
    ctrl.close_disk()
    d.frame(t, 8, 1, b"\x00\x01", (t, 9), length=2)
    fs = d.mount(tmp_path).filesystem
    assert fs.read_only
    with pytest.raises(OSError, match="index"):
        fs.read_file("/DATA")


@pytest.mark.parametrize(
    "link,owner", [((71, 0), 1), ((70, 0), 1), ((85, 0), 1), ((71, 8), 1), ((0, 0), 2)]
)
def test_bad_chain_cannot_borrow_data(tmp_path, link, owner):
    d = AltairDisk()
    d.frame(70, 0, data=entry(b"BROKEN", 71, 0) + entry(b"GOOD", 71, 8) + b"\xff")
    d.frame(71, 0, owner, b"x" * 128, link)
    d.frame(71, 8, 2, b"other")
    ctrl = d.mount(tmp_path)
    fs = ctrl.filesystem
    assert not fs.check()
    assert ctrl.write_block_reason
    with pytest.raises(PermissionError):
        ctrl.delete_item("/GOOD")
    assert (tmp_path / "source.dsk").read_bytes() == d.raw
    assert "DMG" in fs.list_directory("/")[0].attributes
    with pytest.raises(OSError):
        fs.read_file("/BROKEN")
    assert fs.read_file("/GOOD") == b"other"
    assert ctrl.get_file_map_units("/BROKEN") == ([], [])


def test_invalid_directory_never_mounts_as_native(tmp_path):
    d = AltairDisk(True)
    d.raw[34 * 16 * 137 + 4] ^= 1
    path = tmp_path / "bad.dsk"
    path.write_bytes(d.raw)
    ctrl = DiskController()
    ctrl.open_disk(str(path))
    assert ctrl.filesystem is None and ctrl.driver.read_only
    assert ctrl.disk.inspect_sector(34 * 16).info.flags == {"damaged"}


@pytest.fixture(scope="module")
def qapp():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_save_as_preserves_frames(qapp, tmp_path):
    from PyQt6.QtWidgets import QWidget

    from fatfloppy.gui.dialogs import SaveAsDialog

    assert qapp
    parent = QWidget()
    parent.controller = ctrl = AltairDisk(True).mount(tmp_path)
    dialog = SaveAsDialog(
        ctrl.driver.file_path, "MITS_DSK", parent, ctrl.physical_format
    )
    assert dialog.driver_combo.count() == 1
    assert dialog.driver_combo.currentData() == "MITS_DSK"
    dialog.close()
    parent.close()


def test_basic_preview_is_separate_from_stored_bytes(qapp, tmp_path, monkeypatch):
    from PyQt6 import QtCore

    from fatfloppy.gui.hex_viewer import format_hex_dump
    from fatfloppy.gui.main_window import FileBrowserApp

    settings = QtCore.QSettings(
        str(tmp_path / "gui.ini"), QtCore.QSettings.Format.IniFormat
    )
    monkeypatch.setattr(QtCore, "QSettings", lambda *_: settings)
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.QSettings", lambda *_: settings
    )
    d = AltairDisk(True)
    body = b'\x91 "S-100"'
    save = (
        b"\xff"
        + (0x5106 + len(body)).to_bytes(2, "little")
        + b"\x0a\x00"
        + body
        + b"\0\0\0"
    )
    d.frame(34, 0, data=entry(b"BUS", 28, 0) + b"\xff")
    d.frame(28, 0, 1, save)
    w = FileBrowserApp()
    w.controller = d.mount(tmp_path)
    try:
        raw = w.controller.read_stored_file("/BUS")
        w.editor_manager._display_in_viewers("/BUS", "BUS", raw)
        assert w.text_viewer.toPlainText() == '10 PRINT "S-100"'
        assert w.text_viewer.isReadOnly() and not w.save_button.isEnabled()
        assert "Altair BASIC" in w.text_viewer_dock.windowTitle()
        assert w.hex_viewer.toPlainText() == format_hex_dump(save)
        assert w.controller.read_stored_file("/BUS") == save
        w.editor_manager._display_in_viewers("/BAD", "BAD", raw[:-1])
        assert "Altair BASIC" not in w.text_viewer_dock.windowTitle()
        assert w.hex_viewer.toPlainText() == format_hex_dump(raw[:-1])
    finally:
        w.controller.close_disk()
        w.controller = None
        w.close()
        w.deleteLater()
        qapp.processEvents()


def test_altair_binary_and_case_distinct_names(tmp_path):
    d = AltairDisk(True)
    names = [b"X\x80", b"Y\0Z", b" ", b"ABC", b"abc", b"X<80>", b"A\xff"]
    slots = bytearray()
    for i, raw_name in enumerate(names):
        slots.extend(entry(raw_name, 2 + i, 0))
        d.frame(2 + i, 0, i + 1, bytes([i]))
    d.frame(34, 0, data=slots + b"\xff")
    c = d.mount(tmp_path)
    expected = ["X‹80›", "Y‹00›Z", "‹20›", "ABC", "abc", "X<80>", "A‹FF›"]
    rows = c.list_directory_strict()
    assert [row["name"] for row in rows] == expected
    for i, row in enumerate(rows):
        assert c.read_stored_file(row["path"]) == bytes([i])
    with pytest.raises(FileNotFoundError):
        c.read_stored_file("/Abc")
    c.close_disk()
