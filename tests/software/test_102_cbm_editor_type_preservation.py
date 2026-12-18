"""Ordinary CBM saves retain the entry type and REL record organization."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtWidgets import QApplication, QMessageBox

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.main_window import FileBrowserApp

PROFILES = ["cbm_1541_d64", "cbm_1571_d71", "cbm_1581_d81"]
TYPES = [("s", 1), ("p", 2), ("u", 3), ("r:8", 4)]
ORIGINAL = b"ORIGINAL" * 40
EDITED = b"REPLACED" * 80
NEIGHBOR = b"unrelated file must remain unchanged"


def offset(profile, track, sector):
    def sectors(t):
        if profile.endswith("d81"):
            return 40
        t = (t - 1) % 35 + 1
        return 21 if t <= 17 else 19 if t <= 24 else 18 if t <= 30 else 17

    assert 0 <= sector < sectors(track)
    return (sum(sectors(t) for t in range(1, track)) + sector) * 256


def raw_entry(raw, profile, name=b"DATA"):
    track, sector = (40, 3) if profile.endswith("d81") else (18, 1)
    seen = set()
    while track:
        assert (track, sector) not in seen
        seen.add((track, sector))
        start = offset(profile, track, sector)
        block = raw[start : start + 256]
        for slot in range(8):
            index = start + slot * 32
            if raw[index + 2] and raw[index + 5 : index + 21].rstrip(b"\xa0") == name:
                return index, raw[index : index + 32]
        track, sector = block[:2]
    raise AssertionError(f"Missing raw directory entry {name!r}")


def assert_raw_file(raw, profile, kind, expected, *, locked=False, name=b"DATA"):
    """Read independent raw links, directory fields and REL pointer tables."""
    _, entry = raw_entry(raw, profile, name)
    assert entry[2] == 0x80 | (0x40 if locked else 0) | kind
    chain, payload = [], bytearray()
    track, sector = entry[3:5]
    while track:
        assert (track, sector) not in chain
        chain.append((track, sector))
        start = offset(profile, track, sector)
        block = raw[start : start + 256]
        payload += block[2:] if block[0] else block[2 : block[1] + 1]
        track, sector = block[:2]
    assert bytes(payload) == expected
    extra = 0
    if kind == 4:
        assert entry[23] == 8
        anchor = tuple(entry[21:23])
        assert anchor[0]
        groups = [anchor]
        if profile.endswith("d81"):
            start = offset(profile, *anchor)
            super_side = raw[start : start + 256]
            assert super_side[2] == 0xFE
            groups = []
            for i in range(3, 255, 2):
                if not super_side[i]:
                    break
                groups.append(tuple(super_side[i : i + 2]))
            assert tuple(super_side[:2]) == groups[0]
            extra += 1
        pointers = []
        for first in groups:
            sides = []
            track, sector = first
            while track:
                assert (track, sector) not in sides
                sides.append((track, sector))
                start = offset(profile, track, sector)
                block = raw[start : start + 256]
                assert block[2:4] == bytes([len(sides) - 1, 8])
                end = 256 if block[0] else block[1] + 1
                pointers += [tuple(block[i : i + 2]) for i in range(16, end, 2)]
                track, sector = block[:2]
            table = b"".join(bytes(pair) for pair in sides).ljust(12, b"\x00")
            for pair in sides:
                start = offset(profile, *pair)
                assert raw[start + 4 : start + 16] == table
            extra += len(sides)
        assert pointers == chain
    else:
        assert entry[21:24] == bytes(3)
    assert int.from_bytes(entry[30:32], "little") == len(chain) + extra


def make_image(tmp_path, profile, suffix, locked=False):
    image = tmp_path / "typed.img"
    c = DiskController()
    assert c.format_disk_media(profile, file_path=str(image), disk_type="CBM")
    assert c.write_file("/DATA," + suffix, ORIGINAL)
    assert c.write_file("/NEIGHBOR", NEIGHBOR)
    if locked:
        c.close_disk()
        raw = bytearray(image.read_bytes())
        index, _ = raw_entry(raw, profile)
        raw[index + 2] |= 0x40
        image.write_bytes(raw)
        assert c.open_disk(str(image))
    return c, image


def listed_path(c, name="DATA"):
    return next(e["path"] for e in c.list_directory("/") if e["name"] == name)


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("suffix,kind", TYPES)
@pytest.mark.parametrize("locked", [False, True])
def test_listed_and_bare_staged_saves_preserve_type_and_lock(
    tmp_path, profile, suffix, kind, locked
):
    c, image = make_image(tmp_path, profile, suffix, locked)
    try:
        assert c.save_file_to_image(listed_path(c), EDITED + b"!")
        expected = EDITED + b"!" + (bytes(7) if kind == 4 else b"")
        assert_raw_file(image.read_bytes(), profile, kind, expected, locked=locked)
        assert c.save_file_to_image("/DATA", b"XYZ")
        expected = b"XYZ" + (bytes(5) if kind == 4 else b"")
        c.close_disk()
        assert c.open_disk(str(image))
        assert c.read_file(listed_path(c)) == expected
        assert c.read_file("/NEIGHBOR") == NEIGHBOR
        assert_raw_file(image.read_bytes(), profile, kind, expected, locked=locked)
        assert c.filesystem.check()
    finally:
        c.close_disk()


@pytest.mark.parametrize("profile", PROFILES)
def test_rel_growth_rebuilds_all_side_sector_pointers_and_padding(tmp_path, profile):
    c, image = make_image(tmp_path, profile, "r:8")
    data = b"G" * (254 * 121 + 3)
    expected = data + bytes((-len(data)) % 8)
    try:
        assert c.save_file_to_image(listed_path(c), data)
        c.close_disk()
        assert c.open_disk(str(image))
        assert c.read_file(listed_path(c)) == expected
        assert_raw_file(image.read_bytes(), profile, 4, expected)
        assert c.filesystem.check()
        assert c.read_file("/NEIGHBOR") == NEIGHBOR
    finally:
        c.close_disk()


@pytest.mark.parametrize(
    "profile,name", [(PROFILES[0], b"VICTIM,S"), (PROFILES[2], b"A/B")]
)
def test_rel_replacement_keeps_exact_literal_scratch_identity(tmp_path, profile, name):
    c, image = make_image(tmp_path, profile, "r:8")
    c.close_disk()
    raw = bytearray(image.read_bytes())
    index, _ = raw_entry(raw, profile)
    raw[index + 5 : index + 21] = name.ljust(16, b"\xa0")
    image.write_bytes(raw)
    try:
        assert c.open_disk(str(image))
        if name == b"A/B":
            assert c.create_directory("/A")
            assert c.write_file("/A/B", NEIGHBOR)
            other = "/A/B"
        else:
            assert c.write_file("/VICTIM", NEIGHBOR)
            other = "/VICTIM"
        assert c.save_file_to_image(listed_path(c, name.decode()), EDITED)
        assert_raw_file(image.read_bytes(), profile, 4, EDITED, name=name)
        assert c.read_file(other) == NEIGHBOR
        assert c.filesystem.check()
    finally:
        c.close_disk()


@pytest.mark.parametrize("bad_length", [0, 255])
@pytest.mark.parametrize("staged", [False, True])
def test_invalid_existing_rel_length_refuses_before_scratch(
    tmp_path, monkeypatch, bad_length, staged
):
    c, image = make_image(tmp_path, PROFILES[0], "r:8")
    c.close_disk()
    raw = bytearray(image.read_bytes())
    index, entry = raw_entry(raw, PROFILES[0])
    raw[index + 23] = bad_length
    # Keep the side-sector field consistent, so this is specifically an invalid
    # record length rather than the already-guarded mismatched pointer metadata.
    raw[offset(PROFILES[0], *entry[21:23]) + 3] = bad_length
    image.write_bytes(raw)
    try:
        assert c.open_disk(str(image))
        writes = []
        filesystem_type = type(c.filesystem)
        write_ts = filesystem_type._write_ts

        def observed_write(fs, *args):
            writes.append(args)
            return write_ts(fs, *args)

        monkeypatch.setattr(filesystem_type, "_write_ts", observed_write)
        operation = c.save_file_to_image if staged else c.write_file
        with pytest.raises(ValueError):
            operation(listed_path(c), EDITED)
        assert writes == []
        assert image.read_bytes() == raw
        assert c.read_file(listed_path(c)) == ORIGINAL
    finally:
        c.close_disk()


@pytest.mark.parametrize("profile", PROFILES)
def test_low_level_explicit_type_and_record_conversion_remains_supported(
    tmp_path, profile
):
    c, image = make_image(tmp_path, profile, "r:8")
    try:
        assert c.write_file("/DATA,u", b"converted")
        assert_raw_file(image.read_bytes(), profile, 3, b"converted")
        assert c.write_file("/DATA,r:16", b"new record")
        _, entry = raw_entry(image.read_bytes(), profile)
        assert entry[2] == 0x84 and entry[23] == 16
        assert c.read_file("/DATA") == b"new record" + bytes(6)
        assert c.filesystem.check()
        assert c.write_file("/DATA", b"default program")
        assert_raw_file(image.read_bytes(), profile, 2, b"default program")
    finally:
        c.close_disk()


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("suffix,kind", TYPES)
@pytest.mark.parametrize("physical", [False, True], ids=["image", "simulated-physical"])
def test_actual_editor_save_preserves_the_selected_file_type(
    app, tmp_path, monkeypatch, profile, suffix, kind, physical
):
    settings_type = QtCore.QSettings
    settings = settings_type(
        str(tmp_path / "settings.ini"), settings_type.Format.IniFormat
    )
    monkeypatch.setattr(QtCore, "QSettings", lambda *_: settings)
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.QSettings", lambda *_: settings
    )
    for method in ("warning", "critical", "information"):
        monkeypatch.setattr(
            QMessageBox, method, lambda *_: QMessageBox.StandardButton.Ok
        )
    c, image = make_image(tmp_path, profile, suffix)
    if physical:
        monkeypatch.setattr(c.driver, "driver_category", "physical")
        monkeypatch.setattr(
            "fatfloppy.core.drivers.greaseweazle.open_board",
            lambda *_: pytest.fail("No USB"),
        )
    w = FileBrowserApp()
    w.controller = c
    w.refresh_filesystem_ui()
    try:
        item = next(
            w.file_list.topLevelItem(i)
            for i in range(w.file_list.topLevelItemCount())
            if w.file_list.topLevelItem(i).node.name == "DATA"
        )
        w.file_list.setCurrentItem(
            item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
        )
        w._on_file_double_clicked(w.file_list.selectedItems()[0], 0)
        assert not w.text_viewer.isReadOnly()
        assert w.text_viewer.toPlainText() == ORIGINAL.decode()
        w.text_viewer.setPlainText(EDITED.decode())
        assert w.editor_manager.save_file()
        assert not w.editor_manager.has_unsaved_changes()
        assert [i.node.name for i in w.file_list.selectedItems()] == ["DATA"]
        assert_raw_file(image.read_bytes(), profile, kind, EDITED)
        fresh = DiskController()
        try:
            assert fresh.open_disk(str(image))
            assert fresh.read_file(listed_path(fresh)) == EDITED
            assert fresh.read_file("/NEIGHBOR") == NEIGHBOR
            assert fresh.filesystem.check()
        finally:
            fresh.close_disk()
    finally:
        w.editor_manager.text_editor_modified = False
        w.controller.close_disk()
        w.controller = None
        w.close()
        w.deleteLater()
        app.processEvents()
