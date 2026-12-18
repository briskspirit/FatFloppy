import copy
from pathlib import Path
from typing import Any, ClassVar, Optional

from ..northstar import NSI_SIZES, is_northstar, northstar_geometry
from ..physical_format import PhysicalFormat
from ..sectors import SectorMetadata
from ..utils.atomic_io import atomic_write
from ..utils.logging_config import get_logger
from .base_driver import DiskIODriver

EDSK_MAGIC = b"EXTENDED CPC DSK"
AMSTRAD_DSK_MAGIC = b"MV - CPC"
HEADER_PEEK_SIZE = 34


logger = get_logger("IMGImageDriver")


class IMGImageDriver(DiskIODriver):
    """
    Disk I/O driver for raw flat-file image formats (e.g., .IMG, .IMA).

    This driver interprets the image file as a simple binary blob representing
    the disk's sectors laid out sequentially. A PhysicalFormat must be provided
    to describe the disk geometry and sector ordering.
    """

    driver_type: ClassVar[str] = "IMG"
    driver_file_extensions: ClassVar[list[str]] = [
        ".img",
        ".ima",
        ".dsk",
        ".h8d",
        ".nsi",
    ]
    driver_category: ClassVar[str] = "raw"
    driver_description: ClassVar[str] = "Raw sector image driver"
    driver_priority: ClassVar[int] = 10

    def __init__(self, file_path: str, image_data: Optional[bytes] = None):
        """
        Initializes the IMGImageDriver.

        If `image_data` is provided, the driver operates on it in memory.
        Otherwise, it loads the image from the specified `file_path`.

        Args:
            file_path: The path to the raw image file. Required if `image_data`
                       is None.
            image_data: Optional byte array to initialize the driver with,
                        bypassing file I/O for loading.

        Raises:
            ValueError: If `file_path` is not provided and `image_data` is None,
                        or if a structured (non-raw) DSK format is detected.
            FileNotFoundError: If the specified file does not exist.
            IOError: If there is an error reading the file.
        """
        super().__init__()
        self.logger = get_logger(self.__class__.__name__)
        self.file_path: str = file_path
        self.physical_format: Optional[PhysicalFormat] = None
        self.read_only = self._nsi_file
        # Until content detection proves the layout independently, dropping
        # this suffix would also drop the raw, read-only inspection policy.
        self.required_copy_suffix = ".nsi" if self._nsi_file else None
        self.physical_format_set: bool = False
        self.uses_physical_heads: bool = False
        self.dirty: bool = False
        self.image_data: bytearray

        if image_data is not None:
            self.image_data = bytearray(image_data)
            self.dirty = True
            self.logger.debug(
                f"Initialized IMG driver with provided image data of size {len(self.image_data)}"
            )
        else:
            if not self.file_path:
                self.logger.error(
                    "IMG driver initialized without file_path and no image_data."
                )
                raise ValueError(
                    "File path must be provided for IMG driver if image_data is not given."
                )

            if not Path(self.file_path).exists():
                self.logger.info(
                    f"File {self.file_path} does not exist. Initializing empty for new image creation."
                )
                self.image_data = bytearray()
                self.dirty = True
                self.logger.debug("Initialized empty IMG driver for new image creation")
            else:
                try:
                    with Path(self.file_path).open("rb") as f:
                        header_peek = f.read(HEADER_PEEK_SIZE)
                        f.seek(0)
                        if header_peek.startswith(EDSK_MAGIC):
                            msg = (
                                f"EDSK (Extended DSK) format detected in '{self.file_path}'. "
                                "This format is structured and not a raw image."
                            )
                            self.logger.error(msg)
                            raise ValueError(msg)
                        elif header_peek.startswith(AMSTRAD_DSK_MAGIC):
                            msg = (
                                f"Standard Amstrad DSK format detected in '{self.file_path}'. "
                                "This structured format is not a raw image."
                            )
                            self.logger.error(msg)
                            raise ValueError(msg)

                        self.image_data = bytearray(f.read())
                    self.logger.info(
                        f"Loaded image file {self.file_path} as raw image, "
                        f"size {len(self.image_data)}"
                    )
                except FileNotFoundError:
                    self.logger.error(f"Image file not found: {self.file_path}")
                    raise
                except ValueError as ve:
                    self.logger.debug(
                        f"ValueError during IMG driver init for {self.file_path}: {ve}"
                    )
                    raise
                except Exception as e:
                    self.logger.error(
                        f"Failed to read image file {self.file_path}: {e}"
                    )
                    if isinstance(e, OSError):
                        raise
                    raise OSError(f"Failed to read image file {self.file_path}") from e

    @property
    def _nsi_file(self) -> bool:
        return Path(self.file_path or "").suffix.lower() == ".nsi"

    @property
    def allows_geometry_override(self) -> bool:
        """
        IMG files require geometry to be set externally.

        Returns:
            True as geometry override is allowed and required.
        """
        return True

    @property
    def has_embedded_geometry(self) -> bool:
        """
        IMG files have no embedded geometry information.

        Returns:
            False as IMG files have no embedded geometry.
        """
        return False

    @property
    def supports_in_place_formatting(self) -> bool:
        """
        IMG files can be formatted by overwriting their content.

        Returns:
            True if this raw layout allows writing.
        """
        return not self.read_only and not is_northstar(self.physical_format)

    def enable_filesystem_writes(self, filesystem) -> None:
        # Detection tries several candidate filesystems and mappings. Only
        # authorize the final, verified mount, never a probe or a raw NSI.
        if is_northstar(self.physical_format):
            self.read_only = not (
                getattr(filesystem, "filesystem_type", None) in ("CPM", "NSDOS")
                and filesystem.disk.driver is self
                and len(self.image_data) == self.physical_format.total_bytes
                and self.physical_format == northstar_geometry(len(self.image_data))
                and getattr(filesystem, "read_only", True) is False
            )

    def validate_conversion_source(self) -> None:
        if self._nsi_file or is_northstar(self.physical_format):
            raise OSError(
                "Keep the original North Star sector order with an unchanged raw image copy."
            )

    @classmethod
    def creation_extensions(cls, geometry: PhysicalFormat) -> list[str]:
        # H8D designates a raw Heathkit disk, not an arbitrary sector dump.
        from .h17 import H17ImageDriver

        if is_northstar(geometry):
            return [".nsi", ".dsk", ".img"]
        extensions = [ext for ext in cls.driver_file_extensions if ext != ".nsi"]
        if not H17ImageDriver.creation_extensions(geometry):
            extensions.remove(".h8d")
        return extensions

    def image_bytes(self) -> bytes:
        """Return the complete serialized image after applying sector edits."""
        return bytes(self.image_data)

    def flush(self) -> None:
        """
        Writes the in-memory image data back to the file if it is dirty.

        Raises:
            IOError: If the file cannot be written.
        """
        if not self.dirty:
            self.logger.debug("No changes to flush")
            return
        if self.read_only:
            raise PermissionError("Image is read-only")

        try:
            with self.image_update():
                atomic_write(self.file_path, self.image_bytes())
            self.logger.info(
                f"Flushed {len(self.image_data)} bytes to {self.file_path}"
            )
            self.dirty = False
        except Exception as e:
            self.logger.error(f"Failed to flush image data to {self.file_path}: {e}")
            raise OSError(f"Flush failed: {e}") from e

    def get_format_requirements(self) -> dict:
        """
        Returns format requirements for IMG driver.

        Returns:
            Dictionary describing what format information is needed.
        """
        return {
            "needs_format_for_open": False,
            "needs_format_for_io": True,
            "can_derive_format": True,
            "preferred_detection_method": "auto",
        }

    def initialize_new_image(
        self, physical_format: PhysicalFormat, _profile: Optional[Any] = None
    ) -> None:
        """
        Creates a new blank IMG image with the specified format.

        Args:
            physical_format: The physical format to use for the new image.
            _profile: Optional format profile (unused for IMG driver).
        """
        if self.read_only or physical_format.read_only_image:
            raise PermissionError("Cannot initialize a read-only image")
        self.logger.info("Creating new blank IMG image")

        # Calculate required size and initialize image data
        total_size = physical_format.total_bytes
        self.image_data = bytearray(total_size)
        self.dirty = True

        # Set the physical format
        self.set_physical_format(physical_format)

        self.logger.info(f"Created blank IMG image of size {total_size} bytes")

    def prepare_for_format_application(
        self, format_info: dict
    ) -> tuple[bool, Optional[str]]:
        """
        Validates format compatibility for IMG driver.

        Args:
            format_info: Dictionary containing format parameters.

        Returns:
            Tuple of (is_ready, error_message).
        """
        if "physical_format" in format_info:
            pf = format_info["physical_format"]
            expected_size = pf.total_bytes if hasattr(pf, "total_bytes") else None

            if expected_size and len(self.image_data) != expected_size:
                message = (
                    f"Format size ({expected_size} bytes) does not match "
                    f"image size ({len(self.image_data)} bytes). "
                    f"This may indicate a format mismatch."
                )
                self.logger.warning(message)
                return True, message

        return True, None

    def describe_sector(self, cylinder: int, head: int, sector: int) -> SectorMetadata:
        """Check the mapped byte range, including interleave and mixed tracks."""
        try:
            offset = self._calculate_sector_offset(cylinder, head, sector)
        except ValueError as exc:
            # Map geometry can skip tracks whose raw byte lengths are unknown.
            return SectorMetadata(flags=frozenset({"unreadable"}), detail=str(exc))
        track = self.physical_format.get_track_format(cylinder, head)
        sector_id = track.logical_to_physical_sector(sector)
        available = len(self.image_data) - offset
        if offset < 0 or available <= 0:
            return SectorMetadata(
                sector_id, frozenset({"missing"}), "Outside the raw image"
            )
        if available < track.bytes_per_sector:
            return SectorMetadata(
                sector_id,
                frozenset({"truncated"}),
                f"Only {available} bytes in the raw image",
            )
        if is_northstar(self.physical_format):
            side = 1 if cylinder < 35 else 2
            physical = cylinder if side == 1 else 69 - cylinder
            return SectorMetadata(
                sector_id,
                detail=f"North Star side {side} · physical cylinder {physical}",
            )
        return SectorMetadata(sector_id)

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
            ValueError: If the physical format has not been set.
            IOError: If the calculated sector offset is out of the image bounds.
        """
        if not self.physical_format:
            raise ValueError("Physical format not set")

        bytes_per_sector = self.physical_format.get_bytes_per_sector(cylinder, head)
        offset = self._calculate_sector_offset(cylinder, head, sector)

        if offset < 0 or offset + bytes_per_sector > len(self.image_data):
            raise OSError(f"Sector C:{cylinder} H:{head} S:{sector} out of bounds")

        self.logger.debug("Reading sector C:%d H:%d S:%d", cylinder, head, sector)
        return bytes(self.image_data[offset : offset + bytes_per_sector])

    def set_physical_format(self, physical_format: PhysicalFormat) -> None:
        """
        Sets the physical format of the disk.

        This is a required step to enable sector I/O, as it defines the
        disk geometry and CHS-to-offset mapping.

        Args:
            physical_format: The PhysicalFormat object to apply.

        Raises:
            TypeError: If the provided object is not a PhysicalFormat.
        """
        if not isinstance(physical_format, PhysicalFormat):
            raise TypeError("Expected PhysicalFormat object")

        self.read_only = self._nsi_file or bool(physical_format.read_only_image)
        self.physical_format = copy.deepcopy(physical_format)
        self.physical_format_set = True

        if self.image_data and self.physical_format.total_bytes != len(self.image_data):
            self.logger.warning(
                f"Format size {self.physical_format.total_bytes} != "
                f"image size {len(self.image_data)}"
            )
        self.logger.info(
            f"Physical format set with total bytes: {self.physical_format.total_bytes}"
        )

    def validate_for_opening(
        self, source: str, **_kwargs
    ) -> tuple[bool, Optional[str]]:
        """
        Validates whether an IMG file can be opened.

        Args:
            source: Path to the IMG file.
            **_kwargs: Unused for IMG driver.

        Returns:
            Tuple of (is_valid, error_message).
        """
        if not Path(source).exists():
            return False, f"IMG file not found: {source}"

        try:
            with Path(source).open("rb") as f:
                header_peek = f.read(HEADER_PEEK_SIZE)

            if header_peek.startswith(EDSK_MAGIC):
                return False, "File is EDSK format, not a raw IMG"

            if header_peek.startswith(AMSTRAD_DSK_MAGIC):
                return False, "File is Amstrad DSK format, not a raw IMG"

        except Exception as e:
            return False, f"Cannot read file: {e}"

        return True, None

    def validate_state_for_opening(self) -> tuple[bool, Optional[str]]:
        """
        Validates IMG driver state after opening.

        Returns:
            Tuple of (is_valid, error_message).
        """
        if not hasattr(self, "image_data") or not self.image_data:
            return False, "IMG driver has no image data"
        if self._nsi_file and len(self.image_data) not in NSI_SIZES:
            return False, "Incomplete or unsupported North Star image size"

        return True, None

    def write_sector(self, cylinder: int, head: int, sector: int, data: bytes) -> None:
        """
        Writes a single sector to the in-memory image data.

        The data is marked as "dirty" and will be written to the file
        when `flush()` is called.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            sector: The sector number.
            data: The sector data to write.

        Raises:
            ValueError: If physical format is not set or data size is incorrect.
            IOError: If the write operation is outside the image bounds.
        """
        if not self.physical_format:
            raise ValueError("Physical format not set")

        if self.read_only:
            raise PermissionError("Image is read-only")
        if is_northstar(self.physical_format) and not getattr(
            self, "_staged_image_write", False
        ):
            raise PermissionError("North Star writes require a staged file operation")
        bytes_per_sector = self.physical_format.get_bytes_per_sector(cylinder, head)
        if bytes_per_sector <= 0:
            raise ValueError(f"Invalid sector size: {bytes_per_sector}")
        if len(data) != bytes_per_sector:
            raise ValueError(f"Data size mismatch: {len(data)} vs {bytes_per_sector}")

        offset = self._calculate_sector_offset(cylinder, head, sector)
        if offset < 0 or offset + bytes_per_sector > len(self.image_data):
            raise OSError(f"Write out of bounds for C:{cylinder} H:{head} S:{sector}")

        self.image_data[offset : offset + bytes_per_sector] = data
        self.dirty = True
        self.logger.debug("Wrote sector C:%d H:%d S:%d", cylinder, head, sector)

    def _calculate_sector_offset(self, cylinder: int, head: int, sector: int) -> int:
        """
        Calculates the byte offset for a given CHS address.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            sector: The sector number.

        Returns:
            The byte offset from the beginning of the image data.

        Raises:
            ValueError: If the physical format is not set or the CHS is invalid.
        """
        if not self.physical_format:
            raise ValueError("No physical format set")

        try:
            return self.physical_format.chs_to_byte_offset(cylinder, head, sector)
        except (ValueError, NotImplementedError) as e:
            self.logger.error(f"Invalid CHS C:{cylinder} H:{head} S:{sector}: {e}")
            raise ValueError(f"Invalid sector access: {e}") from e
