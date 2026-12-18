"""Hard-sector media and Greaseweazle USB command timing.

Shugart SA400 OEM manual, Fig. 12 and §4.1.2.2
https://retrocmp.de/fdd/shugart/400/SA400_OEM_Manual_Sep78_OCR.pdf#page=21
"""

import struct
from array import array
from bisect import bisect_right
from itertools import accumulate, count

from bitarray import bitarray

from .greaseweazle_board import SimulatedBoard, _index


def checksum(payload):
    result = 0
    for byte in payload:
        result ^= byte
        result = ((result << 1) | (result >> 7)) & 255
    return result


def sample_cells(transitions, ticks, lengths):
    """Quantize transitions on a known clock or reject an off-speed write.

    Allow two ticks for the original USB timestamp and rounding when sampling
    at a different speed.
    """
    for length in lengths:
        cells = bitarray(length)
        cells.setall(0)
        for t in transitions:
            n = round(t * length / ticks)
            if n == 0 or abs(n * ticks - t * length) > 2 * length:
                break
            cells[n - 1] = 1
        else:
            return cells
    raise AssertionError("Flux is out of phase with spindle")


class HardSectorBoard(SimulatedBoard):
    """Simulate a punched disk or None for unrecorded hard-sector media.

    first_sector specifies the next pulse after capture starts. The extra
    index pulse between the last sector and slot zero is numbered N.
    rpm can differ from the nominal recording speed in the geometry.
    """

    def __init__(
        self, monkeypatch, pf, data, *, drive="A", step=1, rpm=None, first_sector=4
    ):
        super().__init__(monkeypatch, pf, data, drive=drive, step=step, rpm=rpm)
        assert step in (1, 2)
        self.sectors = pf.get_sectors_per_track(0, 0)
        assert self.sectors in (10, 16, 32)
        assert 0 <= first_sector <= self.sectors
        self.first_sector = first_sector
        self.hard_sector_ticks = []
        self.passive_writes = False
        self._timing_sources = {}
        self.holes = tuple(
            round(i * self.ticks / self.sectors) for i in range(self.sectors)
        ) + (round((self.sectors - 0.5) * self.ticks / self.sectors),)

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

    def _transitions(self, cells):
        # A full disk capture contains millions of timestamps. A tick offset
        # within one turn fits in an unsigned 32-bit integer.
        return array(
            "I", (round((i + 1) * self.ticks / len(cells)) for i in cells.search(1))
        )

    def _masked(self, elapsed_ticks):
        # Firmware v1.6 src/floppy.c, INDEX interrupt. Noise suppression
        # precedes hard-sector detection. A rejected pulse does not reset
        # the timer; older boards did not expose the mask as a setting.
        mask_us = self.delays[7] if len(self.delays) > 7 else 0
        return elapsed_ticks * 1_000_000 < mask_us * self.sample_freq

    def _read_stream(self, track, ticks, indices):
        assert ticks or indices
        # Start partway through the preceding slot, not on an index edge.
        # Remain inside even a half interval, including on a 32-sector disk.
        first = self.first_sector % len(self.holes)
        start = self.holes[first] - self.ticks // (3 * self.sectors)
        pulses = []
        for i in count(first):
            rev, hole = divmod(i, len(self.holes))
            stop = rev * self.ticks + self.holes[hole]
            if ticks and stop > start + ticks:
                stop = start + ticks
                break
            if pulses and self._masked(stop - pulses[-1]):
                continue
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
            if self._masked(now - previous):
                continue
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
            self._check_recording(turn)
        return array("I", turn)

    def _check_recording(self, transitions):
        raise NotImplementedError

    def recorded_track(self, cylinder, head):
        """Read persisted flux at physical CH using the independent checker."""
        return self._check_recording(self.tracks[cylinder, head])
