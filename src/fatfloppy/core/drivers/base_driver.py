from abc import ABC, abstractmethod
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Any, ClassVar, Optional

from ..physical_format import PhysicalFormat
from ..sectors import SectorMetadata
from ..utils.logging_config import get_logger

# Serialize the last version check and atomic publication across controllers.
# External programs do not participate in this in-process lock.
image_publication = RLock()


class DiskIODriver(ABC):
    """
    An abstract base class for disk image I/O drivers.

    Subclasses must implement the abstract methods to provide format-specific
    logic for accessing sector data.
    """

    driver_type: ClassVar[str] = ""
    driver_file_extensions: ClassVar[list[str]] = []
    driver_category: ClassVar[str] = ""
    driver_priority: ClassVar[int] = 50
    driver_description: ClassVar[str] = ""
    min_fatfloppy_version: ClassVar[Optional[str]] = None

    def __init__(self):
        """
        Initializes the base driver.

        Raises:
            ValueError: If driver_type or driver_category is not defined.
        """
        if not self.driver_type:
            raise ValueError(f"{self.__class__.__name__} must define driver_type")
        if not self.driver_category:
            raise ValueError(f"{self.__class__.__name__} must define driver_category")
        self.logger = get_logger(self.__class__.__name__)
        self.physical_format: Optional[PhysicalFormat] = None

    def run_track_batch(self, operation):
        """Run consecutive track operations together. Images need no setup."""
        return operation()

    # Only controller-mounted images participate. Newly created standalone
    # drivers have no previous host file to compare.
    _mounted_version = None

    @staticmethod
    def _version(path):
        try:
            stat = Path(path).stat()
        except FileNotFoundError:
            return None
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    def remember_image(self):
        self._mounted_version = self._version(self.file_path)

    def check_image_version(self):
        """Avoid publishing a stale buffer over another session's edits."""
        if (
            self._mounted_version is not None
            and self._version(self.file_path) != self._mounted_version
        ):
            raise OSError(
                "Disk image changed outside this session. Reopen it before saving."
            )

    @contextmanager
    def image_update(self):
        """Track successful writes even when the filesystem flushes directly."""
        with image_publication:
            self.check_image_version()
            yield
            if self._mounted_version is not None:
                self.remember_image()

    def enable_filesystem_writes(self, filesystem) -> None:
        """Allow a restricted image driver to validate its mounted filesystem."""
        del filesystem

    @property
    def allows_geometry_override(self) -> bool:
        """
        Indicates whether the driver allows external geometry to override embedded geometry.

        Returns:
            True if set_physical_format() can override file-derived geometry.
        """
        return True

    @property
    def has_embedded_geometry(self) -> bool:
        """
        Indicates whether the driver's file format contains geometry information.

        Returns:
            True if the driver can derive geometry from the file itself.
        """
        return False

    @property
    def requires_initialization(self) -> bool:
        """
        Indicates whether the driver needs explicit initialization.

        Returns:
            True if initialize() must be called before I/O operations.
        """
        return False

    @property
    def supports_in_place_formatting(self) -> bool:
        """
        Indicates whether this driver can format an already-open disk in place.

        Returns:
            True if the driver supports formatting after being opened.
        """
        return True

    # Expose creation capabilities without constructing or opening a driver.
    supports_new_image_creation: ClassVar[bool] = True

    @classmethod
    def creation_extensions(cls, _geometry: PhysicalFormat) -> list[str]:
        """Return extensions suitable for a new image with the given geometry."""
        return list(cls.driver_file_extensions)

    def flush(self) -> None:
        """
        Writes any buffered changes to the disk image file.

        This method can be overridden by subclasses if the driver uses
        in-memory caching or buffering. The default implementation does nothing.
        """
        return

    def get_format_requirements(self) -> dict:
        """
        Returns information about what format information this driver needs.

        Returns:
            A dictionary describing format requirements with keys:
            - needs_format_for_open: Requires format info to open
            - needs_format_for_io: Requires format info for read/write
            - can_derive_format: Can detect format from file
            - preferred_detection_method: 'embedded', 'auto', or 'explicit'
        """
        return {
            "needs_format_for_open": False,
            "needs_format_for_io": True,
            "can_derive_format": False,
            "preferred_detection_method": "explicit",
        }

    def initialize_new_image(
        self, _physical_format: PhysicalFormat, _profile: Optional[Any] = None
    ) -> None:
        """
        Initializes a new blank image with the driver's specific structure.

        This is called when creating a new image file from scratch. Drivers
        that have structured formats (IMD, H17) override this to set up
        their file structure. Raw drivers (IMG) may do nothing.

        Args:
            _physical_format: The physical format for the new image.
            _profile: Optional FormatProfile with additional metadata.

        Raises:
            NotImplementedError: If the driver doesn't support new image creation.
        """
        if not self.supports_new_image_creation:
            raise NotImplementedError(
                f"{self.__class__.__name__} does not support creating new images"
            )

    def prepare_for_format_application(
        self, _format_info: dict
    ) -> tuple[bool, Optional[str]]:
        """
        Prepares the driver for applying a user-specified format.

        This method validates that the format is compatible with the driver
        and performs any necessary pre-application setup.

        Args:
            _format_info: Dictionary containing format parameters.

        Returns:
            A tuple of (is_ready, error_message). If is_ready is False,
            error_message describes the compatibility issue.
        """
        return True, None

    @abstractmethod
    def read_sector(self, cylinder: int, head: int, sector: int) -> bytes:
        """
        Reads a single sector from the disk image.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            sector: The sector number.

        Returns:
            The sector data as a bytes object.

        Raises:
            NotImplementedError: If the subclass does not implement this method.
        """
        raise NotImplementedError

    def describe_sector(
        self, _cylinder: int, _head: int, _sector: int
    ) -> SectorMetadata:
        """Return cached evidence using read_sector coordinates, without media I/O.

        Mark synthesized data missing, truncated or unreadable. Flag suspect
        but complete payloads as damaged so callers can still inspect them.
        """
        return SectorMetadata()

    def get_recorded_sector_size(
        self, _cylinder: int, _head: int, _sector: int
    ) -> Optional[int]:
        """Return a metadata-declared length, or None to use track geometry.

        Coordinates have the same meaning as read_sector, including its
        logical sector index. Most media use the track-wide sector length;
        metadata containers can override it for each captured sector.
        """
        return None

    @abstractmethod
    def set_physical_format(self, physical_format: PhysicalFormat) -> None:
        """
        Sets the physical format of the disk.

        This provides the driver with the necessary geometry (cylinders, heads,
        sectors per track, etc.) to interpret the disk image data.

        Args:
            physical_format: The PhysicalFormat object to apply.

        Raises:
            NotImplementedError: If the subclass does not implement this method.
        """
        raise NotImplementedError

    def validate_conversion_source(self) -> None:
        """Raise if converting through logical sectors would lose captured records."""
        return

    def validate_for_opening(
        self, source: str, **_kwargs
    ) -> tuple[bool, Optional[str]]:
        """
        Validates whether this driver can open the specified source.

        This method checks file existence, format compatibility, and any
        driver-specific requirements before attempting to open.

        Args:
            source: The path to the file or device to open.
            **_kwargs: Additional driver-specific parameters.

        Returns:
            A tuple of (is_valid, error_message). If is_valid is False,
            error_message contains a description of why validation failed.
        """
        if not Path(source).exists():
            return False, f"File not found: {source}"

        return True, None

    def validate_state_for_opening(self) -> tuple[bool, Optional[str]]:
        """
        Validates that the driver is in a valid state after opening.

        This allows drivers to perform post-open validation without the
        controller needing to know driver-specific details.

        Returns:
            Tuple of (is_valid, error_message).
        """
        return True, None

    @abstractmethod
    def write_sector(self, cylinder: int, head: int, sector: int, data: bytes) -> None:
        """
        Writes a single sector to the disk image.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            sector: The sector number.
            data: The sector data to write.

        Raises:
            NotImplementedError: If the subclass does not implement this method.
        """
        raise NotImplementedError
