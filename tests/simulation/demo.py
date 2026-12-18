"""Run the normal Qt browser against an in-memory floppy.

From the checkout with FatFloppy and pytest installed:
    python -m tests.simulation.demo
    python -m tests.simulation.demo --northstar
    python -m tests.simulation.demo --h17
    python -m tests.simulation.demo --altair
    python -m tests.simulation.demo --altair-mini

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
from fatfloppy.core.h17_recording import h17_geometry
from fatfloppy.core.mits_recording import mits_geometry
from fatfloppy.core.northstar import northstar_geometry
from fatfloppy.gui import (
    dialogs,
    drive_diagnostics,
    h17_write,
    main_window,
    mits_write,
    northstar_write,
    soft_sector_write,
)
from fatfloppy.gui.main_window import FileBrowserApp
from fatfloppy.gui.managers import settings_manager
from tests.software.greaseweazle_board import SimulatedBoard
from tests.software.h17_board import SiemensBoard
from tests.software.mits_board import FD400Board, MiniDiskBoard
from tests.software.sa400_board import SA400Board


def _select_virtual_drive(dialog):
    dialog.device.setText("Simulated Greaseweazle")
    dialog.drive_combo.setCurrentIndex(dialog.drive_combo.findData("2"))
    dialog.device.setEnabled(False)
    dialog.drive_combo.setEnabled(False)


class DemoPicker(dialogs.DriveSelectionDialog):
    """Make the single virtual endpoint explicit on every open."""

    recording = None
    drive_inches = "5.25"

    def __init__(self, parent):
        super().__init__(parent)
        _select_virtual_drive(self)
        self.size_combo.setCurrentIndex(self.size_combo.findData(self.drive_inches))
        self.size_combo.setEnabled(False)
        if self.recording:
            self.format_combo.setCurrentIndex(
                self.format_combo.findData(self.recording)
            )
            self.format_combo.setEnabled(False)
        self.double_step.setEnabled(False)


class NorthStarPicker(DemoPicker):
    recording = "northstar.fm.ss"


class H17Picker(DemoPicker):
    recording = "h17.40.ss"


class AltairPicker(DemoPicker):
    recording = "mits.8"
    drive_inches = "8"


class MiniDiskPicker(DemoPicker):
    recording = "mits.mini"


class SoftSectorTarget(soft_sector_write.SoftSectorWriteDialog):
    def __init__(self, recording, parent):
        super().__init__(recording, parent)
        _select_virtual_drive(self)


class DemoTarget(northstar_write.NorthStarWriteDialog):
    """Keep write confirmations pointed at the same simulated endpoint."""

    def __init__(self, recording, parent):
        super().__init__(recording, parent)
        _select_virtual_drive(self)


class H17Target(h17_write.H17WriteDialog):
    def __init__(self, recording, parent):
        super().__init__(recording, parent)
        _select_virtual_drive(self)


class MITSTarget(mits_write.MITSWriteDialog):
    def __init__(self, recording, parent):
        super().__init__(recording, parent)
        _select_virtual_drive(self)


def create_demo(
    patch,
    directory: Path,
    northstar=False,
    h17=False,
    *,
    altair=False,
    altair_mini=False,
):
    prefs = QtCore.QSettings(
        str(directory / "demo.ini"), QtCore.QSettings.Format.IniFormat
    )
    prefs.setFallbacksEnabled(False)
    patch.setattr(QtCore, "QSettings", lambda *_: prefs)
    patch.setattr(settings_manager, "QSettings", lambda *_: prefs)
    resources = Path(__file__).parents[1] / "resources"
    if altair:
        picker = AltairPicker
        data = (resources / "mits" / "lifeboat_cpm22_8inch.dsk").read_bytes()
        board = FD400Board(
            patch, mits_geometry(picker.recording, native=False), data, cold=True
        )
        board.delays = (50000, 10000, 20, 5000, *board.delays[4:])
    elif altair_mini:
        picker = MiniDiskPicker
        data = (resources / "mits" / "synthetic_altair_mini.dsk").read_bytes()
        board = MiniDiskBoard(patch, mits_geometry(picker.recording), data)
        board.delays = (50000, 45000, 5, 1000, *board.delays[4:])
    elif h17:
        picker = H17Picker
        data = (resources / "HDOS" / "HDOS_2-0_TEST.h8d").read_bytes()
        board = SiemensBoard(
            patch, h17_geometry(picker.recording), data, drive="2", rpm=301.25
        )
        board.delays = (50000, 25000, 15, 1000, *board.delays[4:])
    elif northstar:
        picker = NorthStarPicker
        data = (resources / "northstar" / "synthetic_horizon.nsi").read_bytes()
        board = SA400Board(
            patch, northstar_geometry(len(data)), data, drive="2", rpm=297
        )
        # The virtual board's defaults meet the SA400 operating envelope.
        board.delays = (50000, 40000, 15, 1000, *board.delays[4:])
    else:
        picker = DemoPicker
        geometry = FilesystemRegistry.get_all_formats()["ibm_5.25_360k"].physical_format
        image = resources / "populated_read_test_360k.img"
        board = SimulatedBoard(patch, geometry, image.read_bytes(), drive="2")
    # Slow the ideal board down enough to see the UI. This delay is not
    # intended to model spindle speed or mechanical movement.
    board.before_read = board.before_write = lambda *_: sleep(0.1)

    class DemoDiagnostics(drive_diagnostics.DriveDiagnosticsDialog):
        def __init__(self, parent):
            super().__init__(parent)
            _select_virtual_drive(self)
            self.size_combo.setCurrentIndex(
                self.size_combo.findData(picker.drive_inches)
            )
            self.size_combo.setEnabled(False)
            if picker.recording:
                self.format_combo.setCurrentIndex(
                    self.format_combo.findData(picker.recording)
                )
            self.double_step.setEnabled(False)

    patch.setattr(drive_diagnostics, "DriveDiagnosticsDialog", DemoDiagnostics)
    patch.setattr(dialogs, "DriveSelectionDialog", picker)
    patch.setattr(northstar_write, "NorthStarWriteDialog", DemoTarget)
    patch.setattr(h17_write, "H17WriteDialog", H17Target)
    patch.setattr(mits_write, "MITSWriteDialog", MITSTarget)
    image_recording = main_window.image_recording

    def matching_recording(controller):
        # The demo has a single disk and no way to exchange the medium.
        recording = image_recording(controller)
        return recording if recording == picker.recording else None

    def matching_soft_sector(controller):
        if (
            picker is DemoPicker
            and soft_sector_write.soft_sector_image_format(controller)
            == "ibm_5.25_360k"
        ):
            return "ibm_5.25_360k"
        return None

    patch.setattr(main_window, "image_recording", matching_recording)
    patch.setattr(main_window, "soft_sector_image_format", matching_soft_sector)
    patch.setattr(soft_sector_write, "SoftSectorWriteDialog", SoftSectorTarget)
    window = FileBrowserApp()
    window.statusBar().addPermanentWidget(
        QLabel("Simulated floppy · Host files are real")
    )
    return window


def main():
    parser = argparse.ArgumentParser(
        description="Browse a simulated Greaseweazle floppy."
    )
    medium = parser.add_mutually_exclusive_group()
    medium.add_argument(
        "--northstar",
        action="store_true",
        help="Use a 10-sector North Star Horizon disk instead of a 360 KiB PC floppy.",
    )
    medium.add_argument(
        "--h17",
        action="store_true",
        help="Use a 40-track Heathkit H17 drive loaded with HDOS 2.0 Software Tools.",
    )
    medium.add_argument(
        "--altair",
        action="store_true",
        help="Use an 8-inch Altair drive loaded with Lifeboat CP/M.",
    )
    medium.add_argument(
        "--altair-mini",
        action="store_true",
        help="Use an Altair Mini Disk drive loaded with a synthetic DOS disk.",
    )
    args, qt_args = parser.parse_known_args()
    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("FatFloppy drive simulation")
    with TemporaryDirectory() as tmp, MonkeyPatch.context() as patch:
        window = create_demo(
            patch,
            Path(tmp),
            args.northstar,
            args.h17,
            altair=args.altair,
            altair_mini=args.altair_mini,
        )
        window.show()
        QtCore.QTimer.singleShot(0, window.open_physical_floppy)
        return app.exec()


if __name__ == "__main__":
    sys.exit(main())
