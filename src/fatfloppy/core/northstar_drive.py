"""North Star physical recordings. Caller owns the selected, spinning drive."""

from itertools import accumulate
from statistics import mean, median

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


def _align_gaps(track, timing):
    """Fit the encoded records to the measured positions of the punched holes."""
    master = track.master_track()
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
    # Reserve room for the check character plus a trailing gap.
    minimum = (track.presync_bytes + track.sync_bytes + track.bps + 1 + 8) * 16
    if min(widths) < minimum or ends[-1] != length:
        raise OSError("Insufficient space between North Star sector holes")
    aligned = master.bits[:0]
    for i, target in enumerate(widths):
        slot = master.bits[i * width : (i + 1) * width]
        aligned.extend(slot[:target])
        if target > width:
            aligned.extend(slot[-2:] * ((target - width) // 2))
    master.bits = aligned
    master.hardsector_bits = widths
    return master


def _verify_sync(track, flux):
    """Check new records against their physical holes, not just decoded bytes.

    The MDS-A-D starts writing after a 96 µs command window and a reader
    starts locking its PLL partway through the zero preamble. Nominal FB
    is at 1120 µs (GW writes at ~1088 µs). This is a conservative software
    acceptance band around those targets, not a specified controller limit.
    """
    from greaseweazle.codec.ibm.ibm import encode, mfm_encode
    from greaseweazle.track import PLLTrack

    # GW's decoder searches for the first FB and skips over the second.
    # Require both on a newly written double-density disk.
    sync = mfm_encode(encode(bytes([0, 0xFB, 0xFB]))) if track.sync_bytes == 2 else None

    raw = PLLTrack(clock=track.clock, data=flux, time_per_rev=track.time_per_rev)
    if not raw.revolutions:
        raise OSError("Missing North Star revolution during timing verification")
    for rev, turn in enumerate(raw.revolutions):
        bits, times = raw.get_revolution(rev)
        start = 0
        for sector, count in enumerate(turn.hardsector_bits):
            offset = bits[start : start + count].find(track.sync)
            # GW's sync pattern starts one 16-cell zero byte before FB.
            delay = sum(times[start : start + offset + 16]) if offset >= 0 else 0
            # Compare at nominal 300 RPM, independent of readback drive speed.
            if not 0.0008 <= delay <= 0.0014:
                raise OSError(
                    f"North Star sync timing failed on cylinder {track.cyl}, "
                    f"head {track.head}, sector {sector} ({delay * 1e6:.0f} µs). "
                    "Check spindle speed and the sector holes."
                )
            if sync is not None:
                pos = start + offset
                if bits[pos : pos + 48].tobytes() != sync:
                    raise OSError(
                        f"Bad second North Star sync byte on cylinder {track.cyl}, "
                        f"head {track.head}, sector {sector}"
                    )
            start += count


class NorthStarDrive:
    """One uninterrupted operation using the pinned controller codec."""

    def __init__(self, board, recording: str, double_step: bool):
        from greaseweazle.codec.northstar.northstar import NorthStarDef

        self.board = board
        self.write_started = False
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

    def _read_flux(self):
        # Bound the request in firmware too. If the index signal drops
        # out after the first pulse, flux data can still arrive over USB.
        flux = self.board.read_track(revs=_PULSES, ticks=self.board.sample_freq // 2)
        if identify_northstar(flux, self.double_step) != self.rpm:
            raise OSError("North Star drive speed changed during capture")
        return flux

    def read_track(self, logical, *, verify_timing=False):
        cylinder, head = self._seek(logical)
        for attempt in range(2):
            flux = self._read_flux()
            if not flux.list:
                raise OSError(f"No recorded flux on cylinder {cylinder}, head {head}")
            # Never use the codec's BAD SECTOR padding, nor carry recovered
            # sectors over from a previous attempt.
            track = self.definition.mk_track(cylinder, head)
            track.decode_flux(flux)
            if not track.nr_missing():
                data = b"".join(track.sector)
                if len(data) == self.track_bytes:
                    if verify_timing:
                        _verify_sync(track, flux)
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

    def _track_data(self, data, logical):
        start = logical * self.track_bytes
        return data[start : start + self.track_bytes]

    def _write_track(self, logical, data):
        from .greaseweazle_transport import drive_intervals

        cylinder, head = self._seek(logical)
        track = self.definition.mk_track(cylinder, head)
        if len(data) != self.track_bytes or track.set_img_track(data) != len(data):
            raise ValueError("Incomplete North Star track")
        # Even a small change in speed during a disk-long operation shifts
        # the final record relative to its hole. Retime after every seek.
        timing = self._read_flux()
        ticks = timing.ticks_per_rev
        flux = _align_gaps(track, timing).flux_for_writeout(cue_at_index=True)
        # Unlike an IBM index, the firmware must recognize the *second*
        # short interval as sector zero. The parameter is one sector period.
        self.write_started = True
        self.board.write_track(
            flux_list=drive_intervals(flux, ticks),
            cue_at_index=True,
            terminate_at_index=True,
            hard_sector_ticks=int(ticks / 10),
        )

    def _record(self, data, tracks, *, completed=0):
        # Verify at the head before moving on. A second pass after *all*
        # writes also catches a missed step or two heads selecting one side.
        total = completed + 2 * len(tracks) + self.geometry.cylinders
        for logical in tracks:
            cylinder, head = northstar_ch(logical, self.geometry.logical_view_sides)
            location = f"cylinder {cylinder}, head {head}"
            drive_activity(f"Writing North Star {location}", completed, total)
            payload = self._track_data(data, logical)
            self._write_track(logical, payload)
            completed += 1
            drive_activity(f"Verifying {location}", completed, total)
            if self.read_track(logical, verify_timing=True) != payload:
                raise OSError(f"North Star write verification failed on {location}")
            completed += 1
        for logical in range(self.geometry.cylinders):
            cylinder, head = northstar_ch(logical, self.geometry.logical_view_sides)
            location = f"cylinder {cylinder}, head {head}"
            drive_activity(f"Final check of {location}", completed, total)
            if self.read_track(
                logical, verify_timing=logical in tracks
            ) != self._track_data(data, logical):
                raise OSError(f"Final North Star verification failed on {location}")
            completed += 1
        drive_activity("North Star disk verified", completed, total)

    def write_disk(self, data: bytes):
        if self.double_step or len(data) != self.geometry.total_bytes:
            raise ValueError("North Star recording does not fit the selected drive")
        self.measure()
        # Put the boot track on last.
        self._record(data, range(self.geometry.cylinders - 1, -1, -1))

    def apply_changes(self, original: bytes, replacement: bytes):
        """Recheck every sector, then replace only tracks changed by the filesystem."""
        if (
            self.double_step
            or len(original) != self.geometry.total_bytes
            or len(replacement) != len(original)
        ):
            raise ValueError("Invalid North Star recording for this drive")
        count = self.geometry.cylinders
        # Each supported filesystem starts its directory at or before the
        # first file. Change data tracks before publishing new directory entries.
        changed = [
            n
            for n in reversed(range(count))
            if self._track_data(original, n) != self._track_data(replacement, n)
        ]
        if not changed:
            return
        self.measure()
        # These media have no unique serial or sector addresses. A boot or
        # directory match alone cannot identify two different copies.
        total = 2 * (count + len(changed))
        for n in range(count):
            c, h = northstar_ch(n, self.geometry.logical_view_sides)
            drive_activity(f"Checking original cylinder {c}, head {h}", n, total)
            if self.read_track(n) != self._track_data(original, n):
                raise OSError(
                    f"Disk changed on cylinder {c}, head {h}. No tracks written."
                )
        self._record(replacement, changed, completed=count)
