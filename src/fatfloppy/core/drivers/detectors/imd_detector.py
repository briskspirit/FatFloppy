from typing import Any, Optional

from ...filesystem_factory import create_filesystem, get_filesystem_class_by_type
from ...filesystems.cpm_fs import CPMDiskParameterBlock
from ...format_detection import MetadataBasedDetector
from ...mits_cpm import bios_mits_config
from ...physical_format import PhysicalFormat


class IMDFormatDetector(MetadataBasedDetector):
    """
    Format detector for ImageDisk (.IMD) files.

    This detector uses the embedded metadata in IMD files to determine the disk
    format. IMD files contain track-by-track format information including sector
    numbering, encoding (FM/MFM), and data rate, making format detection
    straightforward through metadata inspection.

    The detector uses lenient matching that tolerates rate differences, as IMD
    files may encode the same logical format with different physical rates.
    """

    detector_for_driver = "IMDImageDriver"

    def detect(self) -> tuple[Optional[str], Optional[Any], Optional[PhysicalFormat]]:
        """
        Detects the format of an IMD file.

        Checks boot-supported profiles with their complete layouts before trying
        generic filesystem inference on the metadata-derived geometry.

        Returns:
            Tuple of (format_name, filesystem_config, physical_format).
        """
        if not self.driver.physical_format:
            self.logger.error("IMD driver has no physical format")
            return None, None, None

        physical_format = self.driver.physical_format
        self.disk.set_geometry(physical_format)

        # IMD records physical IDs, not the filesystem's logical translation.
        # A generic CP/M scan can find a plausible scalar skew even when a known
        # layout changes translation between system and data tracks (MITS).
        # Require boot evidence as well as a valid directory: a directory alone
        # can look plausible under several different translations.
        profiled = self._detect_with_profile(physical_format)
        if profiled:
            return profiled

        # Try parsing filesystem with detected geometry
        parsed_fs_config = self._parse_filesystem()

        if parsed_fs_config:
            # Try lenient matching with filesystem config
            matched_profile = self._match_to_known_profile(
                physical_format, parsed_fs_config, strict=False
            )
            if matched_profile and isinstance(parsed_fs_config, CPMDiskParameterBlock):
                # Matching sets of IDs do not establish logical interleave.
                candidate = self.known_formats[matched_profile].physical_format
                if any(
                    candidate.get_track_format(c, h).sector_translation_table
                    != physical_format.get_track_format(c, h).sector_translation_table
                    for c in range(physical_format.cylinders)
                    for h in range(physical_format.heads)
                ):
                    matched_profile = None
            if matched_profile:
                self.logger.info(f"Matched known profile: {matched_profile}")
                return matched_profile, parsed_fs_config, physical_format
            self.logger.info("Filesystem parsed, using driver's physical format")
            return None, parsed_fs_config, physical_format

        # Filesystem parsing failed, try geometry-only matching
        self.logger.info("Filesystem parsing failed, attempting lenient geometry match")
        matched_profile_name = self._match_geometry_only(physical_format)

        if matched_profile_name:
            matched_profile = self.known_formats[matched_profile_name]
            self.logger.info(f"Matched profile by geometry: {matched_profile_name}")

            # Confirm the matched profile's geometry yields a valid filesystem,
            # then return the PROFILE's own config. The profile is authoritative
            # for special no-BPB layouts (e.g. the DEC Rainbow's interleaved
            # FAT12): a generic re-synthesis on the profile geometry can derive a
            # plausible-but-wrong layout (e.g. too small a root directory), so we
            # validate but do not adopt the re-derived config.
            if matched_profile.filesystem_config:
                try:
                    self.disk.set_geometry(matched_profile.physical_format)

                    fs = create_filesystem(self.disk)
                    if fs and fs.get_validity_score() >= fs.validity_threshold:
                        self.logger.info(
                            "Filesystem validated with matched profile's config"
                        )
                        return (
                            matched_profile_name,
                            matched_profile.filesystem_config,
                            matched_profile.physical_format,
                        )
                except Exception as e:
                    self.logger.warning(f"Failed to validate with matched config: {e}")

            return (
                matched_profile_name,
                matched_profile.filesystem_config,
                matched_profile.physical_format,
            )

        return None, None, physical_format

    def _detect_with_profile(
        self, physical_format: PhysicalFormat
    ) -> Optional[tuple[str, Any, PhysicalFormat]]:
        """Validate boot-supported CP/M layouts before scalar-skew inference."""
        marker = "FatFloppy profile="
        hints = [
            line.removeprefix(marker)
            for line in getattr(self.driver, "comment", "").splitlines()
            if line.startswith(marker)
        ]
        best = None
        best_rank = (-1, False)
        try:
            for name, profile in self.known_formats.items():
                candidate = profile.physical_format
                if (
                    not candidate
                    or not isinstance(profile.filesystem_config, CPMDiskParameterBlock)
                    or not self._profile_layout_fits(candidate, physical_format)
                ):
                    continue
                fs_class = get_filesystem_class_by_type(profile.get_filesystem_type())
                if not fs_class:
                    continue
                try:
                    self.disk.set_geometry(candidate)
                    bios = bios_mits_config(self.disk, profile)
                    if (
                        not bios
                        and hints != [name]
                        and not self._has_boot_translation(
                            candidate, profile.filesystem_config
                        )
                    ):
                        continue
                    config = bios or profile.filesystem_config
                    fs = fs_class(self.disk, config=config)
                    score = fs.get_validity_score()
                    if score < fs.validity_threshold:
                        continue
                    exact_rate = all(
                        candidate.get_track_format(c, h).rate
                        == physical_format.get_track_format(c, h).rate
                        for c in range(candidate.cylinders)
                        for h in range(candidate.heads)
                    )
                    rank = (score, exact_rate)
                    if rank > best_rank:
                        best_rank = rank
                        best = (name, config, candidate)
                except Exception as exc:
                    self.logger.debug(f"Profile {name} did not validate: {exc}")
        finally:
            self.disk.set_geometry(physical_format)
        return best

    def _has_boot_translation(
        self, physical_format: PhysicalFormat, config: CPMDiskParameterBlock
    ) -> bool:
        """Recognize a BIOS translation table in the reserved system tracks.

        A known CP/M profile is stronger evidence than generic inference only
        when its nonsequential translation is also present in the boot code.
        This recognizes the MITS BIOS XLATE without depending on its load
        address, image filename, or the IMD records' rotational order.
        """
        table = physical_format.get_track_format(0, 0).sector_translation_table
        if (
            not table
            or table == sorted(table)
            or not 0 < config.off <= (physical_format.cylinders * physical_format.heads)
        ):
            return False
        boot = bytearray()
        for track in range(config.off):
            cylinder, head = divmod(track, physical_format.heads)
            for sector in range(physical_format.get_sectors_per_track(cylinder, head)):
                boot.extend(self.disk.read_sector(cylinder, head, sector))
        return bytes(table) in boot

    @staticmethod
    def _profile_layout_fits(
        candidate: PhysicalFormat, detected: PhysicalFormat
    ) -> bool:
        """Compare every physical track, allowing different grouping and order."""
        if (candidate.cylinders, candidate.heads) != (
            detected.cylinders,
            detected.heads,
        ):
            return False
        try:
            for cylinder in range(detected.cylinders):
                for head in range(detected.heads):
                    expected = candidate.get_track_format(cylinder, head)
                    actual = detected.get_track_format(cylinder, head)
                    if (
                        expected.sectors_per_track != actual.sectors_per_track
                        or expected.bytes_per_sector != actual.bytes_per_sector
                        or expected.encoding.upper() != actual.encoding.upper()
                        or sorted(expected.sector_translation_table)
                        != sorted(actual.sector_translation_table)
                    ):
                        return False
        except ValueError:
            return False
        return True

    def _match_geometry_only(self, physical_format: PhysicalFormat) -> Optional[str]:
        """
        Matches only by geometry, ignoring filesystem config.

        Uses lenient matching that allows rate differences.

        Args:
            physical_format: The detected physical format

        Returns:
            The name of the matching profile, or None if no match found
        """
        # Try strict matching first
        for name, profile in self.known_formats.items():
            if not profile.physical_format:
                continue
            if self._physical_formats_match(
                profile.physical_format, physical_format, strict=True
            ):
                self.logger.info(f"Exact geometry match: {name}")
                return name

        # Fall back to lenient matching (ignore rate)
        for name, profile in self.known_formats.items():
            if not profile.physical_format:
                continue
            if self._physical_formats_match(
                profile.physical_format, physical_format, strict=False
            ):
                self.logger.info(f"Lenient geometry match: {name}")
                return name

        return None
