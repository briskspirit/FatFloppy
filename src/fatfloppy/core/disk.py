from dataclasses import replace
from typing import Optional

from .drivers.base_driver import DiskIODriver
from .physical_format import PhysicalFormat
from .sectors import DecodedSector, SectorInfo
from .utils.logging_config import get_logger

logger = get_logger()


class Disk:
    """
    Represents a disk, providing an abstraction over a DiskIODriver.

    This class uses a PhysicalFormat object to interpret the disk's geometry
    and provides methods for reading and writing sectors using CHS (Cylinder,
    Head, Sector) or LBA (Logical Block Addressing) addressing.
    """

    def __init__(self, driver: DiskIODriver):
        """
        Initializes the Disk object.

        Args:
            driver: An instance of a DiskIODriver subclass that will be used
                for all underlying I/O operations.
        """
        self.logger = get_logger(self.__class__.__name__)
        self.driver: DiskIODriver = driver
        self.physical_format: Optional[PhysicalFormat] = None

    def _driver_head(self, head: int) -> int:
        if getattr(self.driver, "uses_physical_heads", False):
            return self.physical_format.get_physical_head(head)
        return head

    def sector_info(self, lba: int) -> SectorInfo:
        """Describe a map sector without reading the drive or filesystem."""
        geometry = self.physical_format
        if geometry is None:
            raise ValueError("Disk geometry not set")
        cylinder, head, index = geometry.sector_chs(lba)
        meta = self.driver.describe_sector(cylinder, self._driver_head(head), index)
        sector_id = meta.sector_id
        if sector_id is None:
            track = geometry.get_track_format(cylinder, head)
            sector_id = track.logical_to_physical_sector(index)
        return SectorInfo(
            lba,
            cylinder,
            head,
            index,
            sector_id,
            self._sector_size(cylinder, head, index),
            meta.flags,
            meta.detail,
        )

    def inspect_sector(self, lba: int) -> DecodedSector:
        """Read one complete payload. Keep known holes distinct from all-zero data."""
        info = self.sector_info(lba)
        if not info.readable:
            return DecodedSector(info, None)
        try:
            data = self.read_sector(info.cylinder, info.head, info.index, strict=True)
        except OSError as exc:
            reason = str(exc.__cause__ or exc)
            detail = " · ".join(filter(None, (info.detail, reason)))
            failed = replace(info, flags=info.flags | {"unreadable"}, detail=detail)
            return DecodedSector(failed, None)
        # The first physical read can reveal a deleted data address mark.
        if self.driver.driver_category == "physical":
            info = self.sector_info(lba)
        return DecodedSector(info, bytes(data))

    def _sector_size(self, cylinder: int, head: int, sector: int) -> int:
        """Use a recorded sector length when the container declares one."""
        if not self.physical_format:
            raise ValueError("Disk geometry not set")
        physical_head = self._driver_head(head)
        recorded_size = self.driver.get_recorded_sector_size(
            cylinder, physical_head, sector
        )
        if recorded_size is not None:
            return recorded_size
        return self.physical_format.get_bytes_per_sector(cylinder, head)

    def flush(self) -> None:
        """
        Flushes any buffered writes in the underlying driver to the disk medium.

        Raises:
            IOError: If the flush operation fails at the driver level.
        """
        if hasattr(self.driver, "flush"):
            self.logger.debug("Flushing disk")
            try:
                self.driver.flush()
            except Exception as e:
                self.logger.error(f"Disk flush failed: {e}", exc_info=True)
                raise OSError("Disk flush failed") from e

    def read_sector(
        self, cylinder: int, head: int, sector: int, *, strict: bool = False
    ) -> bytes:
        """
        Reads a single sector from the disk at the given CHS address.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            sector: The logical sector index (0-based, sequential within track).

        Returns:
            A bytes object containing the sector data.

        Raises:
            ValueError: If the disk geometry has not been set.
            IOError: If the read operation fails at the driver level.
        """
        if not self.physical_format:
            raise ValueError("Disk geometry not set")

        self.physical_format.validate_chs(cylinder, head, sector)
        self.logger.debug(f"Reading sector C:{cylinder} H:{head} LS:{sector}")

        try:
            bytes_per_sector = self._sector_size(cylinder, head, sector)

            physical_head = self._driver_head(head)

            data = self.driver.read_sector(cylinder, physical_head, sector)

            if strict and len(data) != bytes_per_sector:
                raise OSError("Sector length differs from the recorded geometry")
            if len(data) != bytes_per_sector:
                self.logger.warning(
                    "Driver returned %d bytes for C:%d H:%d LS:%d, expected %d; "
                    "padding/truncating",
                    len(data),
                    cylinder,
                    head,
                    sector,
                    bytes_per_sector,
                )
                if len(data) < bytes_per_sector:
                    data += bytes(bytes_per_sector - len(data))
                else:
                    data = data[:bytes_per_sector]
            return data
        except Exception as e:
            self.logger.error(
                f"Failed to read sector C:{cylinder} H:{head} LS:{sector}: {e}",
                exc_info=True,
            )
            raise OSError(
                f"Failed to read sector C:{cylinder} H:{head} LS:{sector}"
            ) from e

    def read_sectors(
        self, start_cylinder: int, start_head: int, start_sector: int, num_sectors: int
    ) -> bytes:
        """
        Reads a contiguous sequence of sectors from the disk.

        Args:
            start_cylinder: The starting cylinder number.
            start_head: The starting head number.
            start_sector: The starting logical sector index (0-based).
            num_sectors: The total number of sectors to read.

        Returns:
            A bytes object containing the combined data from all read sectors.

        Raises:
            ValueError: If the disk geometry has not been set.
        """
        if not self.physical_format:
            raise ValueError("Disk geometry not set")
        if num_sectors <= 0:
            return b""

        self.logger.debug(
            f"Reading {num_sectors} sectors starting at C:{start_cylinder} "
            f"H:{start_head} S:{start_sector}"
        )
        result = bytearray()
        cylinder, head, sector = start_cylinder, start_head, start_sector

        for _ in range(num_sectors):
            result.extend(self.read_sector(cylinder, head, sector))

            sector += 1
            if sector >= self.physical_format.get_sectors_per_track(cylinder, head):
                sector = 0
                head += 1
                if head >= self.physical_format.heads:
                    head = 0
                    cylinder += 1
        return bytes(result)

    def set_geometry(self, geometry: PhysicalFormat) -> None:
        """
        Sets the physical geometry for the disk and notifies the driver.

        Args:
            geometry: A PhysicalFormat object describing the disk's layout.

        Raises:
            TypeError: If the provided geometry is not a PhysicalFormat object.
        """
        if not isinstance(geometry, PhysicalFormat):
            raise TypeError("geometry must be a PhysicalFormat object")

        self.physical_format = geometry
        self.logger.info(
            f"Disk geometry set: default bytes_per_sector={geometry.bytes_per_sector}"
        )

        if hasattr(self.driver, "set_physical_format"):
            try:
                self.driver.set_physical_format(geometry)
                self.logger.debug("Physical format applied to driver")
            except Exception as e:
                self.logger.error(
                    f"Failed to set physical format on driver: {e}", exc_info=True
                )
                raise

    def write_sector(self, cylinder: int, head: int, sector: int, data: bytes) -> None:
        """
        Writes a single sector to the disk at the given CHS address.

        Args:
            cylinder: The cylinder number.
            head: The head number.
            sector: The logical sector index (0-based, sequential within track).
            data: The byte data to write. Must match the sector size.

        Raises:
            ValueError: If the data size does not match the sector size or if
                disk geometry is not set.
            IOError: If the write operation fails at the driver level.
        """
        if not self.physical_format:
            raise ValueError("Disk geometry not set")

        self.physical_format.validate_chs(cylinder, head, sector)

        bytes_per_sector = self._sector_size(cylinder, head, sector)

        if len(data) != bytes_per_sector:
            raise ValueError(f"Data size {len(data)} != sector size {bytes_per_sector}")

        self.logger.debug(f"Writing sector C:{cylinder} H:{head} LS:{sector}")
        try:
            physical_head = self._driver_head(head)

            self.driver.write_sector(cylinder, physical_head, sector, data)
        except Exception as e:
            self.logger.error(
                f"Failed to write sector C:{cylinder} H:{head} LS:{sector}: {e}",
                exc_info=True,
            )
            raise OSError(
                f"Failed to write sector C:{cylinder} H:{head} LS:{sector}"
            ) from e

    def write_sectors(
        self, start_cylinder: int, start_head: int, start_sector: int, data: bytes
    ) -> None:
        """
        Writes a contiguous sequence of sectors to the disk.

        Args:
            start_cylinder: The starting cylinder number.
            start_head: The starting head number.
            start_sector: The starting logical sector index (0-based).
            data: The byte data to write, split by each sector's recorded or
                track-defined size. A short final sector is padded with zeros.

        Raises:
            ValueError: If the disk geometry has not been set.
        """
        if not self.physical_format:
            raise ValueError("Disk geometry not set")
        if not data:
            return

        self.logger.debug(
            f"Writing data of size {len(data)} starting at C:{start_cylinder} "
            f"H:{start_head} S:{start_sector}"
        )
        cylinder, head, sector = start_cylinder, start_head, start_sector
        data_pos = 0

        while data_pos < len(data):
            bytes_per_sector = self._sector_size(cylinder, head, sector)

            chunk = data[data_pos : data_pos + bytes_per_sector]
            if len(chunk) < bytes_per_sector:
                chunk += bytes(bytes_per_sector - len(chunk))

            self.write_sector(cylinder, head, sector, chunk)
            data_pos += bytes_per_sector

            sector += 1
            if sector >= self.physical_format.get_sectors_per_track(cylinder, head):
                sector = 0
                head += 1
                if head >= self.physical_format.heads:
                    head = 0
                    cylinder += 1
