from typing import Any, Optional

from ...filesystem_factory import get_filesystem_class_by_type
from ...filesystems.fat12_fs import FATFilesystem, FATVolumeInfo
from ...format_detection import FormatDetector
from ...format_profile import FormatProfile
from ...h17_mount import detect_h17_capture, is_h17_drive
from ...mits_mount import detect_mits_capture, is_mits_drive
from ...northstar_mount import detect_capture, is_northstar_drive
from ...physical_format import PhysicalFormat, TrackFormat
from ..greaseweazle import ScannedLayout, _recovered, supports_physical_profile

DEFAULT_CYLS_3_5 = 80
DEFAULT_HEADS_3_5 = 2
DEFAULT_SPT_3_5 = 18
DEFAULT_BPS_3_5 = 512
DEFAULT_RATE_3_5 = 500
DEFAULT_ENCODING_3_5 = "MFM"
DEFAULT_RPM_3_5 = 300

DEFAULT_CYLS_5_25 = 40
DEFAULT_HEADS_5_25 = 2
DEFAULT_SPT_5_25 = 9
DEFAULT_BPS_5_25 = 512
DEFAULT_RATE_5_25 = 250
DEFAULT_ENCODING_5_25 = "MFM"
DEFAULT_RPM_5_25 = 300

DEFAULT_CYLS_8 = 77
DEFAULT_HEADS_8 = 2
DEFAULT_SPT_8 = 26
DEFAULT_BPS_8 = 128
DEFAULT_RATE_8 = 250
DEFAULT_ENCODING_8 = "FM"
DEFAULT_RPM_8 = 360

DRIVE_SIZE_3_5 = "3.5"
DRIVE_SIZE_5_25 = "5.25"
DRIVE_SIZE_8 = "8"

DEFAULT_GAP3_BYTES = 84


