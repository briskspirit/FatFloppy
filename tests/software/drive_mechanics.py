"""Virtual seek, head-load and spindle timing for Greaseweazle drives.

Greaseweazle firmware v1.6 waits a step interval even on the final step
before it starts the seek-settle timer. Drive select precedes motor on.
https://github.com/keirf/greaseweazle-firmware/blob/v1.6/src/floppy.c#L360-L459
"""

from greaseweazle.usb import Cmd


class StepperMechanism:
    """Check configured delays with a virtual clock starting on cylinder zero.

    Give no timing credit for USB latency, host processing, initial calibration
    or firmware overhead (10 µs direction setup and 15 µs step strobe). An
    underspecified delay gives a diagnostic instead of predicting lost steps.
    """

    spin_ms = 1000
    head_count = 1

    def __init__(self, monkeypatch, pf, data, *, drive="2", rpm=None, **kwargs):
        super().__init__(monkeypatch, pf, data, drive=drive, rpm=rpm, **kwargs)
        assert (pf.cylinders - 1) * self.step < self.track_count
        assert pf.heads <= self.head_count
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
            self.head_loaded = self.elapsed_us + self.load_ms * 1000
            self.elapsed_us += select
        elif command == Cmd.Motor and data[3]:
            self.at_speed = self.elapsed_us + self.spin_ms * 1000
            self.elapsed_us += motor * 1000
        elif command == Cmd.Seek:
            if data[2] >= self.track_count:
                raise OSError(f"{self.model} has only {self.track_count} tracks")
            count = abs(self.cylinder - data[2])
            if count > 1 and step < self.step_ms * 1000:
                raise OSError(f"{self.model} requires {self.step_ms} ms between steps")
            if count:
                self.steps += count
                self.settled = (
                    self.elapsed_us + (count - 1) * step + self.access_ms * 1000
                )
                self.elapsed_us += count * step + settle * 1000
        elif command == Cmd.Head and data[2] >= self.head_count:
            raise OSError(f"{self.model} has only one head")
        elif command in (Cmd.ReadFlux, Cmd.WriteFlux):
            if self.elapsed_us < self.head_loaded:
                raise OSError(f"{self.model} head needs {self.load_ms} ms to load")
            if self.elapsed_us < self.at_speed:
                raise OSError(
                    f"{self.model} motor needs {self.spin_ms / 1000:g} s to spin up"
                )
            if self.elapsed_us < self.settled:
                raise OSError(
                    f"{self.model} needs {self.access_ms} ms from the final step to data"
                )
        return super().write(data)

    def _read_stream(self, track, ticks, indices):
        stream = super()._read_stream(track, ticks, indices)
        self.elapsed_us += round(self.capture_ticks * 1_000_000 / self.sample_freq)
        return stream


class SingleHeadMechanism(StepperMechanism):
    """The original hard-sector models have one head and a fixed format."""

    sector_bytes = 256

    def __init__(self, monkeypatch, pf, data, **kwargs):
        super().__init__(monkeypatch, pf, data, **kwargs)
        assert pf.cylinders == self.track_count and self.step == 1
        assert pf.bytes_per_sector == self.sector_bytes
