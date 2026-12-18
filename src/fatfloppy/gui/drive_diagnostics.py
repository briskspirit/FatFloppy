"""A short, read-only drive check that leaves the current image mounted."""

from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QVBoxLayout,
)

from ..core.drive_diagnostics import DriveReport, run_drive_diagnostics
from ..core.h17_recording import H17_FORMATS
from .dialogs import (
    H17_RECORDINGS,
    MITS_RECORDINGS,
    NORTHSTAR_RECORDINGS,
    DriveSelectionDialog,
)


class DriveDiagnosticsDialog(DriveSelectionDialog):
    diagnostics_only = True

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Drive Diagnostics")
        self.setMinimumWidth(490)
        self.allow_writes.hide()
        self.check_head_1 = QCheckBox("Also check head 1 on a double-sided drive")
        layout = self.layout()
        layout.insertWidget(layout.indexOf(self.access_hint), self.check_head_1)
        self.ok_button.setText("Run checks")
        self.format_combo.currentIndexChanged.connect(self._update_heads)
        self.drive_combo.currentIndexChanged.connect(self._reset_head)
        self.size_combo.currentIndexChanged.connect(self._reset_head)
        self.device.textChanged.connect(self._reset_head)
        self._update_heads()
        self.adjustSize()

    def _reset_head(self):
        self.check_head_1.setChecked(False)

    def _on_format_changed(self):
        super()._on_format_changed()
        # The mount dialog also describes filesystem detection and writing.
        # Diagnostics only needs the media, drive and index requirements.
        if self.mits_format == "mits.8":
            layout = MITS_RECORDINGS[self.mits_format][1]
            self.recording_hint.setText(
                f"{layout}. Use a disk with 32 sector holes plus an index hole. "
                "Check that the adapter passes both signals to the index input."
            )
        elif self.h17_format or self.northstar_format:
            if self.h17_format:
                layout = H17_RECORDINGS[self.h17_format][1]
            else:
                layout = NORTHSTAR_RECORDINGS[self.northstar_format][1]
            hint = f"{layout}. Use a disk with 10 sector holes plus an index hole."
            if self.h17_format and H17_FORMATS[self.h17_format][0] == 80:
                hint += " Use a 300 RPM, 96 TPI drive."
            self.recording_hint.setText(hint)
        self.adjustSize()

    def _update_heads(self):
        key = self.format_combo.currentData()
        single = bool(self.mits_format or (key and key.endswith(".ss")))
        if single:
            self._reset_head()
        self.check_head_1.setEnabled(not single)

    def _update_access_hint(self):
        self.access_hint.setText(
            "Insert a known-good, write-protected disk. The drive will spin up, "
            "read tracks 0 and 1, then return to track 0. "
            "Diagnostics leaves the filesystem unmounted and writes no data."
        )

    def options(self):
        return dict(
            device_name=self.device.text().strip() or None,
            drive=self.drive_combo.currentData(),
            drive_size=self.size_combo.currentData(),
            drive_settings=self.drive_settings,
            double_step=self.double_step.isChecked(),
            check_head_1=self.check_head_1.isChecked(),
            **self.recording_options,
        )


class DriveReportDialog(QDialog):
    """Copy the findings or return to the same drive settings for another test."""

    def __init__(self, parent, report: DriveReport):
        super().__init__(parent)
        self.setWindowTitle("Drive Diagnostics")
        self.resize(565, 445)
        layout = QVBoxLayout(self)
        heading = QLabel(report.summary)
        heading.setTextFormat(Qt.TextFormat.PlainText)
        heading.setWordWrap(True)
        font = heading.font()
        font.setBold(True)
        font.setPointSizeF(max(14, font.pointSizeF() * 1.25))
        heading.setFont(font)
        layout.addWidget(heading)
        sections = []
        if report.warnings:
            sections.append(
                "Check these items\n"
                + "\n".join(f"• {text}" for text in report.warnings)
            )
        sections.append(report.details)
        self.details = QPlainTextEdit("\n\n".join(sections))
        self.details.document().setDocumentMargin(10)
        self.details.setReadOnly(True)
        self.details.setAccessibleName("Drive check results")
        layout.addWidget(self.details)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.copy_button = buttons.addButton(
            "Copy report", QDialogButtonBox.ButtonRole.ActionRole
        )
        self.copy_button.clicked.connect(
            lambda: QApplication.clipboard().setText(
                report.summary + "\n\n" + self.details.toPlainText()
            )
        )
        buttons.addButton("Adjust and retry…", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


def show_drive_diagnostics(window):
    if (
        getattr(getattr(window.controller, "driver", None), "driver_category", None)
        == "physical"
    ):
        QMessageBox.warning(
            window,
            "Drive Diagnostics",
            "Close the physical floppy before checking a drive.",
        )
        return
    picker = DriveDiagnosticsDialog(window)
    try:
        while picker.exec():
            options = picker.options()
            results = []
            window._run_threaded_operation(
                lambda options=options: run_drive_diagnostics(**options),
                "Checking floppy drive",
                on_success=results.append,
                cancelable=True,
            )
            if not results:
                return
            report = DriveReportDialog(window, results[0])
            try:
                if not report.exec():
                    return
                # Showing the port just used is not a target change. Keep
                # the selected head and timing for this retry only.
                if not options["device_name"] and results[0].device_name:
                    with QSignalBlocker(picker.device):
                        picker.device.setText(results[0].device_name)
            finally:
                report.deleteLater()
    finally:
        picker.deleteLater()
