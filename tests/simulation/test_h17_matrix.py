"""Exercise the H17 wire format across disk sizes and edit both HDOS heads."""

from dataclasses import replace

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.h17_recording import H17Recording, h17_geometry

from ..software.h17_board import H17Board
from ..software.test_h17_drive import _drive
from ..software.test_h17_mount import _double_sided, _recording


@pytest.mark.slow
@pytest.mark.parametrize(
    "fmt,legacy",
    [
        ("h17.40.ds", False),
        ("h17.40.ds", True),
        ("h17.80.ss", False),
        ("h17.80.ds", False),
    ],
)
def test_full_h17_recording_at_drive_end(monkeypatch, fmt, legacy):
    driver, board, image = _drive(monkeypatch, fmt, blank=True, rpm=303, first_sector=0)
    pf = board.pf
    if legacy:
        image = replace(image, tracks=bytes(i // 20 for i in range(pf.total_sectors)))
    driver.read_only = False
    driver.write_h17_disk(image, confirm_overwrite=True)
    assert board.closed and not board.motor
    locations = [divmod(i, pf.heads) for i in range(pf.cylinders * pf.heads)]
    assert list(board.writes) == locations[::-1]
    assert sum(board.reads.values()) == 1 + 3 * len(locations)
    for track, (c, h) in enumerate(locations):
        base = 10 * track
        assert board.recorded_track(c, h) == image.data[base * 256 : (base + 10) * 256]
        assert board.recorded_headers(c, h) == tuple(
            bytes([image.volumes[base + s], image.tracks[base + s], s])
            for s in image.order[base : base + 10]
        )
    driver.initialize()
    assert H17Recording.from_driver(driver) == image
    driver.close()


@pytest.mark.slow
def test_hdos_edit_matches_file_and_reopens_with_both_heads(monkeypatch, tmp_path):
    original = _double_sided(tmp_path, 40)
    original = replace(
        original, order=bytes((i + 3 * (i // 10)) % 10 for i in range(800))
    )
    reference = tmp_path / "reference.h17disk"
    original.save(reference)
    board = H17Board(
        monkeypatch,
        h17_geometry(original.format),
        original.data,
        volumes=original.volumes,
        order=original.order,
        drive="2",
        rpm=297,
    )
    options = {"drive_size": "5.25", "drive_letter": "2", "h17_format": original.format}
    data = bytes(range(256)) * 54
    c = DiskController()
    for physical in (False, True):
        if physical:
            assert c.open_disk(
                "simulated", "PHYSICAL", allow_physical_writes=True, **options
            )
        else:
            assert c.open_disk(str(reference))
        assert not c.write_block_reason
        assert c.import_file("/", "GAME.BIN", data)
        assert c.read_stored_file("/GAME.BIN") == data
        assert c.read_stored_file("/KEEP.TXT").startswith(b"preserve")
        c.close_disk()
    expected = _recording(reference)
    assert replace(expected, data=original.data) == original
    changed = [
        divmod(i, 2)
        for i in reversed(range(80))
        if expected.data[i * 2560 : (i + 1) * 2560]
        != original.data[i * 2560 : (i + 1) * 2560]
    ]
    assert {h for c, h in changed} == {0, 1} and list(board.writes) == changed
    assert set(board.writes.values()) == {1}
    assert c.open_disk("simulated", "PHYSICAL", **options)
    assert c.read_stored_file("/GAME.BIN") == data
    copy = tmp_path / "readback.h17disk"
    assert c.export_disk(str(copy), "H17")
    assert _recording(copy) == expected
    c.close_disk()
    assert board.closed and not board.motor
