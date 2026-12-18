"""Compare filesystem edits through a simulated drive with an NSI file."""

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.northstar import NORTHSTAR_FORMATS, northstar_geometry

from ..software.northstar_board import NorthStarBoard
from ..software.test_northstar_cpm import _image
from ..software.test_nsdos_fs import image


@pytest.mark.slow
@pytest.mark.parametrize("layout", ["sssd", "ssdd", "dsdd", 0x10, 0x90, 0xB0, 0xF0])
def test_northstar_filesystem_edit_and_reopen(monkeypatch, tmp_path, layout):
    if isinstance(layout, str):
        raw = image(256 if layout == "sssd" else 512, 2 if layout == "dsdd" else 1)
        name = "/CHESS/SD"
        replacement = b"N" * (512 if layout == "sssd" else 1024)
    else:
        raw, old_file = _image(layout)
        name = "/NEW.BIN"
        replacement = bytes(range(256)) * 7
    raw = bytes(raw)
    recording = next(k for k, size in NORTHSTAR_FORMATS.items() if size == len(raw))
    reference = tmp_path / "reference.nsi"
    reference.write_bytes(raw)
    c = DiskController()
    board = NorthStarBoard(
        monkeypatch, northstar_geometry(len(raw)), raw, drive="2", rpm=303
    )
    opts = {"drive_size": "5.25", "drive_letter": "2", "northstar_format": recording}
    for physical in (False, True):
        if physical:
            assert c.open_disk(
                "simulated", "PHYSICAL", allow_physical_writes=True, **opts
            )
        else:
            assert c.open_disk(str(reference))
        assert not c.write_block_reason
        if isinstance(layout, str):
            assert c.write_file(name, replacement)
        else:
            assert c.import_file("/", name[1:], replacement)
            assert c.read_stored_file("/U3:SAMPLE.BIN") == old_file
        assert c.read_stored_file(name) == replacement
        c.close_disk()
    expected = reference.read_bytes()
    assert expected != raw and board.writes
    t = board.pf.bytes_per_sector * 10
    changes = [
        i
        for i in reversed(range(len(raw) // t))
        if raw[i * t : i * t + t] != expected[i * t : i * t + t]
    ]
    tracks = [(i, 0) if i < 35 else (69 - i, 1) for i in changes]
    assert list(board.writes) == tracks and set(board.writes.values()) == {1}
    if layout == "dsdd":
        assert (34, 1) in tracks and (34, 0) in tracks
    assert c.open_disk("simulated", "PHYSICAL", **opts)
    assert c.read_stored_file(name) == replacement
    copy = tmp_path / "copy.nsi"
    assert c.export_disk(str(copy), "IMG")
    assert copy.read_bytes() == c.driver.image_data == expected
    c.close_disk()
    assert board.closed and not board.motor and not board.selected
