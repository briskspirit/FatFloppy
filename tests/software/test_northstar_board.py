"""Check the simulated medium against Greaseweazle at its serial boundary."""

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
