"""Drive timings exercised through the real selection, seek and flux commands."""

from dataclasses import replace

import pytest
from greaseweazle.tools.util import with_drive_selected

from fatfloppy.core import greaseweazle_transport as transport
from fatfloppy.core.controller import DiskController
from fatfloppy.core.drive_presets import timing_presets
from fatfloppy.core.drive_settings import temporary_drive_settings
from fatfloppy.core.drivers.greaseweazle import GreaseweazleDriver

from .timed_soft_board import MODELS, TimedSoftBoard


def _setup(monkeypatch, spec):
    profile = DiskController().known_formats[spec.recording]
    size = profile.media_sizes[0]
    pf = profile.physical_format
    double = spec.cylinders == 80 and pf.cylinders == 40
    board = TimedSoftBoard(
        monkeypatch, pf, bytes(pf.total_bytes), spec, step=2 if double else 1
    )
    board.delays = (10, 10000, 15, 750, 10000, 100, 1000, 200)
    return board, size, timing_presets(size)[spec.preset]


@pytest.mark.parametrize("spec", MODELS, ids=lambda s: f"{s.preset}-{s.recording}")
def test_seek_write_and_reopen(monkeypatch, spec):
    board, size, settings = _setup(monkeypatch, spec)
    original = board.delays
    pf = board.pf

    def open_drive():
        driver = GreaseweazleDriver(
            "simulated",
            drive="2",
            drive_size=size,
            double_step=board.step == 2,
            drive_settings=settings,
        )
        driver.initialize()
        driver.set_physical_format(pf)
        return driver

    driver = open_drive()
    cylinder, head = pf.cylinders - 1, pf.heads - 1
    length = pf.get_track_format(cylinder, head).bytes_per_sector
    assert driver.read_sector(cylinder, head, 0) == bytes(length)
    assert board.steps == cylinder * board.step
    assert driver.read_sector(0, 0, 0) == bytes(
        pf.get_track_format(0, 0).bytes_per_sector
    )
    assert board.reversals == 1
    if head:
        assert board.side_changes >= 2
    replacement = b"X" * length
    if board.step == 2:
        with pytest.raises(PermissionError):
            driver.write_sector(cylinder, head, 0, replacement)
        assert not board.writes
    else:
        driver.write_sector(cylinder, head, 0, replacement)
        driver.flush()
        assert board.writes == {(cylinder, head): 1}
    driver.close()
    assert board.delay_writes and board.delays == original
    assert not board.selected and not board.motor and board.closed
    fresh = open_drive()
    assert fresh.read_sector(cylinder, head, 0) == (
        bytes(length) if board.step == 2 else replacement
    )
    assert fresh.read_sector(cylinder, head, 1) == bytes(length)
    fresh.close()
    assert board.delays == original and not board.pin2_writes
    assert not board.selected and not board.motor and board.closed


def _run(board, settings, operation):
    original = board.delays
    unit = board.connect(None)
    try:
        with temporary_drive_settings(unit, settings):
            with_drive_selected(lambda: operation(unit), unit, board.drive)
    finally:
        unit.ser.close()
        assert not board.selected and not board.motor and board.delays == original


@pytest.mark.parametrize("spec", MODELS, ids=lambda s: f"{s.preset}-{s.recording}")
@pytest.mark.parametrize("fault", ["motor", "step", "settle", "reverse"])
def test_reject_short_delays(monkeypatch, spec, fault):
    board, _, settings = _setup(monkeypatch, spec)
    settings, reason = {
        "motor": (replace(settings, motor_ms=spec.ready_ms - 1), "spin up"),
        "step": (replace(settings, step_us=spec.min_step_us - 1), "between steps"),
        "settle": (replace(settings, settle_ms=0), "final step"),
        "reverse": (replace(settings, settle_ms=0), "reversed"),
    }[fault]

    def operate(unit):
        if fault != "motor":
            unit.seek(2, 0)
        if fault == "reverse":
            unit.seek(0, 0)
        unit.read_track(revs=1, ticks=3 * board.ticks)

    with pytest.raises(OSError, match=reason):
        _run(board, settings, operate)
    assert not board.writes and not board.reads


