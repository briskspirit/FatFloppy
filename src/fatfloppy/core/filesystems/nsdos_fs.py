"""North Star DOS. See System Software Manual Rev. 2.1, Appendix A,
and the July 1980 addendum correcting lengths from blocks to sectors.
"""

from dataclasses import dataclass
from struct import Struct
from typing import Optional

from ..format_profile import FormatProfile
from ..northstar import NSI_SIZES, has_cpm_marker, is_northstar, northstar_geometry
from ..northstar_mount import is_northstar_drive
from ..ownership import FileSpan
from ._flat import Catalog, FlatFile, FlatFilesystem, catalog_name

_ENTRY = Struct("<8sHHB3s")
_TYPES = {0: "FILE", 1: "GO", 2: "BASIC", 3: "DATA", 5: "EDIT", 8: "XEK"}
_DIRECTORY = 4
_CPM_BOOT = b"CPM     " + bytes.fromhex("04 00 10 00 81 00 40")
_KEEP_ADDRESS = "Keep {name} at its current address to preserve the reserved boot area"


@dataclass(frozen=True)
class NSDOSConfig:
    size: int


@dataclass
class _NorthStarCatalog(Catalog):
    directory: bytes
    offsets: dict[str, int]
    vacant: Optional[int]
    labels: list[str]
    blocked: Optional[str]
    fixed_name: Optional[str]


