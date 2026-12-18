"""Check the simulated medium against Greaseweazle at its serial boundary."""

from itertools import accumulate

import pytest
from greaseweazle.codec.northstar.northstar import NorthStarDef
from greaseweazle.tools.util import with_drive_selected

from fatfloppy.core.northstar import NSI_SIZES, northstar_geometry

from .northstar_board import NorthStarBoard


def _definition(bps):
    definition = NorthStarDef("northstar")
    definition.add_param("mode", "fm" if bps == 256 else "mfm")
    definition.add_param("secs", "10")
    definition.finalise()
    return definition


def _payload(bps, track):
    return b"".join(bytes([track, i]) + bytes([255 - i]) * (bps - 2) for i in range(10))


@pytest.mark.parametrize("first_sector", range(11))
@pytest.mark.parametrize("size, rpm", [(NSI_SIZES[0], 297), (NSI_SIZES[1], 303)])
def test_sector_zero_follows_both_short_pulses(monkeypatch, first_sector, size, rpm):
    pf = northstar_geometry(size)
    payload = _payload(pf.bytes_per_sector, 0)
    board = NorthStarBoard(
        monkeypatch, pf, payload * 35, first_sector=first_sector, rpm=rpm
    )
    unit = board.connect(None)

    def read():
        timed = unit.read_track(revs=0, ticks=unit.sample_freq // 2)
        assert sum(timed.index_list) <= unit.sample_freq // 2
        assert sum(timed.index_list) > unit.sample_freq // 2 - board.ticks / 10
        timed.identify_hard_sectors()
        assert timed.ticks_per_rev == board.ticks

        flux = unit.read_track(revs=22)
        assert len(flux.index_list) == 23 and not flux.index_cued
        for i, interval in enumerate(flux.index_list[1:]):
            hole = (first_sector + i) % 11
            expected = board.ticks / (20 if hole in (9, 10) else 10)
            assert interval == pytest.approx(expected, abs=1)
        decoded = _definition(pf.bytes_per_sector).mk_track(0, 0)
        decoded.decode_flux(flux)
        assert not decoded.nr_missing()
        assert decoded.get_img_track() == payload

    with_drive_selected(read, unit, board.drive)
    unit.ser.close()
    assert board.reads == {(0, 0): 2} and not board.writes


def test_double_stepping_and_reversed_second_side(monkeypatch):
    pf = northstar_geometry(NSI_SIZES[2])
    data = b"".join(_payload(512, i) for i in range(70))
    board = NorthStarBoard(monkeypatch, pf, data, step=2, drive="1")
    unit = board.connect(None)

    def read():
        for c, h, logical in [(68, 0, 34), (68, 1, 35), (0, 1, 69)]:
            unit.seek(c, h)
            decoded = _definition(512).mk_track(c // 2, h)
            decoded.decode_flux(unit.read_track(revs=33))
            assert decoded.get_img_track() == _payload(512, logical)
        unit.seek(1, 0)
        blank = unit.read_track(revs=22)
        assert not blank.list
        blank.identify_hard_sectors()
        assert blank.ticks_per_rev == board.ticks

    with_drive_selected(read, unit, board.drive)
    unit.ser.close()


def _intervals(master, ticks):
    flux = master.flux_for_writeout(cue_at_index=True)
    assert flux.index_cued and flux.terminate_at_index
    times = [round(x * ticks / flux.ticks_to_index) for x in accumulate(flux.list)]
    return [t - p for t, p in zip(times, [0] + times)]


@pytest.mark.parametrize("size, rpm", [(NSI_SIZES[0], 297), (NSI_SIZES[2], 303)])
@pytest.mark.parametrize("first_sector", [0, 4, 9, 10])
def test_write_through_true_sector_zero_and_read_back(
    monkeypatch, size, rpm, first_sector
):
    pf = northstar_geometry(size)
    bps = pf.bytes_per_sector
    board = NorthStarBoard(monkeypatch, pf, None, rpm=rpm, first_sector=first_sector)
    unit = board.connect(None)
    head = 1 if pf.cylinders == 70 else 0

    def write():
        unit.seek(34, head)
        timed = unit.read_track(revs=0, ticks=unit.sample_freq // 2)
        timed.identify_hard_sectors()
        assert not timed.list
        ticks = timed.ticks_per_rev
        expected = _payload(bps, 37)
        track = _definition(bps).mk_track(34, head)
        track.set_img_track(expected)
        unit.write_track(
            _intervals(track.master_track(), ticks),
            terminate_at_index=True,
            hard_sector_ticks=int(ticks / 10),
        )
        assert board.recorded_track(34, head) == expected
        assert track.verify_track(unit.read_track(revs=22))

    with_drive_selected(write, unit, board.drive)
    unit.ser.close()
    assert board.writes == {(34, head): 1}
    assert board.hard_sector_ticks == [board.ticks // 10]


def test_rejects_wrong_write_cues_and_record_phase(monkeypatch):
    pf = northstar_geometry(NSI_SIZES[0])
    original = _payload(256, 1)
    board = NorthStarBoard(monkeypatch, pf, original * 35, rpm=303)
    unit = board.connect(None)

    def check():
        unit.read_track(revs=22)
        track = _definition(256).mk_track(0, 0)
        track.set_img_track(_payload(256, 2))
        master = track.master_track()
        intervals = _intervals(master, board.ticks)
        period = board.ticks // 10
        with pytest.raises(AssertionError, match="requires a sector period"):
            unit.write_track(intervals, True)
        for cue, stop in [(False, True), (True, False)]:
            with pytest.raises(AssertionError, match="start and end at index"):
                unit.write_track(
                    intervals, stop, cue_at_index=cue, hard_sector_ticks=period
                )
        for wrong in (period // 2, board.ticks):
            with pytest.raises(AssertionError, match="hard-sector"):
                unit.write_track(intervals, True, hard_sector_ticks=wrong)
        with pytest.raises(AssertionError, match="before next index"):
            unit.write_track(intervals[:2000], True, hard_sector_ticks=period)
        with pytest.raises(AssertionError, match="out of phase"):
            unit.write_track(
                _intervals(master, 4_800_000), True, hard_sector_ticks=period
            )

        # Rotate a full byte sequence away from its starting hole while
        # preserving valid data and clocks. A checksum alone would pass.
        master.bits = master.bits[-128:] + master.bits[:-128]
        with pytest.raises(AssertionError, match="Misplaced sector sync"):
            unit.write_track(
                _intervals(master, board.ticks), True, hard_sector_ticks=period
            )
        assert board.recorded_track(0, 0) == original

    with_drive_selected(check, unit, board.drive)
    unit.ser.close()
    assert not board.writes


@pytest.mark.parametrize("size", NSI_SIZES[:2])
def test_spindle_drift_preserves_old_flux_but_exposes_stale_write_timing(
    monkeypatch, size
):
    pf = northstar_geometry(size)
    bps = pf.bytes_per_sector
    board = NorthStarBoard(monkeypatch, pf, bytes(size), rpm=300)
    board.passive_writes = True
    unit = board.connect(None)

    def write_and_check():
        payload = _payload(bps, 12)
        track = _definition(bps).mk_track(0, 0)
        track.set_img_track(payload)
        old_ticks = board.ticks
        intervals = _intervals(track.master_track(), old_ticks)
        unit.write_track(intervals, True, hard_sector_ticks=old_ticks // 10)
        for speed in (298.35, 297, 302, 300, 298.35):
            board.set_rpm(speed)
            assert board.recorded_track(0, 0) == payload
        flux = unit.read_track(revs=22)
        flux.identify_hard_sectors()
        assert flux.ticks_per_rev == board.ticks > old_ticks
        assert track.verify_track(flux)

        # Replaying the old stream after the same speed change shifts the
        # last sync into the controller's initial 96 µs command window. The
        # pinned decoder still finds all ten payloads and checksums.
        unit.seek(1, 0)
        unit.write_track(intervals, True, hard_sector_ticks=old_ticks // 10)
        assert track.verify_track(unit.read_track(revs=22))
        with pytest.raises(AssertionError, match="out of phase"):
            board.recorded_track(1, 0)

    with_drive_selected(write_and_check, unit, board.drive)
    unit.ser.close()


@pytest.mark.parametrize("size", NSI_SIZES[:2])
def test_check_sync_against_actual_holes_not_equal_slots(monkeypatch, size):
    pf = northstar_geometry(size)
    bps = pf.bytes_per_sector
    board = NorthStarBoard(monkeypatch, pf, None)
    unit = board.connect(None)
    holes = list(board.holes)
    holes[5] += board.sample_freq // 2000
    board.holes = tuple(holes)

    def check():
        payload = _payload(bps, 4)
        track = _definition(bps).mk_track(0, 0)
        track.set_img_track(payload)
        master = track.master_track()
        period = board.ticks // 10
        with pytest.raises(AssertionError, match="Misplaced sector sync"):
            unit.write_track(
                _intervals(master, board.ticks), True, hard_sector_ticks=period
            )

        # Delay record five by 500 us, borrowing cells from its trailing gap.
        # Every other record must remain in place.
        width = len(master.bits) // 10
        shift = 126 if bps == 256 else 250
        start, end = 5 * width, 6 * width
        master.bits[start:end] = master.bits[start - shift : end - shift]
        unit.write_track(
            _intervals(master, board.ticks), True, hard_sector_ticks=period
        )
        assert board.recorded_track(0, 0) == payload
        board.set_rpm(297)
        assert board.recorded_track(0, 0) == payload
        assert track.verify_track(unit.read_track(revs=22))

    with_drive_selected(check, unit, board.drive)
    unit.ser.close()
