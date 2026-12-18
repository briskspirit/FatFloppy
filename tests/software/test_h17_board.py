"""Independent checks of the H17 medium and USB write acceptance."""

from itertools import accumulate

import pytest
from greaseweazle.tools.util import with_drive_selected

from fatfloppy.core.h17_recording import h17_geometry

from .h17_board import H17Board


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

        # Slot zero has header 1b 27 05 and payload 1b 03 then 254 zeroes.
        assert at((lead + 4) * 8) == 0x4E
        assert at((body + 257) * 8) == 0x9A
        for slot in range(10):
            sector = (slot + 5) % 10
            start = (slot * (cells // 20) + 7) // 8 * 8
            header = start + 8 * lead
            data = start + 8 * body
            assert [at(header + 8 * j) for j in range(4)] == [
                0xFD,
                (790 + sector) % 256,
                39,
                sector,
            ]
            assert [at(data + 8 * j) for j in range(3)] == [
                0xFD,
                (790 + sector) % 256,
                3,
            ]
        assert board.recorded_track(78, 1) == payload[-2560:]
        assert board.recorded_headers(78, 1)[0] == bytes((27, 39, 5))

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
