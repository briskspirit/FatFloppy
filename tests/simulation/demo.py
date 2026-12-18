"""Run the normal Qt browser against an in-memory floppy.

From the checkout with FatFloppy and pytest installed:
    python -m tests.simulation.demo
    python -m tests.simulation.demo --northstar

Only Greaseweazle I/O is simulated. Save As, extraction and editing host
images still affect real files. Quit to discard the simulated floppy.
"""

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

from PyQt6 import QtCore
from PyQt6.QtWidgets import QApplication, QLabel
from pytest import MonkeyPatch

from fatfloppy.core.filesystem_registry import FilesystemRegistry
from fatfloppy.core.northstar import northstar_geometry
from fatfloppy.gui import dialogs, main_window, northstar_write
from fatfloppy.gui.main_window import FileBrowserApp
from fatfloppy.gui.managers import settings_manager
from tests.software.greaseweazle_board import SimulatedBoard
from tests.software.sa400_board import SA400Board


class DemoPicker(dialogs.DriveSelectionDialog):
    """Make the single virtual endpoint explicit on every open."""

    def __init__(self, parent):
        super().__init__(parent)
        self.device.setText("Simulated Greaseweazle")
        self.drive_combo.setCurrentIndex(self.drive_combo.findData("2"))
        self.size_combo.setCurrentIndex(self.size_combo.findData("5.25"))
        for widget in (
            self.device,
            self.drive_combo,
            self.size_combo,
            self.double_step,
        ):
            widget.setEnabled(False)


class NorthStarPicker(DemoPicker):
    """Match the simulated ten-sector, single-sided Horizon disk."""

    def __init__(self, parent):
        super().__init__(parent)
        self.format_combo.setCurrentIndex(self.format_combo.findData("northstar.fm.ss"))
        self.format_combo.setEnabled(False)


class DemoTarget(northstar_write.NorthStarWriteDialog):
    """Keep write confirmations pointed at the same simulated endpoint."""

    def __init__(self, recording, parent):
        super().__init__(recording, parent)
        self.device.setText("Simulated Greaseweazle")
        self.drive_combo.setCurrentIndex(self.drive_combo.findData("2"))
        self.device.setEnabled(False)
        self.drive_combo.setEnabled(False)


def create_demo(patch, directory: Path, northstar=False):
    prefs = QtCore.QSettings(
        str(directory / "demo.ini"), QtCore.QSettings.Format.IniFormat
    )
    prefs.setFallbacksEnabled(False)
    patch.setattr(QtCore, "QSettings", lambda *_: prefs)
    patch.setattr(settings_manager, "QSettings", lambda *_: prefs)
    resources = Path(__file__).parents[1] / "resources"
    if northstar:
        patch.setattr(dialogs, "DriveSelectionDialog", NorthStarPicker)
        data = (resources / "northstar" / "synthetic_horizon.nsi").read_bytes()
        board = SA400Board(
            patch, northstar_geometry(len(data)), data, drive="2", rpm=297
        )
        # The virtual board's defaults meet the SA400 operating envelope.
        board.delays = (50000, 40000, 15, 1000, *board.delays[4:])
    else:
        patch.setattr(dialogs, "DriveSelectionDialog", DemoPicker)
        geometry = FilesystemRegistry.get_all_formats()["ibm_5.25_360k"].physical_format
        image = resources / "populated_read_test_360k.img"
        board = SimulatedBoard(patch, geometry, image.read_bytes(), drive="2")
    # Slow the ideal board down enough to see the UI. This delay is not
    # intended to model spindle speed or mechanical movement.
    board.before_read = board.before_write = lambda *_: sleep(0.1)
    patch.setattr(northstar_write, "NorthStarWriteDialog", DemoTarget)

    def matching_recording(controller):
        # The demo has a single disk and no way to exchange the medium.
        recording = northstar_write.image_recording(controller)
        return recording if northstar and recording == "northstar.fm.ss" else None

    patch.setattr(main_window, "image_recording", matching_recording)
    window = FileBrowserApp()
    window.statusBar().addPermanentWidget(
        QLabel("Simulated floppy · Host files are real")
    )
    return window


def main():
    parser = argparse.ArgumentParser(
        description="Browse a simulated Greaseweazle floppy."
    )
    parser.add_argument(
        "--northstar",
        action="store_true",
        help="Use a 10-sector North Star Horizon disk instead of a 360 KiB PC floppy.",
    )
    args, qt_args = parser.parse_known_args()
    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("FatFloppy drive simulation")
    with TemporaryDirectory() as tmp, MonkeyPatch.context() as patch:
        window = create_demo(patch, Path(tmp), args.northstar)
        window.show()
        QtCore.QTimer.singleShot(0, window.open_physical_floppy)
        return app.exec()


if __name__ == "__main__":
    sys.exit(main())
