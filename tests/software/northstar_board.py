"""A rotating SA107 disk and North Star recording at the USB boundary.

Shugart SA400 OEM manual, Fig. 12 and §4.1.2.2
https://retrocmp.de/fdd/shugart/400/SA400_OEM_Manual_Sep78_OCR.pdf#page=21
North Star MDS-A-D manual, p. 33
https://www.hartetechnologies.com/manuals/Northstar/North%20Star%20MDS-A-D%20Double%20Density%20Manual.pdf#page=33

The source encoder uses the controller manual directly. Neither source bytes
nor decoded sectors are passed to the application's Greaseweazle codec.
"""

import struct
from array import array
from bisect import bisect_right
from itertools import accumulate, count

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


def _check_recording(transitions, ticks, bps, holes):
    """Independently inspect physical phase, clocks and checksums after a write.

    The simulator knows its exact sample clock. Allow two ticks for the
    original USB timestamp and rounding when sampling at a different speed.
    """
    double = bps == 512
    # Whole bytes per sector in GW's FM writer yield 49,920 cells. Other
    # writers can use the full 50,000 cells by leaving a partial byte gap.
    for length in (100_000,) if double else (49_920, 50_000):
        cells = bitarray(length)
        cells.setall(0)
        for t in transitions:
            n = round(t * length / ticks)
            if n == 0 or abs(n * ticks - t * length) > 2 * length:
                break
            cells[n - 1] = 1
        else:
            break
    else:
        raise AssertionError("North Star flux is out of phase with spindle")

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
        assert _checksum(field[:-1]) == field[-1], "Bad North Star check character"
        result.extend(field[:-1])
    return bytes(result)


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
        self.hard_sector_ticks = []
        self.passive_writes = False
        self._timing_sources = {}
        self.holes = tuple(round(i * self.ticks / 10) for i in range(10)) + (
            round(0.95 * self.ticks),
        )

    def set_rpm(self, rpm):
        """Change the spindle speed between commands, preserving angular positions."""
        assert rpm > 0
        ticks = round(60 * self.sample_freq / rpm)
        if ticks == self.ticks:
            return

        # Always resample from the original recording. Rounding repeatedly
        # would slowly move the physical holes and transitions. A replaced
        # track (including an injected fault) establishes a new baseline.
        def resample(key, samples):
            last, source, period = self._timing_sources.get(key, (None, None, None))
            if last is not samples:
                source, period = samples, self.ticks
            offsets = (round(t * ticks / period) for t in source)
            result = tuple(offsets) if key is None else array("I", offsets)
            self._timing_sources[key] = result, source, period
            return result

        self.holes = resample(None, self.holes)
        for pos, track in self.tracks.items():
            self.tracks[pos] = resample(pos, track)
        self.ticks = ticks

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
        # A 70-track capture contains millions of timestamps. A tick offset
        # within one turn fits in an unsigned 32-bit integer.
        return array(
            "I", (round((i + 1) * self.ticks / len(cells)) for i in cells.search(1))
        )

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

        self.capture_ticks = stop - start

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

    def _check_write_request(self, data):
        assert len(data) == 8, "Hard-sector write requires a sector period"
        cue, terminate, period = struct.unpack("<BBI", data[2:])
        assert cue == terminate == 1, "Write must start and end at index"
        # Firmware src/floppy.c, index_set_hard_sector_detection and index
        # interrupt. Only the second consecutive short interval is counted.
        threshold = period * 3 // 4
        previous = self.holes[self.first_sector - 1]
        if not self.first_sector:
            previous -= self.ticks
        primed = False
        cues = []
        for i in range(self.first_sector, self.first_sector + 3 * len(self.holes)):
            rev, hole = divmod(i, len(self.holes))
            now = rev * self.ticks + self.holes[hole]
            if now - previous > threshold:
                primed = False
            else:
                primed = not primed
                if not primed:
                    cues.append(now)
            previous = now
        assert len(cues) >= 2, "No hard-sector index under supplied timing"
        assert cues[0] % self.ticks == 0 and cues[1] - cues[0] == self.ticks, (
            "Wrong hard-sector write phase"
        )
        self.hard_sector_ticks.append(period)

    def _revolution(self, intervals):
        # Unit._encode_flux appends a dummy 100 us interval, never emitted.
        assert intervals[-1] == round(self.sample_freq * 100e-6)
        transitions = tuple(accumulate(intervals[:-1]))
        assert transitions[-1] >= self.ticks, "Write stopped before next index"
        # Discard only the portion beyond the next genuine sector-zero cue.
        turn = transitions[: bisect_right(transitions, self.ticks)]
        # In passive mode preserve even badly timed writes so the software
        # under test must diagnose them using a fresh capture.
        if not self.passive_writes:
            _check_recording(turn, self.ticks, self.pf.bytes_per_sector, self.holes)
        return array("I", turn)

    def recorded_track(self, cylinder, head):
        """Read persisted flux at physical CH using the independent checker."""
        return _check_recording(
            self.tracks[cylinder, head],
            self.ticks,
            self.pf.bytes_per_sector,
            self.holes,
        )
