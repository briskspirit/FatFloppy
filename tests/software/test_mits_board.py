"""Check MITS slot timing and drive behavior through Greaseweazle USB."""

from itertools import accumulate
from pathlib import Path

import pytest
from greaseweazle.tools.util import with_drive_selected

from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat

from .mits_board import MITSBoard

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
