"""Shared catalog operations for single-directory, sector-addressed volumes."""

from abc import abstractmethod
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Optional

from ..ownership import FileSpan
from .fs_base import FileInfo, Filesystem


def catalog_name(field: bytes) -> str:
    """Display a space-padded eight-byte name without losing its identity.

    Use delimiters outside ASCII so no literal printable name can collide
    with an escaped byte. An all-space Altair slot can be a live file.
    """
    raw = field.rstrip(b" ")
    if not raw:
        return "‹20›"
    return "".join(chr(b) if 32 <= b < 127 else f"‹{b:02X}›" for b in raw)


@dataclass(frozen=True)
class FlatFile:
    name: str
    kind: str
    spans: tuple[FileSpan, ...]
    error: Optional[str] = None

    @property
    def size(self) -> int:
        return sum(span.length for span in self.spans if span.role == "data")


@dataclass
class Catalog:
    files: dict[str, FlatFile]
    sectors: list[str]
    details: dict[str, str]


class FlatFilesystem(Filesystem):
    """Use the same byte ranges for reads, search, extraction and the map."""

    @property
    def write_block_reason(self) -> Optional[str]:
        return f"{self.title} is read-only"

    @property
    def read_only(self) -> bool:
        return bool(self.write_block_reason)

    validity_threshold = 90
    title: str

    @abstractmethod
    def _parse(self) -> Catalog:
        """Validate the volume and return a bounded snapshot of its catalog."""

    @cached_property
    def catalog(self) -> Catalog:
        return self._parse()

    def get_validity_score(self) -> int:
        try:
            _ = self.catalog
        except (ValueError, OSError) as exc:
            self.logger.debug("Rejected %s: %s", self.title, exc)
            return 0
        return 100

    @classmethod
    def configs_match(cls, config1: Any, config2: Any) -> bool:
        return isinstance(config1, cls.config_class) and config1 == config2

    def get_specific_config(self):
        return self.config or self.config_class()

    def display_name(self, path: str) -> str:
        """Only the leading root separator lies outside the catalog name."""
        return path.removeprefix("/")

    def _lookup(self, path: str) -> FlatFile:
        name = self.display_name(path)
        if not name:
            raise IsADirectoryError(path)
        files = self.catalog.files
        if name in files:
            return files[name]
        matches = [f for f in files.values() if f.name.casefold() == name.casefold()]
        if len(matches) != 1:
            raise FileNotFoundError(path)
        return matches[0]

    def list_directory(self, path: str) -> list[FileInfo]:
        if path not in ("", "/"):
            raise NotADirectoryError(path)
        return [
            FileInfo(
                name=f.name,
                size=f.size,
                is_dir=False,
                datetime=None,
                attributes=f.kind + (" DMG" if f.error else ""),
                starting_cluster=f.spans[0].lba if f.spans else 0,
                path="/" + f.name,
            )
            for f in self.catalog.files.values()
        ]

    def iter_file_spans(self, path: str) -> Iterator[FileSpan]:
        entry = self._lookup(path)
        if entry.error:
            raise OSError(f"{entry.name}: {entry.error}")
        return iter(entry.spans)

    def read_file(self, path: str) -> bytes:
        result = bytearray()
        for span in self.iter_file_spans(path):
            if span.role == "data":
                sector = self.disk.inspect_sector(span.lba)
                if sector.data is None:
                    raise OSError(f"Unreadable sector {span.lba}")
                result.extend(
                    sector.data[span.sector_offset : span.sector_offset + span.length]
                )
        return bytes(result)

    def read_file_raw(self, path: str) -> bytes:
        # Preserve the precise reason a chain failed in the viewer and extractor.
        return self.read_file(path)

    @property
    def allocation_unit_size(self) -> int:
        return self.disk.physical_format.bytes_per_sector

    def get_free_space(self) -> tuple[int, int]:
        sectors = self.catalog.sectors
        unit = self.allocation_unit_size
        return sectors.count("free") * unit, len(sectors) * unit

    def get_allocated_units(self) -> list[int]:
        return [i for i, kind in enumerate(self.catalog.sectors) if kind != "free"]

    def get_file_allocation_units(self, path: str) -> list[int]:
        return list(dict.fromkeys(s.lba for s in self.iter_file_spans(path)))

    def get_file_map_units(self, path: str) -> tuple[list[int], list[int]]:
        units = self.get_file_allocation_units(path)
        index = {s.lba for s in self.iter_file_spans(path) if s.role == "index"}
        return [i for i in units if i not in index], sorted(index)

    def get_disk_map_layout(self) -> dict[str, Any]:
        sectors = self.catalog.sectors
        colors = {
            "system": "#888888",
            "directory": "#4444CC",
            "index": "#9570B8",
            "file": "#44AA44",
            "free": "#DDDDDD",
            "damaged": "#CC4444",
        }
        names = {"file": "File data", "damaged": "Damaged or unaccounted"}
        return {
            "legend": [
                (names.get(k, k.title()), v) for k, v in colors.items() if k in sectors
            ],
            "get_sector_type": lambda i: (
                sectors[i] if 0 <= i < len(sectors) else "free"
            ),
            "allocation_unit_size_sectors": 1,
            "first_data_sector": 0,
            "type_color_map": colors,
            "control_label": "Selected index" if "index" in sectors else None,
        }

    def check(self) -> bool:
        try:
            return "damaged" not in self.catalog.sectors and not any(
                f.error for f in self.catalog.files.values()
            )
        except (ValueError, OSError):
            return False

    def get_display_info(self) -> dict[str, str]:
        cat = self.catalog
        info = {
            "Filesystem": self.title,
            **cat.details,
            "Files": str(len(cat.files)),
            "Read-Only": "yes" if self.read_only else "no",
        }
        damaged = [f for f in cat.files.values() if f.error]
        if damaged:
            first = damaged[0]
            info["File damage"] = f"{first.name}: {first.error}"
            if len(damaged) > 1:
                info["File damage"] += f" (+{len(damaged) - 1} more)"
        if "damaged" in cat.sectors:
            info["Unverified sectors"] = str(cat.sectors.count("damaged"))
        return info

    def validate_new_name(self, _name: str) -> bytes:
        """Check the native name policy and return its padded catalog field."""
        raise PermissionError(f"{self.title} is read-only")

    def resolve_import_path(self, parent: str, name: str) -> str:
        # The slash in a name such as CHESS/SD is part of one catalog key.
        # Never apply host path normalization or the reader's case fallback.
        if parent not in ("", "/"):
            raise NotADirectoryError(parent)
        if name in self.catalog.files:
            raise FileExistsError(f"{name} already exists")
        self.validate_new_name(name)
        return "/" + name

    def resolve_save_path(self, path: str) -> str:
        name = self.display_name(path)
        if name in self.catalog.files:
            return "/" + name
        return self.resolve_import_path("/", name)

    def suggest_import_name(
        self, host_name: str, existing_names: Iterable[str], is_dir: bool = False
    ) -> str:
        """Suggest a single eight-byte name, reserving suffix space on collision."""
        if is_dir:
            raise NotADirectoryError(
                f"{self.title} has no folders. Import files instead."
            )
        existing = set(existing_names) | self.catalog.files.keys()
        base = "".join(c if "!" <= c <= "~" and c != "," else "_" for c in host_name)
        if base in ("", ".", ".."):
            base = "FILE"
        for n in range(1000):
            suffix = f"~{n}" if n else ""
            candidate = base[: 8 - len(suffix)] + suffix
            if candidate in existing:
                continue
            try:
                self.validate_new_name(candidate)
            except FileExistsError:
                continue  # A volume label or a reserved directory alias.
            except ValueError:
                base = "FILE"
                continue
            return candidate
        raise ValueError(f"Cannot generate a unique name for {host_name!r}")

    def name_hint(self) -> str:
        return "read-only volume"

    def write_file(self, _path: str, _data: bytes) -> None:
        raise OSError(f"{self.title} is read-only")

    def delete(self, _path: str) -> None:
        raise OSError(f"{self.title} is read-only")

    def delete_recursive(self, path: str) -> bool:
        self.delete(path)
        return True

    def create_directory(self, _path: str) -> None:
        raise NotADirectoryError(f"{self.title} does not support folders")

    def format_fs(self, _profile, volume_label=None) -> None:
        del volume_label
        raise OSError(f"{self.title} formatting is unsupported")
