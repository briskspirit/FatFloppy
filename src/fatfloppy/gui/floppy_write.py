"""Common target review and version checks for complete disk writes."""

from pathlib import Path

from PyQt6.QtWidgets import QMessageBox

from ..core.driver_factory import DriverFactory
from .dialogs import DriveSelectionDialog


class FloppyWriteDialog(DriveSelectionDialog):
    """Choose a target, keeping the recording and track pitch fixed."""

    family: str
    driver_option = None
    recordings: dict[str, tuple[str, str]]

    @classmethod
    def label_and_layout(cls, recording):
        return cls.recordings[recording]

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
        name, layout = self.label_and_layout(recording)
        self.recording_hint.setText(f"{name} · {layout}. {self.media_hint(recording)}")
        self.recording_hint.show()
        self.allow_writes.setText("Allow overwriting the destination floppy")
        self.ok_button.setText("Review write…")
        self.ok_button.setEnabled(False)
        self.allow_writes.toggled.connect(self.ok_button.setEnabled)
        self.adjustSize()

    def _update_access_hint(self):
        self.access_hint.setText(
            "Use an expendable disk. Writing requires Greaseweazle firmware 1.6 or newer."
        )


def write_floppy(window, target) -> None:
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

    discovered = None
    if device is None:
        from ..core.greaseweazle_transport import discover_write_port

        ports = []
        window._run_threaded_operation(
            discover_write_port,
            "Finding the destination Greaseweazle",
            on_success=ports.append,
            progress_delay_ms=150,
        )
        if not ports:
            return
        discovered = ports[0]
        device = discovered.device

    label, _ = target.label_and_layout(recording)
    filename = Path(source.file_path).name
    notes = [settings.summary]
    if discovered and discovered.serial_number:
        notes.append(f"Board serial number: {discovered.serial_number}")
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
        f"on {device}?\n"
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
        if discovered and discover_write_port() != discovered:
            raise OSError("The detected Greaseweazle changed. Review the target again.")
        options = {target.driver_option: recording} if target.driver_option else {}
        driver = DriverFactory.create(
            "physical",
            source=device,
            drive_letter=drive,
            drive_size=drive_size,
            drive_settings=settings,
            **options,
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
