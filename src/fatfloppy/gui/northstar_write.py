"""Write a mounted North Star image to a separate, explicitly chosen drive."""

from pathlib import Path
from typing import Optional

from PyQt6.QtWidgets import QMessageBox

from ..core.driver_factory import DriverFactory
from ..core.northstar import NORTHSTAR_FORMATS, is_northstar, northstar_geometry
from .dialogs import NORTHSTAR_RECORDINGS, DriveSelectionDialog


def image_recording(controller) -> Optional[str]:
    """Require a complete controller-order IMG, never a size-only match."""
    driver = getattr(controller, "driver", None)
    geometry = getattr(controller, "physical_format", None)
    if (
        getattr(driver, "driver_type", None) != "IMG"
        or not driver.file_path
        or not is_northstar(geometry)
    ):
        return None
    for key, size in NORTHSTAR_FORMATS.items():
        if len(driver.image_data) == size and geometry == northstar_geometry(size):
            return key
    return None


class NorthStarWriteDialog(DriveSelectionDialog):
    """Choose a target, keeping the recording and track pitch fixed."""

    def __init__(self, recording, parent):
        super().__init__(parent)
        self.setWindowTitle("Write North Star Floppy")
        self.size_combo.setCurrentIndex(self.size_combo.findData("5.25"))
        self.size_combo.setEnabled(False)
        self.format_combo.setCurrentIndex(self.format_combo.findData(recording))
        self.format_combo.setEnabled(False)
        self.double_step.setEnabled(False)
        self.double_step.setText("Double stepping is read-only")
        name, layout = NORTHSTAR_RECORDINGS[recording]
        self.recording_hint.setText(
            f"{name} · {layout}. Use a disk with 10 sector holes plus an index hole "
            "in a 300 RPM, 48 TPI drive."
        )
        self.allow_writes.setText("Allow overwriting the destination floppy")
        self.ok_button.setText("Review write…")
        self.ok_button.setEnabled(False)
        self.allow_writes.toggled.connect(self.ok_button.setEnabled)
        self.drive_combo.currentIndexChanged.connect(self._reset_consent)
        self.device.textChanged.connect(self._reset_consent)
        self.adjustSize()

    def _reset_consent(self):
        self.allow_writes.setChecked(False)

    def _update_access_hint(self):
        self.access_hint.setText(
            "Use an expendable disk. Writing requires Greaseweazle firmware 1.6 or newer."
        )


def write_northstar_floppy(window) -> None:
    """Snapshot the source after resolving edits and leave it mounted throughout."""
    if not window.editor_manager.confirm_pending_changes():
        return
    controller = window.controller
    recording = image_recording(controller)
    if not recording:
        QMessageBox.warning(
            window, "Cannot Write Floppy", "Open a complete North Star image first."
        )
        return
    source = controller.driver
    try:
        source.check_image_version()
        data = bytes(source.image_bytes())
    except (ValueError, OSError) as error:
        QMessageBox.warning(window, "Cannot Write Floppy", str(error))
        return

    dialog = NorthStarWriteDialog(recording, window)
    try:
        if (
            not dialog.exec()
            or not dialog.allow_writes.isChecked()
            or dialog.double_step.isChecked()
            or dialog.northstar_format != recording
            or dialog.size_combo.currentData() != "5.25"
        ):
            return
        device = dialog.device.text().strip() or None
        drive = dialog.drive_combo.currentData()
        destination = dialog.drive_combo.currentText()
        settings = dialog.drive_settings
    finally:
        dialog.deleteLater()

    density, _ = NORTHSTAR_RECORDINGS[recording]
    filename = Path(source.file_path).name
    note = (
        "\nUnsaved text edits will stay in the editor and will not be written."
        if window.editor_manager.has_unsaved_changes()
        else ""
    )
    answer = QMessageBox.warning(
        window,
        "Overwrite North Star Floppy?",
        f"Write {filename} ({len(data):,} bytes, {density}) to {destination} "
        f"on {device or 'the auto-detected Greaseweazle'}?\n"
        f"{settings.summary}{note}\n\n"
        "This overwrites all tracks in the image layout and cannot be undone. "
        "Keep the disk inserted until verification finishes.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    if answer != QMessageBox.StandardButton.Yes:
        return
    if window.controller is not controller or controller.driver is not source:
        QMessageBox.warning(window, "Cannot Write Floppy", "The active image changed.")
        return

    def write():
        source.check_image_version()
        if source.image_bytes() != data:
            raise OSError("The image changed. Review it before writing.")
        driver = DriverFactory.create(
            "physical",
            source=device,
            drive_letter=drive,
            drive_size="5.25",
            northstar_format=recording,
            drive_settings=settings,
        )
        driver.read_only = False
        driver.write_northstar_disk(data, confirm_overwrite=True)

    window._run_threaded_operation(
        write,
        f"Writing {filename} to {destination}",
        on_success=lambda _: window.statusBar().showMessage(
            f"Wrote and verified {filename} on {destination}."
        ),
        cancelable=False,
    )
