# src/fatfloppy/core/controller.py
import copy
import shutil
import tempfile
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from typing import Any, Optional

from .disk import Disk
from .drive_settings import DriveSettings
from .driver_factory import DriverFactory
from .drivers import DiskIODriver
from .drivers.base_driver import image_publication
from .filesystem_factory import create_filesystem, get_filesystem_class_by_type
from .filesystems.fs_base import Filesystem
from .format_profile import FormatProfile
from .h17_mount import can_write_h17, is_h17_drive, valid_h17_catalog
from .h17_recording import H17Recording
from .image_verification import conversion_payload, inventory, verify_conversion
from .mits_mount import can_write_mits, is_mits_drive, validate_mits_edit
from .mits_recording import MITSRecording
from .northstar_mount import can_write_northstar, capture_bytes, is_northstar_drive
from .physical_format import PhysicalFormat, TrackFormat
from .utils.logging_config import get_logger

logger = get_logger()


class DiskController:
    """
    Manages disk operations, acting as a high-level interface for interacting
    with physical floppy disks and disk images.
    """

    def __init__(self) -> None:
        """Initializes the DiskController, setting up its initial state."""
        self.logger = get_logger(self.__class__.__name__)
        self.disk: Optional[Disk] = None
        self.filesystem: Optional[Filesystem] = None

        from .filesystem_registry import FilesystemRegistry

        self.logger.info("Loading formats from FilesystemRegistry...")
        self.known_formats: dict[str, FormatProfile] = (
            FilesystemRegistry.get_all_formats()
        )
        self.logger.info(f"Loaded {len(self.known_formats)} formats from registry")
        self.logger.debug(f"Format names: {list(self.known_formats.keys())}")

        self.driver: Optional[DiskIODriver] = None
        self.physical_format: Optional[PhysicalFormat] = None
        self.active_filesystem_config: Optional[Any] = None
        self._detection_cached: bool = False
        self._cached_format_name: Optional[str] = None
        # A detected name alone is insufficient for a geometry-sensitive restore.
        self.selected_profile_name: Optional[str] = None
        self._drive_size_hint: str = "3.5"
        self.last_open_error: Optional[str] = None
        # Keep write_file hooks working inside a save without swapping any
        # public mount state or redirecting readers on another thread.
        self._write_target: ContextVar[Optional[Filesystem]] = ContextVar(
            "write_target", default=None
        )

    @property
    def write_block_reason(self) -> Optional[str]:
        """Explain the current mount's mutation policy to both UI and API callers."""
        if not self.driver or not self.filesystem:
            return "No writable filesystem mounted"
        if self.pending_physical_writes and getattr(
            self.driver, "last_write_error", None
        ):
            return "A write failed. Close Disk to retry or discard pending changes."
        fs_reason = getattr(self.filesystem, "write_block_reason", None)
        if isinstance(fs_reason, str) and fs_reason:
            return fs_reason
        if getattr(self.driver, "read_only", False) is True:
            if self.driver.driver_category == "physical":
                return "Physical drive opened read-only"
            return f"{self.driver.driver_type} image is read-only"
        reason = getattr(self.driver, "write_block_reason", None)
        if isinstance(reason, str) and reason:
            return reason
        if (
            len(getattr(self.filesystem, "inferred_layouts", ())) > 1
            or len(getattr(self.driver, "layout_candidates", ())) > 1
        ):
            return "Ambiguous CP/M layout. Choose a profile before editing."
        if getattr(self.filesystem, "read_only", False) is True:
            return f"{self.filesystem.filesystem_type} volume is read-only"
        return None

    def _require_writable(self) -> None:
        reason = self.write_block_reason
        if reason:
            raise PermissionError(reason)
        self.driver.check_image_version()

    @property
    def pending_physical_writes(self) -> bool:
        return bool(
            self.driver
            and getattr(self.driver, "driver_category", None) == "physical"
            and getattr(self.driver, "dirty", False) is True
        )

    def close_disk(self, *, discard_pending_physical_writes: bool = False) -> None:
        """
        Closes the currently open disk, flushing any pending changes and
        resetting the controller state only after success. Failures retain the
        open disk and pending data for retry and raise OSError. A caller
        may explicitly abandon a failed physical write to release the drive.
        This cannot undo any tracks already written to the disk.
        """
        if discard_pending_physical_writes and not self.pending_physical_writes:
            raise ValueError("No pending physical writes to discard")
        if (
            not discard_pending_physical_writes
            and self.disk
            and self.driver
            and hasattr(self.driver, "dirty")
            and self.driver.dirty
        ):
            try:
                self.logger.info("Flushing changes before closing disk.")
                self.flush()
            except Exception as e:
                self.logger.error(f"Error flushing driver during close: {e}")
                raise OSError(f"Could not close disk: {e}") from e

        if self.driver and hasattr(self.driver, "close"):
            try:
                self.driver.close()
            except Exception as e:
                self.logger.error(f"Error closing driver: {e}")
                raise OSError(f"Could not close disk driver: {e}") from e

        self.disk = None
        self.filesystem = None
        self.driver = None
        self.physical_format = None
        self.active_filesystem_config = None
        self._detection_cached = False
        self._cached_format_name = None
        self.selected_profile_name = None

        self.logger.debug("Disk closed and controller state reset.")

    def create_custom_profile(
        self, format_info: dict[str, Any]
    ) -> Optional[FormatProfile]:
        """
        Creates a new FormatProfile dynamically from a dictionary of parameters.

        Args:
            format_info: Dictionary containing format parameters including
                filesystem_type, profile_name, and physical format details.

        Returns:
            The created FormatProfile, or None if creation fails.

        Raises:
            ValueError: If filesystem_type is missing from format_info.
        """
        try:
            base_profile = None
            if format_info.get("base_profile_name"):
                base_profile = self.known_formats[format_info["base_profile_name"]]
            target_fs_type = format_info.get("filesystem_type")
            if base_profile:
                base_fs_type = base_profile.get_filesystem_type()
                if target_fs_type and target_fs_type != base_fs_type:
                    raise ValueError(
                        "Custom filesystem must match the selected base profile."
                    )
                target_fs_type = base_fs_type
            if not target_fs_type:
                raise ValueError(
                    "The 'filesystem_type' key is required for creating a "
                    "custom profile."
                )

            physical_format = self._create_physical_format(format_info, base_profile)
            fs_class = get_filesystem_class_by_type(target_fs_type)
            if not fs_class:
                self.logger.error(f"Unknown filesystem type: {target_fs_type}")
                return None

            if base_profile and self._uses_base_geometry(
                format_info, base_profile.physical_format
            ):
                filesystem_config_obj = copy.deepcopy(base_profile.filesystem_config)
            else:
                filesystem_config_obj = fs_class.create_config_from_params(
                    format_info, physical_format
                )
            if not filesystem_config_obj:
                self.logger.warning(
                    f"'{target_fs_type}' does not support the requested custom geometry"
                )
                return None

            profile_name = format_info.get("profile_name", "custom")
            profile_description = format_info.get(
                "description",
                f"Custom {physical_format.cylinders}x{physical_format.heads}x"
                f"{physical_format.track_formats[0].sectors_per_track}x"
                f"{physical_format.bytes_per_sector} ({target_fs_type})",
            )

            profile = FormatProfile(
                name=profile_name,
                description=profile_description,
                physical_format=physical_format,
                filesystem_config=filesystem_config_obj,
            )
            self.logger.debug(f"Created custom format profile: {profile.description}")
            return profile

        except (ValueError, KeyError) as e:
            self.logger.error(f"Error creating custom profile: {e}", exc_info=True)
            return None

    def create_directory(self, path: str) -> bool:
        """
        Creates a new directory on the disk.

        Args:
            path: Path where the directory should be created.

        Returns:
            True if directory creation succeeded.

        Raises:
            IOError: If directory creation fails.
            ValueError: If path is invalid.
            NotImplementedError: If filesystem doesn't support directories.
        """
        return self._mutate(lambda fs: fs.create_directory(path))

    def delete_item(self, path: str) -> bool:
        """
        Deletes a file or an empty directory from the disk.

        Args:
            path: Path to the item to delete.

        Returns:
            True if deletion succeeded.

        Raises:
            IOError: If deletion fails.
            ValueError: If path is invalid.
            NotImplementedError: If filesystem doesn't support deletion.
            FileNotFoundError: If the item doesn't exist.
        """
        return self._mutate(lambda fs: fs.delete(path))

    def delete_item_recursive(self, path: str) -> bool:
        """
        Recursively deletes a file or a directory and its contents.

        Args:
            path: Path to the item to delete recursively.

        Returns:
            True if deletion succeeded, False otherwise.

        Raises:
            IOError: If deletion fails.
            ValueError: If path is invalid.
            NotImplementedError: If filesystem doesn't support deletion.
            FileNotFoundError: If the item doesn't exist.
        """
        return self._mutate(lambda fs: fs.delete_recursive(path))

    def detect_format(
        self,
    ) -> tuple[Optional[str], Optional[Any], Optional[PhysicalFormat]]:
        """
        Attempts to auto-detect the disk's format by analyzing its structure.

        Returns cached results if detection has already been performed on the
        current disk to avoid invalidating the filesystem.

        Returns:
            Tuple of (format_name, filesystem_config, physical_format).
        """
        if not self.disk or not self.driver:
            self.logger.error("No disk opened to detect format")
            return None, None, None

        if self._detection_cached:
            self.logger.debug("Returning cached format detection results")
            return (
                self._cached_format_name,
                self.active_filesystem_config,
                self.physical_format,
            )

        from .format_detection import create_format_detector

        try:
            detector = create_format_detector(
                self.disk,
                self.driver,
                self.known_formats,
            )
            format_name, fs_config, physical_format = detector.detect()

            if physical_format and physical_format != self.physical_format:
                self.logger.info(
                    "Auto-detection yielded new physical format. Applying it."
                )
                self.set_geometry(physical_format)

            if fs_config:
                self.active_filesystem_config = fs_config

            self._cached_format_name = format_name
            self._detection_cached = True

            if format_name:
                self.logger.info(f"Detected format: {format_name}")
            elif fs_config:
                self.logger.info(f"Filesystem detected: {type(fs_config).__name__}")
            else:
                self.logger.warning("No format detected")

            return format_name, fs_config, physical_format

        except Exception as e:
            self.logger.exception(f"Format detection failed: {e}")
            return None, None, None

    def detect_geometry(self) -> Optional[PhysicalFormat]:
        """
        Returns the currently detected or set physical format of the disk.

        Returns:
            The physical format, or None if no disk is open or format cannot
            be determined.
        """
        if not self.disk:
            self.logger.error("No disk opened to detect geometry")
            return None
        if self.physical_format:
            return self.physical_format
        format_name, fs_config, physical_format = self.detect_format()
        if format_name:
            profile = self.get_format_by_name(format_name)
            if profile and profile.physical_format:
                return profile.physical_format
        return None

    def export_disk(
        self,
        target_path: str,
        target_disk_type: str,
        volume_label: Optional[str] = None,  # noqa: ARG002
        *,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """
        Exports the currently open disk to a different format, preserving physical layout.

        Copies all sectors in physical order from the current disk to a new image file,
        preserving interleaving and sector ordering, then closes source and opens target.

        Args:
            target_path: Path where the exported image should be created.
            target_disk_type: Type of target format (IMG, IMD, H17, etc.).
            volume_label: Optional volume label (currently unused).
            progress_callback: Report completed tracks during sector conversion.
            is_cancelled: Stop before the next track or final publication.

        Returns:
            True if export succeeded, False on cancellation. An unrecognized
            MITS capture is saved exactly and the physical disk stays mounted.
            Other exports open the completed image.

        Raises:
            ValueError: If no disk is open or target format is invalid.
            IOError: If the export operation fails.
        """
        if not self.disk or not self.driver or not self.physical_format:
            raise ValueError("No disk currently open to export")

        if self.pending_physical_writes:
            raise OSError("Resolve pending physical writes before exporting the disk")
        source_path = getattr(self.driver, "file_path", None)
        self.driver.check_image_version()
        source_type = self.driver.driver_type

        target = Path(target_path)
        if source_path:
            source = Path(source_path)
            if target.resolve() == source.resolve() or (
                target.exists() and source.exists() and target.samefile(source)
            ):
                raise ValueError("Export target must differ from the source file")

        if source_type == target_disk_type and source_path:
            return self._export_same_format(source_path, target_path, target_disk_type)

        if (
            is_northstar_drive(self.driver)
            or is_h17_drive(self.driver)
            or is_mits_drive(self.driver)
        ):
            return self._export_capture(
                target, target_disk_type, progress_callback, is_cancelled
            )

        self.driver.validate_conversion_source()
        source_geometry = copy.deepcopy(self.physical_format)
        source_filesystem_config = self.active_filesystem_config
        try:
            with tempfile.TemporaryDirectory(
                prefix=".fatfloppy-", dir=target.absolute().parent
            ) as staging_dir:
                staged = Path(staging_dir) / target.name
                target_driver = DriverFactory.create(
                    target_disk_type, source=str(staged)
                )
                if not target_driver.supports_new_image_creation:
                    raise ValueError(
                        f"{target_disk_type} driver does not support creating new images"
                    )
                profile = FormatProfile(
                    name="unconfirmed"
                    if (
                        getattr(self.driver, "layout_candidates", ())
                        or len(getattr(self.filesystem, "inferred_layouts", ())) > 1
                    )
                    else "export_temp",
                    description="Temporary profile for export",
                    physical_format=source_geometry,
                    filesystem_config=source_filesystem_config,
                )
                if target_disk_type.upper() == "IMG":
                    self._validate_raw_mapping(source_geometry)
                target_driver.initialize_new_image(source_geometry, profile)
                target_disk = Disk(target_driver)
                target_disk.set_geometry(source_geometry)
                digest = self.driver.run_track_batch(
                    lambda: self._copy_sectors_preserving_layout(
                        target_disk, source_geometry, progress_callback, is_cancelled
                    )
                )
                if digest is None or (is_cancelled and is_cancelled()):
                    return False
                if progress_callback:
                    progress_callback(0, 0, "Verifying the new image…")
                target_driver.flush()
                if (
                    target_disk_type.upper() == "IMG"
                    and staged.stat().st_size != source_geometry.total_bytes
                ):
                    raise OSError(
                        "The raw image length differs from the source geometry"
                    )
                format_info = {"physical_format": source_geometry}
                if source_filesystem_config:
                    format_info["filesystem_config"] = source_filesystem_config
                verify_conversion(self, staged, target_disk_type, format_info, digest)
                if is_cancelled and is_cancelled():
                    return False
                return self._publish_staged_image(
                    staged, target, target_disk_type, format_info
                )
        except Exception as e:
            self.logger.exception(f"Export failed: {e}")
            raise OSError(f"Failed to export disk: {e}") from e

    def flush(self) -> None:
        """
        Writes any buffered data to the disk image or physical disk.

        Raises:
            IOError: If the underlying driver fails to flush. Callers (format,
                close) must not report success when the data never reached the
                image (audit controller.py:432).
        """
        if self.driver and hasattr(self.driver, "flush"):
            try:
                self.driver.flush()
                self.logger.debug("Driver flushed successfully")
            except Exception as e:
                self.logger.error(f"Error flushing driver: {e}")
                raise OSError(f"Failed to flush disk: {e}") from e
        else:
            self.logger.warning(
                "Flush called but no active driver or driver lacks flush method."
            )

    def format_disk_media(
        self,
        format_name: str,
        volume_label: str = "NO NAME",
        file_path: Optional[str] = None,
        disk_type: str = "IMG",
    ) -> bool:
        """
        Formats disk media using a specified format profile.

        On a mounted physical floppy this only resets the filesystem on a
        confirmed recording layout. It cannot low-level format blank tracks.

        Args:
            format_name: Name of the format profile to use.
            volume_label: Volume label to apply to the formatted disk.
            file_path: Path for new image file (required when creating new).
            disk_type: Type of disk image to create.

        Returns:
            True if formatting succeeded, False otherwise.
        """
        creating_new_image = self.disk is None

        if creating_new_image:
            if not file_path:
                self.logger.error("file_path required when creating new image")
                return False
            return self._format_new_image(
                file_path, format_name, volume_label, disk_type
            )
        if file_path is not None and self.driver.driver_category == "physical":
            self.logger.error("Cannot create an image by formatting a mounted drive")
            return False
        return self._format_existing_disk(format_name, volume_label)

    def get_allocated_units(self) -> list[int]:
        """
        Gets a list of all allocated clusters or blocks on the filesystem.

        Returns:
            List of allocated unit numbers, or empty list if unavailable.
        """
        if not self.filesystem or not hasattr(self.filesystem, "get_allocated_units"):
            return []
        try:
            units = self.filesystem.get_allocated_units()
            self.logger.debug(f"Retrieved {len(units)} allocated units")
            return units
        except Exception as e:
            self.logger.error(f"Error getting allocated units: {e}")
            return []

    def get_file_allocation_units(self, file_path: str) -> Optional[list[int]]:
        """
        Get the allocation units used by a specific file.

        Args:
            file_path: Full path to the file on the disk.

        Returns:
            List of allocation unit numbers, or None if file not found or
            filesystem doesn't support this operation.
        """
        if not self.filesystem:
            self.logger.warning("No filesystem available to get file allocation units.")
            return None

        try:
            units = self.filesystem.get_file_allocation_units(file_path)
            self.logger.debug(
                f"File '{file_path}' uses {len(units)} allocation units: {units}"
            )
            return units
        except FileNotFoundError:
            self.logger.warning(f"File not found: {file_path}")
            return None
        except NotImplementedError:
            self.logger.warning(
                f"Filesystem {type(self.filesystem).__name__} doesn't support "
                "get_file_allocation_units"
            )
            return None
        except Exception as e:
            self.logger.error(f"Error getting allocation units for {file_path}: {e}")
            return None

    def get_file_map_units(self, file_path: str) -> tuple[list[int], list[int]]:
        """Separate file allocations from optional supporting control units."""
        mapping = getattr(self.filesystem, "get_file_map_units", None)
        if mapping is None:
            return self.get_file_allocation_units(file_path) or [], []
        try:
            return mapping(file_path)
        except Exception as exc:
            self.logger.error("Error mapping file %r: %s", file_path, exc)
            return [], []

    def get_format_by_name(self, name: str) -> Optional[FormatProfile]:
        """
        Retrieves a format profile by its unique name.

        Args:
            name: Name of the format profile to retrieve.

        Returns:
            The FormatProfile if found, None otherwise.
        """
        profile = self.known_formats.get(name)
        if profile:
            self.logger.debug(f"Retrieved format profile: {name}")
        else:
            self.logger.warning(f"Format profile not found: {name}")
        return profile

    def get_free_space(self) -> Optional[tuple[int, int]]:
        """
        Calculates the free space on the disk.

        Returns:
            Tuple of (free_bytes, total_bytes), or None if unavailable.
        """
        if not self.filesystem or not hasattr(self.filesystem, "get_free_space"):
            return None
        try:
            space_info = self.filesystem.get_free_space()
            self.logger.debug(f"Free space: {space_info}")
            return space_info
        except Exception as e:
            self.logger.error(f"Error getting free space: {e}")
            return None

    def list_directory(self, path: str = "/") -> list[dict[str, Any]]:
        """
        Lists the contents of a directory on the disk.

        Args:
            path: Path to the directory to list.

        Returns:
            List of dictionaries containing file/directory information.
        """
        try:
            return self._list_directory(path, strict=False)
        except Exception as e:
            self.logger.error(f"Error listing directory {path}: {e}")
            return []

    def list_directory_strict(self, path: str = "/") -> list[dict[str, Any]]:
        """List for transfers, distinguishing empty directories from errors."""
        return self._list_directory(path, strict=True)

    def _list_directory(self, path: str, *, strict: bool) -> list[dict[str, Any]]:
        if not self.filesystem:
            raise OSError("No filesystem mounted")
        items = (
            self.filesystem.list_directory_strict(path)
            if strict
            else self.filesystem.list_directory(path)
        )
        self.logger.debug(f"Listed directory {path} with {len(items)} items")
        return [
            {
                "name": item.name,
                "size": item.size,
                "is_dir": item.is_dir,
                "datetime": item.datetime if item.datetime is not None else "",
                "attributes": item.attributes,
                "starting_cluster": item.starting_cluster,
                **({"path": item.path} if item.path is not None else {}),
            }
            for item in items
        ]

    def list_formats(self) -> list[tuple[str, str]]:
        """
        Returns a list of all known, predefined format profiles.

        Returns:
            List of tuples containing (format_name, description).
        """
        formats = [
            (name, profile.description) for name, profile in self.known_formats.items()
        ]
        self.logger.debug(f"Listed {len(formats)} known formats")
        return formats

    def open_disk(
        self,
        source: str,
        disk_type: str = "auto",
        drive_letter: str = "A",
        drive_size: str = "3.5",
        format_info: Optional[dict[str, Any]] = None,
        *,
        allow_physical_writes: bool = False,
        double_step: bool = False,
        drive_settings: Optional[DriveSettings] = None,
        northstar_format: Optional[str] = None,
        h17_format: Optional[str] = None,
        mits_format: Optional[str] = None,
    ) -> bool:
        """
        Opens a disk source and prepares it for use.

        Args:
            source: Path to disk image file or physical drive identifier.
            disk_type: Type of disk (IMG, IMD, H17, PHYSICAL, etc.); "auto"
                (the default) content-detects the right driver.
            drive_letter: PC drive A/B or Shugart select 0/1/2/3.
            drive_size: Physical drive size hint (3.5, 5.25 or 8).
            format_info: Optional format parameters to apply.
            allow_physical_writes: Explicit opt-in for this physical session only.
            double_step: Read 40-track media in an 80-track 5.25-inch drive.
            drive_settings: Temporary overrides for each physical drive selection.
            northstar_format: Explicit North Star hard-sector recording, independent
                of the operating system detected in the captured sectors.
            h17_format: Explicit Heathkit H17 cylinder and head configuration.
            mits_format: Explicit MITS 8-inch or Mini Disk recording.

        Returns:
            True if disk opened successfully, False otherwise.
        """
        self.last_open_error = None
        if self.disk:
            self.close_disk()

        try:
            hard_sectored = sum(
                fmt is not None for fmt in (northstar_format, h17_format, mits_format)
            )
            if hard_sectored > 1:
                raise ValueError("Choose only one hard-sector recording")
            if hard_sectored and (
                (disk_type or "").upper() != "PHYSICAL" or format_info
            ):
                raise ValueError(
                    "Choose a hard-sector recording only on a physical drive "
                    "without a separate filesystem profile."
                )
            # A driver buffers the image during construction. Never pair that
            # buffer with the version of a replacement that arrived mid-open.
            opening_version = (
                DiskIODriver._version(source)
                if source and (disk_type or "").upper() != "PHYSICAL"
                else None
            )
            self.driver = DriverFactory.create(
                disk_type,
                source=source,
                drive_letter=drive_letter,
                drive_size=drive_size,
                **({"double_step": True} if double_step else {}),
                **({"mits_format": mits_format} if mits_format is not None else {}),
                **({"h17_format": h17_format} if h17_format is not None else {}),
                **(
                    {"northstar_format": northstar_format}
                    if northstar_format is not None
                    else {}
                ),
                **(
                    {"drive_settings": drive_settings}
                    if drive_settings is not None
                    else {}
                ),
            )

            if self.driver.driver_category == "physical":
                self.driver.read_only = double_step or not allow_physical_writes
                if mits_format is not None and (
                    not is_mits_drive(self.driver)
                    or self.driver.mits_format != mits_format
                ):
                    raise ValueError("Unsupported MITS Altair recording")
                if h17_format is not None and (
                    not is_h17_drive(self.driver)
                    or self.driver.h17_format != h17_format
                ):
                    raise ValueError("Unsupported Heathkit H17 recording")
                if northstar_format is not None and (
                    not is_northstar_drive(self.driver)
                    or self.driver.northstar_format != northstar_format
                ):
                    raise ValueError("Unsupported North Star recording")

            is_valid, error = self.driver.validate_for_opening(
                source, drive_letter=drive_letter, drive_size=drive_size
            )

            if not is_valid:
                raise ValueError(error or "Driver validation failed")

            is_valid, error = self.driver.validate_state_for_opening()
            if not is_valid:
                raise ValueError(error or "Driver is not ready")

            if self.driver.requires_initialization and hasattr(
                self.driver, "initialize"
            ):
                self.driver.initialize()

            if getattr(self.driver, "file_path", None):
                self.driver.remember_image()
                if (
                    opening_version is None
                    or self.driver._mounted_version != opening_version
                ):
                    raise OSError(f"Disk image changed while opening: {source}")
            self.disk = Disk(self.driver)
            success = self._handle_format(format_info, drive_size)

            if not success or not self.disk or not self.disk.physical_format:
                requirements = self.driver.get_format_requirements()
                if format_info or hard_sectored or requirements["needs_format_for_io"]:
                    raise ValueError(
                        self.last_open_error or "Could not determine the disk geometry"
                    )
                else:
                    self.logger.warning(
                        f"No format set for {source}, but driver allows deferred format"
                    )

            self.filesystem = self._create_filesystem_with_config()

            self.physical_format = self.disk.physical_format
            if self.filesystem and (
                self.physical_format.read_only_image
                or is_h17_drive(self.driver)
                or is_mits_drive(self.driver)
            ):
                self.driver.enable_filesystem_writes(self.filesystem)
            try:
                self.active_filesystem_config = (
                    self.filesystem.get_specific_config() if self.filesystem else None
                )
            except (OSError, ValueError) as e:
                self.logger.debug(
                    f"Could not get filesystem config (disk may be unformatted): {e}"
                )
                self.active_filesystem_config = None

            if (
                self.driver.driver_category == "physical"
                and not is_h17_drive(self.driver)
                and not is_mits_drive(self.driver)
                and not getattr(self.driver, "write_block_reason", None)
                and self.filesystem
            ):
                from .filesystems.hdos_fs import HDOSFilesystem

                if isinstance(self.filesystem, HDOSFilesystem):
                    self.driver.write_block_reason = (
                        self.filesystem.h37_write_block_reason()
                    )

            self.logger.info(
                f"Disk '{source}' opened successfully. Type: {disk_type}. "
                f"Final Geometry: {self.physical_format}"
            )
            return True

        except Exception as e:
            self.last_open_error = str(e) or type(e).__name__
            self.logger.exception(
                f"Error opening disk '{source}' (Type: {disk_type}): {e}"
            )
            self.close_disk()
            return False

    def read_stored_file(self, path: str) -> Optional[bytes]:
        """Read all stored bytes for export or preview, including HDOS padding."""
        reader = getattr(self.filesystem, "read_file_raw", None)
        return reader(path) if reader is not None else self.read_file(path)

    def read_file(self, path: str) -> Optional[bytes]:
        """
        Reads the contents of a file from the disk.

        Args:
            path: Path to the file to read.

        Returns:
            File contents as bytes, or None if read fails.
        """
        if not self.filesystem:
            return None
        try:
            data = self.filesystem.read_file(path)
            self.logger.debug(f"Read file {path} with size {len(data)} bytes")
            return data
        except ValueError as e:
            self.logger.error(f"ValueError reading file {path}: {e}")
            return None
        except Exception as e:
            self.logger.error(f"Error reading file {path}: {e}")
            return None

    def set_format(self, profile: FormatProfile) -> None:
        """
        Applies a specific format profile to the currently open disk.

        Args:
            profile: The FormatProfile to apply.

        Raises:
            ValueError: If no disk is open or profile is invalid.
        """
        if not self.disk or not self.driver:
            raise ValueError("No disk opened")
        if not profile or not profile.physical_format:
            raise ValueError("Invalid FormatProfile provided")
        if is_mits_drive(self.driver):
            raise ValueError("Cannot override a mounted MITS filesystem")
        if is_h17_drive(self.driver):
            raise ValueError("Cannot override a mounted H17 filesystem")
        if is_northstar_drive(self.driver):
            # Two CP/M allocation layouts share the same recording. Even a
            # geometry-compatible profile must not replace the detected DPB.
            raise ValueError("Cannot override a mounted North Star filesystem")

        self.logger.info(f"Setting format using profile: {profile.name}")
        physical_format_to_set = copy.deepcopy(profile.physical_format)

        if profile.filesystem_config:
            self.active_filesystem_config = profile.filesystem_config

        self.disk.set_geometry(physical_format_to_set)

        if hasattr(self.driver, "set_physical_format"):
            self.driver.set_physical_format(physical_format_to_set)
        else:
            self.logger.warning(
                f"Driver type {type(self.driver).__name__} does not support "
                "set_physical_format."
            )

        self.physical_format = self.disk.physical_format
        self._detection_cached = False
        self._cached_format_name = None

    def set_geometry(self, geometry: PhysicalFormat) -> None:
        """
        Explicitly sets the physical geometry for the current disk and driver.

        Args:
            geometry: The PhysicalFormat to apply.

        Raises:
            ValueError: If no disk is currently open.
        """
        if not self.disk or not self.driver:
            raise ValueError("No disk opened to set geometry")
        if is_mits_drive(self.driver) and geometry != self.driver.physical_format:
            raise ValueError("Cannot override the MITS recording format")
        if is_h17_drive(self.driver) and geometry != self.driver.physical_format:
            raise ValueError("Cannot override the H17 recording format")
        if is_northstar_drive(self.driver) and geometry != self.driver.physical_format:
            raise ValueError("Cannot override the North Star recording format")

        self.disk.set_geometry(geometry)
        self.physical_format = geometry

        if hasattr(self.driver, "set_physical_format"):
            self.driver.set_physical_format(copy.deepcopy(geometry))

        self.logger.debug(f"Geometry set on controller, disk, and driver: {geometry}")

    def write_file(self, path: str, data: bytes) -> bool:
        """
        Writes data to a file on the disk.

        Creates the file if it doesn't exist.

        Args:
            path: Path where the file should be written.
            data: File contents to write.

        Returns:
            True if write succeeded.

        Raises:
            IOError: If write operation fails.
            ValueError: If path is invalid.
            NotImplementedError: If filesystem doesn't support writing.
        """
        if not self.filesystem:
            self.logger.error("write_file called but no filesystem is active.")
            return False
        self._require_writable()
        if self._write_target.get() is None and self._requires_archive_verification():
            return self._mutate(lambda fs: fs.write_file(path, data))
        try:
            filesystem = self._write_target.get() or self.filesystem
            filesystem.write_file(path, data)
            self.logger.debug(f"Wrote file {path} with size {len(data)} bytes")
            return True
        except (OSError, ValueError, NotImplementedError) as e:
            self.logger.error(f"Error writing file {path}: {e}")
            raise
        except Exception as e:
            self.logger.exception(
                f"An unexpected error occurred while writing file {path}: {e}"
            )
            raise

    def import_directory(self, source: Path, destination: str) -> bool:
        """Commit a host directory and its entire subtree as one image edit."""

        def copy_tree(fs, local, path):
            if local.is_symlink():
                raise ValueError(f"Cannot import directory link {local}")
            if not self.create_directory(path):
                raise OSError(f"Could not create {path}")
            existing = {item.name for item in fs.list_directory(path)}
            for child in sorted(local.iterdir()):
                if child.is_symlink() or not (child.is_file() or child.is_dir()):
                    raise ValueError(f"Cannot import link or special file {child}")
                name = fs.suggest_import_name(
                    child.name, existing, is_dir=child.is_dir()
                )
                existing.add(name)
                if child.is_dir():
                    copy_tree(fs, child, path.rstrip("/") + "/" + name)
                elif not self.import_file(path, name, child.read_bytes()):
                    raise OSError(f"Could not import {child}")

        def import_tree(fs):
            token = self._write_target.set(fs)
            try:
                copy_tree(fs, source, destination)
            finally:
                self._write_target.reset(token)
            return True

        return self._mutate(import_tree)

    def import_file(self, parent: str, name: str, data: bytes) -> bool:
        """Create a new entry. Never interpret import as an editor replacement."""

        def create(fs):
            path = fs.resolve_import_path(parent, name)
            fs.write_file(path, data)
            return True

        return self._mutate(create)

    def save_file_to_image(self, path: str, data: bytes) -> bool:
        """Stage an exact editor replacement or create a file in an image."""
        if not self.driver or not self.disk or not self.filesystem:
            return False
        if self.driver.driver_category == "physical":
            raise ValueError("Staged file saves require an image driver")
        path = self.filesystem.resolve_save_path(path)

        def write(filesystem):
            token = self._write_target.set(filesystem)
            try:
                return bool(self.write_file(path, data))
            finally:
                self._write_target.reset(token)

        return self._mutate(write)

    def _requires_archive_verification(self) -> bool:
        # These profiles require the original hard-sector container. Mutating
        # a single sector outside a transaction could change format detection.
        return (
            is_mits_drive(self.driver)
            or is_h17_drive(self.driver)
            or getattr(self.physical_format, "read_only_image", None)
            in (
                "IMG",
                "MITS_DSK",
            )
        )

    @staticmethod
    def _verify_archive_edit(staged: Path, filesystem: Filesystem) -> None:
        """Prove that a fresh automatic open still sees the edited catalog."""
        check = DiskController()
        try:
            if not check.open_disk(str(staged)) or not check.filesystem:
                raise OSError("The edited image could not be reopened automatically")
            disk = filesystem.disk
            if (
                check.driver.driver_type != disk.driver.driver_type
                or check.driver.image_bytes() != disk.driver.image_bytes()
                or check.physical_format != disk.physical_format
                or check.filesystem.filesystem_type != filesystem.filesystem_type
                or not filesystem.configs_match(
                    filesystem.get_specific_config(), check.active_filesystem_config
                )
                or check.write_block_reason
            ):
                raise OSError(
                    "The edited image would reopen with a different or unverified layout"
                )
        finally:
            check.close_disk()

    def _mutate(self, operation: Callable[[Filesystem], Optional[bool]]) -> bool:
        """Commit one logical mutation, including any intermediate driver flushes.

        Physical operations use the driver's verification and retry machinery.
        Image operations work on an isolated graph. A false result or exception
        discards the entire graph, leaving even previously buffered edits intact.
        """
        if not self.filesystem:
            return False
        self._require_writable()
        nested_target = self._write_target.get()
        if nested_target is not None:
            return operation(nested_target) is not False
        if (
            is_northstar_drive(self.driver)
            or is_h17_drive(self.driver)
            or is_mits_drive(self.driver)
        ):
            return self._mutate_capture(operation)
        if self.driver.driver_category == "physical":
            return operation(self.filesystem) is not False
        original_driver = self.driver
        original_version = original_driver._mounted_version
        original_path = getattr(original_driver, "file_path", None)
        if not original_path:
            raise ValueError("The image driver has no destination path")
        target = Path(original_path).resolve()
        attributes = (
            "driver",
            "disk",
            "filesystem",
            "physical_format",
            "active_filesystem_config",
        )
        # A single deepcopy preserves driver/disk/filesystem/BAM aliases and cycles.
        candidate = copy.deepcopy({name: getattr(self, name) for name in attributes})
        driver = candidate["driver"]
        filesystem = candidate["filesystem"]
        published = False
        try:
            with tempfile.TemporaryDirectory(
                prefix=".fatfloppy-save-", dir=target.parent
            ) as staging_dir:
                staged = Path(staging_dir) / target.name
                driver.file_path = str(staged)
                driver.remember_image()
                driver.dirty = True
                driver.flush()
                archive = self._requires_archive_verification()
                if archive:
                    driver._staged_image_write = True
                filesystem._staged_image_write = True
                try:
                    if operation(filesystem) is False:
                        return False
                finally:
                    filesystem._staged_image_write = False
                    if archive:
                        driver._staged_image_write = False
                driver.flush()
                if driver.dirty or not staged.is_file():
                    raise OSError("Image mutation was not flushed")
                if archive:
                    self._verify_archive_edit(staged, filesystem)
                if target.exists():
                    shutil.copymode(target, staged)
                driver.remember_image()
                driver.file_path = original_path
                with image_publication:
                    if (
                        self.driver is not original_driver
                        or original_driver._mounted_version != original_version
                    ):
                        raise OSError("The active image changed during the operation")
                    original_driver.check_image_version()
                    staged.replace(target)
                    published = True
                    self.__dict__.update(candidate)
        except OSError as exc:
            if not published:
                raise
            self.logger.warning(f"Image saved, but staging cleanup failed: {exc}")
        return True

    def _mutate_capture(
        self, operation: Callable[[Filesystem], Optional[bool]]
    ) -> bool:
        """Validate a hard-sector edit before asking the drive to write any track."""
        driver = self.driver
        filesystem = self.filesystem
        heath = is_h17_drive(driver)
        mits = is_mits_drive(driver)
        if mits:
            snapshot, can_write = MITSRecording.from_driver, can_write_mits
        elif heath:
            snapshot, can_write = H17Recording.from_driver, can_write_h17
        else:
            snapshot, can_write = capture_bytes, can_write_northstar
        original = snapshot(driver)
        with tempfile.TemporaryDirectory(prefix=".fatfloppy-capture-") as staging_dir:
            if mits:
                staged = Path(staging_dir) / "capture.dsk"
                original.save(staged)
                candidate = self._check_mits_copy(staged, original)
            elif heath:
                staged = Path(staging_dir) / "capture.h17disk"
                original.save(staged)
                candidate = self._check_h17_copy(staged, original)
            else:
                staged = Path(staging_dir) / "capture.nsi"
                candidate = self._open_northstar_copy(staged, original)
            try:
                if not candidate._mutate(operation):
                    return False
                if mits:
                    edited = replace(original, data=candidate.driver.image_bytes())
                    check = self._check_mits_copy(staged, edited)
                    try:
                        validate_mits_edit(original, edited, check.filesystem)
                    finally:
                        check.close_disk()
                elif heath:
                    # The independently reopened copy must preserve every
                    # recorded header, slot position and reserved system byte.
                    edited = H17Recording.from_driver(candidate.driver)
                    reserved = (30 if filesystem.filesystem_type == "CPM" else 10) * 256
                    if (
                        edited != replace(original, data=edited.data)
                        or edited.data[:reserved] != original.data[:reserved]
                    ):
                        raise OSError(
                            "H17 headers or system tracks changed during editing"
                        )
                    check = self._check_h17_copy(staged, edited)
                    try:
                        if not valid_h17_catalog(edited, check.filesystem):
                            raise OSError(
                                "Could not validate the edited H17 allocation map"
                            )
                    finally:
                        check.close_disk()
                else:
                    # NSI's own image transaction already checks a fresh reopen.
                    edited = candidate.driver.image_bytes()
            finally:
                candidate.close_disk()

        if (
            self.driver is not driver
            or self.filesystem is not filesystem
            or snapshot(driver) != original
        ):
            raise OSError("The active disk changed during the operation")
        self._require_writable()
        try:
            if mits:
                driver.apply_mits_image(edited.data)
            elif heath:
                driver.apply_h17_image(edited.data)
            else:
                driver.apply_northstar_image(edited)
            refreshed = self._create_filesystem_with_config()
            if snapshot(driver) != edited or not can_write(driver, refreshed):
                raise OSError(
                    "Could not verify the updated disk. Reopen it to check its contents."
                )
            self.filesystem = refreshed
        except Exception:
            # A partial physical write cannot be rolled back or retried safely.
            # Never show the old catalog as the contents of the changed disk.
            driver.read_only = True
            driver.image_data = b""
            self.filesystem = None
            self.active_filesystem_config = None
            self._cached_format_name = None
            raise
        return True

    def _apply_user_format(self, format_info: dict[str, Any]) -> None:
        """
        Resolves format info and applies it to the current disk and driver.

        Cleanly separates physical format from filesystem config.

        Args:
            format_info: Dictionary containing format parameters.

        Raises:
            ValueError: If format cannot be resolved or applied.
        """

        physical_format = None
        filesystem_config = None

        if "physical_format" in format_info:
            physical_format = format_info["physical_format"]
            if not isinstance(physical_format, PhysicalFormat):
                raise ValueError(
                    "'physical_format' key must contain a PhysicalFormat object"
                )
            self.logger.debug("Using directly provided PhysicalFormat object")

            if "filesystem_config" in format_info:
                filesystem_config = format_info["filesystem_config"]
                self.logger.debug(
                    f"Using directly provided filesystem config: "
                    f"{type(filesystem_config).__name__}"
                )

        elif "format_name" in format_info:
            profile = self.get_format_by_name(format_info["format_name"])
            if profile:
                if self.driver.driver_category == "physical":
                    from .drivers.greaseweazle import supports_physical_profile

                    if (
                        self._drive_size_hint not in profile.media_sizes
                        or not supports_physical_profile(
                            profile, double_step=self.driver.double_step
                        )
                    ):
                        raise ValueError(
                            f"{profile.name} is incompatible with this drive or "
                            "requires an unsupported recording format."
                        )
                self._cached_format_name = profile.name
                physical_format = profile.physical_format
                filesystem_config = profile.filesystem_config
                self.logger.debug(
                    f"Resolved format from profile: {format_info['format_name']}"
                )

        elif any(k in format_info for k in ["cylinders", "heads", "sectors_per_track"]):
            physical_format = self._create_physical_format(format_info)
            self.logger.debug("Created custom physical format from parameters")

            if "filesystem_type" in format_info:
                from .filesystem_factory import get_filesystem_class_by_type

                fs_class = get_filesystem_class_by_type(format_info["filesystem_type"])
                if fs_class and hasattr(fs_class, "create_config_from_params"):
                    filesystem_config = fs_class.create_config_from_params(
                        format_info, physical_format
                    )
                    self.logger.debug(
                        f"Created {format_info['filesystem_type']} config "
                        "from parameters"
                    )

        if not physical_format:
            raise ValueError(
                "Could not resolve a valid physical format from the provided "
                "format_info."
            )

        if (
            physical_format.read_only_image
            and physical_format.read_only_image != self.driver.driver_type
        ):
            raise ValueError(
                "This archive profile requires its original image container."
            )

        try:
            self.set_geometry(physical_format)

            if self.driver.driver_category == "physical" and filesystem_config:
                filesystem_config = self._check_physical_filesystem(filesystem_config)
            if filesystem_config:
                self.active_filesystem_config = filesystem_config
                self.logger.debug(
                    f"Stored filesystem config: {type(filesystem_config).__name__}"
                )

            self.logger.info("User-defined format applied successfully.")
        except Exception as e:
            self.logger.error(f"Error applying user format: {e}")
            raise ValueError(f"Failed to apply format: {e}") from e

    def _check_physical_filesystem(self, selected):
        """Keep a manual recording profile from overriding on-disk FAT offsets."""
        from .filesystems.fat12_fs import FATFilesystem, FATVolumeInfo

        try:
            boot = self.disk.read_sector(0, 0, 0, strict=True)
            observed = FATVolumeInfo.from_bytes(boot)
        except (OSError, ValueError):
            self.driver.write_block_reason = "Could not verify the boot sector"
            return selected

        if not observed.is_valid():
            if not isinstance(selected, FATVolumeInfo):
                return selected
            # DOS 1.x disks have no BPB. Require the same independent checks
            # of both FATs and the root directory as automatic detection.
            probe = FATFilesystem(self.disk)
            score = probe.get_validity_score()
            observed = probe.get_specific_config()
            if (
                score < probe.validity_threshold
                or not observed
                or not observed.is_valid()
            ):
                self.driver.write_block_reason = "Could not confirm the FAT layout"
                return selected

        geometry = self.disk.physical_format
        if (
            not isinstance(selected, FATVolumeInfo)
            or observed.total_sectors != geometry.total_sectors
            or observed.num_heads != geometry.heads
            or observed.sectors_per_track != geometry.get_sectors_per_track(0, 0)
            or observed.bytes_per_sector != geometry.bytes_per_sector
        ):
            self.driver.write_block_reason = (
                "FAT boot sector conflicts with the selected physical profile"
            )
            return None
        if not FATFilesystem.configs_match(selected, observed):
            # The same sector geometry can have different FAT sizes, cluster
            # sizes or root directory lengths. Show the disk's real contents.
            self.driver.write_block_reason = (
                "FAT layout differs from the selected physical profile"
            )
        return observed

    @staticmethod
    def _validate_raw_mapping(geometry: PhysicalFormat) -> None:
        """Prove a bijection on each track before writing a headerless image."""
        position = 0
        for c in range(geometry.cylinders):
            for h in range(geometry.heads):
                track = geometry.get_track_format(c, h)
                count, size = track.sectors_per_track, track.bytes_per_sector
                expected = range(position, position + count * size, size)
                offsets = sorted(
                    geometry.chs_to_byte_offset(c, h, s) for s in range(count)
                )
                if offsets != list(expected):
                    raise ValueError(
                        f"Raw IMG cannot preserve the sector IDs on cylinder {c}, head {h}. "
                        "Keep a metadata-based image instead."
                    )
                position += count * size
        if position != geometry.total_bytes:
            raise ValueError("Incomplete raw sector mapping")

    def _copy_sectors_preserving_layout(
        self,
        target_disk: Disk,
        geometry: PhysicalFormat,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> Optional[bytes]:
        """
        Copies all sectors to preserve disk layout.

        Reads sectors from source using logical indices, writes to target.
        The logical sector indices and their order are what matter - drivers
        handle their own physical layout internally.

        Args:
            target_disk: The target Disk instance.
            geometry: The PhysicalFormat containing layout information.

        Returns:
            Digest of the ordered source sector bytes.

        Raises:
            IOError: If sector operations fail.
        """
        digest = sha256()
        total_sectors = 0
        cylinders = geometry.cylinders
        heads = geometry.heads

        self.logger.info(f"Copying disk: {cylinders} cylinders, {heads} heads")

        for cylinder in range(cylinders):
            for head in range(heads):
                if is_cancelled and is_cancelled():
                    return None
                if progress_callback:
                    track = cylinder * heads + head
                    count = cylinders * heads
                    progress_callback(
                        track, count, f"Copying track {track + 1} of {count}"
                    )
                try:
                    track_format = geometry.get_track_format(cylinder, head)
                except ValueError:
                    self.logger.warning(
                        f"No track format for C:{cylinder} H:{head}, skipping"
                    )
                    continue

                sectors_per_track = track_format.sectors_per_track

                # Iterate through logical sector indices (0-based, sequential)
                for logical_sector_index in range(sectors_per_track):
                    try:
                        sector_data = conversion_payload(self.disk, total_sectors)

                        # Write using logical sector index
                        target_disk.write_sector(
                            cylinder, head, logical_sector_index, sector_data
                        )
                        digest.update(sector_data)
                        total_sectors += 1

                    except Exception as e:
                        self.logger.error(
                            f"Failed to copy sector C:{cylinder} H:{head} "
                            f"LS:{logical_sector_index}: {e}"
                        )
                        raise OSError(
                            f"Sector copy failed at C:{cylinder} H:{head} "
                            f"LS:{logical_sector_index}: {e}"
                        ) from e

                if (cylinder + 1) % 10 == 0 or cylinder == cylinders - 1:
                    self.logger.debug(
                        f"Export progress: cylinder {cylinder + 1}/{cylinders} "
                        f"({total_sectors} sectors copied)"
                    )

        return digest.digest()

    def _create_filesystem_with_config(self) -> Optional[Filesystem]:
        """
        Creates a filesystem instance, using stored config if available.

        Returns:
            The created Filesystem instance, or None if creation fails.
        """
        if not self.disk:
            return None

        if self.active_filesystem_config:
            from .filesystem_registry import FilesystemRegistry

            config_type = type(self.active_filesystem_config)

            for fs_class in FilesystemRegistry.get_all():
                if (
                    hasattr(fs_class, "config_class")
                    and fs_class.config_class is not None
                    and fs_class.config_class == config_type
                ):
                    self.logger.info(
                        f"Creating {fs_class.__name__} with detected config"
                    )
                    try:
                        return fs_class(self.disk, config=self.active_filesystem_config)
                    except Exception as e:
                        self.logger.warning(
                            f"Failed to create filesystem with config: {e}"
                        )
                        break

        if self.driver.driver_category == "physical" and getattr(
            self.driver, "write_block_reason", None
        ):
            # The bounded media probe already exhausted credible candidates.
            # A filesystem-wide blind scan can repeat thousands of failed seeks.
            return None
        if getattr(self.disk.physical_format, "read_only_image", None):
            # No validated catalog. Retain the raw image layout for inspection.
            return None
        if getattr(self.driver, "native_framing", False) is True:
            # A damaged or boot-only Altair disk still has native sector
            # headers. A second, generic scan may mistake its bytes for CP/M.
            return None
        self.logger.debug("No stored config, using filesystem auto-detection")
        return create_filesystem(self.disk)

    @staticmethod
    def _uses_base_geometry(
        format_info: dict[str, Any], physical_format: PhysicalFormat
    ) -> bool:
        """The dialog displays the first track; unchanged values retain all regions."""
        values = {
            "cylinders": physical_format.cylinders,
            "heads": physical_format.heads,
            "bytes_per_sector": physical_format.bytes_per_sector,
            "sectors_per_track": physical_format.track_formats[0].sectors_per_track,
        }
        return all(
            format_info.get(key, value) == value for key, value in values.items()
        )

    def _create_physical_format(
        self, format_info: dict[str, Any], base_profile: Optional[FormatProfile] = None
    ) -> PhysicalFormat:
        """
        Constructs a PhysicalFormat object from a dictionary of parameters.

        Args:
            format_info: Dictionary containing physical format parameters.
            base_profile: Optional base profile to use for defaults.

        Returns:
            The constructed PhysicalFormat instance.
        """
        default_track_format = TrackFormat(
            track_start=0,
            track_end=79,
            head_start=0,
            head_end=1,
            sectors_per_track=18,
            encoding="MFM",
            rate=500,
            interleave=1,
            iam_present=True,
            gap3_bytes=84,
        )
        default_phys = PhysicalFormat(
            cylinders=80,
            heads=2,
            rpm=300,
            heads_inverted=False,
            bytes_per_sector=512,
            track_formats=[default_track_format],
        )

        if base_profile and base_profile.physical_format:
            default_phys = base_profile.physical_format
            if default_phys.track_formats:
                default_track_format = default_phys.track_formats[0]

            if self._uses_base_geometry(format_info, default_phys):
                # A single displayed track must not flatten zoned layouts or
                # discard explicit sector translations elsewhere on the disk.
                physical_format = copy.deepcopy(default_phys)
                for key in ("rpm", "heads_inverted"):
                    setattr(
                        physical_format,
                        key,
                        format_info.get(key, getattr(default_phys, key)),
                    )
                updates = {}
                for key in (
                    "encoding",
                    "rate",
                    "interleave",
                    "id_start",
                    "iam_present",
                    "gap1_bytes",
                    "gap2_bytes",
                    "gap3_bytes",
                    "cskew",
                    "hskew",
                ):
                    default = getattr(default_track_format, key)
                    if key in (
                        "gap1_bytes",
                        "gap2_bytes",
                        "gap3_bytes",
                        "cskew",
                        "hskew",
                    ):
                        default = default or None
                    if key in format_info and format_info[key] != default:
                        updates[key] = format_info[key]
                if "interleave" in updates or "id_start" in updates:
                    updates["sector_translation_table"] = None
                physical_format.track_formats = [
                    replace(tf, **updates) for tf in physical_format.track_formats
                ]
                self._validate_sector_ids(physical_format)
                return physical_format

        track_format = TrackFormat(
            track_start=0,
            track_end=format_info.get("cylinders", default_phys.cylinders) - 1,
            head_start=0,
            head_end=format_info.get("heads", default_phys.heads) - 1,
            sectors_per_track=format_info.get(
                "sectors_per_track", default_track_format.sectors_per_track
            ),
            encoding=format_info.get("encoding", default_track_format.encoding),
            rate=format_info.get("rate", default_track_format.rate),
            interleave=format_info.get("interleave", default_track_format.interleave),
            id_start=format_info.get("id_start", default_track_format.id_start),
            iam_present=format_info.get(
                "iam_present", default_track_format.iam_present
            ),
            gap1_bytes=format_info.get("gap1_bytes", default_track_format.gap1_bytes),
            gap2_bytes=format_info.get("gap2_bytes", default_track_format.gap2_bytes),
            gap3_bytes=format_info.get("gap3_bytes", default_track_format.gap3_bytes),
            cskew=format_info.get("cskew", default_track_format.cskew),
            hskew=format_info.get("hskew", default_track_format.hskew),
        )

        physical_format = PhysicalFormat(
            cylinders=format_info.get("cylinders", default_phys.cylinders),
            heads=format_info.get("heads", default_phys.heads),
            rpm=format_info.get("rpm", default_phys.rpm),
            heads_inverted=format_info.get(
                "heads_inverted", default_phys.heads_inverted
            ),
            bytes_per_sector=format_info.get(
                "bytes_per_sector", default_phys.bytes_per_sector
            ),
            track_formats=[track_format],
        )
        self._validate_sector_ids(physical_format)
        return physical_format

    @staticmethod
    def _validate_sector_ids(physical_format: PhysicalFormat) -> None:
        """Image metadata and physical ID fields serialize sector IDs as bytes."""
        for track in physical_format.track_formats:
            if any(
                not isinstance(sector_id, int) or not 0 <= sector_id <= 255
                for sector_id in track.sector_translation_table
            ):
                raise ValueError("Sector IDs must fit in the range 0 to 255.")

    def _execute_format(self, profile: FormatProfile, volume_label: str) -> bool:
        """
        Executes the actual formatting operation.
        Args:
            profile: The FormatProfile to use for formatting.
            volume_label: Volume label to apply.
        Returns:
            True if formatting succeeded, False otherwise.
        """
        if profile.physical_format.read_only_image:
            self.logger.error("Cannot format an archival image profile")
            return False
        fs_type = profile.get_filesystem_type()
        if not fs_type:
            self.logger.error("Cannot determine filesystem type from profile")
            return False
        from .filesystem_factory import get_filesystem_class_by_type

        fs_class = get_filesystem_class_by_type(fs_type)
        if not fs_class:
            self.logger.error(f"No filesystem handler for type '{fs_type}'")
            return False
        self.logger.info(
            f"Formatting with profile: {profile.name} (filesystem: {fs_type})"
        )
        # Invalidate the detection cache up front: once formatting starts writing,
        # any previously cached detection no longer describes the disk even if the
        # format later fails partway (audit controller.py:1116).
        self._detection_cached = False
        self._cached_format_name = None
        try:
            if self.disk.physical_format != profile.physical_format or (
                hasattr(self.driver, "physical_format")
                and self.driver.physical_format != profile.physical_format
            ):
                self.set_format(profile)

            if profile.filesystem_config:
                filesystem_handler = fs_class(
                    self.disk, config=profile.filesystem_config
                )
            else:
                filesystem_handler = fs_class(self.disk)

            # Filesystem formatters only replace metadata. Keep the normal
            # preflight and disk-swap checks even on fully populated tracks.
            filesystem_handler.format_fs(profile, volume_label=volume_label)
            self.flush()
            self.filesystem = filesystem_handler
            self.physical_format = self.disk.physical_format
            self.active_filesystem_config = profile.filesystem_config
            final_vol_label = self.filesystem.get_volume_label() or volume_label
            self.logger.info(
                f"Format complete for profile '{profile.name}'. "
                f"Volume: '{final_vol_label}'"
            )
            return True
        except Exception as e:
            self.logger.exception(
                f"Error during format with profile '{profile.name}': {e}"
            )
            self.filesystem = None
            self.active_filesystem_config = None
            return False

    def _open_northstar_copy(self, staged: Path, data: bytes) -> "DiskController":
        """Blindly reopen a complete capture, proving the layout and every byte."""
        staged.write_bytes(data)
        candidate = DiskController()
        if (
            not candidate.open_disk(str(staged))
            or candidate.driver.driver_type != "IMG"
            or candidate.driver.image_bytes() != data
            or candidate.physical_format != self.physical_format
            or type(candidate.filesystem) is not type(self.filesystem)
            or (
                self.filesystem
                and not self.filesystem.configs_match(
                    self.active_filesystem_config, candidate.active_filesystem_config
                )
            )
        ):
            candidate.close_disk()
            raise OSError(
                "The North Star copy did not reopen with the same bytes and layout"
            )
        return candidate

    def _check_mits_copy(
        self,
        staged: Path,
        recording: MITSRecording,
        *,
        allow_recovery_copy: bool = False,
    ) -> Optional["DiskController"]:
        """Verify the reopened layout. Only export may retain an unrecognized DSK."""
        candidate = DiskController()
        if (
            not candidate.open_disk(str(staged))
            or candidate.driver.driver_type != "MITS_DSK"
            or candidate.driver.image_bytes() != recording.data
            or candidate.driver.native_framing != self.driver.native_framing
            or candidate.driver.system_tracks != self.driver.system_tracks
            or type(candidate.filesystem) is not type(self.filesystem)
            or candidate.active_filesystem_config != self.active_filesystem_config
        ):
            candidate.close_disk()
            if allow_recovery_copy:
                return None
            raise OSError(
                "The Altair copy did not reopen with the same bytes and layout"
            )
        return candidate

    def _check_h17_copy(
        self, staged: Path, recording: H17Recording, disk_type: str = "H17"
    ) -> "DiskController":
        """Compare the serialized H17 headers or prove an equivalent raw mapping."""
        candidate = DiskController()
        try:
            if (
                not candidate.open_disk(str(staged))
                or candidate.driver.driver_type != disk_type
            ):
                raise OSError("Could not automatically reopen the Heathkit copy")
            if disk_type == "H17":
                if H17Recording.from_driver(candidate.driver) != recording:
                    raise OSError(
                        "H17 sector data or headers changed during serialization"
                    )
                if self.filesystem and (
                    type(candidate.filesystem) is not type(self.filesystem)
                    or candidate.active_filesystem_config
                    != self.active_filesystem_config
                ):
                    raise OSError(
                        "The H17 copy reopened with a different filesystem layout"
                    )
            elif (
                candidate.driver.image_bytes() != recording.data
                or type(candidate.filesystem) is not type(self.filesystem)
                or candidate.physical_format.cylinders != self.physical_format.cylinders
                or candidate.physical_format.heads != self.physical_format.heads
                or inventory(candidate.filesystem) != inventory(self.filesystem)
            ):
                # A raw CP/M image may represent the BIOS skew by the track
                # mapping instead of the DPB. Compare every file's bytes.
                raise OSError(
                    "Raw copy did not preserve the files. Save as H17 instead."
                )
            return candidate
        except Exception:
            candidate.close_disk()
            raise

    def _export_capture(
        self,
        target: Path,
        disk_type: str,
        progress_callback: Optional[Callable[[int, int, str], None]],
        is_cancelled: Optional[Callable[[], bool]],
    ) -> bool:
        """Export a complete captured recording without reading a different disk."""
        from .drivers.img import IMGImageDriver

        driver = self.driver
        disk_type = disk_type.upper()
        heath = is_h17_drive(driver)
        mits = is_mits_drive(driver)
        if mits:
            if disk_type != "MITS_DSK" or target.suffix.lower() != ".dsk":
                raise ValueError("Save the complete MITS recording as a .dsk image")
            snapshot = MITSRecording.from_driver
        elif heath:
            snapshot = H17Recording.from_driver
            allowed = {"H17": (".h17disk", ".h17")}
            if self.filesystem and driver.h17_raw_export:
                allowed["IMG"] = (".h8d", ".img", ".dsk")
            if target.suffix.lower() not in allowed.get(disk_type, ()):
                raise ValueError("Save this Heathkit capture as an H17 disk image")
        else:
            snapshot = capture_bytes
            suffixes = (
                IMGImageDriver.creation_extensions(self.physical_format)
                if self.filesystem
                else [".nsi"]
            )
            if disk_type != "IMG" or target.suffix.lower() not in suffixes:
                raise ValueError(
                    "Save a North Star capture as " + " or ".join(suffixes)
                )
        data = snapshot(driver)
        if is_cancelled and is_cancelled():
            return False
        with tempfile.TemporaryDirectory(
            prefix=".fatfloppy-", dir=target.absolute().parent
        ) as staging_dir:
            staged = Path(staging_dir) / target.name
            if progress_callback:
                progress_callback(0, 0, "Verifying the captured image…")
            if mits:
                data.save(staged)
                reopened = self._check_mits_copy(staged, data, allow_recovery_copy=True)
                if reopened:
                    reopened.close_disk()
            elif heath:
                if disk_type == "H17":
                    data.save(staged)
                else:
                    staged.write_bytes(data.data)
                self._check_h17_copy(staged, data, disk_type).close_disk()
            else:
                self._open_northstar_copy(staged, data).close_disk()
            if is_cancelled and is_cancelled():
                return False
            if self.driver is not driver or snapshot(driver) != data:
                raise OSError("The active disk changed during export")
            if mits:
                if staged.read_bytes() != data.data:
                    raise OSError("The saved Altair frames differ from the capture")
                if not reopened:
                    # An unknown disk or severely damaged boot area can fail
                    # the DSK signature checks. Preserve the complete capture
                    # without adopting a guessed layout or weakening detection.
                    staged.replace(target)
                    return True
            return self._publish_staged_image(staged, target, disk_type, None)

    def _export_same_format(
        self, source_path: str, target_path: str, disk_type: str
    ) -> bool:
        """
        Handles export when source and target formats are the same.

        Simply copies the file and reopens it - no sector-level operations needed.

        Args:
            source_path: Source file path.
            target_path: Target file path.
            disk_type: Disk type for both source and target.

        Returns:
            True if successful.

        Raises:
            IOError: If file operations fail.
        """
        self.logger.info(
            f"Same format export ({disk_type}): copying file and reopening"
        )

        target = Path(target_path)
        required_suffix = getattr(self.driver, "required_copy_suffix", None)
        if required_suffix and target.suffix.lower() != required_suffix:
            raise ValueError(
                f"Keep the {required_suffix} extension so this image reopens safely."
            )

        format_info = None
        if self.physical_format:
            format_info = {"physical_format": copy.deepcopy(self.physical_format)}
            if self.active_filesystem_config:
                format_info["filesystem_config"] = self.active_filesystem_config

        try:
            # Flush without giving up the source until a complete copy is ready.
            self.flush()
            with tempfile.TemporaryDirectory(
                prefix=".fatfloppy-", dir=target.absolute().parent
            ) as staging_dir:
                staged = Path(staging_dir) / target.name
                shutil.copy2(source_path, staged)
                success = self._publish_staged_image(
                    staged, target, disk_type, format_info
                )
                # The adopted copy was reopened with explicit geometry, so
                # preserve any proof from automatic detection of the source.
                if success and hasattr(self.driver, "required_copy_suffix"):
                    self.driver.required_copy_suffix = required_suffix
                return success
        except Exception as e:
            self.logger.error(f"Same-format export failed: {e}")
            raise OSError(f"Export failed: {e}") from e

    def _publish_staged_image(
        self,
        staged: Path,
        target: Path,
        disk_type: str,
        format_info: Optional[dict[str, Any]],
    ) -> bool:
        """Validate output, then atomically publish it and adopt its open state."""
        candidate = DiskController()
        if not candidate.open_disk(str(staged), disk_type, format_info=format_info):
            raise OSError("Could not reopen the completed image")
        # Keep the source state available until the filesystem rename succeeds.
        # A flush failure must abort before replacing any existing target.
        if self.driver:
            # Copying the inspection view is not user confirmation of a
            # guessed mapping. Preserve its guard on the adopted graph.
            choices = getattr(self.driver, "layout_candidates", ())
            if choices:
                candidate.driver.layout_candidates = choices
            candidate._cached_format_name = self._cached_format_name
            self.flush()
        staged.replace(target)
        old_driver = self.driver
        candidate.driver.file_path = str(target)
        for attribute in (
            "driver",
            "disk",
            "filesystem",
            "physical_format",
            "active_filesystem_config",
            "_detection_cached",
            "_cached_format_name",
            "_drive_size_hint",
        ):
            setattr(self, attribute, getattr(candidate, attribute))
        # Image drivers hold no open handles. Release physical-device resources
        # after publication; a cleanup error cannot undo the completed export.
        if old_driver and hasattr(old_driver, "close"):
            try:
                old_driver.close()
            except Exception as exc:
                self.logger.warning(f"Image saved, but source cleanup failed: {exc}")
        return True

    def _format_existing_disk(self, format_name: str, volume_label: str) -> bool:
        """
        Formats an already-open disk.

        Args:
            format_name: Name of the format to apply.
            volume_label: Volume label to apply.

        Returns:
            True if formatting succeeded, False otherwise.
        """
        if not self.disk or not self.driver:
            self.logger.error("No disk opened to format")
            return False
        if getattr(self.driver, "read_only", False) is True:
            self.logger.error("Cannot format read-only media")
            return False
        if not self.driver.supports_in_place_formatting:
            self.logger.error(
                f"{self.driver.__class__.__name__} does not support "
                "in-place formatting. Close disk and use format_disk_media "
                "with file_path."
            )
            return False

        if self.driver.driver_category == "physical":
            # Never infer a destructive request from a typo or change geometry
            # while there are buffered edits to the currently mounted disk.
            profile = self.get_format_by_name(format_name)
            compatible, error = self.driver.prepare_for_format_application(
                {"format_name": format_name}
            )
            if not compatible or not profile:
                self.logger.error("Invalid physical format request: %s", error)
                return False
            geometry = profile.physical_format
            if profile.get_filesystem_type() == "HDOS" and geometry.cylinders in (
                40,
                80,
            ):
                # The image formatter emits a minimal label without H37
                # volume geometry. A reset would remove the write evidence.
                self.logger.error(
                    "Cannot recreate a complete physical H37 volume label"
                )
                return False
            if (
                self.driver.dirty
                or self.write_block_reason
                or not self.driver.verify_writes
                or not self.driver.using_custom_diskdef
                or self.driver.measured_rpm != geometry.rpm
                or self.disk.physical_format != geometry
                or self.driver.physical_format != geometry
            ):
                self.logger.error(
                    "Physical filesystem formatting requires a clean, writable "
                    "disk with matching geometry, speed and write verification"
                )
                return False
        else:
            profile = self._resolve_format_profile(format_name)
        if not profile:
            return False

        return self._execute_format(profile, volume_label)

    def _format_new_image(
        self, file_path: str, format_name: str, volume_label: str, disk_type: str
    ) -> bool:
        """
        Creates and formats a new disk image.

        Args:
            file_path: Path where the new image should be created.
            format_name: Name of the format to use.
            volume_label: Volume label to apply.
            disk_type: Type of image to create.

        Returns:
            True if creation and formatting succeeded, False otherwise.
        """
        profile = self._resolve_format_profile(format_name)
        if not profile:
            return False
        target = Path(file_path)
        try:
            with tempfile.TemporaryDirectory(
                prefix=".fatfloppy-", dir=target.absolute().parent
            ) as staging_dir:
                staged = Path(staging_dir) / target.name
                candidate = DiskController()
                candidate.driver = DriverFactory.create(disk_type, source=str(staged))
                if not candidate.driver.supports_new_image_creation:
                    self.logger.error(
                        f"{disk_type} driver does not support creating new images"
                    )
                    return False
                candidate.driver.initialize_new_image(profile.physical_format, profile)
                candidate.disk = Disk(candidate.driver)
                candidate.set_format(profile)
                if not candidate._execute_format(profile, volume_label):
                    return False
                success = self._publish_staged_image(
                    staged,
                    target,
                    disk_type,
                    {
                        "physical_format": profile.physical_format,
                        "filesystem_config": profile.filesystem_config,
                    },
                )
                if success:
                    self._cached_format_name = profile.name
                return success
        except Exception as e:
            self.logger.exception(f"Error creating image {file_path}: {e}")
            return False

    def _handle_format(
        self, format_info: Optional[dict[str, Any]], drive_size: str
    ) -> bool:
        """
        Coordinates format handling when a disk is opened.

        Args:
            format_info: Optional format information dictionary.
            drive_size: The drive size hint (e.g., "3.5", "5.25").

        Returns:
            True if format handling succeeded, False otherwise.
        """
        self._drive_size_hint = drive_size
        self.selected_profile_name = None

        # User provided explicit format - apply it
        if format_info:
            self.logger.info("Applying user-provided format")
            try:
                self._apply_user_format(format_info)
                if format_info.get("format_name") == self._cached_format_name:
                    self.selected_profile_name = self._cached_format_name
                self._detection_cached = True
                return True
            except Exception as e:
                self.last_open_error = str(e)
                self.logger.error(f"Failed to apply user format: {e}")
                return False

        # No explicit format - use auto-detection
        self.logger.info("No explicit format provided, using auto-detection")
        try:
            format_name, fs_config, physical_format = self.detect_format()

            # Apply detected format
            if format_name:
                self.logger.info(f"Auto-detected format: {format_name}")
                self._cached_format_name = format_name

                # For metadata-based formats, use the profile's canonical geometry
                # to correct any discrepancies in the derived format
                if format_name in self.known_formats:
                    profile = self.known_formats[format_name]
                    if profile.physical_format:
                        self.set_geometry(profile.physical_format)

            if physical_format and not format_name:
                # Geometry detected but no named format
                self.set_geometry(physical_format)
                self.logger.info("Auto-detection set geometry without format name")

            if fs_config:
                self.active_filesystem_config = fs_config
                self.logger.info(
                    f"Auto-detection found filesystem config: {type(fs_config).__name__}"
                )

            # Check if we have enough to proceed
            requirements = self.driver.get_format_requirements()
            if requirements["needs_format_for_io"] and not self.disk.physical_format:
                self.logger.error(
                    "Auto-detection failed and format is required for I/O"
                )
                return False

            return True

        except Exception as e:
            self.logger.error(f"Auto-detection failed: {e}", exc_info=True)
            return False

    def _resolve_format_profile(self, format_name: str) -> Optional[FormatProfile]:
        """
        Resolves a format name to a FormatProfile.

        Args:
            format_name: Name of the format to resolve.

        Returns:
            The resolved FormatProfile or None.
        """
        profile = self.known_formats.get(format_name)

        if not profile:
            if self.disk and self.disk.physical_format:
                for name, prof in self.known_formats.items():
                    if prof.physical_format == self.disk.physical_format:
                        profile = prof
                        self.logger.info(
                            f"Using format profile '{name}' matching current geometry"
                        )
                        break

            if (
                not profile
                and self.driver
                and hasattr(self.driver, "physical_format")
                and self.driver.physical_format
            ):
                profile = FormatProfile(
                    name="custom_runtime",
                    description="Custom (Runtime)",
                    physical_format=self.driver.physical_format,
                    filesystem_config=None,
                )

            if not profile:
                self.logger.error(f"Cannot resolve format profile '{format_name}'")
                return None

        if not profile.physical_format:
            self.logger.error(f"Format profile '{format_name}' has no physical format")
            return None

        return profile
