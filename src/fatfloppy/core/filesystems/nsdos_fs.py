"""North Star DOS. See System Software Manual Rev. 2.1, Appendix A,
and the July 1980 addendum correcting lengths from blocks to sectors.
"""

from dataclasses import dataclass
from struct import Struct

from ..format_profile import FormatProfile
from ..northstar import NSI_SIZES, has_cpm_marker, is_northstar, northstar_geometry
from ..ownership import FileSpan
from ._flat import Catalog, FlatFile, ReadOnlyFlatFilesystem

_ENTRY = Struct("<8sHHB3s")
_TYPES = {0: "FILE", 1: "GO", 2: "BASIC", 3: "DATA", 5: "EDIT", 8: "XEK"}
_DIRECTORY = 4


@dataclass(frozen=True)
class NSDOSConfig:
    size: int


class NorthStarDOSFilesystem(ReadOnlyFlatFilesystem):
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
                description=f'5.25" North Star DOS {density} (read-only)',
                physical_format=northstar_geometry(size),
                filesystem_config=NSDOSConfig(size),
            )
        return profiles

    def get_specific_config(self) -> NSDOSConfig:
        return NSDOSConfig(self.disk.physical_format.total_bytes)

    def _parse(self) -> Catalog:
        geometry = self.disk.physical_format
        driver = self.disk.driver
        if (
            not is_northstar(geometry)
            or driver.driver_type != "IMG"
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
        sectors = ["directory"] * _DIRECTORY + ["free"] * (total - _DIRECTORY)
        shared = set()
        for raw_name, start, count, kind, extra in _ENTRY.iter_unpack(directory):
            if raw_name == b" " * 8:
                # The unused tail of a deleted entry may still contain addresses.
                continue
            name = raw_name.rstrip(b" ").decode("ascii")
            if (
                not name.isprintable()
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
                continue
            if name in files:
                raise ValueError("Duplicate North Star filename")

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
        if list(files) == ["CPM"] and directory[:15] == b"CPM     " + bytes.fromhex(
            "04 00 10 00 81 00 40"
        ):
            # Lifeboat 1.45 has a boot alias but no reliable FORMAT marker.
            raise ValueError("North Star CP/M boot alias")
        details = {"Directory": "Sectors 0–3"}
        if labels:
            details["Labels / aliases"] = " ".join(labels)
        if shared:
            details["Shared sectors"] = str(len(shared))
        if geometry.cylinders == 70:
            details["Side 2"] = "Tracks 35–69, cylinders 34–0"
        return Catalog(files, sectors, details)
