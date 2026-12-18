"""Check MITS slot timing and drive behavior through Greaseweazle USB."""

from itertools import accumulate
from pathlib import Path

import pytest
from greaseweazle.tools.util import with_drive_selected

from fatfloppy.core.drive_settings import DriveSettings, temporary_drive_settings
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat

from .mits_board import FD400Board, MiniDiskBoard, MITSBoard

MEDIA = Path(__file__).parents[1] / "resources" / "mits"


def _geometry(sectors):
    tracks, rpm, rate = (77, 360, 250) if sectors == 32 else (35, 300, 125)
    track = TrackFormat(
        0, tracks - 1, 0, 0, sectors, "FM", rate, bytes_per_sector=128, id_start=0
    )
    return PhysicalFormat(tracks, 1, rpm, False, 128, [track])


@pytest.mark.parametrize(
    "sectors,phase", [(n, p) for n in (16, 32) for p in range(n + 1)]
)
def test_altair_two_short_intervals_then_slot_zero(monkeypatch, sectors, phase):
    pf = _geometry(sectors)
    board = MITSBoard(monkeypatch, pf, None, first_sector=phase)
    unit = board.connect(None)

    def sample():
        flux = unit.read_track(revs=3 * (sectors + 1), ticks=unit.sample_freq * 7 // 10)
        widths = flux.index_list[1:]
        assert len(widths) == 3 * (sectors + 1)
        for i, width in enumerate(widths):
            slot = (phase + i) % (sectors + 1)
            interval = board.ticks / sectors
            assert width == pytest.approx(
                interval if slot < sectors - 1 else interval / 2, abs=1
            )
        flux.identify_hard_sectors()
        flux.cue_at_index()
        assert len(flux.index_list) >= 2 and flux.ticks_per_rev == board.ticks
        assert all(len(turn) == sectors for turn in flux.sector_list)
        assert all(
            abs(slot - board.ticks / sectors) <= 1
            for turn in flux.sector_list
            for slot in turn
        )

    with_drive_selected(sample, unit, board.drive)
    unit.ser.close()


@pytest.mark.parametrize(
    "sectors,bit_count,lead,legacy",
    [
        (16, 25_000, 18, False),
        (16, 25_000, 17, True),
        (32, 41_667, 14, False),
        (32, 41_667, 11, True),
    ],
)
def test_raw_usb_replays_all_137_bytes_msb_first(
    monkeypatch, sectors, bit_count, lead, legacy
):
    pf = _geometry(sectors)
    source = "lifeboat_cpm22_8inch.dsk" if sectors == 32 else "cpm22at11_mini_5inch.dsk"
    image = (MEDIA / source).read_bytes()
    board = MITSBoard(
        monkeypatch,
        pf,
        image,
        legacy=legacy,
        step=2 if sectors == 16 else 1,
        first_sector=sectors,
    )
    unit = board.connect(None)
    c = pf.cylinders - 1

    def sample():
        if board.step == 2:
            unit.seek(2 * c - 1, 0)
            assert not unit.read_track(revs=3 * (sectors + 1)).list
        unit.seek(c * board.step, 0)
        flux = unit.read_track(revs=3 * (sectors + 1))
        flux.identify_hard_sectors()
        flux.cue_at_index()
        ticks = board.ticks
        # Inspect transition positions directly, without either FM decoder.
        cells = {
            round(2 * bit_count * t / ticks)
            for t in accumulate(flux.list)
            if t <= ticks
        }
        assert set(range(1, 2 * bit_count, 2)) <= cells
        for slot in range(sectors):
            start = round(slot * bit_count / sectors)
            d7 = start + 8 * lead
            assert not cells.intersection(range(2 * start + 2, 2 * d7 + 2, 2))
            assert 2 * d7 + 2 in cells
            frame = bytes(
                sum(
                    1 << (7 - bit)
                    for bit in range(8)
                    if 2 * (d7 + j * 8 + bit + 1) in cells
                )
                for j in range(137)
            )
            offset = (c * sectors + slot) * 137
            assert frame == image[offset : offset + 137]
        assert (
            board.recorded_track(c * board.step, 0)
            == image[c * sectors * 137 : (c + 1) * sectors * 137]
        )

    with_drive_selected(sample, unit, board.drive)
    unit.ser.close()


@pytest.mark.parametrize("sectors", [16, 32])
def test_board_checks_written_clocks_and_d7_location(monkeypatch, sectors):
    pf = _geometry(sectors)
    image = (b"\x80" + bytes(136)) * sectors * pf.cylinders
    board = MITSBoard(monkeypatch, pf, image)
    unit = board.connect(None)

    def write():
        unit.read_track(revs=3 * (sectors + 1))
        times = list(board.tracks[0, 0])

        def submit(times):
            samples = times + [board.ticks + times[0]]
            intervals = [t - p for t, p in zip(samples, [0] + samples)]
            unit.write_track(
                intervals, True, hard_sector_ticks=round(board.ticks / sectors)
            )

        with pytest.raises(AssertionError, match="FM clock"):
            submit(times[:40] + times[41:])
        # The initial field has one clock per bit until D7.
        d7 = board.lead * 8 + 1
        with pytest.raises(AssertionError, match="D7 sync"):
            submit(times[:d7] + times[d7 + 1 :])
        # On this test disk only D7 carries a data pulse. Add one halfway
        # between the first two FM clocks following the captured bytes.
        gap = d7 + 8 * 137
        pulse = (times[gap] + times[gap + 1]) // 2
        with pytest.raises(AssertionError, match="byte 138"):
            submit(times[: gap + 1] + [pulse] + times[gap + 1 :])
        assert not board.writes
        submit(times)
        assert board.writes == {(0, 0): 1}
        board.set_rpm(pf.rpm * 0.99)
        assert board.recorded_track(0, 0) == image[: sectors * 137]

    with_drive_selected(write, unit, board.drive)
    unit.ser.close()


def test_adapter_requires_inner_track_current_selection(monkeypatch):
    board = MITSBoard(monkeypatch, _geometry(32), None, tg43=True)
    unit = board.connect(None)
    track = board.ticks
    samples = [round((2 * i + 1) * track / 83328) for i in range(41_665)]
    intervals = [t - p for t, p in zip(samples, [0] + samples)]
    board.passive_writes = True

    def write():
        unit.seek(42, 0)
        unit.write_track(intervals, True, hard_sector_ticks=track // 32)
        unit.seek(43, 0)
        with pytest.raises(AssertionError, match="TG43"):
            unit.write_track(intervals, True, hard_sector_ticks=track // 32)
        unit.set_pin(2, False)
        unit.write_track(intervals, True, hard_sector_ticks=track // 32)

    with_drive_selected(write, unit, board.drive)
    assert board.pin2_at_write == [(42, True), (43, True), (43, False)]
    assert board.writes == {(42, 0): 1, (43, 0): 1}
    unit.ser.close()


@pytest.mark.parametrize(
    "sectors,settings",
    [
        (16, DriveSettings(50000, 45000, 5, 1000)),
        (32, DriveSettings(50000, 10000, 20, 5000)),
        (32, DriveSettings(40000, 10000, 20, 0)),
    ],
)
def test_mechanism_seek_and_spin_time(monkeypatch, sectors, settings):
    pf = _geometry(sectors)
    if sectors == 16:
        board = MiniDiskBoard(monkeypatch, pf, None)
    else:
        board = FD400Board(monkeypatch, pf, None, cold=bool(settings.motor_ms))
    unit = board.connect(None)
    original = board.delays

    def exercise():
        unit.seek(0, 0)
        unit.read_track(revs=0, ticks=board.ticks)
        unit.seek(pf.cylinders - 1, 0)
        unit.read_track(revs=0, ticks=board.ticks)
        with pytest.raises(OSError, match="has only one head"):
            unit.seek(0, 1)
        with pytest.raises(OSError, match="tracks"):
            unit.seek(pf.cylinders, 0)

    with temporary_drive_settings(unit, settings):
        with_drive_selected(exercise, unit, board.drive)
    assert board.steps == 2 * (pf.cylinders - 1)
    assert board.elapsed_us == (
        settings.select_us
        + 1000 * settings.motor_ms
        + board.steps * settings.step_us
        + 2 * 1000 * settings.settle_ms
        + 2 * round(60_000_000 / pf.rpm)
    )
    assert board.delays == original and not board.writes and not board.motor
    unit.ser.close()


@pytest.mark.parametrize(
    "sectors,settings,reason",
    [
        (16, DriveSettings(50000, 45000, 5, 999), "spin up"),
        (16, DriveSettings(50000, 44999, 6, 1000), "between steps"),
        (16, DriveSettings(50000, 45000, 4, 1000), "final step"),
        (32, DriveSettings(50000, 10000, 20, 4999), "spin up"),
        (32, DriveSettings(50000, 9999, 21, 5000), "between steps"),
        (32, DriveSettings(50000, 10000, 19, 5000), "final step"),
        (32, DriveSettings(39999, 10000, 20, 0), "head needs"),
    ],
)
def test_mechanism_rejects_short_delays(monkeypatch, sectors, settings, reason):
    pf = _geometry(sectors)
    board = (
        MiniDiskBoard(monkeypatch, pf, None)
        if sectors == 16
        else FD400Board(monkeypatch, pf, None, cold=bool(settings.motor_ms))
    )
    unit = board.connect(None)
    original = board.delays

    def exercise():
        unit.read_track(revs=0, ticks=board.ticks)
        unit.seek(2, 0)
        unit.read_track(revs=0, ticks=board.ticks)

    with temporary_drive_settings(unit, settings), pytest.raises(OSError, match=reason):
        with_drive_selected(exercise, unit, board.drive)
    assert board.delays == original and not board.writes and not board.motor
    unit.ser.close()


@pytest.mark.parametrize("sectors", [16, 32])
@pytest.mark.parametrize("legacy", [True, False])
def test_spindle_ripple_moves_holes_and_flux_together(monkeypatch, sectors, legacy):
    """Read a recording whose angular velocity varies during each turn."""
    from math import sin, tau

    from fatfloppy.core.mits_drive import MITSDrive

    pf = _geometry(sectors)
    source = "lifeboat_cpm22_8inch.dsk" if sectors == 32 else "cpm22at11_mini_5inch.dsk"
    image = (MEDIA / source).read_bytes()
    board = MITSBoard(monkeypatch, pf, image, legacy=legacy, first_sector=sectors - 1)

    # A smooth synthetic stress case, within the FD400's instantaneous
    # speed envelope. Integrate a ±1% variation of time per unit angle,
    # keeping the total revolution time unchanged.
    def time_at(t):
        return round(t + 0.01 * board.ticks / tau * sin(tau * t / board.ticks))

    track = board._source_track(0, 0)
    board.tracks[0, 0] = tuple(map(time_at, track))
    board.holes = tuple(map(time_at, board.holes))
    unit = board.connect(None)
    drive = MITSDrive(unit, "mits.8" if sectors == 32 else "mits.mini", False)

    def read():
        drive.measure()
        assert drive.rpm == pf.rpm
        assert drive.read_track(0) == image[: sectors * 137]

    with_drive_selected(read, unit, board.drive)
    unit.ser.close()
