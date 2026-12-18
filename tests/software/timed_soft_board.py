"""Independent mechanical limits for legacy soft-sector drives.

The values below describe the mechanisms, not the delay values sent to GW.
See the drive manual links in README. Representative variants are selected
where one timing preset also covers other head counts, pitches or speeds.
"""

from dataclasses import dataclass

from greaseweazle.usb import Cmd

from fatfloppy.core import greaseweazle_transport as transport

from .drive_mechanics import StepperMechanism
from .greaseweazle_board import SimulatedBoard


@dataclass(frozen=True)
class Mechanism:
    preset: str
    recording: str
    cylinders: int
    heads: int
    rpm: int
    ready_ms: int
    min_step_us: int
    last_step_us: int
    load_ms: int = 0
    pre_us: int = 0
    post_us: int = 0
    select_us: int = 1
    # When no distinct turnaround is given, wait for full settling.
    reverse_us: int = 0
    post_to_head_us: int = 0
    read_after_head_us: int = 100


MODELS = (
    # Sony's errata correct the write-to-step time in Fig. 3-6 to microseconds.
    Mechanism(
        "Sony MP-F53W",
        "ibm_3.5_720k",
        80,
        2,
        300,
        900,
        6000,
        21000,
        pre_us=100,
        post_us=895,
        select_us=2,
    ),
    # TEAC §§8.3.4–7 use strict lower bounds; START-to-READY can be
    # twice the specified 400 ms spindle startup.
    Mechanism(
        "TEAC FD-35HFN-22",
        "ibm_3.5_1.44m",
        80,
        2,
        300,
        800,
        3001,
        18001,
        pre_us=101,
        post_us=650,
        reverse_us=6001,
        post_to_head_us=651,
        read_after_head_us=101,
    ),
    # Tandon TM100-2, Fig. 3-2.
    Mechanism(
        "Tandon TM100-1 / -2",
        "ibm_5.25_360k",
        40,
        2,
        300,
        250,
        5000,
        20000,
        post_us=900,
    ),
    # JU-475-2 Fig. 5-6, MAXI and MINI modes respectively.
    Mechanism(
        "Panasonic JU-475-2",
        "ibm_5.25_1.2m",
        80,
        2,
        360,
        500,
        3000,
        18000,
        pre_us=100,
        post_us=590,
        select_us=4,
    ),
    Mechanism(
        "Panasonic JU-475-2",
        "ibm_5.25_360k",
        80,
        2,
        300,
        500,
        3000,
        18000,
        pre_us=100,
        post_us=1100,
        select_us=4,
    ),
    # TEAC FD-55B and F, Fig. 212 with head load on select.
    Mechanism(
        "TEAC FD-55A / B", "ibm_5.25_360k", 40, 2, 300, 800, 6000, 21000, 35, 100, 1000
    ),
    Mechanism(
        "TEAC FD-55E / F / G",
        "hdos_5.25_400k_dssd",
        80,
        2,
        300,
        800,
        3000,
        18000,
        35,
        100,
        1000,
    ),
    # Shugart general control diagrams: a cold AC spindle and head load.
    Mechanism(
        "Shugart SA800 / SA801",
        "cpm_8_sssd_250k_sequential",
        77,
        1,
        360,
        2000,
        8000,
        18000,
        35,
    ),
    Mechanism(
        "Shugart SA850 / SA851",
        "hdos_8_1m_dsdd",
        77,
        2,
        360,
        2000,
        3000,
        18000,
        50,
        100,
        reverse_us=15000,
    ),
)


class TimedSoftBoard(StepperMechanism, SimulatedBoard):
    """Model the four access delays plus v1.6's asynchronous write guards.

    Include the actual revolutions spent on reads. A track scan between
    a head switch and a write can legitimately satisfy the pre-write time.
    """

    def __init__(self, monkeypatch, pf, data, spec, **kwargs):
        self.spec = spec
        self.model = spec.preset
        self.track_count = spec.cylinders
        self.head_count = spec.heads
        self.load_ms = spec.load_ms
        self.spin_ms = spec.ready_ms
        self.step_ms = spec.min_step_us / 1000
        self.access_ms = spec.last_step_us / 1000
        self.selected_at = 0
        self.side_changed = self.write_end = None
        self.side_changes = 0
        self.direction = 0
        self.reversals = 0
        super().__init__(monkeypatch, pf, data, rpm=spec.rpm, **kwargs)
        monkeypatch.setattr(transport, "sleep", self._sleep)

    def _sleep(self, seconds):
        self.elapsed_us += round(seconds * 1_000_000)

    def write(self, data):
        if self._writing:
            response = super().write(data)
            self.write_end = self.elapsed_us
            return response
        command = data[0]
        change = command == Cmd.Head and data[2] != self.head
        if command == Cmd.Select:
            self.selected_at = self.elapsed_us
        # The spin-up wait can also satisfy select-to-step timing.
        if (
            command == Cmd.Seek
            and self.elapsed_us - self.selected_at < self.spec.select_us
        ):
            raise OSError(f"{self.model} select delay too short")
        if self.write_end is not None and (
            command in (Cmd.Seek, Cmd.WriteFlux) or change
        ):
            # Firmware waits only for the remainder of a pending timer.
            self.elapsed_us = max(self.elapsed_us, self.write_end + self.delays[6])
            limit = self.spec.post_us
            if change:
                limit = max(limit, self.spec.post_to_head_us)
            if self.elapsed_us - self.write_end < limit:
                raise OSError(f"{self.model} post-write delay too short")
        if change:
            self.side_changed = self.elapsed_us
            self.side_changes += 1
        if (
            command == Cmd.ReadFlux
            and self.side_changed is not None
            and self.elapsed_us - self.side_changed < self.spec.read_after_head_us
        ):
            raise OSError(f"{self.model} read before head switch settled")
        if command == Cmd.WriteFlux and self.side_changed is not None:
            self.elapsed_us = max(self.elapsed_us, self.side_changed + self.delays[5])
            if self.elapsed_us - self.side_changed < self.spec.pre_us:
                raise OSError(f"{self.model} pre-write delay too short")
        if command == Cmd.Seek and data[2] != self.cylinder:
            direction = 1 if data[2] > self.cylinder else -1
            if self.direction == -direction:
                self.reversals += 1
                last_step = self.settled - self.spec.last_step_us
                turnaround = self.spec.reverse_us or self.spec.last_step_us
                if self.elapsed_us - last_step < turnaround:
                    raise OSError(f"{self.model} reversed before settling")
            self.direction = direction
        return super().write(data)
