"""Short, read-only checks on a selected Greaseweazle drive, without mounting."""

from dataclasses import dataclass, replace
from statistics import mean, median
from typing import Optional

from .drive_activity import drive_activity, drive_cancelled
from .drive_settings import DriveSettings
from .drivers import greaseweazle as gw
from .hard_sectors import identify_hard_sectors
from .mits_recording import FRAME_SIZE

_HOLE_HINT = {
    10: "North Star or Heathkit H17",
    16: "MITS Altair Mini Disk",
    32: "MITS Altair 8-inch",
}


@dataclass(frozen=True)
class DriveReport:
    summary: str
    details: str
    warnings: tuple[str, ...]
    device_name: Optional[str] = None


def _check_cancelled():
    if drive_cancelled():
        raise InterruptedError("Drive diagnostics canceled")


def _intervals(flux):
    # The first delay starts at command receipt, anywhere on the disk.
    return flux.index_list[0 if flux.index_cued else 1 :]


def _hard_sector_count(intervals):
    """Suggest a candidate from the gap between pairs of short intervals.

    Always confirm the entire pattern with the same checks as a real read.
    """
    if not intervals:
        return None
    short = median(intervals) * 0.75
    pairs = [
        i
        for i, (a, b) in enumerate(zip(intervals, intervals[1:]))
        if a < short and b < short
    ]
    if len(pairs) >= 2:
        count = pairs[1] - pairs[0] - 1
        if count in _HOLE_HINT:
            return count
    return None


