"""Collect plugins discovered through pkgutil instead of static imports."""

from PyInstaller.utils.hooks import collect_submodules

# Drivers include detectors. Filesystems include their format definitions.
# Do not silently ship a partial plugin tree when a package import fails.
hiddenimports = [
    *collect_submodules("fatfloppy.core.drivers", on_error="raise"),
    *collect_submodules("fatfloppy.core.filesystems", on_error="raise"),
]
