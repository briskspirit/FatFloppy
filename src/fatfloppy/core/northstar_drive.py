"""North Star physical recordings. Caller owns the selected, spinning drive."""

from .drive_activity import drive_activity
from .hard_sectors import HardSectorDrive
from .northstar import NORTHSTAR_FORMATS, northstar_ch, northstar_geometry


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


class NorthStarDrive(HardSectorDrive):
    """One uninterrupted operation using the pinned controller codec."""

    name = "North Star"

    def __init__(self, board, recording: str, double_step: bool):
        from greaseweazle.codec.northstar.northstar import NorthStarDef

        super().__init__(
            board, northstar_geometry(NORTHSTAR_FORMATS[recording]), double_step
        )
        self.track_bytes = self.geometry.bytes_per_sector * 10
        self.definition = NorthStarDef("northstar")
        self.definition.add_param("mode", "fm" if self.track_bytes == 2560 else "mfm")
        self.definition.add_param("secs", "10")
        self.definition.finalise()

    def _ch(self, logical):
        return northstar_ch(logical, self.geometry.logical_view_sides)

    def _fits(self, data):
        return isinstance(data, bytes) and len(data) == self.geometry.total_bytes

    def _recording(self, tracks):
        return b"".join(tracks)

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

    def _track_data(self, data, logical):
        start = logical * self.track_bytes
        return data[start : start + self.track_bytes]

    def _make_master(self, cylinder, head, data):
        track = self.definition.mk_track(cylinder, head)
        if len(data) != self.track_bytes or track.set_img_track(data) != len(data):
            raise ValueError("Incomplete North Star track")
        minimum = (track.presync_bytes + track.sync_bytes + track.bps + 1 + 8) * 16
        return track.master_track(), minimum