class NorthStarDOSFilesystem(FlatFilesystem):
    filesystem_type = "NSDOS"
    title = "North Star DOS"
    config_class = NSDOSConfig

    @classmethod
    def get_format_definitions(cls) -> dict[str, FormatProfile]:
        profiles = {}
        for size, density in zip(NSI_SIZES, ("SSSD", "SSDD", "DSDD")):
            name = f"nsdos_5.25_{density.lower()}"
            profiles[name] = FormatProfile(
                name=name,
                media_sizes=("5.25",),
                description=f'5.25" North Star DOS {density}',
                physical_format=northstar_geometry(size),
                filesystem_config=NSDOSConfig(size),
            )
        return profiles

    def get_specific_config(self) -> NSDOSConfig:
        return NSDOSConfig(self.disk.physical_format.total_bytes)

    def _parse(self) -> _NorthStarCatalog:
        geometry = self.disk.physical_format
        driver = self.disk.driver
        if (
            not is_northstar(geometry)
            or (driver.driver_type != "IMG" and not is_northstar_drive(driver))
            or len(driver.image_data) != geometry.total_bytes
            or (self.config and self.config != self.get_specific_config())
        ):
            raise ValueError("Expected a complete North Star sector image")

        bps = geometry.bytes_per_sector
        total = geometry.total_bytes // bps
        directory = b"".join(
            self.disk.read_sector(0, 0, i, strict=True) for i in range(_DIRECTORY)
        )
        if has_cpm_marker(directory):
            raise ValueError("North Star CP/M compatibility catalog")
        files = {}
        labels = []
        offsets = {}
        vacant = None
        boot_alias = False
        control_name = False
        sectors = ["directory"] * _DIRECTORY + ["free"] * (total - _DIRECTORY)
        shared = set()
        for offset in range(0, len(directory), _ENTRY.size):
            raw_name, start, count, kind, extra = _ENTRY.unpack_from(directory, offset)
            if raw_name == b" " * 8:
                # The unused tail of a deleted entry may still contain addresses.
                if vacant is None:
                    vacant = offset
                continue
            name = catalog_name(raw_name)
            if any(byte < 32 or byte == 127 for byte in raw_name):
                control_name = True
            if (
                raw_name == bytes(8)
                or " " in name
                or "," in name
                or start + count > total
                or bool(kind & 128) != (bps == 512)
            ):
                raise ValueError("Invalid North Star directory entry")

            if not count or start < _DIRECTORY:
                # Release labels, annotations and aliases for sectors 0–3
                # (including <*> on 5.2) don't consume additional space.
                if count and start + count > _DIRECTORY:
                    raise ValueError("North Star file overlaps its directory")
                labels.append(name)
                boot_alias |= start == _DIRECTORY
                continue
            if name in files:
                raise ValueError("Duplicate North Star filename")
            offsets[name] = offset

            file_type = kind & 127
            attr = _TYPES.get(file_type, f"Type {file_type}")
            if file_type == 1:
                attr += f" {int.from_bytes(extra[:2], 'little'):04X}H"
            # A BASIC program may carry a used-block hint in extra[0].
            # Many originals leave it blank or stale. Preserve every sector.
            spans = []
            for position in range(count):
                lba = start + position
                if sectors[lba] == "file":
                    shared.add(lba)
                sectors[lba] = "file"
                spans.append(FileSpan(lba, 0, bps, position * bps))
            files[name] = FlatFile(name, attr, tuple(spans))

        # A blank directory alone is indistinguishable from padding.
        # Several CP/M boot disks also carry labels without any NS-DOS files.
        if not files:
            raise ValueError("No North Star DOS data extents")
        if list(files) == ["CPM"] and directory.startswith(_CPM_BOOT):
            # Lifeboat 1.45 has a boot alias but no reliable FORMAT marker.
            raise ValueError("North Star CP/M boot alias")
        details = {"Directory": "Sectors 0–3"}
        blocked = None
        if labels:
            details["Labels / aliases"] = " ".join(labels)
        if "PASNS:" in labels or "TSS/C" in labels or directory.startswith(_CPM_BOOT):
            # Compatibility directories can omit operating system data entirely.
            blocked = "North Star compatibility directory with unverified allocations"
        elif (
            control_name
            or len(labels) != len(set(labels))
            or files.keys() & set(labels)
        ):
            blocked = "Ambiguous North Star directory names"
        elif shared:
            details["Shared sectors"] = str(len(shared))
            blocked = "North Star files share sectors"
        # Some disks retain a loader at address 4 without a DOS entry.
        # Avoid mistaking the remnants of an ordinary deleted file for DOS.
        fixed_name = None
        if self._has_loader() or (
            boot_alias and len(set(driver.image_data[4 * bps : 5 * bps])) > 1
        ):
            # Only the first file's start tells us where the boot area ends.
            # Moving it would silently expand the reservation on reopen, even
            # when a label points to data currently covered by a file at 4.
            first = min(files.values(), key=lambda f: f.spans[0].lba)
            fixed_name = first.name
            start = first.spans[0].lba
            if start > _DIRECTORY:
                sectors[_DIRECTORY:start] = ["system"] * (start - _DIRECTORY)
                details["Reserved data"] = f"Sectors 4–{start - 1}"
        if geometry.cylinders == 70:
            details["Side 2"] = "Tracks 35–69, cylinders 34–0"
        return _NorthStarCatalog(
            files,
            sectors,
            details,
            directory,
            offsets,
            vacant,
            labels,
            blocked,
            fixed_name,
        )

    @property
    def write_block_reason(self) -> Optional[str]:
        return self.catalog.blocked

    def _has_loader(self) -> bool:
        # The 8080 JMP table in the first DOS sector also identifies renamed
        # system files. Single-density split loaders have a four-Y prefix.
        bps = self.allocation_unit_size
        header = self.disk.driver.image_data[4 * bps : 4 * bps + 32]
        jump = 4 if bps == 256 else 10
        return header[jump : jump + 12 : 3] == b"\xc3" * 4 or header.startswith(
            b"YYYY\x2a\x37"
        )

    def file_write_block_reason(self, path: str) -> Optional[str]:
        name = self.display_name(path)
        file = self.catalog.files.get(name)
        if file:
            start = file.spans[0].lba
            # BOOT + DOSAB is a split loader on some single-density originals.
            if (
                start == 4
                and (
                    self._has_loader()
                    or name.upper() in ("BOOT", "DOS", "DOS4")
                    or name.upper().endswith(".DOS")
                )
            ) or (start == 5 and name == "DOSAB"):
                return "North Star bootstrap files are protected"
        return None

    def delete_block_reason(self, paths: list[str]) -> Optional[str]:
        """Check a whole selection before the first individual deletion."""
        if self.write_block_reason:
            return self.write_block_reason
        names = set()
        for path in paths:
            reason = self.file_write_block_reason(path)
            if reason:
                return reason
            name = self.display_name(path)
            if name not in self.catalog.files:
                return f"North Star file {name} was not found"
            if name == self.catalog.fixed_name:
                return _KEEP_ADDRESS.format(name=name)
            names.add(name)
        if names == self.catalog.files.keys():
            return (
                "Keep at least one file so the disk can be identified as North Star DOS"
            )
        return None

    def name_hint(self) -> str:
        return "1–8 printable ASCII characters except spaces and commas"

    def validate_new_name(self, name: str) -> bytes:
        if not 1 <= len(name) <= 8 or any(
            not "!" <= c <= "~" or c == "," for c in name
        ):
            raise ValueError(f"North Star names require {self.name_hint()}")
        if name in self.catalog.labels:
            raise FileExistsError(f"{name} is a North Star label or directory alias")
        return name.encode("ascii").ljust(8, b" ")

    def _editable(self, path: str) -> str:
        if not getattr(self, "_staged_image_write", False):
            raise PermissionError("North Star writes require a staged image edit")
        reason = self.write_block_reason or self.file_write_block_reason(path)
        if reason:
            raise PermissionError(reason)
        if not self.disk.driver.image_data.startswith(self.catalog.directory):
            raise OSError("North Star directory changed during editing")
        return self.display_name(path)

    def _allocate(self, name: str, count: int) -> int:
        """Keep the old address, then try DOS CR's append rule, then a gap."""
        sectors = self.catalog.sectors.copy()
        append = len(sectors) - sectors[::-1].index("file")
        old = self.catalog.files.get(name)
        if old:
            start = old.spans[0].lba
            for span in old.spans:
                sectors[span.lba] = "free"
            if sectors[start : start + count].count("free") == count:
                return start
            if name == self.catalog.fixed_name:
                raise PermissionError(_KEEP_ADDRESS.format(name=name))
        if append + count <= len(sectors):
            return append
        run = 0
        for lba, kind in enumerate(sectors):
            run = run + 1 if kind == "free" else 0
            if run == count:
                return lba + 1 - count
        raise OSError(f"North Star DOS needs {count} contiguous free sectors")

    def _store(
        self, offset: int, entry: bytes, start: int = 0, data: bytes = b""
    ) -> None:
        """Update just one directory slot and its new extent in the staged image."""
        bps = self.allocation_unit_size
        driver = self.disk.driver
        expected = bytearray(driver.image_data)
        if data:
            payload = data + bytes(-len(data) % bps)
            expected[start * bps : start * bps + len(payload)] = payload
            self.disk.write_sectors(
                *self.disk.physical_format.lba_to_chs(start), payload
            )
        if entry != self.catalog.directory[offset : offset + _ENTRY.size]:
            expected[offset : offset + _ENTRY.size] = entry
            sector = offset // bps
            self.disk.write_sector(
                0, 0, sector, bytes(expected[sector * bps : (sector + 1) * bps])
            )
        if driver.image_data != expected:
            raise OSError("North Star image did not match the planned edit")
        del self.catalog
        if self.write_block_reason:
            raise OSError(self.write_block_reason)

    def write_file(self, path: str, data: bytes) -> None:
        name = self._editable(path)
        if not data:
            raise ValueError("North Star DOS requires at least one byte of file data")
        bps = self.allocation_unit_size
        count = (len(data) + bps - 1) // bps
        offset = self.catalog.offsets.get(name)
        if offset is None:
            raw_name = self.validate_new_name(name)
            offset = self.catalog.vacant
            if offset is None:
                raise OSError("North Star directory is full")
            kind = 128 if bps == 512 else 0
            extra = b"   "
        else:
            raw_name, _, old_count, kind, extra = _ENTRY.unpack_from(
                self.catalog.directory, offset
            )
            if kind & 127 == 2 and len(data) != old_count * bps:
                raise ValueError(
                    f"Replace a BASIC program with exactly {old_count * bps} bytes "
                    "to preserve its used-block field"
                )
            if kind & 127 == 1 and count > old_count:
                address = int.from_bytes(extra[:2], "little")
                if address + count * bps > 65536:
                    raise ValueError("GO program exceeds the 16-bit load range")
        start = self._allocate(name, count)
        self._store(
            offset, _ENTRY.pack(raw_name, start, count, kind, extra), start, data
        )

    def delete(self, path: str) -> None:
        name = self._editable(path)
        if name not in self.catalog.files:
            raise FileNotFoundError(path)
        reason = self.delete_block_reason([path])
        if reason:
            raise PermissionError(reason)
        self._store(self.catalog.offsets[name], b" " * _ENTRY.size)
