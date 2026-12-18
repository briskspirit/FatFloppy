"""MITS Altair DOS and Disk BASIC on 137-byte hard-sector images.

See Altair DOS User's Manual, Appendix B, and BASIC 4.1, Appendix H,
with the Mini-Disk layout addendum. File links and allocation markers
live *outside* the 128 decoded bytes, so flat 128-byte dumps won't do.
"""

from dataclasses import dataclass
from functools import cached_property
from typing import Optional

from ..format_profile import FormatProfile
from ..ownership import FileSpan
from ..physical_format import PhysicalFormat, TrackFormat
from ._flat import Catalog, FlatFile, FlatFilesystem, catalog_name


@dataclass(frozen=True)
class AltairConfig:
    tracks: int


@dataclass
class AltairCatalog(Catalog):
    slots: bytes
    positions: dict[str, int]
    groups: dict[str, list[tuple[int, int]]]
    free_groups: list[tuple[int, int]]


class AltairFilesystem(FlatFilesystem):
    filesystem_type = "ALTAIR"
    config_class = AltairConfig
    title = "Altair DOS / Disk BASIC"

    @classmethod
    def get_format_definitions(cls) -> dict[str, FormatProfile]:
        profiles = {}
        for tracks, spt, size in [(77, 32, "8"), (35, 16, "5.25")]:
            name = f"altair_{size}_dos_basic"
            profiles[name] = FormatProfile(
                name=name,
                media_sizes=(size,),
                description=f'{size}" MITS Altair DOS / Disk BASIC',
                physical_format=PhysicalFormat(
                    tracks,
                    1,
                    360,
                    False,
                    128,
                    [
                        TrackFormat(
                            0,
                            tracks - 1,
                            0,
                            0,
                            spt,
                            "FM",
                            250,
                            bytes_per_sector=128,
                            id_start=0,
                            iam_present=False,
                        )
                    ],
                    read_only_image="MITS_DSK",
                ),
                filesystem_config=AltairConfig(tracks),
            )
        return profiles

    def get_specific_config(self) -> AltairConfig:
        return AltairConfig(self.disk.physical_format.cylinders)

    def _slot(self, logical: int) -> int:
        # The disk map stays in physical order. Every pointer is logical.
        return logical if self.mini else (logical * 17) % 32

    def _lba(self, track: int, logical: int) -> int:
        return track * self.spt + self._slot(logical)

    def _frame(self, track: int, logical: int) -> bytes:
        from ..drivers.mits_dsk import valid_native_data_frame

        frame = self.disk.driver.read_frame(track, self._slot(logical))
        if not valid_native_data_frame(frame, track, logical):
            raise ValueError(f"Invalid frame at track {track}, sector {logical}")
        return frame

    def _parse(self) -> AltairCatalog:
        geometry = self.disk.physical_format
        if not geometry or not getattr(self.disk.driver, "native_framing", False):
            raise ValueError("Native Altair files require complete MITS frames")
        self.mini = geometry.cylinders == 35
        self.spt = 16 if self.mini else 32
        self.directory = 34 if self.mini else 70
        self.boot = self.disk.driver.system_tracks
        if (
            geometry.cylinders not in (35, 77)
            or geometry.heads != 1
            or geometry.bytes_per_sector != 128
            or (self.config and self.config != self.get_specific_config())
            or any(
                t.sectors_per_track != self.spt
                or t.sector_translation_table
                != list(range(t.id_start, t.id_start + self.spt))
                for t in geometry.track_formats
            )
        ):
            raise ValueError("Unexpected native Altair geometry")

        # Validate directory framing even for an empty disk. Ignore slot
        # contents beyond FF and unused bytes, which frequently contain junk.
        slots = bytearray()
        for logical in range(self.spt):
            frame = self._frame(self.directory, logical)
            if frame[2]:
                raise ValueError("File sector on the directory track")
            slots.extend(frame[7:135])

        sectors = ["damaged"] * (geometry.cylinders * self.spt)
        free_groups = []
        for track in range(geometry.cylinders):
            if track < self.boot or track == self.directory:
                kind = "directory" if track == self.directory else "system"
                sectors[track * self.spt : (track + 1) * self.spt] = [kind] * self.spt
                continue
            # Only the first header in a group determines free space.
            # Keep allocated groups without a verified owner unaccounted.
            for start in range(0, self.spt, 8):
                try:
                    free = self._frame(track, start)[2] == 0
                except ValueError:
                    continue
                if free:
                    free_groups.append((track, start))
                    for s in range(start, start + 8):
                        sectors[self._lba(track, s)] = "free"

        files = {}
        positions = {}
        groups = {}
        for pos in range(0, len(slots), 16):
            slot = slots[pos : pos + 16]
            if slot[0] == 0xFF:
                break
            if not slot[0]:
                continue
            # BASIC 4.1, pp. 52–53: only the first byte is restricted.
            name = catalog_name(slot[:8])
            if name in files or slot[10] not in (2, 4):
                raise ValueError("Invalid Altair directory entry")
            positions[name] = pos
            random = slot[10] == 4
            kind = "RANDOM" if random else "SEQ"
            try:
                spans, groups[name] = self._walk(
                    pos // 16 + 1, slot[8], slot[9], random
                )
            except ValueError as exc:
                files[name] = FlatFile(name, kind, (), str(exc))
                continue
            for span in spans:
                sectors[span.lba] = "index" if span.role == "index" else "file"
            files[name] = FlatFile(name, kind, tuple(spans))
        else:
            raise ValueError("Missing Altair directory terminator")
        return AltairCatalog(
            files,
            sectors,
            {
                "Directory track": str(self.directory),
                "System tracks": str(self.boot),
                "Free groups (1 KiB)": str(sectors.count("free") // 8),
            },
            bytes(slots),
            positions,
            groups,
            free_groups,
        )

    def _walk(
        self, number: int, track: int, sector: int, random: bool
    ) -> tuple[list[FileSpan], list[tuple[int, int]]]:
        """Walk explicit links, cross-checking both index sectors on random files."""
        spans = []
        visited = set()
        groups = []
        index = bytearray()
        count = 0
        size = 0
        while True:
            if (
                not self.boot <= track < self.disk.physical_format.cylinders
                or track == self.directory
                or sector >= self.spt
            ):
                raise ValueError(f"Invalid link to track {track}, sector {sector}")
            lba = self._lba(track, sector)
            if lba in visited:
                raise ValueError(f"Repeated sector at track {track}, sector {sector}")
            # Sequential files may skip a sector. Random records are
            # addressed directly by the group index plus a three-bit offset.
            if random and sector % 8 != len(visited) % 8:
                raise ValueError("Random record order disagrees with the index")
            group = (track, sector - sector % 8)
            if not groups or groups[-1] != group:
                if sector % 8:
                    raise ValueError("Link into the middle of an allocation group")
                groups.append(group)
            frame = self._frame(track, sector)
            if frame[2] != number:
                raise ValueError(f"Wrong owner at track {track}, sector {sector}")
            length = frame[3]
            if random and len(visited) < 2:
                if not visited:
                    count = length
                elif length != count:
                    raise ValueError("Inconsistent random file index lengths")
                index.extend(frame[7:135])
                spans.append(FileSpan(lba, 0, 128, None, "index"))
            else:
                if length > 128 or (random and length != 128):
                    raise ValueError(
                        f"Invalid byte count at track {track}, sector {sector}"
                    )
                if length:
                    spans.append(FileSpan(lba, 0, length, size))
                    size += length
                if length < 128:
                    spans.append(FileSpan(lba, length, 128 - length, None, "slack"))
            visited.add(lba)
            track, sector = frame[5:7]
            if not (track or sector):
                break
        if random:
            base = 0 if self.mini else 6
            expected = [(base + (v & 63), (v >> 6) * 8) for v in index[:count]]
            if len(visited) != 8 * count or groups != expected:
                raise ValueError("Random file index disagrees with sector links")
        # Unused sectors in an allocated group can contain older file data.
        # They belong on the map but never in extraction or file searches.
        for track, start in groups:
            for sector in range(start, start + 8):
                lba = self._lba(track, sector)
                if lba not in visited:
                    spans.append(FileSpan(lba, 0, 128, None, "slack"))
        return spans, groups

    @cached_property
    def write_block_reason(self) -> Optional[str]:
        if not self.check():
            return "Damaged files or unaccounted Altair allocation groups"
        return self.disk.driver.native_frame_error()

    def name_hint(self) -> str:
        return "1–8 printable ASCII characters, case-sensitive, no trailing spaces"

    def validate_new_name(self, name: str) -> bytes:
        if (
            not 1 <= len(name) <= 8
            or not name.isascii()
            or not name.isprintable()
            or name.endswith(" ")
        ):
            raise ValueError(f"Altair names require {self.name_hint()}")
        return name.encode("ascii").ljust(8, b" ")

    @staticmethod
    def _claim_slot(slots: bytearray) -> int:
        # Reuse deleted entries without changing any existing file numbers.
        # The last slot must remain available for the FF terminator.
        for pos in range(0, len(slots) - 16, 16):
            if slots[pos] == 0:
                return pos
            if slots[pos] == 0xFF:
                slots[pos + 16] = 0xFF
                return pos
        raise OSError("Altair directory is full")

    def write_file(self, path: str, data: bytes) -> None:
        self._edit(path, data, deleting=False)

    def delete(self, path: str) -> None:
        self._edit(path, b"", deleting=True)

    def _edit(self, path: str, data: bytes, *, deleting: bool) -> None:
        if not getattr(self, "_staged_image_write", False):
            raise PermissionError("Altair writes require a staged image operation")
        if self.write_block_reason:
            raise PermissionError(self.write_block_reason)
        cat = self.catalog
        name = self.display_name(path)
        entry = cat.files.get(name)
        slots = bytearray(cat.slots)
        changes = {}
        existing = cat.groups.get(name, [])
        if entry:
            pos = cat.positions[name]
        elif deleting:
            raise FileNotFoundError(path)
        else:
            field = self.validate_new_name(name)
            pos = self._claim_slot(slots)
            slots[pos : pos + 8] = field
            slots[pos + 10] = 2

        if deleting:
            slots[pos] = 0
            released = existing
        elif entry and entry.size == len(data):
            self._replace_data_spans(entry, data, changes)
            released = []
        elif entry and entry.kind == "RANDOM":
            raise ValueError("Altair random files require an exact-size replacement")
        else:
            # Prefer the existing chain, then high tracks (71–76 on 8" disks
            # are sequential-only). Even an empty file owns one group.
            needed = max(1, (len(data) + 1023) // 1024)
            groups = (existing + cat.free_groups[::-1])[:needed]
            if len(groups) != needed:
                raise OSError("Not enough free Altair allocation groups")
            # Mini-Disk 0/0 is addressable from a directory entry only.
            # As a sector link it would terminate the chain.
            if (0, 0) in groups:
                groups.remove((0, 0))
                groups.insert(0, (0, 0))
            slots[pos + 8 : pos + 10] = bytes(groups[0])
            released = existing[needed:]
            self._write_sequential(pos // 16 + 1, groups, data, changes)

        # Retain the contents of released groups, including the old links.
        for group in released:
            frame = bytearray(self._frame(*group))
            frame[2] = 0
            changes[group] = frame
        for offset in range(0, len(slots), 128):
            block = slots[offset : offset + 128]
            if block != cat.slots[offset : offset + 128]:
                sector = offset // 128
                frame = bytearray(self._frame(self.directory, sector))
                frame[7:135] = block
                changes[self.directory, sector] = frame
        self.disk.driver.update_native_frames(self, changes)
        self.__dict__.pop("catalog", None)
        self.__dict__.pop("write_block_reason", None)
        if (
            self.write_block_reason
            or (name in self.catalog.files) == deleting
            or (not deleting and self.read_file(path) != data)
        ):
            raise OSError("Altair file verification failed")

    def _replace_data_spans(
        self, entry: FlatFile, data: bytes, changes: dict[tuple[int, int], bytearray]
    ) -> None:
        """Keep short records, skipped sectors and random indexes in place."""
        for span in entry.spans:
            if span.role != "data":
                continue
            track, physical = divmod(span.lba, self.spt)
            logical = self._slot(physical)  # The permutation is its own inverse.
            frame = bytearray(self._frame(track, logical))
            start = span.file_offset
            offset = 7 + span.sector_offset
            frame[offset : offset + span.length] = data[start : start + span.length]
            changes[track, logical] = frame

    def _write_sequential(
        self,
        number: int,
        groups: list[tuple[int, int]],
        data: bytes,
        changes: dict[tuple[int, int], bytearray],
    ) -> None:
        """Write full 128-byte records and one exact final count, including zero."""
        chain = [(t, s + i) for t, s in groups for i in range(8)]
        count = max(1, (len(data) + 127) // 128)
        for i, address in enumerate(chain[:count]):
            frame = bytearray(self._frame(*address))
            chunk = data[i * 128 : (i + 1) * 128]
            frame[2] = number
            frame[3] = len(chunk)
            frame[5:7] = bytes(chain[i + 1]) if i + 1 < count else b"\0\0"
            frame[7 : 7 + len(chunk)] = chunk
            changes[address] = frame
