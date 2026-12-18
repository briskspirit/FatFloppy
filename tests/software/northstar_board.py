"""A rotating SA107 disk and North Star recording at the USB boundary.

Shugart SA400 OEM manual, Fig. 12 and §4.1.2.2
https://retrocmp.de/fdd/shugart/400/SA400_OEM_Manual_Sep78_OCR.pdf#page=21
North Star MDS-A-D manual, p. 33
https://www.hartetechnologies.com/manuals/Northstar/North%20Star%20MDS-A-D%20Double%20Density%20Manual.pdf#page=33

The source encoder uses the controller manual directly. Neither source bytes
nor decoded sectors are passed to the application's Greaseweazle codec.
"""

from bitarray import bitarray

from .hard_sector_board import HardSectorBoard, checksum, sample_cells


def _recording(track, bps):
    """Independently encode ten numbered-by-position records in one turn."""
    double = bps == 512
    # Half of each pair of cells carries a data bit. Leave 96 microseconds
    # after each hole, then record the zero preamble, FB sync and payload.
    # Assume the unmodified gap between records contains encoded zeros.
    data = bitarray(50_000 if double else 25_000)
    data.setall(0)
    for sector in range(10):
        payload = track[sector * bps : (sector + 1) * bps]
        field = bitarray()
        field.frombytes(
            bytes(32 if double else 16)
            + (b"\xfb\xfb" if double else b"\xfb")
            + payload
            + bytes([checksum(payload)])
        )
        start = sector * (len(data) // 10) + (24 if double else 12)
        data[start : start + len(field)] = field
    cells = bitarray(2 * len(data))
    cells[1::2] = data
    # FM always has a clock transition. MFM has one only between zero bits.
    cells[0::2] = ~(data | (data >> 1)) if double else True
    return cells


def _check_recording(transitions, ticks, bps, holes):
    """Independently inspect physical phase, clocks and checksums after a write.

    The simulator knows its exact sample clock. Allow two ticks for the
    original USB timestamp and rounding when sampling at a different speed.
    """
    double = bps == 512
    # Whole bytes per sector in GW's FM writer yield 49,920 cells. Other
    # writers can use the full 50,000 cells by leaving a partial byte gap.
    cells = sample_cells(transitions, ticks, (100_000,) if double else (49_920, 50_000))

    data = cells[1::2]
    if double:
        assert cells[::2] == ~(data | (data >> 1)), "Broken MFM clock"
    else:
        assert cells[::2].all(), "Broken FM clock"
    sync = bitarray()
    sync.frombytes(b"\xfb\xfb" if double else b"\xfb")
    # The eleventh hole is an index marker inside sector nine. Read each
    # record relative to its actual leading edge, including off-center holes.
    assert len(holes) == 11 and holes[0] == 0
    edges = [round(t * len(data) / ticks) for t in holes[:10]] + [len(data)]
    result = bytearray()
    for n, hole in enumerate(holes[:10]):
        slot = data[edges[n] : edges[n + 1]]
        pos = slot.find(sync)
        # At nominal speed the controller syncs ~1,120 us after the hole.
        # GW's whole-track preamble places sync at ~1,088 us.
        delay_us = 200_000 * ((edges[n] + pos) / len(data) - hole / ticks)
        assert 1050 <= delay_us <= 1150, "Misplaced sector sync"
        start = pos + len(sync)
        assert start + 8 * (bps + 1) <= len(slot), "Record crosses next sector hole"
        field = slot[start : start + 8 * (bps + 1)].tobytes()
        assert checksum(field[:-1]) == field[-1], "Bad North Star check character"
        result.extend(field[:-1])
    return bytes(result)


class NorthStarBoard(HardSectorBoard):
    """Load an NSI in controller order, or None for unrecorded punched media."""

    def __init__(self, monkeypatch, pf, data, **kwargs):
        super().__init__(monkeypatch, pf, data, **kwargs)
        assert pf.cylinders in (35, 70) and pf.heads == 1
        assert pf.bytes_per_sector in (256, 512)

    def _source_track(self, cylinder, head):
        physical, half_track = divmod(cylinder, self.step)
        # A double-sided NSI runs back down side 1 from cylinder 34.
        logical = 69 - physical if head else physical
        if (
            self.data is None
            or half_track
            or physical >= 35
            or logical >= self.pf.cylinders
        ):
            return ()
        bps = self.pf.bytes_per_sector
        start = logical * 10 * bps
        cells = _recording(self.data[start : start + 10 * bps], bps)
        return self._transitions(cells)

    def _check_recording(self, transitions):
        return _check_recording(
            transitions, self.ticks, self.pf.bytes_per_sector, self.holes
        )
