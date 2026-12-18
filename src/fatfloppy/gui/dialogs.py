# src/fatfloppy/gui/dialogs.py
import logging
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.drive_settings import DriveSettings
from ..core.h17_recording import H17_FORMATS
from ..core.northstar import is_northstar

logger = logging.getLogger(__name__)

NORTHSTAR_RECORDINGS = {
    "northstar.fm.ss": ("SSSD", "One side, single density, 256 bytes per sector"),
    "northstar.mfm.ss": ("SSDD", "One side, double density, 512 bytes per sector"),
    "northstar.mfm.ds": ("DSDD", "Two sides, double density, 512 bytes per sector"),
}
H17_RECORDINGS = {
    key: (
        f"{tracks} tracks · 1 side"
        if heads == 1
        else f"{tracks} tracks per side · 2 sides",
        f"{tracks * heads * 10 * 256 // 1024} KiB, 256 bytes per sector",
    )
    for key, (tracks, heads) in H17_FORMATS.items()
}


MITS_RECORDINGS = {
    "mits.8": ('8" · 32 sectors', "77 tracks, one side, 360 RPM"),
    "mits.mini": ("Mini Disk · 16 sectors", "35 tracks, one side, 300 RPM"),
}


def mits_media_hint(recording: str, *, double_step: bool = False) -> str:
    if recording == "mits.8":
        return (
            "Use a disk with 32 sector holes plus an index hole. "
            "Check that the adapter passes both signals to the index input. "
            "Check pin 2 wiring before writing. Drive settings include a Pertec FD400 preset."
        )
    media = "Use a disk with 16 sector holes plus an index hole."
    if double_step:
        return f"{media} Double stepping also supports 360 RPM drives."
    return f"{media} Drive settings include an Altair 88-MDS preset."


def recording_label(key: str) -> str:
    """Use the same name in the picker and the mounted drive details."""
    if key in MITS_RECORDINGS:
        return f"MITS Altair {MITS_RECORDINGS[key][0]}"
    if key in H17_RECORDINGS:
        return f"Heathkit H17 · {H17_RECORDINGS[key][0]}"
    return f"North Star {NORTHSTAR_RECORDINGS[key][0]} · 10 hard sectors"


def _create_format_parameters_group() -> tuple[QGroupBox, dict[str, QWidget]]:
    """
    Creates the 'Format Parameters' group box with all its widgets.

    This helper function is used to avoid code duplication between dialogs
    that require the same set of format parameter input fields.

    Returns:
        A tuple containing the created QGroupBox and a dictionary mapping
        widget names to the widget instances.
    """
    group = QGroupBox("Format Parameters")
    layout = QFormLayout()
    widgets = {}

    widgets["cylinders_spin"] = QSpinBox()
    widgets["cylinders_spin"].setRange(1, 100)
    widgets["cylinders_spin"].setValue(80)
    layout.addRow("Cylinders:", widgets["cylinders_spin"])

    widgets["heads_spin"] = QSpinBox()
    widgets["heads_spin"].setRange(1, 2)
    widgets["heads_spin"].setValue(2)
    layout.addRow("Heads:", widgets["heads_spin"])

    widgets["sectors_spin"] = QSpinBox()
    widgets["sectors_spin"].setRange(1, 100)
    widgets["sectors_spin"].setValue(18)
    layout.addRow("Sectors/track:", widgets["sectors_spin"])

    widgets["bytes_per_sector_combo"] = QComboBox()
    for size_val in [128, 256, 512, 1024, 2048, 4096, 8192]:
        widgets["bytes_per_sector_combo"].addItem(f"{size_val} bytes", size_val)
    widgets["bytes_per_sector_combo"].setCurrentIndex(2)
    layout.addRow("Sector size:", widgets["bytes_per_sector_combo"])

    widgets["encoding_combo"] = QComboBox()
    widgets["encoding_combo"].addItem("MFM", "MFM")
    widgets["encoding_combo"].addItem("FM", "FM")
    layout.addRow("Encoding:", widgets["encoding_combo"])

    widgets["rate_combo"] = QComboBox()
    for rate_val in [125, 250, 300, 500, 1000]:
        widgets["rate_combo"].addItem(f"{rate_val} kbps", rate_val)
    widgets["rate_combo"].setCurrentIndex(3)
    layout.addRow("Data rate:", widgets["rate_combo"])

    widgets["rpm_combo"] = QComboBox()
    for rpm_val in [300, 360]:
        widgets["rpm_combo"].addItem(f"{rpm_val} RPM", rpm_val)
    layout.addRow("RPM:", widgets["rpm_combo"])

    widgets["interleave_spin"] = QSpinBox()
    widgets["interleave_spin"].setRange(1, 255)
    widgets["interleave_spin"].setValue(1)
    layout.addRow("Interleave:", widgets["interleave_spin"])

    widgets["id_start_spin"] = QSpinBox()
    widgets["id_start_spin"].setRange(0, 255)
    widgets["id_start_spin"].setValue(1)
    layout.addRow("Sector ID Start:", widgets["id_start_spin"])

    widgets["iam_present_check"] = QCheckBox("IAM Present")
    widgets["iam_present_check"].setChecked(True)
    layout.addRow(widgets["iam_present_check"])

    for gap_name, default_val in [
        ("gap1_bytes", 0),
        ("gap2_bytes", 0),
        ("gap3_bytes", 84),
    ]:
        widgets[f"{gap_name}_spin"] = QSpinBox()
        widgets[f"{gap_name}_spin"].setRange(0, 255)
        widgets[f"{gap_name}_spin"].setSpecialValueText("Default (0)")
        if default_val != 0:
            widgets[f"{gap_name}_spin"].setValue(default_val)
        layout.addRow(
            f"{gap_name.replace('_', ' ').capitalize()}:", widgets[f"{gap_name}_spin"]
        )

    for skew_name, default_val in [("cskew", 0), ("hskew", 0)]:
        widgets[f"{skew_name}_spin"] = QSpinBox()
        widgets[f"{skew_name}_spin"].setRange(0, 255)
        widgets[f"{skew_name}_spin"].setSpecialValueText("Default (0)")
        widgets[f"{skew_name}_spin"].setValue(default_val)
        layout.addRow(
            f"{skew_name.replace('skew', ' Skew').capitalize()}:",
            widgets[f"{skew_name}_spin"],
        )

    group.setLayout(layout)
    return group, widgets


