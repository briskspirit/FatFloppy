"""Compare whole physical Altair file transactions to the same edits on disk images."""

from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.mits_recording import FRAME_SIZE, mits_geometry

from ..software.mits_board import FD400Board, MiniDiskBoard
from ..software.test_altair_fs import AltairDisk


@pytest.mark.slow
@pytest.mark.parametrize("mini", [False, True])
@pytest.mark.parametrize("native", [True, False])
def test_mits_filesystem_edit_and_reopen(monkeypatch, tmp_path, mini, native):
    fmt = "mits.mini" if mini else "mits.8"
    geometry = mits_geometry(fmt)
    if native:
        raw = bytes(AltairDisk(mini).raw)
        name = "TEST"
    else:
        path = Path(__file__).parents[1] / "resources/mits"
        sample = "cpm22at11_mini_5inch.dsk" if mini else "lifeboat_cpm22_8inch.dsk"
        raw = (path / sample).read_bytes()[: geometry.total_sectors * FRAME_SIZE]
        name = "TEST.BIN"

    reference = tmp_path / "reference.dsk"
    reference.write_bytes(raw)
    data = bytes(range(256)) * 5
    board = (
        MiniDiskBoard(monkeypatch, geometry, raw, rpm=297, legacy=True)
        if mini
        else FD400Board(
            monkeypatch, geometry, raw, rpm=363, cold=True, tg43=True, legacy=True
        )
    )
    settings = (
        DriveSettings(50000, 45000, 5, 1000)
        if mini
        else DriveSettings(50000, 10000, 20, 5000, tg43=True)
    )
    opts = {
        "drive_size": "5.25" if mini else "8",
        "drive_letter": "2",
        "mits_format": fmt,
        "drive_settings": settings,
    }
    controller = DiskController()
    for physical in (False, True):
        if physical:
            assert controller.open_disk(
                "simulated", "PHYSICAL", allow_physical_writes=True, **opts
            )
        else:
            assert controller.open_disk(str(reference))
        assert not controller.write_block_reason
        assert controller.import_file("/", name, data)
        assert controller.read_stored_file("/" + name) == data
        assert not controller.write_block_reason
        controller.close_disk()

    expected = reference.read_bytes()
    assert len(expected) == len(raw) and expected != raw
    width = len(raw) // geometry.cylinders
    changed = [
        (t, 0)
        for t in reversed(range(geometry.cylinders))
        if raw[t * width : (t + 1) * width] != expected[t * width : (t + 1) * width]
    ]
    assert list(board.writes) == changed and set(board.writes.values()) == {1}
    for t, head in changed:
        assert board.recorded_track(t, head) == expected[t * width : (t + 1) * width]
    board.set_rpm(303 if mini else 357)
    assert controller.open_disk("simulated", "PHYSICAL", **opts)
    assert controller.read_stored_file("/" + name) == data
    copy = tmp_path / "capture.dsk"
    assert controller.export_disk(str(copy), "MITS_DSK")
    assert copy.read_bytes() == controller.driver.image_data == expected
    controller.close_disk()
    assert board.closed and not board.selected and not board.motor and board.pin2
