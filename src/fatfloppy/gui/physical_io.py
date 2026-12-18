"""Keep filesystem calls which may seek a floppy off the GUI thread."""

from typing import Callable, Optional, TypeVar

from PyQt6.QtCore import QCoreApplication, QThread

from ..core.h17_mount import is_h17_drive
from ..core.mits_mount import is_mits_drive
from ..core.northstar_mount import is_northstar_drive

T = TypeVar("T")


def hard_sector_recording(driver) -> Optional[str]:
    if is_h17_drive(driver):
        return driver.h17_format
    if is_mits_drive(driver):
        return driver.mits_format
    if is_northstar_drive(driver):
        return driver.northstar_format
    return None


def lost_hard_sector_capture(controller) -> bool:
    """The port stays open after a failed write, but the old bytes are stale."""
    driver = getattr(controller, "driver", None)
    return hard_sector_recording(driver) is not None and not driver.image_data


def run_physical_io(window, title: str, operation: Callable[[], T]) -> T:
    """Run pure disk work and return its result on the caller's thread.

    Images and calls inside a batch worker take the direct path. The modal
    runner keeps the same drive exclusively in use until the worker finishes.
    """
    driver = getattr(getattr(window, "controller", None), "driver", None)
    if getattr(driver, "driver_category", None) != "physical":
        return operation()
    app = QCoreApplication.instance()
    if app is None or QThread.currentThread() != app.thread():
        return operation()

    results = []
    errors = []
    window._run_threaded_operation(
        operation,
        title,
        on_success=results.append,
        on_error=errors.append,
        progress_delay_ms=40,
    )
    if errors:
        raise errors[0]
    if not results:
        raise OSError(f"{title} did not finish")
    return results[0]
