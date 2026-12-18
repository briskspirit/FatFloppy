"""Headless release check using the application's own plugin registries."""

import hashlib
import importlib
import json
import sys
import traceback
from pathlib import Path

from . import __version__


def inventory() -> dict:
    from .core.detector_registry import DetectorRegistry
    from .core.driver_factory import DriverFactory
    from .core.filesystem_registry import FilesystemRegistry

    # The driver tolerates a missing backend at import time. Load one disk
    # definition to exercise the packaged codec and its resources without USB.
    physical = DriverFactory.get_driver_class("PHYSICAL")
    if physical is None:
        raise RuntimeError("Greaseweazle driver is missing")
    backend = importlib.import_module(physical.__module__)
    if not backend.GREASEWEAZLE_AVAILABLE or not backend.codec.get_diskdef("ibm.360"):
        raise RuntimeError("Greaseweazle codec or definitions are missing")

    return {
        "assets": {
            name: hashlib.sha256(
                (Path(__file__).parent / "assets" / name).read_bytes()
            ).hexdigest()
            for name in ("icons/fatfloppy_icon.png", "fonts/JetBrainsMono-Regular.ttf")
        },
        "drivers": sorted(DriverFactory.list_registered_types()),
        "detectors": sorted(DetectorRegistry.list_registered_drivers()),
        "filesystems": sorted(FilesystemRegistry.list_registered_types()),
        "profiles": sorted(FilesystemRegistry.get_all_formats()),
    }


def read_sample(image: Path, member: str) -> list[str]:
    from .core.controller import DiskController

    controller = DiskController()
    try:
        if not image.is_file() or not controller.open_disk(str(image)):
            raise ValueError(f"Could not open {image.name}")
        data = controller.read_file(member)
        if data is None:
            raise ValueError(f"Could not read {member} from {image.name}")
        return [
            controller.driver.driver_type,
            controller.filesystem.filesystem_type,
            hashlib.sha256(data).hexdigest(),
        ]
    finally:
        controller.close_disk()


def run_check(directory: Path) -> int:
    """Write diagnostics to a new file even in Windows builds without stdout."""
    try:
        request = json.loads((directory / "samples.json").read_text(encoding="utf-8"))
        report = {
            "version": __version__,
            "frozen": bool(getattr(sys, "frozen", False)),
            "inventory": inventory(),
            "samples": {
                name: read_sample(directory / Path(name).name, member)
                for name, member in request.items()
            },
        }
    except Exception:
        report = {"error": traceback.format_exc()}
    with (directory / "result.json").open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
    return int("error" in report)
