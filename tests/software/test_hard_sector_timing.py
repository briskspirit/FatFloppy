"""Raw index pulses with arbitrary starting phase on a ten, sixteen or 32-sector disk."""

import pytest
from greaseweazle.flux import Flux

from fatfloppy.core.hard_sectors import identify_hard_sectors


def _measure(sectors, rpm, *, start=0, damage=None):
    pattern = [2] * (sectors - 1) + [1, 1]
    intervals = (pattern * 4)[start : start + 3 * len(pattern)]
    if damage is not None:
        damage(intervals)
    # Sample units of half a physical slot, plus a partial interval at entry.
    flux = Flux([0.25] + intervals, [], 2 * sectors * rpm / 60, index_cued=False)
    return flux


@pytest.mark.parametrize("count,rpm", [(10, 300), (16, 300), (32, 360)])
def test_all_capture_phases(count, rpm):
    for phase in range(count + 1):
        flux = _measure(count, rpm, start=phase)
        assert (
            identify_hard_sectors(flux, False, "Test", sectors=count, rpm=rpm, turns=3)
            == rpm
        )
        assert len(flux.index_list) >= 2
        assert all(turn == [2] * count for turn in flux.sector_list)


@pytest.mark.parametrize("count,wrong", [(10, 16), (16, 10), (16, 32), (32, 16)])
def test_wrong_sector_count_or_shifted_index(count, wrong):
    with pytest.raises(OSError, match="pulses"):
        identify_hard_sectors(_measure(wrong, 300), False, "test", sectors=count)
    for offset in (-1, 0, 1):

        def corrupt(intervals, offset=offset):
            intervals[count + offset] = 1.5

        with pytest.raises(OSError, match="pulses"):
            identify_hard_sectors(
                _measure(count, 300, damage=corrupt), False, "test", sectors=count
            )


def test_native_and_double_stepped_spindle_rules():
    assert identify_hard_sectors(_measure(16, 360), True, "Mini", sectors=16) == 360
    with pytest.raises(OSError, match="300 RPM"):
        identify_hard_sectors(_measure(16, 360), False, "Mini", sectors=16)
    with pytest.raises(OSError, match="360 RPM"):
        identify_hard_sectors(_measure(32, 300), False, "8-inch", sectors=32, rpm=360)