def _set_default_parameters_for_size(size: str, widgets: dict[str, QWidget]) -> None:
    """
    Sets default format parameters on the widgets based on the drive size.

    Args:
        size: The drive size string ("3.5", "5.25", or "8").
        widgets: A dictionary of the format parameter widgets.
    """
    if size == "3.5":
        widgets["cylinders_spin"].setValue(80)
        widgets["heads_spin"].setValue(2)
        widgets["sectors_spin"].setValue(18)
        widgets["bytes_per_sector_combo"].setCurrentIndex(
            widgets["bytes_per_sector_combo"].findData(512)
        )
        widgets["encoding_combo"].setCurrentIndex(
            widgets["encoding_combo"].findData("MFM")
        )
        widgets["rate_combo"].setCurrentIndex(widgets["rate_combo"].findData(500))
        widgets["rpm_combo"].setCurrentIndex(widgets["rpm_combo"].findData(300))
        widgets["gap3_bytes_spin"].setValue(84)
    elif size == "5.25":
        widgets["cylinders_spin"].setValue(40)
        widgets["heads_spin"].setValue(2)
        widgets["sectors_spin"].setValue(9)
        widgets["bytes_per_sector_combo"].setCurrentIndex(
            widgets["bytes_per_sector_combo"].findData(512)
        )
        widgets["encoding_combo"].setCurrentIndex(
            widgets["encoding_combo"].findData("MFM")
        )
        widgets["rate_combo"].setCurrentIndex(widgets["rate_combo"].findData(250))
        widgets["rpm_combo"].setCurrentIndex(widgets["rpm_combo"].findData(300))
        widgets["gap3_bytes_spin"].setValue(50)
    elif size == "8":
        widgets["cylinders_spin"].setValue(77)
        widgets["heads_spin"].setValue(1)
        widgets["sectors_spin"].setValue(26)
        widgets["bytes_per_sector_combo"].setCurrentIndex(
            widgets["bytes_per_sector_combo"].findData(128)
        )
        widgets["encoding_combo"].setCurrentIndex(
            widgets["encoding_combo"].findData("FM")
        )
        widgets["rate_combo"].setCurrentIndex(widgets["rate_combo"].findData(250))
        widgets["rpm_combo"].setCurrentIndex(widgets["rpm_combo"].findData(360))
        widgets["gap3_bytes_spin"].setValue(26)

    widgets["interleave_spin"].setValue(1)
    widgets["id_start_spin"].setValue(1)
    widgets["iam_present_check"].setChecked(True)
    widgets["gap1_bytes_spin"].setValue(0)
    widgets["gap2_bytes_spin"].setValue(0)
    widgets["cskew_spin"].setValue(0)
    widgets["hskew_spin"].setValue(0)


def _populate_params_from_profile(profile: Any, widgets: dict[str, QWidget]) -> None:
    """
    Populates the format parameter widgets from a format profile object.

    Args:
        profile: The format profile object.
        widgets: A dictionary of the format parameter widgets.
    """
    try:
        if not (
            profile
            and profile.physical_format
            and profile.physical_format.track_formats
        ):
            return

        pf = profile.physical_format
        tf = pf.track_formats[0]

        widgets["cylinders_spin"].setValue(pf.cylinders)
        widgets["heads_spin"].setValue(pf.heads)
        widgets["sectors_spin"].setValue(tf.sectors_per_track)
        for key, value in (
            ("bytes_per_sector", pf.bytes_per_sector),
            ("encoding", tf.encoding),
            ("rate", tf.rate),
            ("rpm", pf.rpm),
        ):
            combo = widgets[f"{key}_combo"]
            if combo.findData(value) < 0:
                combo.addItem(str(value), value)
            combo.setCurrentIndex(combo.findData(value))
        widgets["interleave_spin"].setValue(tf.interleave)

        val_id_start = getattr(tf, "id_start", 1)
        widgets["id_start_spin"].setValue(
            val_id_start if val_id_start is not None else 1
        )
        widgets["iam_present_check"].setChecked(getattr(tf, "iam_present", True))

        for attr_name in ["gap1_bytes", "gap2_bytes", "gap3_bytes", "cskew", "hskew"]:
            val = getattr(tf, attr_name, None)
            widgets[f"{attr_name}_spin"].setValue(val if val is not None else 0)

    except Exception as e:
        logger.error(f"Error setting format parameters from profile: {e}")


# Presets affect delays only. Pin 2 depends on the specific drive wiring.
_TIMING_PRESETS = (
    ("Board defaults", DriveSettings(), None),
    ("Belt drive", DriveSettings(50000, 25000, 15, 1000), None),
    # SA400 OEM manual, figures 3 and 4. GW waits one step plus settle.
    ("Shugart SA400", DriveSettings(50000, 40000, 15, 1000), None),
    # 88-MDS TP-4 and drive specs, 8800b service manual pp. 70, 112.
    ("Altair 88-MDS", DriveSettings(50000, 45000, 5, 1000), "mits.mini"),
    # Pertec FD400 OEM table 1-1. Allow for a cold start.
    ("Pertec FD400", DriveSettings(50000, 10000, 20, 5000), "mits.8"),
)


