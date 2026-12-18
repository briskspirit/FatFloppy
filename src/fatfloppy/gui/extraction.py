"""Plan host outputs before publishing any bytes. No Qt objects or callbacks required."""

import os
from dataclasses import dataclass, field
from pathlib import Path

from fatfloppy.core.filesystems.fs_base import default_suggest_host_name
from fatfloppy.core.sectors import DecodedSector
from fatfloppy.core.utils.atomic_io import atomic_write


def _unique_host_name(name: str, used: set[str]) -> str:
    """
    Uniquifies a host filename within a batch.

    Two distinct on-disk names can map to the same host-safe name (e.g.
    "COPY/ALL" and "COPY_ALL" both become "COPY_ALL"), so multi-item
    extraction appends " (2)", " (3)", ... when the name was already produced
    earlier in the same batch (case-insensitively for host portability).


    Args:
        name: The host-safe candidate name.
        used: Names already produced in this batch (updated in place).

    Returns:
        A name unique within the current batch.
    """
    candidate = name
    counter = 2
    used_keys = {value.casefold() for value in used}
    while candidate.casefold() in used_keys:
        candidate = f"{name} ({counter})"
        counter += 1
    used.add(candidate)
    return candidate


def _sanitize_local_name(name: str) -> str:
    """
    Reduces an untrusted on-disk filename to a single safe path component.

    Disk-image filenames are untrusted (CP/M and HDOS names are not validated on
    read, so they can contain '/', '\\' or '..'). Stripping the path and rejecting
    traversal segments prevents an extracted file from escaping the chosen
    directory (audit file_manager.py:698).

    Args:
        name: The raw filename from the disk image.

    Returns:
        A safe, non-empty single path component.
    """
    candidate = name.replace("\\", "/").split("/")[-1].strip()
    if not candidate or candidate in (".", ".."):
        return "_unnamed_"
    return candidate


def _safe_local_join(base_dir: str, name: str) -> str:
    """
    Joins an untrusted on-disk name onto a base directory, safely.

    Args:
        base_dir: The trusted local destination directory.
        name: The untrusted on-disk name.

    Returns:
        The local path string for the sanitized name.

    Raises:
        ValueError: If the resolved path would escape base_dir.
    """
    safe = _sanitize_local_name(name)
    base = Path(base_dir).resolve()
    target = (base / safe).resolve()
    if target != base and base not in target.parents:
        raise ValueError(f"Unsafe extraction path for on-disk name '{name}'")
    return str(Path(base_dir) / safe)


def _source_child_path(directory: str, name: str) -> str:
    """Append an opaque disk entry name without normalizing its identity.

    CBM names can contain slashes and dot segments, including a leading slash.
    Only the root directory separator is special here.
    """
    return (directory if directory == "/" else directory + "/") + name


def _host_extraction_path(
    base_dir: str, name: str, used_names: set[str], filesystem=None
) -> str:
    """Choose a unique host-safe child path and reject symlink escapes."""
    host_name = (
        filesystem.suggest_host_name(name)
        if filesystem is not None
        else default_suggest_host_name(name)
    )
    # Uniquify the final component, even if a filesystem's name policy fails
    # to remove a separator or traversal segment itself.
    local_name = _unique_host_name(_sanitize_local_name(host_name), used_names)
    return _safe_local_join(base_dir, local_name)


@dataclass(frozen=True)
class Output:
    source: str
    path: Path
    directory: bool
    replace: bool = False
    allow_root: bool = False


@dataclass
class Result:
    copied: int = 0
    skipped: int = 0
    partial: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def summary(self):
        counts = (
            f"{self.copied} copied, {len(self.partial)} partial, "
            f"{self.skipped} skipped, {len(self.errors)} failed."
        )
        return "\n".join(
            [
                counts,
                *self.errors,
                *(f"Partial or damaged file: {p}" for p in self.partial),
            ]
        )


