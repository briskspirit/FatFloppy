"""Write a complete IBM FM/MFM image, including system and unused sectors."""

from greaseweazle import usb
from greaseweazle.codec.ibm import ibm

from .drive_activity import drive_activity
from .greaseweazle_transport import drive_intervals
from .soft_sector_recording import SoftSectorRecording


class SoftSectorWriter:
    """One explicitly confirmed overwrite. No mounted reads or write cache."""

    def __init__(self, driver, recording: SoftSectorRecording):
        if not isinstance(recording, SoftSectorRecording):
            raise ValueError("A complete soft-sector recording is required")
        recording.validate_for_write()
        if recording.drive_size != driver.drive_size:
            raise ValueError("Drive size does not match the recording")
        self.driver = driver
        self.geometry = recording.physical_format
        self.write_started = False
        self.tracks = recording.tracks

        # Prove that every track fits the requested rate before touching
        # media, including the different boot tracks of mixed-density disks.
        driver.set_physical_format(self.geometry)
        if not driver.using_custom_diskdef:
            raise ValueError("The layout cannot be encoded at the requested speed")
        self.masters = []
        for i, track in enumerate(self.tracks):
            drive_activity("Preparing soft-sector recording", i, 4 * len(self.tracks))
            self.masters.append(
                driver._master_track(
                    track.cylinder,
                    track.head,
                    track.payloads_by_id(),
                    track.marks_by_id(),
                )
            )

    def _sample(self, turns):
        """Discard the partial turn and check every interval, not just the mean."""
        unit = self.driver.usb
        flux = unit.read_track(revs=turns)
        intervals = flux.index_list[1:]
        rpm = self.geometry.rpm
        if len(intervals) != turns or any(
            t <= 0 or abs(60 * unit.sample_freq / t - rpm) > 0.03 * rpm
            for t in intervals
        ):
            raise OSError(
                f"Expected one index pulse per turn at {rpm} RPM. Check the drive speed and use soft-sectored media."
            )
        return flux

    def _verify(self, track):
        # Decode raw sectors at the required clock. A fixed decoder can
        # drop extra IDs or supply filler for missing ones. Never consult
        # cached bytes, and do not merge weak reads across revolutions.
        flux = self._sample(1)
        c, h = track.cylinder, track.head
        tf = self.geometry.get_track_format(c, h)
        decoded = ibm.IBMTrack(c, h, ibm.Mode[tf.encoding])
        decoded.clock = 5e-4 / tf.rate
        decoded.time_per_rev = 60 / self.geometry.rpm
        decoded.decode_flux(flux)
        payloads, marks = self.driver._checked_track(decoded, c, h)
        if marks != track.marks_by_id():
            raise OSError("Sector data marks differ from the image")
        for sector_id, data in track.payloads_by_id().items():
            if payloads.get(sector_id) != data:
                raise OSError(
                    f"Sector ID {sector_id} is unreadable or differs from the image"
                )

    def _write(self, master):
        # Recheck and retime against the actual spindle at this position.
        unit = self.driver.usb
        ticks = self._sample(1).ticks_per_rev
        master.time_per_rev = ticks / unit.sample_freq
        flux = master.flux_for_writeout(cue_at_index=True)
        intervals = drive_intervals(flux, ticks)
        self.write_started = True
        unit.write_track(
            intervals, cue_at_index=True, terminate_at_index=True, nr_retries=0
        )

    def write_disk(self):
        unit = self.driver.usb
        count = len(self.tracks)
        total = 4 * count
        drive_activity("Checking write protection, index and speed", count, total)
        unit.seek(0, 0)
        self._sample(3)
        try:
            if not unit.get_pin(28):
                raise PermissionError("The floppy is write-protected")
        except usb.CmdError as error:
            # Some boards do not expose this input. Firmware also checks
            # write protection on the actual write command.
            if error.code not in (usb.Ack.BadPin, usb.Ack.BadCommand):
                raise

        # Write the boot track last. Verify immediately while still on the
        # track. Returning from a different position for a full second pass
        # catches missed steps or a head-select line stuck on one side.
        done = count
        for i in reversed(range(count)):
            track = self.tracks[i]
            c, h = track.cylinder, track.head
            location = f"cylinder {c}, head {h}"
            phase = "Writing"
            try:
                drive_activity(f"{phase} {location}", done, total)
                unit.seek(c, h)
                self._write(self.masters[i])
                done += 1
                phase = "Verifying"
                drive_activity(f"{phase} {location}", done, total)
                self._verify(track)
                done += 1
            except Exception as error:
                raise OSError(f"{phase} {location} failed. {error}") from error

        for track in self.tracks:
            c, h = track.cylinder, track.head
            location = f"cylinder {c}, head {h}"
            drive_activity(f"Final check of {location}", done, total)
            try:
                unit.seek(c, h)
                self._verify(track)
                done += 1
            except Exception as error:
                raise OSError(
                    f"Final verification failed on {location}. {error}"
                ) from error
        drive_activity("Soft-sector disk verified", total, total)
