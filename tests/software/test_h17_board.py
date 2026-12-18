"""Independent checks of the H17 medium and USB write acceptance."""

from itertools import accumulate

import pytest
from greaseweazle.tools.util import with_drive_selected

from fatfloppy.core.h17_recording import h17_geometry

from .h17_board import H17Board, SiemensBoard


@pytest.mark.parametrize(
    "mame, cells, lead, body", [(False, 51_200, 12, 34), (True, 50_000, 15, 32)]
)
def test_h17_wire_bytes_at_each_hole(monkeypatch, mame, cells, lead, body):
    pf = h17_geometry("h17.40.ds")
    payload = b"".join(i.to_bytes(2, "little") + bytes(254) for i in range(800))
    board = H17Board(
        monkeypatch,
        pf,
        payload,
        mame=mame,
        step=2,
        rpm=301.25,
        first_sector=10,
        volumes=bytes(i % 256 for i in range(800)),
        order=bytes([5, 6, 7, 8, 9, 0, 1, 2, 3, 4]) * 80,
    )
    unit = board.connect(None)

    def read():
        unit.seek(77, 1)
        assert not unit.read_track(revs=22).list
        unit.seek(78, 1)
        flux = unit.read_track(revs=22)
        flux.identify_hard_sectors()
        flux.cue_at_index()
        assert flux.ticks_per_rev == board.ticks
        # Start at the first real sector edge. There are always clock
        # transitions and a second transition in each "1" bit.
        positions = {
            round(t * cells / board.ticks)
            for t in accumulate(flux.list)
            if t < board.ticks
        }
        assert set(range(1, cells, 2)) <= positions

        def at(bit):
            return sum(1 << i for i in range(8) if 2 * (bit + i + 1) in positions)

        # Slot zero has header 1b 4f 05 and payload 1b 03 then 254 zeroes.
        assert at((lead + 4) * 8) == 0xEF
        assert at((body + 257) * 8) == 0x9A
        for slot in range(10):
            sector = (slot + 5) % 10
            start = (slot * (cells // 20) + 7) // 8 * 8
            header = start + 8 * lead
            data = start + 8 * body
            assert [at(header + 8 * j) for j in range(4)] == [
                0xFD,
                (790 + sector) % 256,
                79,
                sector,
            ]
            assert [at(data + 8 * j) for j in range(3)] == [
                0xFD,
                (790 + sector) % 256,
                3,
            ]
        assert board.recorded_track(78, 1) == payload[-2560:]
        assert board.recorded_headers(78, 1)[0] == bytes((27, 79, 5))
        unit.seek(78, 0)
        unit.read_track(revs=22)
        assert board.recorded_headers(78, 0)[0] == bytes((17, 78, 5))

    with_drive_selected(read, unit, board.drive)
    unit.ser.close()


def test_h17_write_checks_both_checksums_and_actual_sector_phase(monkeypatch):
    pf = h17_geometry("h17.40.ss")
    payload = b"\x01" + bytes(pf.total_bytes - 1)
    board = H17Board(monkeypatch, pf, payload, first_sector=9)
    unit = board.connect(None)

    def write():
        unit.read_track(revs=22)
        origin = list(board.tracks[0, 0])

        def submit(times):
            # Strobe through the index. The head writes just one turn.
            times = times + [board.ticks + times[0]]
            intervals = [t - p for t, p in zip(times, [0] + times)]
            unit.write_track(intervals, True, hard_sector_ticks=board.ticks // 10)

        for bit, reason in [
            (12 * 8, "header sync"),
            (13 * 8, "header checksum"),
            (34 * 8, "data sync"),
            (35 * 8, "data checksum"),
        ]:
            times = set(origin)
            times.symmetric_difference_update([round((bit + 1) * board.ticks / 25_600)])
            with pytest.raises(AssertionError, match=reason):
                submit(sorted(times))

        wrong_holes = list(board.holes)
        wrong_holes[5] += board.sample_freq // 2000
        original = board.holes
        board.holes = tuple(wrong_holes)
        with pytest.raises(AssertionError, match="header sync"):
            submit(origin)
        assert not board.writes
        board.holes = original
        submit(origin)
        board.set_rpm(297)
        assert board.recorded_track(0, 0) == payload[:2560]
        assert board.writes == {(0, 0): 1}

    with_drive_selected(write, unit, board.drive)
    unit.ser.close()


def test_siemens_fdd100_5_step_and_settle_over_usb(monkeypatch):
    board = SiemensBoard(monkeypatch, h17_geometry("h17.40.ss"), None)
    unit = board.connect(None)

    def capture():
        unit.seek(39, 0)
        assert board.elapsed_us == 50_000 + 1_000_000 + 39 * 25_000 + 15_000
        assert not unit.read_track(revs=22).list
        assert board.elapsed_us == 2_040_000 + 406_667
        assert board.steps == 39
        with pytest.raises(OSError, match="40 tracks"):
            unit.seek(40, 0)
        with pytest.raises(OSError, match="only one head"):
            unit.seek(39, 1)

    board.delays = (50_000, 25_000, 15, 1000, *board.delays[4:])
    with_drive_selected(capture, unit, board.drive)
    unit.ser.close()


@pytest.mark.parametrize(
    "delays, error",
    [
        ((0, 25_000, 15, 0), "50 ms to load"),
        ((50_000, 25_000, 15, 999), "1 s to spin up"),
        ((50_000, 24_000, 16, 1000), "25 ms between steps"),
        ((50_000, 25_000, 14, 1000), "40 ms from the final step"),
    ],
)
def test_siemens_rejects_short_delays(monkeypatch, delays, error):
    board = SiemensBoard(monkeypatch, h17_geometry("h17.40.ss"), None)
    board.delays = (*delays, *board.delays[4:])
    unit = board.connect(None)

    def capture():
        unit.read_track(revs=22)
        unit.seek(2, 0)
        unit.read_track(revs=22)

    with pytest.raises(OSError, match=error):
        with_drive_selected(capture, unit, board.drive)
    unit.ser.close()
    assert not board.motor and not board.writes


def test_excessive_index_mask_hides_short_pulses_on_read_and_write(monkeypatch):
    board = H17Board(monkeypatch, h17_geometry("h17.40.ss"), None, first_sector=0)
    unit = board.connect(None)
    # At 300 RPM the extra hole is exactly 10 ms after sector nine. The
    # firmware accepts equality. At 303 RPM both short intervals shrink.
    board.delays = (*board.delays[:7], 10_000)

    def check():
        clear = unit.read_track(revs=22)
        turn = [board.ticks // 10] * 9 + [board.ticks // 20] * 2
        assert clear.index_list[1:] == turn * 2
        board.set_rpm(303)
        filtered = unit.read_track(revs=0, ticks=board.ticks * 2)
        assert len(filtered.index_list) == 20
        assert all(
            abs(interval - board.ticks / 10) <= 1
            for interval in filtered.index_list[1:]
        )
        with pytest.raises(AssertionError, match="No hard-sector index"):
            unit.write_track([100] * 100, True, hard_sector_ticks=board.ticks // 10)

    with_drive_selected(check, unit, board.drive)
    unit.ser.close()
    assert not board.writes
