"""Drive session for ten-sector media with a double pulse at index."""

from abc import ABC, abstractmethod
from itertools import accumulate
from statistics import mean, median

from .drive_activity import drive_activity, drive_cancelled

# A ten-sector SA107 disk has nine full intervals and two half intervals
# between the leading edges of successive holes. The second short interval
# ends at sector 0. Capture two turns so even a mid-sector start includes
# a complete index-to-index revolution.
_PATTERN = (1,) * 9 + (0.5, 0.5)
_PULSES = 2 * len(_PATTERN)


def identify_hard_sectors(flux, double_step: bool, name: str) -> int:
    """Validate *raw* index timing before letting GW group the hole pairs."""
    # The first delay is from command start to the first pulse.
    intervals = flux.index_list[0 if flux.index_cued else 1 :]
    error = "Expected a 10-sector hard-sectored disk (11 pulses per revolution)"
    if len(intervals) < _PULSES:
        raise OSError(error)
    full = median(intervals)
    # Accept a capture starting at any hole. Allow modest variation in
    # individual spacings, but never a missing, duplicate or misplaced hole.
    if full <= 0 or not any(
        all(
            abs(ticks - full * _PATTERN[(i + start) % len(_PATTERN)]) <= full * 0.05
            for i, ticks in enumerate(intervals)
        )
        for start in range(len(_PATTERN))
    ):
        raise OSError(error)
    flux.identify_hard_sectors()
    flux.cue_at_index()
    if not flux.sector_list or any(len(turn) != 10 for turn in flux.sector_list):
        raise OSError(error)
    rpm = 60 * flux.sample_freq / flux.ticks_per_rev
    for nominal in (300, 360) if double_step else (300,):
        if abs(rpm - nominal) <= nominal * 0.03:
            return nominal
    raise OSError(
        f"{name} requires a 300 RPM drive (measured {rpm:.1f} RPM). "
        "360 RPM is supported only for double-step reading."
    )


