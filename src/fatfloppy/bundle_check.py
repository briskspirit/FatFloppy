"""Headless release check using the application's own plugin registries."""

import hashlib
import importlib
import json
import sys
import traceback
from pathlib import Path

from . import __version__


def _check_northstar_codecs() -> None:
    """Exercise the packaged FM/MFM codecs and timing checks without a board."""
    from .core.northstar import NORTHSTAR_FORMATS
    from .core.northstar_drive import NorthStarDrive, _verify_sync

    for recording in NORTHSTAR_FORMATS:
        drive = NorthStarDrive(None, recording, False)
        track = drive.definition.mk_track(0, 0)
        payload = bytes(range(256)) * (drive.track_bytes // 256)
        track.set_img_track(payload)
        flux = track.master_track().flux()
        decoded = drive.definition.mk_track(0, 0)
        decoded.decode_flux(flux)
        if decoded.nr_missing() or b"".join(decoded.sector) != payload:
            raise RuntimeError(f"Greaseweazle codec failed for {recording}")
        _verify_sync(decoded, flux)


def _check_h17_codec() -> None:
    from .core.h17_drive import H17Drive, H17Track, decode_track

    drive = H17Drive(None, "h17.40.ds", False)
    track = H17Track(
        bytes(range(256)) * 10,
        bytes(range(10)),
        bytes(reversed(range(10))),
        bytes([3]) * 10,
    )
    master, _ = drive._make_master(1, 1, track)
    if decode_track(master.flux(), 1, logical=3, verify_timing=True) != track:
        raise RuntimeError("Heathkit H17 codec failed")


def _check_mits_codecs() -> None:
    from .core.mits_drive import MITSDrive

    for recording in ("mits.8", "mits.mini"):
        drive = MITSDrive(None, recording, False)
        track = b"".join(
            bytes((0x80, slot)) + bytes(range(135)) for slot in range(drive.sectors)
        )
        master, _ = drive._make_master(0, 0, track)
        if drive._decode(0, master.flux(revs=2), True) != track:
            raise RuntimeError(f"Altair codec failed for {recording}")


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

    _check_northstar_codecs()
    _check_h17_codec()
    _check_mits_codecs()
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
