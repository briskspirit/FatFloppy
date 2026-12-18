"""
Crash-safe file writing helpers.

Disk-image drivers persist the whole image on flush. Writing in place (open the
original with "wb" and rewrite it) means a crash, kill, or ENOSPC partway through
leaves the user's only copy truncated or empty. ``atomic_write`` instead writes a
temporary file in the same directory, fsyncs it, and atomically renames it over
the target, so the original is never left in a partially written state.
"""

import contextlib
import os
import stat
import tempfile
from pathlib import Path


def atomic_write(file_path: str, data: bytes, *, replace: bool = True) -> None:
    """
    Atomically writes ``data`` to ``file_path``.

    The data is written to a temporary file in the same directory, flushed to
    stable storage with ``os.fsync``, and then atomically renamed over the
    target. On any failure the temporary file is removed and the original file
    (if any) is left untouched.

    Args:
        file_path: Destination path.
        data: Bytes to write.
        replace: If false, never replace an existing destination.

    Raises:
        OSError: If the data cannot be written or the rename fails.
    """
    # On Windows with Python 3.9, Path.resolve() can return the link itself
    # when its destination doesn't exist yet. Never rename over a link.
    target = Path(os.path.realpath(file_path))
    if not replace and (Path(file_path).is_symlink() or target.exists()):
        raise FileExistsError(file_path)
    if target.is_symlink():
        raise OSError(f"Cannot resolve symbolic link: {file_path}")

    # Special files (character devices like /dev/null, FIFOs, etc.) cannot be
    # atomically replaced - a rename would swap the node for a regular file.
    # Write to them directly; there is nothing to protect.
    if target.exists() and not target.is_file():
        with target.open("wb") as f:
            f.write(data)
        return

    mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else None
    fd, tmp_name = tempfile.mkstemp(
        dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if mode is not None:
                tmp_path.chmod(mode)
            os.fsync(f.fileno())
        if replace:
            tmp_path.replace(target)
        else:
            # Reserve the name exclusively even on FAT hosts without hard links.
            # A racing copy must never overwrite another file.
            with target.open("xb"):
                pass
            try:
                tmp_path.replace(target)
            except BaseException:
                target.unlink(missing_ok=True)
                raise
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise
