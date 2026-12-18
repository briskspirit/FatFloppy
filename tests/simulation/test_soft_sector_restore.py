"""Restore complete IBM images to blank simulated media and inspect the flux."""

from hashlib import shake_256

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.soft_sector_recording import soft_sector_image_recording
from tests.software.greaseweazle_board import SimulatedBoard
from tests.software.soft_sector_verifier import verify_written_track


@pytest.mark.slow
def test_restore_blank_360k(monkeypatch, tmp_path):
    path = tmp_path / "360k.img"
    contents = shake_256(b"HELLO.BIN").digest(12000)
    source = DiskController()
    assert source.format_disk_media("ibm_5.25_360k", file_path=str(path))
    assert source.write_file("/HELLO.BIN", contents)
    source.close_disk()

    # Distinguish sectors even in free space. A filesystem-only copy or a
    # swapped pair of otherwise empty tracks must fail this comparison.
    image = path.read_bytes()
    assert len(image) == 360 * 1024
    image = image[:32768] + shake_256(b"unused").digest(len(image) - 32768)
    path.write_bytes(image)
    assert source.open_disk(str(path))
    recording = soft_sector_image_recording(source)
    source.close_disk()

    board = SimulatedBoard(monkeypatch, recording.physical_format, None, drive="2")
    target = GreaseweazleDriver("simulated", drive="2", drive_size="5.25")
    target.read_only = False
    target.write_soft_sector_disk(recording, confirm_overwrite=True)
    assert board.closed and not board.motor and not board.selected
    positions = [(c, h) for c in range(40) for h in range(2)]
    assert board.writes == dict.fromkeys(positions, 1)
    assert list(board.writes)[-1] == (0, 0)
    for i, position in enumerate(positions):
        start = i * 9 * 512
        assert verify_written_track(board, *position) == image[start : start + 9 * 512]

    # A new controller must recover the file using only persisted flux.
    fresh = DiskController()
    assert fresh.open_disk(None, "physical", "2", "5.25")
    assert fresh.read_file("/HELLO.BIN") == contents
    fresh.close_disk()
    assert board.closed and not board.motor and not board.selected
    assert board.writes == dict.fromkeys(positions, 1)
