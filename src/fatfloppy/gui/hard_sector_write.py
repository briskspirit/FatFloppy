"""Common target review and version checks for complete hard-sector writes."""

from pathlib import Path

from PyQt6.QtWidgets import QMessageBox

from ..core.driver_factory import DriverFactory
from .dialogs import DriveSelectionDialog


class HardSectorWriteDialog(DriveSelectionDialog):
    """Choose a target, keeping the recording and track pitch fixed."""

    family: str
    driver_option: str
    recordings: dict[str, tuple[str, str]]

    @staticmethod
    def drive_size(_recording) -> str:
        return "5.25"

    @staticmethod
    def recording_bytes(controller, _data) -> int:
        return controller.physical_format.total_bytes

    def media_hint(self, recording) -> str:
        pitch = self.track_pitch(recording)
        return (
            "Use a disk with 10 sector holes plus an index hole "
            f"in a 300 RPM, {pitch} TPI drive."
        )

    @staticmethod
    def review_details(_controller, _data) -> str:
        return ""

    def __init__(self, recording, parent):
        super().__init__(parent)
        self.setWindowTitle(f"Write {self.family} Floppy")
        self.size_combo.setCurrentIndex(
            self.size_combo.findData(self.drive_size(recording))
        )
        self.size_combo.setEnabled(False)
        self.format_combo.setCurrentIndex(self.format_combo.findData(recording))
        self.format_combo.setEnabled(False)
        self.double_step.setEnabled(False)
        self.double_step.setText("Double stepping is read-only")
        name, layout = self.recordings[recording]
        self.recording_hint.setText(f"{name} · {layout}. {self.media_hint(recording)}")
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


def write_hard_sector_floppy(window, target) -> None:
    """Snapshot the source after resolving edits and leave it mounted throughout."""
    if not window.editor_manager.confirm_pending_changes():
        return
    controller = window.controller
    recording = target.image_recording(controller)
    if not recording:
        QMessageBox.warning(
            window,
            "Cannot Write Floppy",
            f"Open a complete {target.family} image first.",
        )
        return
    source = controller.driver
    try:
        source.check_image_version()
        data = target.snapshot(controller)
        size = target.recording_bytes(controller, data)
        drive_size = target.drive_size(recording)
        details = target.review_details(controller, data)
    except (ValueError, OSError) as error:
        QMessageBox.warning(window, "Cannot Write Floppy", str(error))
        return

    dialog = target(recording, window)
    try:
        if (
            not dialog.exec()
            or not dialog.allow_writes.isChecked()
            or dialog.double_step.isChecked()
            or dialog.format_combo.currentData() != recording
            or dialog.size_combo.currentData() != drive_size
        ):
            return
        device = dialog.device.text().strip() or None
        drive = dialog.drive_combo.currentData()
        destination = dialog.drive_combo.currentText()
        settings = dialog.drive_settings
    finally:
        dialog.deleteLater()

    label, _ = target.recordings[recording]
    filename = Path(source.file_path).name
    notes = [settings.summary]
    if details:
        notes.append(details)
    if window.editor_manager.has_unsaved_changes():
        notes.append(
            "Unsaved text edits will stay in the editor and will not be written."
        )
    review = "\n".join(notes)
    answer = QMessageBox.warning(
        window,
        f"Overwrite {target.family} Floppy?",
        f"Write {filename} ({size:,} bytes, {label}) to {destination} "
        f"on {device or 'the auto-detected Greaseweazle'}?\n"
        f"{review}\n\n"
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
        if target.snapshot(controller) != data:
            raise OSError("The image changed. Review it before writing.")
        driver = DriverFactory.create(
            "physical",
            source=device,
            drive_letter=drive,
            drive_size=drive_size,
            drive_settings=settings,
            **{target.driver_option: recording},
        )
        driver.read_only = False
        target.write_disk(driver, data)

    window._run_threaded_operation(
        write,
        f"Writing {filename} to {destination}",
        on_success=lambda _: window.statusBar().showMessage(
            f"Wrote and verified {filename} on {destination}."
        ),
        cancelable=False,
    )