class _Probe:
    def __init__(self, driver, check_head_1):
        self.driver = driver
        self.unit = driver.usb
        self.recording = driver._recording_drive() if driver._hard_sectored else None
        self.step = 2 if driver.double_step else 1
        self.check_head_1 = check_head_1
        self.summary = [f"Drive {driver.drive}"]
        self.lines = [
            f"Greaseweazle firmware {self.unit.major}.{self.unit.minor} · "
            f'{driver.drive_size}" drive',
            f"Port: {driver.device_name}",
            f"{driver.drive_settings.summary}\n",
        ]
        self.warnings: list[str] = []

    def run(self):
        _check_cancelled()
        drive_activity("Checking write protection and track zero")
        self._write_protect()
        _check_cancelled()
        try:
            self.unit.seek(0, 0)
            self.lines.append("Track zero asserted at cylinder 0.")
            self._measure()
        except gw.usb.CmdError as error:
            if error.code == gw.usb.Ack.NoIndex:
                self.warnings.append(
                    "No index signal. Check the disk, door, drive select, motor delay and index wiring."
                )
            elif error.code == gw.usb.Ack.NoTrk0:
                self.warnings.append(
                    "Track zero not found. Check drive select, step timing and the track-zero sensor."
                )
            else:
                raise
        except gw.usb.error.Fatal as error:
            # Unit.seek checks the active-low track-zero pin after each seek.
            self.warnings.append(str(error))
        _check_cancelled()
        if len(self.summary) == 1:
            self.summary.append("speed unavailable")
        self.lines.append(
            "\nRead-only sample. Write operation and full travel were not tested."
        )
        return DriveReport(
            " · ".join(self.summary),
            "\n".join(self.lines),
            tuple(self.warnings),
            self.driver.device_name,
        )

    def _write_protect(self):
        try:
            protected = not self.unit.get_pin(28)
        except gw.usb.CmdError as error:
            if error.code not in (gw.usb.Ack.BadCommand, gw.usb.Ack.BadPin):
                raise
            self.warnings.append("Write-protect sensing is unavailable on this board.")
        else:
            self.lines.append(
                "Write protect asserted (pin 28 low)."
                if protected
                else "Write protect not asserted (pin 28 high)."
            )

    def _capture(self, turns, ticks=0):
        _check_cancelled()
        flux = self.unit.read_track(revs=turns, ticks=ticks, nr_retries=0)
        _check_cancelled()
        return flux

    def _measure(self):
        drive_activity("Measuring spindle speed and index spacing")
        # Preserve a partial report when a drive produces only a few pulses
        # before the same 2.5 second deadline used by DriveUnit.
        flux = self._capture(5, self.unit.sample_freq * 5 // 2)
        periods = _intervals(flux)
        if len(periods) < 5 or min(periods) <= 0:
            self.warnings.append(
                "Missing or invalid index intervals. Check the index signal."
            )
            return
        self.lines.append("")
        sectors = None
        if min(periods) < self.unit.sample_freq * 0.1:
            # A short interval might be another hole or noise. Sample
            # long enough to see several full turns, starting at any hole.
            drive_activity("Checking hard-sector hole spacing")
            flux = self._capture(0, self.unit.sample_freq)
            gaps = _intervals(flux)
            sectors = _hard_sector_count(gaps)
            if gaps:
                self.lines.append(
                    f"{len(gaps)} raw index intervals · median spacing "
                    f"{median(gaps) * 1000 / flux.sample_freq:.2f} ms."
                )
            if not sectors:
                self.warnings.append(
                    "Unrecognized index pattern. Check the disk, index sensor and index mask."
                )
                return
            try:
                identify_hard_sectors(
                    flux, True, "Hard-sector scan", sectors=sectors, turns=3
                )
            except OSError as error:
                self.warnings.append(str(error))
                return
            periods = flux.index_list
            self.lines.append(
                f"{sectors + 1} pulses per turn · {sectors} sectors and an extra index hole. "
                f"Consistent with {_HOLE_HINT[sectors]}."
            )
            self.summary.append(f"{sectors} hard sectors")
            if self.unit.version < (1, 6):
                self.warnings.append(
                    "Hard-sector writing requires firmware 1.6 or newer."
                )
        else:
            self.lines.append("Single-index timing · assuming one pulse per turn.")

        speeds = [60 * flux.sample_freq / period for period in periods]
        rpm = 60 * flux.sample_freq / mean(periods)
        nominal = min((300, 360), key=lambda n: abs(rpm - n))
        spread = max(speeds) - min(speeds)
        self.summary.append(f"{rpm:.1f} RPM")
        self.lines.append(
            f"{len(speeds)} turns · {min(speeds):.1f}–{max(speeds):.1f} RPM · "
            f"{spread * 100 / nominal:.2f}% peak-to-peak spread."
        )
        # Match the writer's per-turn and peak-to-peak limits.
        tolerance = nominal * 0.03
        if (
            any(abs(speed - nominal) > tolerance for speed in speeds)
            or spread > tolerance
        ):
            self.warnings.append(
                "Speed outside 3% of 300/360 RPM or spread above 3%. "
                "Check motor delay, speed selection, belt and index signal."
            )
            return
        if self.recording:
            if sectors != self.recording.sectors:
                self.warnings.append(
                    f"The selected recording expects {self.recording.sectors} hard sectors. "
                    "Check the disk and recording selection."
                )
                return
            if nominal != self.recording.geometry.rpm and not self.driver.double_step:
                self.warnings.append(
                    f"The selected recording needs {self.recording.geometry.rpm} RPM. "
                    "Check the drive speed and stepping mode."
                )
                return
            self.recording.rpm = nominal
        elif sectors:
            self.warnings.append(
                "Select the matching hard-sector recording to check track data."
            )
            return
        self._check_tracks(flux, nominal)

    def _check_tracks(self, flux, nominal):
        """Read logical cylinder 1 and revisit 0. The USB client checks /TRK0."""
        track_map = (
            {self.recording._ch(i): i for i in range(self.recording.track_count)}
            if self.recording
            else None
        )
        targets = [(0, 0), (1, 0), (0, 0)]
        if self.check_head_1:
            if track_map is None or (0, 1) in track_map:
                targets.append((0, 1))
            else:
                self.lines.append("Skipped head 1 for the single-sided recording.")
        self.lines.append("")
        missing = []
        first_read = None
        for index, (c, h) in enumerate(targets):
            _check_cancelled()
            label = f"C{c}/H{h}" + (" on return" if index == 2 else "")
            drive_activity(f"Reading {label}", index, len(targets))
            _check_cancelled()
            if index:
                self.unit.seek(c * self.step, h)
                if index == 2:
                    self.lines.append(
                        f"Track zero cleared on seek to physical cylinder {self.step} and asserted on return."
                    )
                _check_cancelled()
                # A failed USB transfer must stop the test immediately.
                # Only a local decode failure is safe to continue past.
                flux = self.recording._sample() if self.recording else self._capture(2)
                _check_cancelled()
            decoded = (
                self._hard_track(track_map[c, h], flux, label)
                if self.recording
                else self._ibm_sectors(c, h, flux, nominal)
            )
            if index == 0:
                first_read = decoded
            elif index == 2 and first_read and decoded and first_read != decoded:
                self.warnings.append(
                    "Track zero changed on the return seek. Check for missed steps or unstable reads."
                )
            if not self.recording:
                if not decoded:
                    missing.append(label)
                    continue
                ids = {(x, y) for x, y, _r in decoded}
                actual = ", ".join(f"C{x}/H{y}" for x, y in sorted(ids))
                if ids == {(c, h)}:
                    self.lines.append(
                        f"{label} · {len(decoded)} IBM sectors with valid CRCs."
                    )
                else:
                    self.lines.append(
                        f"{label} · {len(decoded)} IBM sectors at {actual}."
                    )
                if ids != {(c, h)}:
                    self.warnings.append(
                        f"Expected {label}, found {actual}. Check stepping, side selection and disk layout."
                    )
        _check_cancelled()
        if targets[-1][1]:
            self.unit.seek(0, 0)
        if missing:
            self.warnings.append(
                f"No CRC-valid IBM sectors at {', '.join(missing)}. "
                "Try a known-good formatted disk and check density, stepping and side selection."
            )
        if self.recording:
            self.lines.append(
                "A decoded hard-sector track alone cannot confirm the physical head position."
            )
        drive_activity("Drive checks finished", len(targets), len(targets))

    def _hard_track(self, logical, flux, label):
        try:
            data = self.recording._decode(logical, flux, False)
        except OSError as error:
            self.warnings.append(f"{label} · {error}")
            return None
        text = f"{self.recording.name} track decoded"
        if self.driver.h17_format:
            text += f" · recorded track ID {data.tracks[0]}"
        elif self.driver.mits_format:
            # Addressed MITS frames start with D7 and a 7-bit track
            # number. Fill and non-addressed boot records can differ.
            if set(data[::FRAME_SIZE]) == {logical | 0x80}:
                text += f" · track byte 0x{logical | 0x80:02X} in every frame"
            else:
                self.warnings.append(
                    f"{label} · Altair frame headers do not confirm track {logical}. "
                    "Check stepping and recording layout."
                )
        self.lines.append(f"{label} · {text}.")
        return data

    def _ibm_sectors(self, c, h, flux, nominal):
        if not flux.list:
            return {}
        if self.driver.double_step:
            nominal = 300
            flux.scale((60 / nominal) / flux.time_per_rev)
        scan = gw._ScanDecoder(nominal).decode_flux(c, h, flux)
        recovered = {
            (s.idam.c, s.idam.h, s.idam.r): (s.dam.mark, bytes(s.dam.data))
            for s in scan.track.sectors
            if gw._recovered(s)
        }
        if len(recovered) != len(scan.track.sectors):
            self.warnings.append(
                f"C{c}/H{h} · Some IBM sector addresses were repeated or had CRC errors."
            )
        return recovered


def run_drive_diagnostics(
    device_name: Optional[str],
    drive: str,
    drive_size: str,
    *,
    double_step: bool = False,
    drive_settings: Optional[DriveSettings] = None,
    northstar_format: Optional[str] = None,
    h17_format: Optional[str] = None,
    mits_format: Optional[str] = None,
    check_head_1: bool = False,
) -> DriveReport:
    """Run once on an idle drive. Only request head 1 for a two-head mechanism."""
    if drive not in gw.VALID_DRIVE_LETTERS or drive_size not in gw.VALID_DRIVE_SIZES:
        raise ValueError("Invalid drive select or drive size")
    driver = gw.GreaseweazleDriver(
        device_name,
        drive,
        drive_size,
        double_step=double_step,
        drive_settings=drive_settings,
        northstar_format=northstar_format,
        h17_format=h17_format,
        mits_format=mits_format,
    )
    # Never toggle write current or install write guards for a read.
    driver.drive_settings = replace(
        driver.drive_settings, tg43=False, min_pre_write_us=None, min_post_write_us=None
    )
    _check_cancelled()
    try:
        driver._connect()
        _check_cancelled()
        return driver._run_selected(_Probe(driver, check_head_1).run)
    except (gw.usb.CmdError, gw.usb.error.Fatal) as error:
        raise OSError(f"Greaseweazle drive check failed. {error}") from error
    finally:
        driver.close()