@pytest.mark.parametrize(
    "spec",
    [s for s in MODELS if s.pre_us > 100 or s.post_us > 1000],
    ids=lambda s: s.preset,
)
@pytest.mark.parametrize("guarded", [True, False])
def test_firmware_write_guards(monkeypatch, spec, guarded):
    board, _, settings = _setup(monkeypatch, spec)

    def switch_and_write(unit):
        unit.seek(0, 1)
        unit.write_track([200] * (board.ticks // 200), terminate_at_index=True)
        unit.seek(2, 0)

    if guarded:
        _run(board, settings, switch_and_write)
        assert board.writes == {(0, 1): 1}
    else:
        settings = replace(settings, min_pre_write_us=None, min_post_write_us=None)
        before = spec.pre_us > 100
        with pytest.raises(OSError, match="pre-write" if before else "post-write"):
            _run(board, settings, switch_and_write)
        assert board.writes == ({} if before else {(0, 1): 1})


@pytest.mark.parametrize(
    "spec", [s for s in MODELS if s.select_us > 1], ids=lambda s: s.recording
)
def test_select_before_step_on_running_motor(monkeypatch, spec):
    board, _, settings = _setup(monkeypatch, spec)
    # A running spindle needs no additional motor delay.
    settings = replace(settings, select_us=spec.select_us - 1, motor_ms=0)
    with pytest.raises(OSError, match="select delay"):
        _run(board, settings, lambda unit: unit.seek(2, 0))
    assert not board.steps


@pytest.mark.parametrize(
    "spec", [s for s in MODELS if s.load_ms], ids=lambda s: s.preset
)
def test_head_load_before_capture(monkeypatch, spec):
    board, _, settings = _setup(monkeypatch, spec)
    board.spin_ms = 0  # Motor already at speed when the head loads.
    settings = replace(settings, select_us=1000 * spec.load_ms - 1, motor_ms=0)
    with pytest.raises(OSError, match="to load"):
        _run(
            board, settings, lambda unit: unit.read_track(revs=1, ticks=3 * board.ticks)
        )
    assert not board.reads


@pytest.mark.parametrize("guarded", [False, True])
def test_fd35_strict_post_write_side_change(monkeypatch, guarded):
    spec = next(s for s in MODELS if s.preset == "TEAC FD-35HFN-22")
    board, _, settings = _setup(monkeypatch, spec)
    board.delays = (*board.delays[:6], 650, 200)

    def change_side(unit):
        unit.write_track([200] * (board.ticks // 200), terminate_at_index=True)
        # A seek to the current cylinder consumes the delay but no steps.
        unit.seek(0, 1)

    if guarded:
        _run(board, settings, change_side)
        assert board.side_changes == 1
    else:
        with pytest.raises(OSError, match="post-write"):
            _run(board, replace(settings, min_post_write_us=None), change_side)
        assert not board.side_changes


@pytest.mark.parametrize(
    "spec", [s for s in MODELS if s.reverse_us], ids=lambda s: s.preset
)
def test_turnaround_can_precede_read_ready(monkeypatch, spec):
    board, _, settings = _setup(monkeypatch, spec)
    settings = replace(settings, step_us=spec.reverse_us, settle_ms=0)

    def reverse(unit):
        unit.seek(1, 0)
        unit.seek(0, 0)

    _run(board, settings, reverse)
    assert board.reversals == 1


@pytest.mark.parametrize(
    "spec",
    [s for s in MODELS if s.heads > 1],
    ids=lambda s: f"{s.preset}-{s.recording}",
)
def test_read_both_sides_without_stepping(monkeypatch, spec):
    board, _, settings = _setup(monkeypatch, spec)

    def switch_and_read(unit):
        for head in (1, 0):
            unit.seek(0, head)
            unit.read_track(revs=1, ticks=3 * board.ticks)

    _run(board, settings, switch_and_read)
    assert board.reads == {(0, 1): 1, (0, 0): 1} and not board.steps


def test_switch_wait_is_once_per_side_and_survives_a_repeat_seek(monkeypatch):
    spec = next(s for s in MODELS if s.preset == "TEAC FD-35HFN-22")
    board, _, settings = _setup(monkeypatch, spec)
    waits = []

    def wait(seconds):
        waits.append(seconds)
        board._sleep(seconds)

    monkeypatch.setattr(transport, "sleep", wait)

    def capture(unit):
        unit.seek(0, 1)
        unit.seek(0, 1)
        unit.read_track(revs=1, ticks=3 * board.ticks)
        unit.read_track(revs=1, ticks=3 * board.ticks)
        unit.seek(1, 1)
        unit.read_track(revs=1, ticks=3 * board.ticks)

    _run(board, settings, capture)
    assert len(waits) == 1 and board.side_changes == 1