class Extraction:
    def __init__(self, controller, before_read=None):
        self.controller = controller
        self.fs = getattr(controller, "filesystem", None)
        self.before_read = before_read

    def save_editor_copy(self, source: str, path: Path, data: bytes) -> None:
        """Publish only to the host path confirmed in the native save dialog."""
        self._save_copy(Output(source, path, False, replace=path.exists()), data)

    def save_sector_copy(self, sector: DecodedSector, path: Path) -> None:
        """Export exactly the inspected payload without accessing the medium again."""
        info, data = sector.info, sector.data
        if data is None or not info.readable:
            raise ValueError(f"No readable data for sector {info.lba}.")
        if info.size <= 0 or len(data) != info.size:
            raise ValueError(
                f"Sector {info.lba} does not contain exactly {info.size} bytes."
            )

        # As for recovered files, keep damaged bytes in a new host file.
        replace = "damaged" not in info.flags and path.exists()
        self._save_copy(
            Output(f"Sector {info.lba}", path, False, replace=replace), data
        )

    def _save_copy(self, output: Output, data: bytes) -> None:
        self._check(output)
        atomic_write(str(output.path), data, replace=output.replace)

    def _check(self, output):
        path = output.path
        source = getattr(getattr(self.controller, "driver", None), "file_path", None)
        if isinstance(source, (str, os.PathLike)):
            image = Path(source)
            if path.resolve() == image.resolve() or (
                path.exists() and image.exists() and path.samefile(image)
            ):
                raise ValueError(f"Cannot replace the open disk image: {path}")
        if path.is_symlink() or (
            path.exists()
            and not (
                (output.replace and path.is_file())
                or (output.allow_root and path.is_dir())
            )
        ):
            raise FileExistsError(
                f"Already exists: {path}. Choose a different destination."
            )

    def _plan(self, output, entries, ancestors=()):
        self._check(output)
        entries.append(output)
        if not output.directory:
            return
        if output.source in ancestors or len(ancestors) >= 128:
            raise ValueError(
                f"Recursive or excessively deep directory: {output.source}"
            )
        listing = getattr(
            self.controller, "list_directory_strict", self.controller.list_directory
        )
        used: set[str] = set()
        for child in listing(output.source):
            name = child["name"]
            if child["is_dir"] and name in (".", ".."):
                continue
            path = _host_extraction_path(str(output.path), name, used, self.fs)
            source = child.get("path") or _source_child_path(output.source, name)
            self._plan(
                Output(source, Path(path), child["is_dir"]),
                entries,
                (*ancestors, output.source),
            )

    def _read(self, source):
        # Obtain recovery status from the same directory entry as the bytes,
        # after any volume attachment. Some formats legitimately strip headers.
        read_with_status = getattr(self.fs, "read_file_with_status", None)
        if read_with_status is not None:
            return read_with_status(source)
        reader = getattr(self.controller, "read_stored_file", self.controller.read_file)
        return reader(source), False

    def run(self, outputs, progress=None):
        result = Result()
        entries = []
        for output in outputs:
            try:
                self._plan(output, entries)
            except Exception as exc:
                result.errors.append(f"{output.source}: {exc}")
        if result.errors:
            result.skipped = len(outputs) - len(result.errors)
            return result
        for index, output in enumerate(entries):
            try:
                if progress:
                    progress(index, len(entries), f"Extracting {output.source}...")
                if output.directory:
                    output.path.mkdir(exist_ok=output.allow_root)
                    continue
                if self.before_read:
                    self.before_read(output.source)
                data, partial = self._read(output.source)
                if data is None:
                    raise OSError("Could not read file data")
                self._check(output)
                if partial and output.path.exists():
                    raise FileExistsError(
                        "Partial or damaged data cannot replace an existing file. "
                        "Choose a new destination to save the recovered bytes."
                    )
                atomic_write(
                    str(output.path), data, replace=output.replace and not partial
                )
                if partial:
                    result.partial.append(output.source)
                else:
                    result.copied += 1
            except Exception as exc:
                result.errors.append(f"{output.source}: {exc}")
        if progress:
            progress(len(entries), len(entries), result.summary())
        return result