class DriveSettingsDialog(QDialog):
    """Edit session overrides without connecting to a Greaseweazle."""

    def __init__(
        self,
        settings: DriveSettings,
        parent: QWidget,
        *,
        mits_format: Optional[str] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Drive settings")
        self.setMinimumWidth(380)
        layout = QVBoxLayout(self)
        timing = QGroupBox("Drive timing")
        form = QFormLayout(timing)
        self.timing_preset = QComboBox()
        self.timing_preset.setPlaceholderText("Custom")
        self.timing_preset.setToolTip(
            "Choose a preset or edit any delay below. Presets leave pin 2 unchanged."
        )
        for name, values, recording in _TIMING_PRESETS:
            if recording is None or recording == mits_format:
                self.timing_preset.addItem(name, values)
        form.addRow("Timing preset", self.timing_preset)
        self.select_us = self._delay(form, "Drive select (µs)")
        self.step_us = self._delay(form, "Step interval (µs)")
        self.settle_ms = self._delay(form, "Head settle (ms)")
        self.motor_ms = self._delay(form, "Motor spin-up (ms)")
        self.min_pre_write_us = self._delay(form, "Min. before write (µs)")
        self.min_post_write_us = self._delay(form, "Min. after write (µs)")
        self.min_pre_write_us.setToolTip(
            "Minimum delay after changing heads before writing. Longer board delays are kept."
        )
        self.min_post_write_us.setToolTip(
            "Minimum delay after writing before moving or changing heads. Longer board delays are kept."
        )
        self._timing_fields = {
            "select_us": self.select_us,
            "step_us": self.step_us,
            "settle_ms": self.settle_ms,
            "motor_ms": self.motor_ms,
            "min_pre_write_us": self.min_pre_write_us,
            "min_post_write_us": self.min_post_write_us,
        }
        self.timing_preset.currentIndexChanged.connect(self._apply_preset)
        for spin in self._timing_fields.values():
            spin.valueChanged.connect(self._sync_preset)
        layout.addWidget(timing)

        pin_form = QFormLayout()
        self.pin2 = QComboBox()
        self.pin2.addItem("Unchanged", None)
        self.pin2.addItem("High (H)", True)
        self.pin2.addItem("Low (L)", False)
        if mits_format == "mits.8":
            self.pin2.addItem("TG43 · 8-inch write current", "tg43")
            guidance = (
                "TG43 drives pin 2 low from track 43 during writes. "
                "Check the drive and adapter wiring. Leave pin 2 unchanged "
                "if your adapter generates TG43."
            )
        else:
            guidance = "Pin 2 behavior varies by drive. Check the drive manual before changing it."
        pin_form.addRow("Pin 2", self.pin2)
        layout.addLayout(pin_form)
        hint = QLabel(guidance)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.reset_button = buttons.addButton(
            "Reset all", QDialogButtonBox.ButtonRole.ResetRole
        )
        self.reset_button.setToolTip("Clear all timing and pin 2 overrides.")
        self.reset_button.setAutoDefault(False)
        self.reset_button.clicked.connect(lambda: self._load(DriveSettings()))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._load(settings)

    @staticmethod
    def _delay(form: QFormLayout, label: str) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(-1, 65535)
        spin.setSpecialValueText("Board default")
        spin.setToolTip(
            "Clear the field to use the board setting. Zero means no delay."
        )

        def clear_if_empty(text):
            if not text:
                spin.setValue(-1)
                spin.selectAll()

        spin.lineEdit().textEdited.connect(clear_if_empty)
        form.addRow(label, spin)
        return spin

    def _load(self, settings: DriveSettings) -> None:
        self.pin2.setCurrentIndex(
            self.pin2.findData("tg43" if settings.tg43 else settings.pin2)
        )
        self._load_timing(settings)
        self._sync_preset()

    def _load_timing(self, settings: DriveSettings) -> None:
        for field, spin in self._timing_fields.items():
            delay = getattr(settings, field)
            with QSignalBlocker(spin):
                spin.setValue(-1 if delay is None else delay)

    def _apply_preset(self, index: int) -> None:
        if index >= 0:
            self._load_timing(self.timing_preset.itemData(index))

    def _sync_preset(self) -> None:
        # A manual edit can match another preset. Never overwrite an
        # in-progress change or move the cursor when updating the label.
        timing = replace(self.get_settings(), pin2=None, tg43=False)
        combo = self.timing_preset
        index = next(
            (i for i in range(combo.count()) if combo.itemData(i) == timing), -1
        )
        with QSignalBlocker(combo):
            combo.setCurrentIndex(index)

    def get_settings(self) -> DriveSettings:
        def delay(spin):
            return None if spin.value() == -1 else spin.value()

        pin = self.pin2.currentData()
        return DriveSettings(
            **{field: delay(spin) for field, spin in self._timing_fields.items()},
            pin2=None if pin == "tg43" else pin,
            tg43=pin == "tg43",
        )


class DriveSelectionDialog(QDialog):
    """A dialog for selecting a floppy drive and its format parameters."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """
        Initializes the DriveSelectionDialog.

        Args:
            parent: The parent widget, if any.
        """
        super().__init__(parent)
        self.setWindowTitle("Open Physical Floppy")
        self.resize(480, 320)
        self.drive_settings = DriveSettings()

        self.format_params_group: QGroupBox
        self.format_widgets: dict[str, QWidget]
        self._init_ui()

    def set_drive_settings(self, settings: DriveSettings) -> None:
        """Restore explicit choices only after selecting the target port and drive."""
        if settings.tg43 and self.mits_format != "mits.8":
            raise ValueError("TG43 requires an 8-inch MITS recording")
        self.drive_settings = settings
        self.settings_hint.setText(settings.summary)
        self.adjustSize()

    def _reset_drive_target(self) -> None:
        """The new mechanism may have different timing and pin 2 wiring."""
        self.allow_writes.setChecked(False)
        if self.drive_settings.active:
            self.set_drive_settings(DriveSettings())

    def _edit_drive_settings(self) -> None:
        dialog = DriveSettingsDialog(
            self.drive_settings, self, mits_format=self.mits_format
        )
        if dialog.exec():
            self.set_drive_settings(dialog.get_settings())
        dialog.deleteLater()

    @property
    def northstar_format(self) -> Optional[str]:
        """Select a hard-sector recording independently of the filesystem."""
        key = self.format_combo.currentData()
        return key if key in NORTHSTAR_RECORDINGS else None

    @property
    def h17_format(self) -> Optional[str]:
        key = self.format_combo.currentData()
        return key if key in H17_FORMATS else None

    @property
    def mits_format(self) -> Optional[str]:
        key = self.format_combo.currentData()
        return key if key in MITS_RECORDINGS else None

    @property
    def recording_options(self) -> dict[str, str]:
        """Pass the chosen recording separately from filesystem detection."""
        for option in ("northstar_format", "h17_format", "mits_format"):
            key = getattr(self, option)
            if key is not None:
                return {option: key}
        return {}

    def get_selection(self) -> tuple[str, str, dict[str, Any]]:
        """
        Gets the user's drive and format selections for opening a physical drive.

        Returns:
            A tuple of (drive_letter, drive_size, format_info). A hard-sector
            recording still uses automatic filesystem detection. Only custom
            geometries and named filesystem profiles populate format_info.
        """
        drive_letter = self.drive_combo.currentData()
        drive_size = self.size_combo.currentData()
        format_key = self.format_combo.currentData()

        format_info: dict[str, Any] = {}

        if format_key == "custom":
            format_info = {
                "cylinders": self.format_widgets["cylinders_spin"].value(),
                "heads": self.format_widgets["heads_spin"].value(),
                "sectors_per_track": self.format_widgets["sectors_spin"].value(),
                "bytes_per_sector": (
                    self.format_widgets["bytes_per_sector_combo"].currentData()
                ),
                "encoding": self.format_widgets["encoding_combo"].currentData(),
                "rate": self.format_widgets["rate_combo"].currentData(),
                "rpm": self.format_widgets["rpm_combo"].currentData(),
                "interleave": self.format_widgets["interleave_spin"].value(),
                "id_start": self.format_widgets["id_start_spin"].value(),
                "iam_present": (self.format_widgets["iam_present_check"].isChecked()),
            }
            for key in ["gap1_bytes", "gap2_bytes", "gap3_bytes", "cskew", "hskew"]:
                value = self.format_widgets[f"{key}_spin"].value()
                format_info[key] = value if value != 0 else None
        elif format_key is not None and not self.recording_options:
            # A predefined profile was selected (Auto-detect stores None).
            format_info = {"format_name": format_key}

        return drive_letter, drive_size, format_info

    def _create_buttons(self, layout: QVBoxLayout) -> None:
        """Creates the OK and Cancel buttons."""
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        layout.addWidget(buttons)

    def _create_drive_selection_widgets(self, layout: QVBoxLayout) -> None:
        """Creates widgets for drive selection."""
        form = QFormLayout()
        self.device = QLineEdit()
        self.device.setPlaceholderText("Auto-detect Greaseweazle")
        self.device.setToolTip("Optional serial port, e.g. COM4 or /dev/ttyACM0")
        form.addRow("Device port", self.device)
        self.drive_combo = QComboBox()
        for letter in ("A", "B", "0", "1", "2", "3"):
            name = (
                f"PC drive {letter}" if letter.isalpha() else f"Shugart select {letter}"
            )
            self.drive_combo.addItem(name, letter)
        form.addRow("Drive", self.drive_combo)
        self.size_combo = QComboBox()
        for size in ("3.5", "5.25", "8"):
            self.size_combo.addItem(f'{size}"', size)
        self.size_combo.currentIndexChanged.connect(self._update_format_list)
        form.addRow("Drive size", self.size_combo)
        self.format_combo = QComboBox()
        self.format_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.format_combo.setMinimumContentsLength(32)
        form.addRow("Disk format", self.format_combo)
        layout.addLayout(form)
        self.recording_hint = QLabel()
        self.recording_hint.setWordWrap(True)
        layout.addWidget(self.recording_hint)
        self.double_step = QCheckBox()
        self.double_step.toggled.connect(self._update_format_list)
        layout.addWidget(self.double_step)
        settings = QHBoxLayout()
        self.settings_button = QPushButton("Drive settings…")
        self.settings_button.setAutoDefault(False)
        self.settings_button.clicked.connect(self._edit_drive_settings)
        settings.addWidget(self.settings_button)
        self.settings_hint = QLabel(self.drive_settings.summary)
        self.settings_hint.setWordWrap(True)
        settings.addWidget(self.settings_hint, 1)
        layout.addLayout(settings)

    def _init_ui(self) -> None:
        """Keep the drive selection and buttons visible on smaller screens."""
        main_layout = QVBoxLayout(self)
        self.setMinimumWidth(440)
        self._create_drive_selection_widgets(main_layout)

        self.format_params_group, self.format_widgets = (
            _create_format_parameters_group()
        )
        self.params_area = QScrollArea()
        self.params_area.setWidgetResizable(True)
        self.params_area.setWidget(self.format_params_group)
        self.params_area.setMinimumHeight(240)
        self.params_area.setMaximumHeight(360)
        main_layout.addWidget(self.params_area)

        self.allow_writes = QCheckBox("Enable experimental writes for this session")
        main_layout.addWidget(self.allow_writes)
        self.access_hint = QLabel()
        self.access_hint.setWordWrap(True)
        main_layout.addWidget(self.access_hint)
        self.allow_writes.toggled.connect(self._update_access_hint)
        self.device.textChanged.connect(self._reset_drive_target)
        self.drive_combo.currentIndexChanged.connect(self._reset_drive_target)
        self.size_combo.currentIndexChanged.connect(self._reset_drive_target)
        self._update_access_hint()
        self._create_buttons(main_layout)
        self.ok_button.setText("Open")
        self._update_format_list()
        self.format_combo.currentIndexChanged.connect(self._on_format_changed)

    def _update_access_hint(self) -> None:
        self.access_hint.setText(
            "Use expendable disks only. A failed write can permanently damage data."
            if self.allow_writes.isChecked()
            else "Opens read-only. Use File → Close Disk before swapping floppies."
        )
        self.adjustSize()

    def _on_format_changed(self) -> None:
        """
        Handles changes in the format selection combo box.

        Enables/disables and populates the format parameters group.
        """
        format_key = self.format_combo.currentData()
        recording = self.northstar_format or self.h17_format or self.mits_format
        if self.drive_settings.tg43 and recording != "mits.8":
            self.set_drive_settings(replace(self.drive_settings, tg43=False))
        tracks = 40
        if recording in MITS_RECORDINGS:
            tracks = 77 if recording == "mits.8" else 35
            _, layout = MITS_RECORDINGS[recording]
            hint = mits_media_hint(recording, double_step=self.double_step.isChecked())
            self.recording_hint.setText(f"{layout}. {hint}")
        elif recording:
            if recording in H17_FORMATS:
                tracks, _ = H17_FORMATS[recording]
                _, layout = H17_RECORDINGS[recording]
                systems = "HDOS and Heath CP/M" if recording == "h17.40.ss" else "HDOS"
            else:
                tracks = 35
                _, layout = NORTHSTAR_RECORDINGS[recording]
                systems = "North Star DOS and CP/M"
            pitch = " Use a 300 RPM, 96 TPI drive." if tracks == 80 else ""
            self.recording_hint.setText(
                f"{layout}. Use a disk with 10 sector holes plus an index hole. "
                f"FatFloppy checks for {systems}.{pitch}"
            )
        self.recording_hint.setVisible(recording is not None)
        self.double_step.setVisible(
            self.size_combo.currentData() == "5.25" and tracks <= 40
        )
        self.double_step.setText(
            f"{tracks}-track disk in an 80-track drive (double step, read-only)"
        )
        is_custom = format_key == "custom"
        self.format_params_group.setEnabled(is_custom)
        self.params_area.setVisible(is_custom)
        self.adjustSize()

        if is_custom:
            _set_default_parameters_for_size(
                self.size_combo.currentData(), self.format_widgets
            )
        elif format_key is not None and not recording:
            try:
                from ..core.filesystem_registry import FilesystemRegistry

                all_formats = FilesystemRegistry.get_all_formats()
                profile = all_formats.get(format_key)
                _populate_params_from_profile(profile, self.format_widgets)
            except Exception as e:
                logger.error(f"Error loading format definition for '{format_key}': {e}")

    def _update_format_list(self) -> None:
        """
        Updates the list of available formats based on the selected drive size.
        """
        current_data = self.format_combo.currentData()
        self.format_combo.clear()
        drive_size = self.size_combo.currentData()
        self.format_combo.addItem(
            "Auto-detect (soft sectors)"
            if drive_size in ("5.25", "8")
            else "Auto-detect",
            None,
        )
        self.format_combo.addItem("Custom...", "custom")
        if drive_size != "5.25":
            with QSignalBlocker(self.double_step):
                self.double_step.setChecked(False)
        stepping = self.double_step.isChecked()
        if drive_size == "5.25":
            for key in (*NORTHSTAR_RECORDINGS, *H17_RECORDINGS):
                if stepping and key in H17_FORMATS and H17_FORMATS[key][0] > 40:
                    continue
                self.format_combo.addItem(recording_label(key), key)
        if drive_size in ("5.25", "8"):
            key = "mits.8" if drive_size == "8" else "mits.mini"
            self.format_combo.addItem(recording_label(key), key)
        if stepping:
            self.allow_writes.setChecked(False)
        self.allow_writes.setEnabled(not stepping)
        self.format_widgets["cylinders_spin"].setMaximum(40 if stepping else 84)
        self.format_widgets["rpm_combo"].setEnabled(not stepping)

        try:
            from ..core.drivers.greaseweazle import supports_physical_profile
            from ..core.filesystem_registry import FilesystemRegistry

            all_formats = FilesystemRegistry.get_all_formats()
            for name, profile in all_formats.items():
                if drive_size in profile.media_sizes and supports_physical_profile(
                    profile, double_step=stepping
                ):
                    self.format_combo.addItem(f"{profile.description} ({name})", name)
        except Exception as e:
            logger.error(f"Error loading format definitions: {e}")

        if current_data is not None:
            idx = self.format_combo.findData(current_data)
            if idx != -1:
                self.format_combo.setCurrentIndex(idx)

        self._on_format_changed()


class CreateImageDialog(QDialog):
    """A dialog for creating a new blank disk image file with specified parameters."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """
        Initializes the CreateImageDialog.

        Args:
            parent: The parent widget, if any.
        """
        super().__init__(parent)
        self.setWindowTitle("Create Disk Image")
        self._suggested_name = ""
        self._chosen_output = None
        self._loading_profile = False
        self._geometry_controller = None

        self.format_params_group: QGroupBox
        self.format_widgets: dict[str, QWidget]
        self._init_ui()

    def get_selection(self) -> tuple[str, dict[str, Any], str, str]:
        """
        Gets the user's selections for creating a new disk image.

        Returns:
            A tuple containing the full file path, format information dictionary,
            volume label, and output format type (driver type string like "IMG" or "IMD").

        Raises:
            ValueError: If the directory or file name is not provided, or if
                        the specified path is a directory.
        """
        directory = self.directory_input.text().strip()
        file_name = self.file_name_input.text().strip()
        if not directory or not file_name:
            raise ValueError("Both directory and file name must be provided.")

        file_path = Path(directory) / file_name
        if file_path.is_dir():
            raise ValueError(
                f"The path '{file_path}' is a directory. Please specify a "
                f"valid file name."
            )

        volume_label = self.volume_label_input.text().strip().upper() or "NO NAME"

        from ..core.driver_factory import DriverFactory

        self._match_typed_extension()
        output = self.extension_combo.currentData()
        if not output:
            raise ValueError("No image format supports the selected geometry.")
        suffix = file_path.suffix.lower()
        if (
            suffix in DriverFactory.get_extension_to_drivers_map()
            and suffix != output[0]
        ):
            raise ValueError(f"{suffix} cannot represent this image layout.")
        return str(file_path), self._format_info(), volume_label, output[1]

    def _format_info(self) -> dict[str, Any]:
        format_info: dict[str, Any] = {}

        if self.advanced_checkbox.isChecked():
            from ..core.filesystem_registry import FilesystemRegistry

            base_name = self.format_combo.currentData()
            base_profile = FilesystemRegistry.get_all_formats().get(base_name)
            if not base_profile or not base_profile.get_filesystem_type():
                raise ValueError(
                    "Select a filesystem profile for custom image creation."
                )
            format_info = {
                "base_profile_name": base_name,
                "filesystem_type": base_profile.get_filesystem_type(),
                "cylinders": self.format_widgets["cylinders_spin"].value(),
                "heads": self.format_widgets["heads_spin"].value(),
                "sectors_per_track": self.format_widgets["sectors_spin"].value(),
                "bytes_per_sector": (
                    self.format_widgets["bytes_per_sector_combo"].currentData()
                ),
                "encoding": self.format_widgets["encoding_combo"].currentData(),
                "rate": self.format_widgets["rate_combo"].currentData(),
                "rpm": self.format_widgets["rpm_combo"].currentData(),
                "interleave": self.format_widgets["interleave_spin"].value(),
                "id_start": self.format_widgets["id_start_spin"].value(),
                "iam_present": (self.format_widgets["iam_present_check"].isChecked()),
            }
            for key in ["gap1_bytes", "gap2_bytes", "gap3_bytes", "cskew", "hskew"]:
                value = self.format_widgets[f"{key}_spin"].value()
                format_info[key] = value if value != 0 else None
        else:
            profile_name = self.format_combo.currentData()
            if not profile_name:
                raise ValueError(
                    "A format profile must be selected if not using advanced settings."
                )
            format_info = {"profile_name": profile_name}

        return format_info

    def _create_advanced_settings_widgets(self, layout: QVBoxLayout) -> None:
        """Creates the 'Advanced Settings' checkbox."""
        self.advanced_checkbox = QCheckBox("Advanced Settings (Custom Geometry)")
        self.advanced_checkbox.stateChanged.connect(self._toggle_advanced_settings)
        layout.addWidget(self.advanced_checkbox)

    def _create_buttons(self, layout: QVBoxLayout) -> None:
        """Creates the OK and Cancel buttons."""
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addStretch()
        layout.addWidget(buttons)

    def _create_file_path_widgets(self, layout: QVBoxLayout) -> None:
        """Creates widgets for selecting the output directory and file name."""
        directory_layout = QHBoxLayout()
        directory_layout.addWidget(QLabel("Directory:"))
        self.directory_input = QLineEdit()
        self.directory_input.setPlaceholderText("Select or enter directory")
        directory_layout.addWidget(self.directory_input)
        self.select_directory_button = QPushButton("...")
        self.select_directory_button.clicked.connect(self._select_directory)
        directory_layout.addWidget(self.select_directory_button)
        layout.addLayout(directory_layout)

        file_name_layout = QHBoxLayout()
        file_name_layout.addWidget(QLabel("File Name:"))
        self.file_name_input = QLineEdit()
        self.file_name_input.setPlaceholderText("Enter file name")
        file_name_layout.addWidget(self.file_name_input)
        self.extension_combo = QComboBox()
        self.extension_combo.currentIndexChanged.connect(self._on_output_changed)
        self.file_name_input.editingFinished.connect(self._match_typed_extension)
        file_name_layout.addWidget(self.extension_combo)
        layout.addLayout(file_name_layout)

    def _create_format_widgets(self, layout: QVBoxLayout) -> None:
        """Creates widgets for format selection."""
        format_layout = QHBoxLayout()
        format_layout.addWidget(QLabel("Format:"))
        self.format_combo = QComboBox()
        format_layout.addWidget(self.format_combo)
        format_layout.addStretch()
        layout.addLayout(format_layout)

    def _create_size_widgets(self, layout: QVBoxLayout) -> None:
        """Creates widgets for disk size selection."""
        from ..core.filesystem_registry import FilesystemRegistry

        size_layout = QHBoxLayout()
        size_layout.addWidget(QLabel("Disk Size:"))
        self.size_combo = QComboBox()
        self.size_combo.addItem('3.5"', "3.5")
        self.size_combo.addItem('5.25"', "5.25")
        self.size_combo.addItem('8"', "8")
        self.size_combo.addItem("Logical blocks", "logical")
        if any(
            not p.media_sizes for p in FilesystemRegistry.get_all_formats().values()
        ):
            self.size_combo.addItem("Other", "other")
        self.size_combo.currentIndexChanged.connect(self._update_format_list)
        size_layout.addWidget(self.size_combo)
        size_layout.addStretch()
        layout.addLayout(size_layout)

    def _create_volume_label_widgets(self, layout: QVBoxLayout) -> None:
        """Creates the widget for entering a volume label."""
        volume_label_layout = QHBoxLayout()
        volume_label_layout.addWidget(QLabel("Volume Label:"))
        self.volume_label_input = QLineEdit()
        self.volume_label_input.setMaxLength(11)
        volume_label_layout.addWidget(self.volume_label_input)
        volume_label_layout.addStretch()
        layout.addLayout(volume_label_layout)

    def _init_ui(self) -> None:
        """Initializes and lays out the UI components."""
        main_layout = QVBoxLayout()

        self._create_size_widgets(main_layout)
        self._create_format_widgets(main_layout)
        self._create_file_path_widgets(main_layout)
        self._create_advanced_settings_widgets(main_layout)

        self.format_params_group, self.format_widgets = (
            _create_format_parameters_group()
        )
        self.format_widgets["cylinders_spin"].setMaximum(1000)
        main_layout.addWidget(self.format_params_group)

        self._create_volume_label_widgets(main_layout)

        self._update_format_list()
        self.format_combo.currentIndexChanged.connect(self._on_format_changed)
        for widget in self.format_widgets.values():
            if isinstance(widget, QSpinBox):
                widget.valueChanged.connect(self._populate_extension_combo)
            elif isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._populate_extension_combo)

        self._create_buttons(main_layout)
        self.setLayout(main_layout)
        self._toggle_advanced_settings()

    def _on_format_changed(self) -> None:
        from ..core.filesystem_registry import FilesystemRegistry

        self._loading_profile = True
        try:
            profile = FilesystemRegistry.get_all_formats().get(
                self.format_combo.currentData()
            )
            if profile:
                _populate_params_from_profile(profile, self.format_widgets)
            else:
                _set_default_parameters_for_size(
                    self.size_combo.currentData(), self.format_widgets
                )
        finally:
            self._loading_profile = False
        self._populate_extension_combo()

    def _populate_extension_combo(self) -> None:
        """Offer only encoders that can represent the selected track layout."""
        from ..core.controller import DiskController
        from ..core.driver_factory import DriverFactory
        from ..core.filesystem_registry import FilesystemRegistry

        if self._loading_profile:
            return
        profile = FilesystemRegistry.get_all_formats().get(
            self.format_combo.currentData()
        )
        options = {}
        if profile:
            geometry = profile.physical_format
            if self.advanced_checkbox.isChecked():
                # Use the same zone and sector-ID rules as the eventual create.
                if self._geometry_controller is None:
                    self._geometry_controller = DiskController()
                try:
                    geometry = self._geometry_controller._create_physical_format(
                        self._format_info(), profile
                    )
                except ValueError:
                    geometry = None
            if geometry:
                options = DriverFactory.image_outputs(geometry)

        with QSignalBlocker(self.extension_combo):
            self.extension_combo.clear()
            indices = {}
            for name, (description, extensions) in options.items():
                for ext in extensions:
                    indices[ext, name] = self.extension_combo.count()
                    self.extension_combo.addItem(f"{ext} ({description})", (ext, name))
            defaults = [
                (options[name][1][0], name)
                for name in ("CBM", "MITS_DSK", "IMG")
                if name in options
            ]
            for choice in [self._chosen_output, *defaults]:
                if choice in indices:
                    self.extension_combo.setCurrentIndex(indices[choice])
                    break
            if self.file_name_input.text() != self._suggested_name:
                self._match_typed_extension()
        self._update_file_name()

    def _on_output_changed(self) -> None:
        self._chosen_output = self.extension_combo.currentData()
        self._update_file_name()

    def _match_typed_extension(self) -> None:
        """Honor a manually entered suffix when it identifies an available encoder."""
        suffix = Path(self.file_name_input.text().strip()).suffix.lower()
        current = self.extension_combo.currentData()
        if not current or not suffix or current[0] == suffix:
            return
        for i in range(self.extension_combo.count()):
            if self.extension_combo.itemData(i)[0] == suffix:
                self.extension_combo.setCurrentIndex(i)
                return

    def _select_directory(self) -> None:
        """Opens a dialog to select a directory."""
        start_dir = self.directory_input.text() or str(Path.home())
        directory = QFileDialog.getExistingDirectory(
            self, "Select Directory", start_dir
        )
        if directory:
            self.directory_input.setText(directory)

    def _toggle_advanced_settings(self) -> None:
        """
        Shows or hides the advanced format parameters group.

        Based on the state of the 'Advanced Settings' checkbox.
        """
        is_checked = self.advanced_checkbox.isChecked()
        self.format_params_group.setVisible(is_checked)
        self._populate_extension_combo()
        self.adjustSize()

    def _update_file_name(self) -> None:
        from ..core.driver_factory import DriverFactory

        output = self.extension_combo.currentData()
        if not output:
            return
        extension = output[0]
        current = self.file_name_input.text().strip()
        if not current or current == self._suggested_name:
            self._suggested_name = f"{self.format_combo.currentData()}{extension}"
            self.file_name_input.setText(self._suggested_name)
        elif (
            Path(current).suffix.lower() != extension
            and Path(current).suffix.lower()
            in DriverFactory.get_extension_to_drivers_map()
        ):
            self.file_name_input.setText(str(Path(current).with_suffix(extension)))

    def _update_format_list(self) -> None:
        """List writable filesystems with declared support for this medium."""
        from ..core.filesystem_registry import FilesystemRegistry

        size = self.size_combo.currentData()
        defaults = {
            "3.5": "ibm_3.5_1.44m",
            "5.25": "ibm_5.25_360k",
            "8": "ibm_8_250k",
            "logical": "rt11_logical_494",
        }
        with QSignalBlocker(self.format_combo):
            current = self.format_combo.currentData()
            self.format_combo.clear()
            for name, profile in FilesystemRegistry.get_all_formats().items():
                if (
                    size not in (profile.media_sizes or ("other",))
                    or profile.physical_format.read_only_image
                ):
                    continue
                fs_type = profile.get_filesystem_type()
                if not fs_type:
                    continue
                fs = FilesystemRegistry.get_by_name(fs_type)
                if fs and getattr(fs, "read_only", False) is not True:
                    self.format_combo.addItem(f"{profile.description} ({name})", name)

            for choice in (current, defaults.get(size)):
                index = self.format_combo.findData(choice)
                if index >= 0:
                    self.format_combo.setCurrentIndex(index)
                    break
        self._on_format_changed()


class SaveAsDialog(QDialog):
    """A dialog for saving the current disk image to a different format/location."""

    def __init__(
        self,
        current_source: Optional[str],
        current_driver_type: str,
        parent: Optional[QWidget] = None,
        geometry=None,
    ) -> None:
        """
        Initializes the SaveAsDialog.

        Args:
            current_source: Current file path or source identifier.
            current_driver_type: Current driver type (IMG, IMD, etc.).
            parent: The parent widget, if any.
            geometry: The source layout to be stored by the output driver.
        """
        super().__init__(parent)
        self.setWindowTitle("Save Disk Image As")
        self.resize(500, 200)

        from ..core.driver_factory import DriverFactory

        self.current_driver_type = current_driver_type.upper()
        self.current_source = (
            Path(current_source)
            if current_source and self.current_driver_type != "PHYSICAL"
            else None
        )
        self._outputs = DriverFactory.image_outputs(
            geometry,
            self.current_driver_type if self.current_source else None,
        )

        self._required_copy_suffix = None
        controller = getattr(parent, "controller", None)
        driver = getattr(controller, "driver", None)
        self._northstar_capture = (
            self.current_driver_type == "PHYSICAL" and is_northstar(geometry)
        )
        # A 10 × 256-byte geometry also occurs on soft-sector Heath disks.
        self._h17_capture = (
            self.current_driver_type == "PHYSICAL"
            and getattr(driver, "h17_format", None) in H17_FORMATS
        )
        self._mits_capture = (
            self.current_driver_type == "PHYSICAL"
            and getattr(driver, "mits_format", None) in MITS_RECORDINGS
        )
        if self._mits_capture:
            self._outputs = {"MITS_DSK": ("MITS Altair disk", [".dsk"])}
            self._required_copy_suffix = ".dsk"
        elif self._h17_capture:
            self._outputs = {"H17": ("Heathkit H17 disk", [".h17disk", ".h17"])}
            if getattr(driver, "h17_raw_export", False) is True:
                self._outputs["IMG"] = ("Raw sector data", [".h8d", ".img", ".dsk"])
        elif self._northstar_capture:
            # Preserve the controller-order sectors in a raw NSI. An unknown
            # filesystem cannot distinguish this geometry on a generic .img.
            fs = getattr(controller, "filesystem", None)
            extensions = [".nsi"]
            if getattr(fs, "filesystem_type", None) in ("NSDOS", "CPM"):
                extensions.extend((".dsk", ".img"))
            else:
                self._required_copy_suffix = ".nsi"
            self._outputs = {"IMG": ("North Star sector image", extensions)}
        elif (
            self.current_source
            and driver
            and driver.driver_type == self.current_driver_type
        ):
            try:
                driver.validate_conversion_source()
            except (OSError, ValueError) as exc:
                # A decoded conversion can discard irreplaceable frame metadata.
                self._outputs = {
                    k: v
                    for k, v in self._outputs.items()
                    if k == self.current_driver_type
                }
                self.setToolTip(str(exc))
            self._required_copy_suffix = getattr(driver, "required_copy_suffix", None)
            if self._required_copy_suffix:
                self._outputs = {
                    self.current_driver_type: (
                        driver.driver_description,
                        [self._required_copy_suffix],
                    )
                }
        self._init_ui()

    def get_selection(self) -> tuple[str, str]:
        """
        Gets the user's selections for saving the disk image.

        Returns:
            A tuple containing (file_path, driver_type).

        Raises:
            ValueError: If the directory or file name is not provided.
        """
        directory = self.directory_input.text().strip()
        file_name = self.file_name_input.text().strip()

        if not directory or not file_name:
            raise ValueError("Both directory and file name must be provided.")

        file_path = Path(directory) / file_name

        if self.current_source and file_path.resolve() == self.current_source.resolve():
            raise ValueError("Select a different file to save a copy.")

        self._match_typed_extension()
        driver_type = self.driver_combo.currentData()
        if not driver_type:
            raise ValueError("No image format supports this disk layout.")
        from ..core.driver_factory import DriverFactory

        suffix = file_path.suffix.lower()
        if self._required_copy_suffix and suffix != self._required_copy_suffix:
            raise ValueError(
                f"Keep the {self._required_copy_suffix} extension to reopen this image safely."
            )
        if suffix not in self._outputs[driver_type][1]:
            if self._h17_capture:
                raise ValueError("Use .h17disk or .h17 to keep the H17 sector headers.")
            if self._northstar_capture:
                raise ValueError("Use .nsi, .dsk or .img to save this North Star disk.")
            if suffix in DriverFactory.get_extension_to_drivers_map():
                raise ValueError(f"{suffix} cannot represent this image layout.")
        return str(file_path), driver_type

    def _create_buttons(self, layout: QVBoxLayout) -> None:
        """Creates the OK and Cancel buttons."""
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addStretch()
        layout.addWidget(buttons)

    def _create_driver_selection_widgets(self, layout: QVBoxLayout) -> None:
        """Creates widgets for output format/driver selection."""
        driver_layout = QHBoxLayout()
        driver_layout.addWidget(QLabel("Output Format:"))

        self.driver_combo = QComboBox()
        self._populate_driver_combo()
        self.driver_combo.currentIndexChanged.connect(self._on_driver_changed)

        driver_layout.addWidget(self.driver_combo)
        driver_layout.addStretch()
        layout.addLayout(driver_layout)
        if self._mits_capture or self._h17_capture:
            if self._mits_capture:
                message = (
                    "DSK preserves all 137 bytes per sector, including the header, "
                    "checksum and file links."
                )
            else:
                message = (
                    "H17 preserves sector headers, volume numbers and sector order."
                )
                if "IMG" in self._outputs:
                    message += " Raw images contain only the 256-byte sector data."
            self.capture_hint = QLabel(message)
            self.capture_hint.setWordWrap(True)
            layout.addWidget(self.capture_hint)

    def _create_file_path_widgets(self, layout: QVBoxLayout) -> None:
        """Creates widgets for selecting the output directory and file name."""
        directory_layout = QHBoxLayout()
        directory_layout.addWidget(QLabel("Directory:"))
        self.directory_input = QLineEdit()
        self.directory_input.setPlaceholderText("Select or enter directory")

        directory = self.current_source.parent if self.current_source else Path.home()
        self.directory_input.setText(str(directory))

        directory_layout.addWidget(self.directory_input)

        self.select_directory_button = QPushButton("...")
        self.select_directory_button.clicked.connect(self._select_directory)
        directory_layout.addWidget(self.select_directory_button)
        layout.addLayout(directory_layout)

        file_name_layout = QHBoxLayout()
        file_name_layout.addWidget(QLabel("File Name:"))
        self.file_name_input = QLineEdit()
        self.file_name_input.setPlaceholderText("Enter file name")

        self.file_name_input.editingFinished.connect(self._match_typed_extension)

        file_name_layout.addWidget(self.file_name_input)
        layout.addLayout(file_name_layout)

    def _init_ui(self) -> None:
        """Initializes and lays out the UI components."""
        main_layout = QVBoxLayout()

        self._create_driver_selection_widgets(main_layout)
        self._create_file_path_widgets(main_layout)
        self._create_buttons(main_layout)

        self.setLayout(main_layout)

        self._on_driver_changed()

    def _on_driver_changed(self) -> None:
        """Keep the source stem and choose an extension for this output."""
        from ..core.driver_factory import DriverFactory

        driver = self.driver_combo.currentData()
        if not driver:
            return
        extensions = self._outputs[driver][1]
        extension = extensions[0]
        if (
            self.current_source
            and driver == self.current_driver_type
            and self.current_source.suffix.lower() in extensions
        ):
            extension = self.current_source.suffix
        current = self.file_name_input.text().strip()
        if current:
            suffix = Path(current).suffix
            if suffix.lower() in DriverFactory.get_extension_to_drivers_map():
                current = current[: -len(suffix)]
        else:
            current = (
                f"{self.current_source.stem}-copy" if self.current_source else "disk"
            )
        self.file_name_input.setText(current + extension)

    def _match_typed_extension(self) -> None:
        """Keep the selected encoder if more than one driver uses the suffix."""
        suffix = Path(self.file_name_input.text().strip()).suffix.lower()
        current = self.driver_combo.currentData()
        if not current or suffix in self._outputs[current][1]:
            return
        for name, (_, extensions) in self._outputs.items():
            if suffix in extensions:
                with QSignalBlocker(self.driver_combo):
                    self.driver_combo.setCurrentIndex(self.driver_combo.findData(name))
                break

    def _populate_driver_combo(self) -> None:
        """Prefer a same-format copy or a capture that preserves sector headers."""
        self.driver_combo.clear()
        for name, (description, extensions) in self._outputs.items():
            display = f"{description} ({', '.join(extensions)})"
            self.driver_combo.addItem(display, name)
        for preferred in (
            self.current_driver_type,
            "H17" if self._h17_capture else "IMG",
        ):
            index = self.driver_combo.findData(preferred)
            if index >= 0:
                self.driver_combo.setCurrentIndex(index)
                break

    def _select_directory(self) -> None:
        """Opens a dialog to select a directory."""
        start_dir = self.directory_input.text() or str(Path.home())
        directory = QFileDialog.getExistingDirectory(
            self, "Select Directory", start_dir
        )
        if directory:
            self.directory_input.setText(directory)