class GreaseweazleFormatDetector(FormatDetector):
    """Score only profiles consistent with the medium and any valid FAT BPB."""

    detector_for_driver = "GreaseweazleDriver"

    def __init__(self, disk, driver, known_formats: dict[str, FormatProfile]):
        super().__init__(disk, driver, known_formats)
        self.drive_size = driver.drive_size
        if is_northstar_drive(driver):
            # Use only canonical profiles for the selected hard-sector recording.
            self.known_formats = {
                name: profile
                for name, profile in known_formats.items()
                if profile.physical_format == driver.physical_format
            }

    def detect(self) -> tuple[Optional[str], Optional[Any], Optional[PhysicalFormat]]:
        if is_mits_drive(self.driver):
            return detect_mits_capture(self.disk, self.driver)
        if is_h17_drive(self.driver):
            return detect_h17_capture(self.disk, self.driver)
        if is_northstar_drive(self.driver):
            return detect_capture(self.driver, self.known_formats)
        default = self._get_default_geometry()
        self.disk.set_geometry(default)
        self.driver.write_block_reason = "No complete physical layout was detected"
        try:
            with self.driver.probing():
                return self.driver.run_track_batch(lambda: self._detect(default))
        except (OSError, ValueError, AttributeError, TypeError) as error:
            self.logger.warning("Physical detection failed: %s", error)
            self.disk.set_geometry(default)
            return None, None, default

    def _detect(self, default):
        primary = self.driver.scan_track(0, 0)
        layout = ScannedLayout.from_track(primary, 0, 0)
        if not all(_recovered(s) for s in primary.sectors):
            raise OSError("Incomplete primary track scan")
        first = min(primary.sectors, key=lambda s: s.idam.r)
        try:
            bpb = FATVolumeInfo.from_bytes(bytes(first.dam.data))
            if not bpb.is_valid():
                bpb = None
        except ValueError:
            bpb = None

        secondary = None
        head_read_failed = False
        try:
            track = self.driver.scan_track(0, 1)
        except OSError:
            # A single-sided drive may reject a seek to head 1. We can
            # still inspect it, but an error is no proof of a blank side.
            head_read_failed = True
        else:
            if track.sectors:
                secondary = ScannedLayout.from_track(track, 0, 1)
                if not all(_recovered(s) for s in track.sectors):
                    raise OSError("Incomplete secondary track scan")

        heads = 2 if secondary else 1
        observed = layout.geometry(default.cylinders, heads)
        matches = []
        for profile in self.known_formats.values():
            pf = profile.physical_format
            if (
                self.drive_size not in profile.media_sizes
                or not supports_physical_profile(
                    profile, double_step=self.driver.double_step
                )
            ):
                continue
            if pf.heads != heads or not layout.matches(pf, 0, 0):
                continue
            if secondary and not secondary.matches(pf, 0, 1):
                continue
            if bpb and not self._bpb_matches(profile, bpb):
                continue
            try:
                score, config = self._score(profile, bpb)
            except Exception as error:
                self.logger.debug("Profile %s failed: %s", profile.name, error)
                continue
            if score:
                matches.append((score, profile, config))

        if not matches:
            self.driver.write_block_reason = (
                "No profile matches the observed track layout and filesystem"
            )
            self.disk.set_geometry(observed)
            return None, None, observed

        score, best, config = max(matches, key=lambda entry: entry[0])
        self.disk.set_geometry(best.physical_format)
        if any(s == score and p != best for s, p, _ in matches):
            self.driver.write_block_reason = (
                "Multiple physical profiles match this disk"
            )
        elif head_read_failed:
            self.driver.write_block_reason = "Could not verify the second head"
        elif self.driver.measured_rpm != best.physical_format.rpm:
            self.driver.write_block_reason = "Drive speed does not confirm this layout"
        elif self.driver.using_custom_diskdef:
            self.driver.write_block_reason = None
        return best.name, config, best.physical_format

    @staticmethod
    def _bpb_matches(profile, bpb):
        pf = profile.physical_format
        config = profile.filesystem_config
        return (
            FATFilesystem.configs_match(config, bpb)
            and bpb.sectors_per_track == pf.get_sectors_per_track(0, 0)
            and bpb.num_heads == pf.heads
            and bpb.total_sectors == pf.total_sectors
            and bpb.num_fats == config.num_fats
            and bpb.reserved_sectors == config.reserved_sectors
        )

    def _score(self, profile, bpb):
        fs_type = profile.get_filesystem_type()
        fs_class = get_filesystem_class_by_type(fs_type) if fs_type else None
        if not fs_class:
            return 0, None
        self.disk.set_geometry(profile.physical_format)
        if not self.driver.using_custom_diskdef:
            return 0, None

        # Never pass candidate FAT parameters to a validator that preserves
        # caller overrides. A pre-BPB disk must pass independent synthesis.
        if fs_class is FATFilesystem:
            fs = fs_class(self.disk, config=bpb)
        else:
            fs = fs_class(self.disk, config=profile.filesystem_config)
        score = fs.get_validity_score()
        config = fs.get_specific_config()
        if score < fs.validity_threshold or not config:
            return 0, None
        if hasattr(fs_class, "configs_match") and not fs_class.configs_match(
            profile.filesystem_config, config
        ):
            return 0, None
        return score, config

    def _get_default_geometry(self) -> PhysicalFormat:
        """
        Returns default geometry based on drive size.

        Returns:
            PhysicalFormat with default geometry for the drive size.
        """
        size_defaults = {
            DRIVE_SIZE_3_5: (
                DEFAULT_CYLS_3_5,
                DEFAULT_HEADS_3_5,
                DEFAULT_SPT_3_5,
                DEFAULT_BPS_3_5,
                DEFAULT_RATE_3_5,
                DEFAULT_ENCODING_3_5,
                DEFAULT_RPM_3_5,
            ),
            DRIVE_SIZE_5_25: (
                DEFAULT_CYLS_5_25,
                DEFAULT_HEADS_5_25,
                DEFAULT_SPT_5_25,
                DEFAULT_BPS_5_25,
                DEFAULT_RATE_5_25,
                DEFAULT_ENCODING_5_25,
                DEFAULT_RPM_5_25,
            ),
            DRIVE_SIZE_8: (
                DEFAULT_CYLS_8,
                DEFAULT_HEADS_8,
                DEFAULT_SPT_8,
                DEFAULT_BPS_8,
                DEFAULT_RATE_8,
                DEFAULT_ENCODING_8,
                DEFAULT_RPM_8,
            ),
        }

        cyls, heads, spt, bps, rate, enc, rpm = size_defaults.get(
            self.drive_size, size_defaults[DRIVE_SIZE_3_5]
        )

        tf = TrackFormat(
            0,
            cyls - 1,
            0,
            heads - 1,
            spt,
            enc,
            rate,
            bytes_per_sector=bps,
            gap3_bytes=DEFAULT_GAP3_BYTES,
        )
        return PhysicalFormat(cyls, heads, rpm, False, bps, [tf])
