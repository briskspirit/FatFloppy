"""A short, read-only drive check that leaves the current image mounted."""

from PyQt6.QtCore import Qt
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
from .dialogs import DriveSelectionDialog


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

    def _update_heads(self):
        key = self.format_combo.currentData()
        single = bool(self.mits_format or (key and key.endswith(".ss")))
        if single:
            self._reset_head()
        self.check_head_1.setEnabled(not single)

    def _update_access_hint(self):
        self.access_hint.setText(
            "Insert a known-good, write-protected disk. The drive will spin up, "
            "read track zero, seek one track and return. No data will be written."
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
            finally:
                report.deleteLater()
    finally:
        picker.deleteLater()
