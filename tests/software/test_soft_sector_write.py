"""Destructive soft-sector writes are opt-in, verified and isolated from mounts."""

from dataclasses import replace
from itertools import accumulate
from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController
from fatfloppy.core.drive_activity import report_drive_activity
from fatfloppy.core.drive_settings import DriveSettings
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver
from fatfloppy.core.soft_sector_recording import soft_sector_image_recording

from .greaseweazle_board import SimulatedBoard, _index


@pytest.fixture(scope="module")
def source():
    c = DiskController()
    path = Path(__file__).parents[1] / "resources/populated_read_test_360k.img"
    assert c.open_disk(str(path))
    result = soft_sector_image_recording(c)
    c.close_disk()
    return result


@pytest.fixture
def destination(monkeypatch, source):
    board = SimulatedBoard(monkeypatch, source.physical_format, None, drive="2")
    before = board.delays
    driver = GreaseweazleDriver(
        "simulated",
        drive="2",
        drive_size="5.25",
        drive_settings=DriveSettings(1000, 5000, 15, 500, pin2=False),
    )
    driver.read_only = False
    yield board, driver
    assert not driver.initialized and driver.usb is None and not driver.dirty
    assert board.closed and not board.selected and not board.motor
    assert board.delays == before and board.pin2


@pytest.mark.parametrize(
    "fault",
    [
        "unconfirmed",
        "truthy",
        "read_only",
        "double_step",
        "size",
        "verify",
        "pending",
        "hard",
        "mounted",
        "truncated",
    ],
)
def test_bad_request_never_connects(source, destination, fault):
    board, target = destination
    confirm = True
    if fault == "unconfirmed":
        confirm = False
    elif fault == "truthy":
        confirm = 1
    elif fault == "read_only":
        target.read_only = True
    elif fault == "double_step":
        target.double_step = True
    elif fault == "size":
        target.drive_size = "3.5"
    elif fault == "verify":
        target.verify_writes = False
    elif fault == "mounted":
        target.initialized = True
    elif fault == "pending":
        target.dirty_tracks.add((0, 0))
    elif fault == "hard":
        target = GreaseweazleDriver(
            "simulated", drive_size="5.25", h17_format="h17.40.ss"
        )
    elif fault == "truncated":
        source = replace(source, tracks=source.tracks[:-1])
    with pytest.raises((PermissionError, ValueError)):
        target.write_soft_sector_disk(source, confirm_overwrite=confirm)
    assert (
        not board.reads
        and not board.motor_starts
        and not board.delay_writes
        and not board.writes
    )
    if fault == "pending":
        assert target.dirty_tracks == {(0, 0)}
        target.dirty_tracks.clear()
    if fault == "mounted":
        assert target.initialized
        target.initialized = False


@pytest.mark.parametrize(
    "fault",
    ["protected", "no index", "360 rpm", "hard sectors", "late speed change", "seek"],
)
def test_drive_preflight_rejects_unsuitable_media(source, destination, fault):
    board, target = destination
    if fault == "protected":
        board.write_protected = True
    elif fault == "no index":
        board.no_index = True
    elif fault == "360 rpm":
        board.ticks = board.sample_freq // 6
    elif fault == "hard sectors":
        board.ticks //= 10
    elif fault == "late speed change":

        def speed_change(c, h):
            if c == 39 and h == 1:
                board.ticks = board.sample_freq // 6

        board.before_read = speed_change
    elif fault == "seek":

        def reject_seek(c, h):
            if c == 39 and h == 1:
                raise OSError("head jam")

        board.before_read = reject_seek
    with pytest.raises(OSError, match="No tracks written"):
        target.write_soft_sector_disk(source, confirm_overwrite=True)
    assert not board.writes


def test_misaligned_or_bad_readback_stops_before_next_track(source, destination):
    board, target = destination

    def damage(c, h):
        if board.writes[c, h]:
            board.tracks[c, h] = board._source_track(c, h)

    board.before_read = damage
    with pytest.raises(
        OSError, match="partially written.*Verifying cylinder 39, head 1"
    ):
        target.write_soft_sector_disk(source, confirm_overwrite=True)
    assert board.writes == {(39, 1): 1}


def test_aliased_heads_caught_by_final_pass(source, destination):
    board, target = destination

    def alias(c, h):
        # The head switch fails at cylinder 1. Immediate reads at the
        # currently selected position still see the sector just written.
        if (c, h) == (1, 0) and board.writes[c, h]:
            board.tracks[1, 1] = board.tracks[1, 0]

    board.before_read = alias
    with pytest.raises(
        OSError,
        match="partially written.*Final verification failed on cylinder 1, head 1",
    ):
        target.write_soft_sector_disk(source, confirm_overwrite=True)
    assert len(board.writes) == 80


def test_firmware_write_protect_still_enforced_without_pin_readback(
    source, destination
):
    board, target = destination
    board.pin28_supported = False
    board.write_protected = True
    with pytest.raises(OSError, match="(?i)protect"):
        target.write_soft_sector_disk(source, confirm_overwrite=True)
    assert not board.writes


def test_verified_at_nonideal_speed_in_one_motor_run(source, destination):
    board, target = destination
    board.ticks = round(60 * board.sample_freq / 295.5)
    reports = []
    with report_drive_activity(lambda *args: reports.append(args)):
        target.write_soft_sector_disk(source, confirm_overwrite=True)
    assert board.motor_starts == 1
    assert list(board.writes)[-1] == (0, 0)
    assert len(board.writes) == 80
    assert all(n == 1 for n in board.writes.values())
    assert all(n >= 3 for n in board.reads.values())
    updates = [i for _, i, t in reports if t]
    assert sorted(set(updates)) == list(range(241))
    first_write = next(i for m, i, _ in reports if m.startswith("Writing "))
    assert first_write == 0
    assert updates == sorted(updates)
    assert "verified" in reports[-1][0]


def test_unstable_index_cannot_pass_on_average_rpm(monkeypatch, source, destination):
    board, target = destination
    intervals = [round(board.sample_freq * 60 / rpm) for rpm in (294, 306, 300)]
    stream = b"".join(_index(t) for t in accumulate([1234, *intervals])) + b"\0"
    monkeypatch.setattr(board, "_read_stream", lambda *_: stream)
    with pytest.raises(OSError, match="No tracks written.*Unstable"):
        target.write_soft_sector_disk(source, confirm_overwrite=True)
    assert board.reads == {(0, 0): 1} and not board.writes