def align_gaps(master, timing, minimum: int, name: str):
    """Fit the encoded records to the measured positions of the punched holes."""
    # GW emits ten equal slots. Preserve the encoded clock and all data.
    # Adjust only trailing zero runs, by complete clock/data pairs. Round
    # the absolute position of each hole so errors cannot accumulate.
    periods = [mean(values) for values in zip(*timing.sector_list)]
    length = len(master.bits)
    width = length // 10
    ends = [2 * round(t * length / (2 * sum(periods))) for t in accumulate(periods)]
    widths = [end - start for start, end in zip([0] + ends[:-1], ends)]
    if widths == master.hardsector_bits:
        return master
    if min(widths) < minimum or ends[-1] != length:
        raise OSError(f"Insufficient space between {name} sector holes")
    aligned = master.bits[:0]
    for i, target in enumerate(widths):
        slot = master.bits[i * width : (i + 1) * width]
        aligned.extend(slot[:target])
        if target > width:
            aligned.extend(slot[-2:] * ((target - width) // 2))
    master.bits = aligned
    master.hardsector_bits = widths
    return master


class UnreadableSectorError(OSError):
    """An incomplete record may benefit from one fresh capture."""


class HardSectorDrive(ABC):
    """One selected, spinning drive. Subclasses define track order and codec."""

    name: str

    def __init__(self, board, geometry, double_step: bool):
        self.board = board
        self.geometry = geometry
        self.track_count = geometry.cylinders * geometry.heads
        self.double_step = double_step
        self.write_started = False

    @abstractmethod
    def _ch(self, logical):
        """Translate an image track number to drive cylinder and head."""

    @abstractmethod
    def _decode(self, logical, flux, verify_timing):
        """Decode one complete track, including any recorded headers."""

    @abstractmethod
    def _track_data(self, data, logical):
        """Return the equivalent track in the supplied recording."""

    @abstractmethod
    def _recording(self, tracks):
        """Assemble the recording in image order."""

    @abstractmethod
    def _make_master(self, cylinder, head, data):
        """Return a nominal master track and minimum slot size in bitcells."""

    @abstractmethod
    def _fits(self, data):
        """Validate a complete source against the selected recording."""

    def measure(self):
        drive_activity(f"Checking {self.name} index holes and spindle speed")
        self.board.seek(0, 0)
        # Time limit even if this is a soft-sectored or unpunched disk.
        flux = self.board.read_track(revs=0, ticks=self.board.sample_freq // 2)
        self.rpm = identify_hard_sectors(flux, self.double_step, self.name)
        self.ticks = flux.ticks_per_rev

    def _seek(self, logical):
        cylinder, head = self._ch(logical)
        self.board.seek(cylinder * (2 if self.double_step else 1), head)
        return cylinder, head

    def _read_flux(self):
        # Bound the request in firmware too. If the index signal drops
        # out after the first pulse, flux data can still arrive over USB.
        flux = self.board.read_track(revs=_PULSES, ticks=self.board.sample_freq // 2)
        if identify_hard_sectors(flux, self.double_step, self.name) != self.rpm:
            raise OSError(f"{self.name} drive speed changed during capture")
        return flux

    def read_track(self, logical, *, verify_timing=False):
        cylinder, head = self._seek(logical)
        for attempt in range(2):
            flux = self._read_flux()
            try:
                return self._decode(logical, flux, verify_timing)
            except UnreadableSectorError:
                if attempt:
                    raise
                drive_activity(f"Retrying cylinder {cylinder}, head {head}")

    def capture(self):
        self.measure()
        tracks = []
        total = self.track_count
        for logical in range(total):
            if drive_cancelled():
                raise InterruptedError(f"{self.name} read canceled")
            cylinder, head = self._ch(logical)
            drive_activity(
                f"Reading {self.name} cylinder {cylinder}, head {head}", logical, total
            )
            tracks.append(self.read_track(logical))
        drive_activity(f"{self.name} capture complete", total, total)
        return self._recording(tracks)

    def _write_track(self, logical, data, original):
        from .greaseweazle_transport import drive_intervals

        cylinder, head = self._seek(logical)
        master, minimum = self._make_master(cylinder, head, data)
        # Even a small change in speed during a disk-long operation shifts
        # the final record relative to its hole. Retime after every seek.
        timing = self._read_flux()
        # A new seek can miss even after the full-disk preflight passed.
        # Check the same flux used for alignment, without another seek or
        # retry. Only a confirmed whole-disk replacement accepts a blank.
        if original is not None and self._decode(
            logical, timing, False
        ) != self._track_data(original, logical):
            raise OSError(
                f"Disk changed before writing cylinder {cylinder}, head {head}. Check the disk and drive."
            )
        ticks = timing.ticks_per_rev
        flux = align_gaps(master, timing, minimum, self.name).flux_for_writeout(
            cue_at_index=True
        )
        # Unlike an IBM index, the firmware must recognize the *second*
        # short interval as sector zero. The parameter is one sector period.
        self.write_started = True
        self.board.write_track(
            flux_list=drive_intervals(flux, ticks),
            cue_at_index=True,
            terminate_at_index=True,
            hard_sector_ticks=int(ticks / 10),
        )

    def _record(self, data, tracks, *, completed=0, original=None):
        # Verify at the head before moving on. A second pass after *all*
        # writes also catches a missed step or two heads selecting one side.
        total = completed + 2 * len(tracks) + self.track_count
        for logical in tracks:
            cylinder, head = self._ch(logical)
            location = f"cylinder {cylinder}, head {head}"
            drive_activity(f"Writing {self.name} {location}", completed, total)
            payload = self._track_data(data, logical)
            self._write_track(logical, payload, original)
            completed += 1
            drive_activity(f"Verifying {location}", completed, total)
            if self.read_track(logical, verify_timing=True) != payload:
                raise OSError(f"{self.name} write verification failed on {location}")
            completed += 1
        for logical in range(self.track_count):
            cylinder, head = self._ch(logical)
            location = f"cylinder {cylinder}, head {head}"
            drive_activity(f"Final check of {location}", completed, total)
            if self.read_track(
                logical, verify_timing=logical in tracks
            ) != self._track_data(data, logical):
                raise OSError(f"Final {self.name} verification failed on {location}")
            completed += 1
        drive_activity(f"{self.name} disk verified", completed, total)

    def write_disk(self, data):
        if self.double_step or not self._fits(data):
            raise ValueError(f"{self.name} recording does not fit the selected drive")
        self.measure()
        # Put the boot track on last.
        self._record(data, range(self.track_count - 1, -1, -1))

    def apply_changes(self, original, replacement):
        """Recheck every sector, then replace only tracks changed by the filesystem."""
        if self.double_step or not self._fits(original) or not self._fits(replacement):
            raise ValueError(f"Invalid {self.name} recording for this drive")
        count = self.track_count
        # Start at the far end, leaving the boot tracks until last.
        changed = [
            n
            for n in reversed(range(count))
            if self._track_data(original, n) != self._track_data(replacement, n)
        ]
        if not changed:
            return
        self.measure()
        # A boot or directory match alone cannot identify two different copies.
        total = 2 * (count + len(changed))
        for n in range(count):
            c, h = self._ch(n)
            drive_activity(f"Checking original cylinder {c}, head {h}", n, total)
            if self.read_track(n) != self._track_data(original, n):
                raise OSError(
                    f"Disk changed on cylinder {c}, head {h}. No tracks written."
                )
        self._record(replacement, changed, completed=count, original=original)
