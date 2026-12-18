from ...format_detection import MetadataBasedDetector
from ...h17_mount import bios_cpm_config


class H17FormatDetector(MetadataBasedDetector):
    """
    Format detector for H17 (.h17disk) files.

    This detector uses the embedded metadata in H17 files to determine the disk
    format. H17 files contain complete geometry and sector header information,
    making format detection straightforward through metadata inspection.
    """

    detector_for_driver = "H17ImageDriver"

    def detect(self):
        """An empty or sparse CP/M directory cannot identify its own block size."""
        from ...filesystem_factory import get_filesystem_class_by_type

        geometry = self.driver.physical_format
        comment = self.driver.get_disk_comment() or ""
        marker = "Created by FatFloppy\r\nFatFloppy profile="
        if geometry and comment.startswith(marker):
            name = comment.removeprefix(marker)
            profile = self.known_formats.get(name)
            if (
                profile
                and profile.get_filesystem_type() == "CPM"
                and self._physical_formats_match(profile.physical_format, geometry)
            ):
                self.disk.set_geometry(geometry)
                try:
                    fs_class = get_filesystem_class_by_type("CPM")
                    fs = fs_class(self.disk, config=profile.filesystem_config)
                    if fs.get_validity_score() >= fs.validity_threshold:
                        return name, profile.filesystem_config, profile.physical_format
                except (OSError, ValueError) as exc:
                    self.logger.debug("Cannot validate H17 profile %s: %s", name, exc)
        if geometry:
            self.disk.set_geometry(geometry)
            config = bios_cpm_config(self.disk)
            if config:
                # Keep physical sector order. The DPB carries the software skew.
                return None, config, geometry
        return super().detect()
