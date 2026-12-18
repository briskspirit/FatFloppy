"""Run the normal Qt browser against an in-memory floppy.

From the checkout with FatFloppy and pytest installed:
    python -m tests.simulation.demo

Only Greaseweazle I/O is simulated. Save As, extraction and editing host
images still affect real files. Quit to discard the simulated floppy.
"""

import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from PyQt6 import QtCore
from PyQt6.QtWidgets import QApplication, QLabel
from pytest import MonkeyPatch

from fatfloppy.core.filesystem_registry import FilesystemRegistry
from fatfloppy.gui import dialogs
from fatfloppy.gui.main_window import FileBrowserApp
from fatfloppy.gui.managers import settings_manager
from tests.software.greaseweazle_board import SimulatedBoard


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


def create_demo(patch, directory: Path):
    prefs = QtCore.QSettings(
        str(directory / "demo.ini"), QtCore.QSettings.Format.IniFormat
    )
    prefs.setFallbacksEnabled(False)
    patch.setattr(QtCore, "QSettings", lambda *_: prefs)
    patch.setattr(settings_manager, "QSettings", lambda *_: prefs)
    patch.setattr(dialogs, "DriveSelectionDialog", DemoPicker)
    geometry = FilesystemRegistry.get_all_formats()["ibm_5.25_360k"].physical_format
    image = Path(__file__).parents[1] / "resources" / "populated_read_test_360k.img"
    board = SimulatedBoard(patch, geometry, image.read_bytes(), drive="2")
    # Slow the ideal board down enough to see the UI. This delay is not
    # intended to model spindle speed or mechanical movement.
    board.before_read = board.before_write = lambda *_: time.sleep(0.1)
    window = FileBrowserApp()
    window.statusBar().addPermanentWidget(
        QLabel("Simulated floppy · Host files are real")
    )
    return window


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("FatFloppy drive simulation")
    with TemporaryDirectory() as tmp, MonkeyPatch.context() as patch:
        window = create_demo(patch, Path(tmp))
        window.show()
        QtCore.QTimer.singleShot(0, window.open_physical_floppy)
        return app.exec()


if __name__ == "__main__":
    sys.exit(main())
