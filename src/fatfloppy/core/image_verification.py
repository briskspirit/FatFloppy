"""Independent checks for a converted image before its publication."""

from hashlib import sha256


def inventory(filesystem):
    """Fingerprint every file by operation address, including empty folders."""
    result = {}
    pending = [("/", 0)]
    read = getattr(filesystem, "read_file_raw", filesystem.read_file)
    while pending:
        folder, depth = pending.pop()
        if depth > 128:
            raise OSError(f"Recursive or excessively deep directory at {folder}")
        for entry in filesystem.list_directory_strict(folder):
            if entry.is_dir and entry.name in (".", ".."):
                continue
            address = entry.path or folder.rstrip("/") + "/" + entry.name
            if address in result:
                raise OSError(f"Duplicate address in conversion: {address}")
            if entry.is_dir:
                pending.append((address, depth + 1))
                result[address] = None
            else:
                result[address] = sha256(read(address)).digest()
    return result


def verify_conversion(source, staged, target_type, format_info, expected_digest):
    """Check serialized sectors with the intended geometry, then test a blind reopen."""
    from .controller import DiskController

    check = DiskController()
    try:
        if not check.open_disk(str(staged), target_type, format_info=format_info):
            raise OSError("Cannot reread the serialized sectors")
        geometry = format_info["physical_format"]
        digest = sha256()
        for c in range(geometry.cylinders):
            for h in range(geometry.heads):
                for s in range(geometry.get_sectors_per_track(c, h)):
                    digest.update(check.disk.read_sector(c, h, s, strict=True))
        if digest.digest() != expected_digest:
            raise OSError("Serialized sectors differ from the source")
        if not source.filesystem:
            # A sector-only image may have no detectable filesystem or geometry.
            return
        if (
            not check.open_disk(str(staged))
            or not check.filesystem
            or check.filesystem.filesystem_type != source.filesystem.filesystem_type
            or inventory(check.filesystem) != inventory(source.filesystem)
        ):
            raise OSError(
                "Automatic reopen did not reproduce the source files. "
                "Keep the original format or use a container that preserves the layout."
            )
    finally:
        check.close_disk()
