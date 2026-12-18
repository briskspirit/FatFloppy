"""SA400 single-sided mechanism with a virtual clock, no real sleeps.

Shugart SA400 OEM manual (Sep 1978), figures 3–5:
https://retrocmp.de/fdd/shugart/400/SA400_OEM_Manual_Sep78_OCR.pdf#page=13
Greaseweazle firmware v1.6 waits a step interval even on the final step
before it starts the seek-settle timer. Drive select precedes motor on.
https://github.com/keirf/greaseweazle-firmware/blob/v1.6/src/floppy.c#L360-L459
"""

from greaseweazle.usb import Cmd

from .northstar_board import NorthStarBoard


class SA400Board(NorthStarBoard):
    """Check the earliest permitted access for a healthy 35-track SA400.

    Ignore host processing and USB latency. An underspecified delay gives a
    diagnostic rather than pretending to predict which step would be lost.
    """

    def __init__(self, monkeypatch, pf, data, *, drive="2", rpm=300):
        super().__init__(monkeypatch, pf, data, drive=drive, rpm=rpm)
        assert pf.cylinders == 35 and pf.bytes_per_sector == 256
        self.elapsed_us = 0
        self.head_loaded = self.at_speed = self.settled = 0
        self.steps = 0

    def write(self, data):
        if self._writing:
            # One physical turn from sector zero, ignoring time to cue.
            self.elapsed_us += round(self.ticks * 1_000_000 / self.sample_freq)
            return super().write(data)
        command = data[0]
        select, step, settle, motor = self.delays[:4]
        if command == Cmd.Select:
            self.head_loaded = self.elapsed_us + 75_000
            self.elapsed_us += select
        elif command == Cmd.Motor and data[3]:
            self.at_speed = self.elapsed_us + 1_000_000
            self.elapsed_us += motor * 1000
        elif command == Cmd.Seek:
            if data[2] > 34:
                raise OSError("SA400 has only 35 tracks")
            count = abs(self.cylinder - data[2])
            if count > 1 and step < 40_000:
                raise OSError("SA400 requires 40 ms between steps")
            if count:
                self.steps += count
                self.settled = self.elapsed_us + (count - 1) * step + 50_000
                self.elapsed_us += count * step + settle * 1000
        elif command == Cmd.Head and data[2]:
            raise OSError("SA400 has only one head")
        elif command in (Cmd.ReadFlux, Cmd.WriteFlux):
            if self.elapsed_us < self.head_loaded:
                raise OSError("SA400 head needs 75 ms to load")
            if self.elapsed_us < self.at_speed:
                raise OSError("SA400 motor needs 1 s to spin up")
            if self.elapsed_us < self.settled:
                raise OSError("SA400 needs 50 ms from the final step to data")
        return super().write(data)

    def _read_stream(self, track, ticks, indices):
        stream = super()._read_stream(track, ticks, indices)
        self.elapsed_us += round(self.capture_ticks * 1_000_000 / self.sample_freq)
        return stream
