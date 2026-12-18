"""North Star physical recordings. Caller owns the selected, spinning drive."""

from statistics import median

from .drive_activity import drive_activity, drive_cancelled
from .northstar import NORTHSTAR_FORMATS, northstar_ch, northstar_geometry

# A ten-sector SA107 disk has nine full intervals and two half intervals
# between the leading edges of successive holes. The second short interval
# ends at sector 0. Capture two turns so even a mid-sector start includes
# a complete index-to-index revolution.
_PATTERN = (1,) * 9 + (0.5, 0.5)
_PULSES = 2 * len(_PATTERN)


def identify_northstar(flux, double_step: bool) -> int:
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
        f"North Star requires a 300 RPM drive (measured {rpm:.1f} RPM). "
        "360 RPM is supported only for double-step reading."
    )


class NorthStarDrive:
    """One uninterrupted operation using the pinned controller codec."""

    def __init__(self, board, recording: str, double_step: bool):
        from greaseweazle.codec.northstar.northstar import NorthStarDef

        self.board = board
        self.geometry = northstar_geometry(NORTHSTAR_FORMATS[recording])
        self.double_step = double_step
        self.track_bytes = self.geometry.bytes_per_sector * 10
        self.definition = NorthStarDef("northstar")
        self.definition.add_param("mode", "fm" if self.track_bytes == 2560 else "mfm")
        self.definition.add_param("secs", "10")
        self.definition.finalise()

    def measure(self):
        drive_activity("Checking North Star index holes and spindle speed")
        self.board.seek(0, 0)
        # Time limit even if this is a soft-sectored or unpunched disk.
        flux = self.board.read_track(revs=0, ticks=self.board.sample_freq // 2)
        self.rpm = identify_northstar(flux, self.double_step)
        self.ticks = flux.ticks_per_rev

    def _seek(self, logical):
        cylinder, head = northstar_ch(logical, self.geometry.logical_view_sides)
        self.board.seek(cylinder * (2 if self.double_step else 1), head)
        return cylinder, head

    def read_track(self, logical):
        cylinder, head = self._seek(logical)
        for attempt in range(2):
            flux = self.board.read_track(revs=_PULSES)
            if identify_northstar(flux, self.double_step) != self.rpm:
                raise OSError("North Star drive speed changed during capture")
            if not flux.list:
                raise OSError(f"No recorded flux on cylinder {cylinder}, head {head}")
            # Never use the codec's BAD SECTOR padding, nor carry recovered
            # sectors over from a previous attempt.
            track = self.definition.mk_track(cylinder, head)
            track.decode_flux(flux)
            if not track.nr_missing():
                data = b"".join(track.sector)
                if len(data) == self.track_bytes:
                    return data
            if not attempt:
                drive_activity(f"Retrying cylinder {cylinder}, head {head}")
        missing = ", ".join(str(i) for i, s in enumerate(track.sector) if s is None)
        raise OSError(
            f"Unreadable North Star sectors on cylinder {cylinder}, "
            f"head {head}: {missing}. Check the recording format and media."
        )

    def capture(self) -> bytes:
        self.measure()
        tracks = []
        total = self.geometry.cylinders
        for logical in range(total):
            if drive_cancelled():
                raise InterruptedError("North Star read canceled")
            cylinder, head = northstar_ch(logical, self.geometry.logical_view_sides)
            drive_activity(
                f"Reading North Star cylinder {cylinder}, head {head}", logical, total
            )
            tracks.append(self.read_track(logical))
        drive_activity("North Star capture complete", total, total)
        return b"".join(tracks)
