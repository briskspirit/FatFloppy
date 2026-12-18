"""A rotating SA107 disk and North Star recording at the USB boundary.

Shugart SA400 OEM manual, Fig. 12 and §4.1.2.2
https://retrocmp.de/fdd/shugart/400/SA400_OEM_Manual_Sep78_OCR.pdf#page=21
North Star MDS-A-D manual, p. 33
https://www.hartetechnologies.com/manuals/Northstar/North%20Star%20MDS-A-D%20Double%20Density%20Manual.pdf#page=33

The source encoder uses the controller manual directly. Neither source bytes
nor decoded sectors are passed to the application's Greaseweazle codec.
"""

from bisect import bisect_right
from itertools import count

from bitarray import bitarray

from .greaseweazle_board import SimulatedBoard, _index


def _checksum(payload):
    result = 0
    for byte in payload:
        result ^= byte
        result = ((result << 1) | (result >> 7)) & 255
    return result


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
            + bytes([_checksum(payload)])
        )
        start = sector * (len(data) // 10) + (24 if double else 12)
        data[start : start + len(field)] = field
    cells = bitarray(2 * len(data))
    cells[1::2] = data
    # FM always has a clock transition. MFM has one only between zero bits.
    cells[0::2] = ~(data | (data >> 1)) if double else True
    return cells


class NorthStarBoard(SimulatedBoard):
    """Load an NSI in controller order, or None for unrecorded punched media.

    first_sector specifies the next pulse after capture starts. It can be
    0..9 or 10 for the extra hole halfway between sectors nine and zero.
    The physical spindle runs at rpm while the recording was made at 300 RPM.
    """

    def __init__(
        self, monkeypatch, pf, data, *, drive="A", step=1, rpm=None, first_sector=4
    ):
        super().__init__(monkeypatch, pf, data, drive=drive, step=step, rpm=rpm)
        assert pf.cylinders in (35, 70) and pf.heads == 1
        assert pf.bytes_per_sector in (256, 512) and step in (1, 2)
        assert 0 <= first_sector <= 10
        self.first_sector = first_sector
        self.holes = tuple(round(i * self.ticks / 10) for i in range(10)) + (
            round(0.95 * self.ticks),
        )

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
        return tuple(round((i + 1) * self.ticks / len(cells)) for i in cells.search(1))

    def _read_stream(self, track, ticks, indices):
        assert ticks or indices
        # Start partway through the preceding slot, not on an index edge.
        start = self.holes[self.first_sector] - self.ticks // 30
        pulses = []
        for i in count(self.first_sector):
            rev, hole = divmod(i, len(self.holes))
            stop = rev * self.ticks + self.holes[hole]
            if ticks and stop > start + ticks:
                stop = start + ticks
                break
            pulses.append(stop)
            if len(pulses) == indices:
                break

        # Place the index events between real transitions. A marker is a
        # delay from the last flux reversal and must not split its interval.
        transitions = [
            rev * self.ticks + t
            for rev in range(start // self.ticks, stop // self.ticks + 1)
            for t in track
        ]
        wire = bytearray()
        dummy = self._unit._encode_flux([])
        previous = start
        lo = bisect_right(transitions, start)
        for i, edge in enumerate(pulses + [stop]):
            hi = bisect_right(transitions, edge, lo)
            if hi > lo:
                block = transitions[lo:hi]
                intervals = [t - p for t, p in zip(block, [previous] + block)]
                wire.extend(self._unit._encode_flux(intervals)[: -len(dummy)])
                previous = block[-1]
            if i < len(pulses):
                wire.extend(_index(edge - previous))
            lo = hi
        return bytes(wire) + b"\x00"

    def _check_write_request(self, _data):
        raise AssertionError("Hard-sector write support is not enabled")
