# src/fatfloppy/gui/managers/disk_manager.py
"""
Manages disk-related operations including opening, creating, and visualizing disks.
"""

import copy
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QMainWindow, QMessageBox

from ...core.controller import DiskController
from ...core.filesystem_registry import FilesystemRegistry
from ...core.mits_mount import is_mits_drive
from ..dialogs import SaveAsDialog, recording_label
from ..physical_io import hard_sector_recording, run_physical_io


@dataclass
class FilesystemSummary:
    display: dict[str, Any]
    space: Optional[tuple[int, int]]
    units: list[int]
    unit_size: int


class DiskManager(QObject):
    """Handles all disk-related operations for the GUI application."""

    disk_opened = pyqtSignal(str)
    disk_closed = pyqtSignal()
    status_message = pyqtSignal(str)
    error_occurred = pyqtSignal(str, str)
    geometry_updated = pyqtSignal()
    filesystem_updated = pyqtSignal()
    map_update_needed = pyqtSignal()

    def __init__(self, parent: "QMainWindow") -> None:
        """
        Initialize the disk manager.

        Args:
            parent: The main window that owns this manager.
        """
        super().__init__(parent)
        self.parent = parent
        self.logger: logging.Logger = parent.logger

        self.current_head: int = 0
        self.busy_units: list[Any] = []
        self.free_space: int = 0
        self.total_space: int = 0
        self.selected_file_path: Optional[str] = None
        self.selected_file_units: list[int] = []
        self.selected_control_units: list[int] = []

    def clear_file_selection(self) -> None:
        """Clears the currently selected file highlighting on disk map."""
        self.selected_file_path = None
        self.selected_file_units = []
        self.selected_control_units = []
        self.map_update_needed.emit()

    def _flush_before_replacement(self) -> None:
        controller = self.parent.controller
        if controller and controller.pending_physical_writes is True:
            raise OSError(
                "Use File → Close Disk to resolve pending physical writes first."
            )
        if (
            controller
            and getattr(controller.driver, "driver_category", None) != "physical"
        ):
            controller.flush()

    def create_disk_image(self) -> None:
        """Opens dialog to create a new disk image and formats it."""
        from ..dialogs import CreateImageDialog

        self.logger.debug("Attempting to create a new disk image.")
        if not self.parent.editor_manager.confirm_pending_changes():
            return
        dialog = CreateImageDialog(self.parent)
        if not dialog.exec():
            self.logger.debug("Create Disk Image dialog cancelled.")
            return

        try:
            file_path, format_info, volume_label, output_format = dialog.get_selection()
            self.logger.info(
                f"Creating image: {file_path}, format_info: {format_info}, "
                f"volume_label: {volume_label}, output_format: {output_format}"
            )
        except ValueError as e:
            QMessageBox.warning(self.parent, "Warning", str(e))
            self.logger.warning(f"Invalid selection for disk image creation: {e}")
            return

        target = Path(file_path)
        if target.exists() or target.is_symlink():
            reply = QMessageBox.question(
                self.parent,
                "Overwrite File?",
                f"The file '{target.name}' already exists.\n"
                "Do you want to overwrite it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.logger.debug("Image creation cancelled: overwrite declined.")
                return

        try:
            # Get the profile to validate it exists/can be created
            profile = self._get_format_profile(format_info)
            if not profile:
                self.error_occurred.emit(
                    "Error", "Failed to determine format profile for creation."
                )
                self.logger.error(
                    "Failed to get format profile for disk image creation."
                )
                return
            if not profile.physical_format or not profile.filesystem_config:
                self.error_occurred.emit(
                    "Error", "Selected format profile is incomplete for creation."
                )
                self.logger.error(
                    f"Incomplete format profile for creation: {profile.name}"
                )
                return

            # Always create the new image on a fresh controller. Reusing the
            # live controller would make format_disk_media() in-place reformat
            # the currently open disk (or physical floppy) instead of creating
            # a new file. The live controller is only swapped in on success.
            # Flush first: the requested path may replace the currently open
            # image, whose old buffer must not overwrite the new image on close.
            self._flush_before_replacement()
            controller = DiskController()
            format_name = profile.name

            # If this is a custom profile, add it to the controller's known formats
            if "profile_name" not in format_info:
                controller.known_formats[format_name] = profile
                self.logger.debug(
                    f"Temporarily registered custom profile: {format_name}"
                )

            self.status_message.emit(
                f"Creating and formatting disk image: {Path(file_path).name}..."
            )

            # Use the existing format_disk_media method with explicit disk_type
            if controller.format_disk_media(
                format_name=format_name,
                volume_label=volume_label,
                file_path=file_path,
                disk_type=output_format,  # This forces the correct driver!
            ):
                self.logger.info(
                    f"Successfully created and formatted disk image: {file_path}"
                )
                if not self.parent.reset_ui(confirm_changes=False):
                    controller.close_disk()
                    return
                self.parent.controller = controller
                self._finalize_disk_open(file_path, is_image=True)
            else:
                self.error_occurred.emit(
                    "Error", "Failed to create and format disk image."
                )
                self.logger.error(f"Failed to create/format disk image: {file_path}")

        except Exception as e:
            self.error_occurred.emit(
                "Error", f"An unexpected error occurred during image creation: {str(e)}"
            )
            self.logger.exception("Unexpected error during disk image creation.")

    def get_disk_map_data(self) -> dict[str, Any]:
        """
        Gets current data needed for disk map rendering.

        Returns:
            Dictionary containing disk map rendering data.
        """
        return {
            "controller": self.parent.controller,
            "current_head": self.current_head,
            "busy_units": self.busy_units,
            "free_space": self.free_space,
            "total_space": self.total_space,
            "selected_file_units": self.selected_file_units,
            "selected_control_units": self.selected_control_units,
            "selected_file_path": self.selected_file_path,
        }

    def profile_choices(self):
        """Offer distinct inspection mappings on the current disk."""
        c = self.parent.controller
        choices = {}
        if not c or not c.driver or not getattr(c.driver, "file_path", None):
            return choices
        for dpb in getattr(c.filesystem, "inferred_layouts", ()):
            label = (
                f"CP/M · {128 << dpb.bsh} B blocks · {dpb.drm + 1} entries · "
                f"{dpb.off} reserved tracks · skew {dpb.skew}"
            )
            choices[label] = {
                "physical_format": c.physical_format,
                "filesystem_config": dpb,
            }
        candidates = getattr(c.driver, "layout_candidates", ())
        # Include compatible known configurations for raw files where a
        # damaged directory prevented automatic identification.
        for name, profile in c.known_formats.items():
            if candidates and name not in candidates:
                continue
            if not candidates:
                if c.driver.driver_category != "raw":
                    continue
                if profile.physical_format.total_bytes != len(c.driver.image_data):
                    continue
                if (
                    c.filesystem
                    and profile.get_filesystem_type() != c.filesystem.filesystem_type
                ):
                    continue
            choices[f"{profile.description} ({profile.name})"] = {
                "format_name": profile.name
            }
        return choices

    def choose_profile(self):
        from PyQt6.QtWidgets import QInputDialog

        controller = self.parent.controller
        if (
            controller
            and controller.driver
            and controller.driver.driver_category == "physical"
        ):
            self.open_physical_floppy(reopen=True)
            return

        choices = self.profile_choices()
        if not choices:
            return
        label, ok = QInputDialog.getItem(
            self.parent,
            "Reopen with profile",
            "Choose the layout used when the disk was written.\n"
            "A wrong choice can change file contents or damage later writes.",
            list(choices),
            0,
            False,
        )
        if ok and label in choices:
            self.open_disk_image_by_path(
                self.parent.controller.driver.file_path, format_info=choices[label]
            )

    def open_disk_image_by_path(self, file_path: str, *, format_info=None) -> None:
        """
        Opens a disk image file at the specified path.

        Args:
            file_path: The path to the disk image file to open.
        """
        if not file_path or not Path(file_path).exists():
            self.logger.warning(f"File path does not exist: {file_path}")
            return

        if not self.parent.editor_manager.confirm_pending_changes():
            return

        # Content-detect the driver rather than trusting the extension, so an
        # image with a wrong/ambiguous extension (e.g. a MITS .dsk saved as .img)
        # still opens. The factory tries specific formats first, raw IMG last.
        disk_type = "auto"
        self.logger.info(f"Auto-detecting driver for '{Path(file_path).name}'.")

        try:
            # The candidate may refer to this same file (including aliases).
            # It must read any pending writes, never a stale on-disk snapshot.
            self._flush_before_replacement()
            controller = DiskController()
            self.status_message.emit(f"Opening disk: {Path(file_path).name}...")

            if controller.open_disk(file_path, disk_type, format_info=format_info):
                if format_info:
                    fs = controller.filesystem
                    if not fs or fs.get_validity_score() < fs.validity_threshold:
                        controller.close_disk()
                        raise ValueError(
                            "The selected layout does not match the filesystem."
                        )
                    if not controller._cached_format_name:
                        dpb = format_info["filesystem_config"]
                        controller._cached_format_name = f"CP/M · {128 << dpb.bsh} B blocks · {dpb.drm + 1} entries · skew {dpb.skew}"
                self.logger.info(
                    f"Successfully opened disk image: {file_path} (Type: {disk_type})"
                )
                # A direct return value must authorize the controller swap;
                # signal receivers cannot return a Cancel/close-failure result.
                if not self.parent.reset_ui(confirm_changes=False):
                    controller.close_disk()
                    return
                self.parent.controller = controller
                self._finalize_disk_open(file_path, is_image=True)
            else:
                self.error_occurred.emit(
                    "Error",
                    f"Failed to open {disk_type} disk image. Check logs for details.",
                )
                self.logger.error(f"Failed to open disk image: {file_path}")
        except ValueError as e:
            self.error_occurred.emit(
                "Error", f"Failed to parse or load image file: {str(e)}"
            )
            self.logger.error(f"ValueError opening disk image {file_path}: {e}")
        except Exception as e:
            self.error_occurred.emit("Error", f"Failed to open disk image: {str(e)}")
            self.logger.exception(f"Unexpected error opening disk image {file_path}.")

    def open_disk_image_file(self) -> None:
        """Opens a disk image file selected by the user."""
        from PyQt6.QtWidgets import QFileDialog

        self.logger.debug("Attempting to open a disk image file.")
        file_path, _ = QFileDialog.getOpenFileName(
            self.parent, "Open Disk Image", "", self.parent.file_dialog_filter
        )
        if not file_path:
            self.logger.debug("Open Disk Image file dialog cancelled.")
            return

        self.open_disk_image_by_path(file_path)

    def open_physical_floppy(self, *, reopen: bool = False) -> None:
        """Opens a physical floppy drive using Greaseweazle."""
        from ..dialogs import DriveSelectionDialog

        self.logger.debug("Attempting to open a physical floppy.")
        if not self.parent.editor_manager.confirm_pending_changes():
            return

        try:
            dialog = DriveSelectionDialog(self.parent)
            if reopen:
                # Carry over the connection and drive settings. Never turn an
                # inferred profile into user confirmation or inherit writes.
                driver = self.parent.controller.driver
                dialog.setWindowTitle("Reopen Physical Floppy")
                dialog.device.setText(driver.device_name or "")
                dialog.drive_combo.setCurrentIndex(
                    dialog.drive_combo.findData(driver.drive)
                )
                dialog.size_combo.setCurrentIndex(
                    dialog.size_combo.findData(driver.drive_size)
                )
                dialog.double_step.setChecked(driver.double_step)
                recording = hard_sector_recording(driver)
                if recording:
                    # Retain the explicit recording and detect the filesystem again.
                    dialog.format_combo.setCurrentIndex(
                        dialog.format_combo.findData(recording)
                    )
                dialog.set_drive_settings(driver.drive_settings)
                dialog.format_combo.setFocus()
            if not dialog.exec():
                self.logger.debug("Drive Selection dialog cancelled.")
                return

            drive_letter, drive_size, format_info = dialog.get_selection()
            device = dialog.device.text().strip() or None
            double_step = dialog.double_step.isChecked()
            allow_writes = dialog.allow_writes.isChecked() and not double_step
            drive_settings = dialog.drive_settings
            # Only 5.25-inch and 8-inch drives offer hard-sector recordings.
            recording_options = (
                dialog.recording_options if drive_size in ("5.25", "8") else {}
            )
            self.logger.info(
                f"Opening physical floppy: Drive {drive_letter}, "
                f"Size {drive_size}, Format {format_info}"
            )

            # A board can only have one active serial connection. Release it
            # after the picker is accepted, before opening a new session.
            current = self.parent.controller
            if (
                current
                and current.driver
                and current.driver.driver_category == "physical"
                and not self.parent.reset_ui(confirm_changes=False)
            ):
                return

            def open_operation(progress_callback=None, is_cancelled=None):
                if progress_callback:
                    progress_callback(0, 0, "Preparing drive…")

                if self.parent.controller:
                    self.parent.controller.flush()
                controller = DiskController()

                if progress_callback:
                    progress_callback(0, 0, "Opening floppy and checking format…")

                success = controller.open_disk(
                    device,
                    "physical",
                    double_step=double_step,
                    drive_settings=drive_settings,
                    drive_letter=drive_letter,
                    drive_size=drive_size,
                    allow_physical_writes=allow_writes,
                    format_info=format_info,
                    **recording_options,
                )

                if not success:
                    raise OSError(
                        controller.last_open_error or "Drive initialization failed"
                    )

                if is_cancelled and is_cancelled():
                    controller.close_disk()
                    return None

                if progress_callback:
                    progress_callback(100, 100, "Complete")

                return controller

            def on_success(controller):
                if not self.parent.reset_ui(confirm_changes=False):
                    controller.close_disk()
                    return
                self.parent.controller = controller
                self._finalize_disk_open(
                    f'Drive {drive_letter} ({drive_size}")',
                    is_image=False,
                    drive_letter=drive_letter,
                    drive_size=drive_size,
                    format_info=format_info,
                )

            def on_error(exception):
                self.error_occurred.emit(
                    "Error", f"Failed to open physical floppy: {str(exception)}"
                )
                self.logger.error("Error opening physical floppy: %s", exception)

            self.parent._run_threaded_operation(
                open_operation,
                "Opening Physical Floppy",
                on_success=on_success,
                on_error=on_error,
                cancelable=bool(recording_options),
                # A late Cancel must not orphan an already opened connection.
                keep_completed_result=bool(recording_options),
            )

        except Exception as e:
            self.error_occurred.emit(
                "Error", f"Failed to open physical floppy: {str(e)}"
            )
            self.logger.exception("Unexpected error opening physical floppy.")

    def save_as_disk_image(self) -> None:
        """Opens dialog to save current disk image to a different format/location."""

        if not self.parent.controller or not self.parent.controller.disk:
            QMessageBox.warning(
                self.parent,
                "No Disk Open",
                "No disk is currently open to save.",
            )
            self.logger.warning("Save As called with no disk open.")
            return

        if not self.parent.editor_manager.confirm_pending_changes():
            return

        current_source = getattr(self.parent.controller.driver, "file_path", None)
        current_driver_type = self.parent.controller.driver.driver_type

        self.logger.debug(
            f"Opening Save As dialog (current: {current_source}, "
            f"type: {current_driver_type})"
        )

        dialog = SaveAsDialog(
            current_source,
            current_driver_type,
            self.parent,
            self.parent.controller.physical_format,
        )
        if not dialog.exec():
            self.logger.debug("Save As dialog cancelled.")
            return

        try:
            target_path, target_driver_type = dialog.get_selection()
            self.logger.info(
                f"Save As: target={target_path}, format={target_driver_type}"
            )
        except ValueError as e:
            QMessageBox.warning(self.parent, "Warning", str(e))
            self.logger.warning(f"Invalid Save As selection: {e}")
            return

        if Path(target_path).exists():
            reply = QMessageBox.question(
                self.parent,
                "Overwrite File?",
                f"The file '{Path(target_path).name}' already exists.\n"
                "Do you want to overwrite it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.logger.debug("Save As cancelled - user declined overwrite.")
                return

        controller = self.parent.controller

        physical = controller.driver.driver_category == "physical"

        def export(progress_callback=None, is_cancelled=None):
            if progress_callback:
                progress_callback(0, 0, "Copying and verifying disk contents…")
            options = (
                {"progress_callback": progress_callback, "is_cancelled": is_cancelled}
                if physical
                else {}
            )
            if not controller.export_disk(target_path, target_driver_type, **options):
                if is_cancelled and is_cancelled():
                    return None
                raise OSError("The disk could not be saved.")
            return target_path

        def finish(path):
            if is_mits_drive(controller.driver):
                # A complete recording can be saved even if no image decoder
                # can identify the contents. Keep the active physical session.
                self.status_message.emit(
                    f"Saved {Path(path).name} · Physical floppy still open"
                )
                QMessageBox.information(
                    self.parent,
                    "Altair Capture Saved",
                    "All captured sectors were saved. FatFloppy could not recognize "
                    "the saved DSK, so the physical floppy remains open.",
                )
                return
            self.parent.editor_manager.clear_text_viewer_state()
            self.parent.editor_manager.clear_hex_viewer_state()
            self._finalize_disk_open(path, is_image=True)
            self.status_message.emit(f"Saved as {Path(path).name}")

        def failed(error):
            message = f"Could not save {Path(target_path).name}.\n{error}"
            self.status_message.emit(message.splitlines()[0])
            self.error_occurred.emit("Save As failed", message)

        self.parent._run_threaded_operation(
            export,
            f"Saving {Path(target_path).name}",
            on_success=finish,
            on_error=failed,
            cancelable=physical,
            keep_completed_result=physical,
        )

    def toggle_head(self) -> None:
        """
        Switches between disk heads for visualization if disk has multiple heads.
        """
        if self.parent.controller and self.parent.controller.physical_format.heads > 1:
            self.current_head = 1 - self.current_head
            self.logger.info(f"Switched to head: {self.current_head}")
            self.map_update_needed.emit()
        else:
            QMessageBox.information(
                self.parent,
                "Info",
                "All tracks are already shown in one view.",
            )
            self.logger.info("Head switching unavailable for this view.")

    def update_file_selection(
        self, file_path: Optional[str], *, redraw: bool = True
    ) -> None:
        """
        Updates which file is highlighted on the disk map.

        Args:
            file_path: Path to the file to highlight, or None to clear.
            redraw: Request a full redraw unless the caller updates highlights only.
        """
        self.selected_file_path = file_path
        self.selected_file_units = []
        self.selected_control_units = []

        if file_path and self.parent.controller:
            controller = self.parent.controller
            units, self.selected_control_units = run_physical_io(
                self.parent,
                "Locating file on disk",
                lambda: controller.get_file_map_units(file_path),
            )
            if units:
                self.selected_file_units = units
                units_preview = f"{units[:10]}{'...' if len(units) > 10 else ''}"
                self.logger.debug(
                    f"File '{Path(file_path).name}' uses "
                    f"{len(units)} units: {units_preview}"
                )
            else:
                self.logger.debug(
                    f"File '{Path(file_path).name}' has no allocation units"
                )

        if redraw:
            self.map_update_needed.emit()

    def update_detected_format_info(self) -> None:
        """Updates the detected container/driver and format-profile display."""
        controller = self.parent.controller
        if not controller or not controller.driver:
            self.parent.detected_format_info.setText("No disk loaded")
            return

        driver = controller.driver
        driver_type = getattr(driver, "driver_type", "?")
        driver_desc = getattr(driver, "driver_description", "")
        if driver_type == "physical":
            selector = (
                f"PC {driver.drive}"
                if driver.drive.isalpha()
                else f"Shugart {driver.drive}"
            )
            lines = [f'Greaseweazle · {selector} · {driver.drive_size}"']
            recording = hard_sector_recording(driver)
            if recording:
                lines.append(recording_label(recording))
            if driver.double_step:
                lines.append("Double stepping · read-only")
            if driver.drive_settings.active:
                lines.append(driver.drive_settings.summary)
            rpm = driver.measured_rpm
            if recording and driver.spindle_rpm:
                lines.append(f"Measured speed: {driver.spindle_rpm:.1f} RPM")
            else:
                lines.append(
                    f"Drive speed: {rpm} RPM" if rpm else "Drive speed unconfirmed"
                )
            if driver.write_block_reason and not driver.double_step:
                lines.append(driver.write_block_reason)
        else:
            lines = [
                f"Container: {driver_type}"
                + (f" — {driver_desc}" if driver_desc else "")
            ]

        format_name = getattr(controller, "_cached_format_name", None)
        if format_name:
            lines.append(f"Profile: {format_name}")
            profile = controller.get_format_by_name(format_name)
            description = getattr(profile, "description", None) if profile else None
            if description:
                lines.append(f"    {description}")
        elif controller.filesystem:
            # No shipped profile matched - the layout was inferred (no-BPB FAT,
            # no-DPB CP/M, etc.). Name the filesystem so the source is still clear.
            fs_name = type(controller.filesystem).__name__.replace("Filesystem", "")
            lines.append(f"Profile: auto-inferred ({fs_name})")

        self.parent.detected_format_info.setText("\n".join(lines))
        self.logger.debug("Detected format info updated.")

    def update_geometry_info(self) -> None:
        """Updates the physical geometry information display."""
        if not self.parent.controller or not self.parent.controller.physical_format:
            self.parent.physical_format_info.setText("Disk geometry not available")
            return

        geometry = self.parent.controller.physical_format
        try:
            capacity = f"{geometry.total_bytes / 1024:,.3f}".rstrip("0").rstrip(".")
            totals = (
                f"Total Sectors: {geometry.total_sectors}\nTotal Size: {capacity} KiB"
            )
        except ValueError:
            # A capture can describe sectors on either side of an absent track.
            totals = f"Mapped Sectors: {geometry.sector_count}\nIncomplete track layout"

        imd_comment = ""
        if (
            hasattr(self.parent.controller.driver, "comment")
            and self.parent.controller.driver.comment
        ):
            comment = self.parent.controller.driver.comment
            display_comment = (comment[:60] + "...") if len(comment) > 63 else comment
            # Generic label used for both IMD and TD0 archive comments.
            imd_comment = f"Archive Comment: {display_comment}\n"

        def values(field: str) -> str:
            distinct = {getattr(track, field) for track in geometry.track_formats}
            return " / ".join(str(value) for value in sorted(distinct)) or "N/A"

        if geometry.logical_view_sides:
            # Image tracks are a logical sequence. The I/O geometry's head
            # count, rate and RPM do not describe the original drive.
            details = (
                f"Physical Sides: {geometry.logical_view_sides}\n"
                f"Logical Tracks: {geometry.cylinders}\n"
            )
        else:
            speed = (
                "Layout speed"
                if getattr(self.parent.controller.driver, "driver_type", None)
                == "physical"
                else "Rotation Speed"
            )
            details = (
                f"Data Rate: {values('rate')} kbps\n"
                f"{speed}: {geometry.rpm} RPM\n"
                f"Number of Heads: {geometry.heads}\n"
                f"Number of Cylinders: {geometry.cylinders}\n"
            )
        info = (
            f"{imd_comment}"
            f"Encoding: {values('encoding')}\n"
            f"{details}"
            f"Bytes per Sector: {values('bytes_per_sector')}\n"
            f"Sectors per Track: {values('sectors_per_track')}\n"
            f"{totals}"
        )
        self.parent.physical_format_info.setText(info)
        self.logger.debug("Physical geometry info updated.")

    def read_summary(self) -> FilesystemSummary:
        """Read one consistent set of allocation data for the map and sidebar."""
        c = self.parent.controller
        if not c or not c.filesystem:
            return FilesystemSummary({}, None, [], 512)
        try:
            return FilesystemSummary(
                dict(c.filesystem.get_display_info()),
                c.get_free_space(),
                c.get_allocated_units(),
                c.filesystem.allocation_unit_size or 512,
            )
        except Exception:
            self.logger.exception("Could not read filesystem information")
            return FilesystemSummary({}, None, [], 512)

    def update_filesystem_info(
        self, summary: Optional[FilesystemSummary] = None
    ) -> None:
        """Updates the filesystem information display."""
        if not self.parent.controller:
            self.parent.filesystem_info.setText("No disk loaded")
            return

        if self.parent.controller.filesystem:
            if summary is None:
                summary = run_physical_io(
                    self.parent, "Reading disk information", self.read_summary
                )
            fs_info_dict = summary.display.copy()
            if (
                "Read-Only" in fs_info_dict
                and self.parent.controller.write_block_reason
            ):
                fs_info_dict["Read-Only"] = "yes"
            fs_info_lines: list[str] = []

            if "Filesystem Type" in fs_info_dict:
                fs_info_lines.append(
                    f"Filesystem Type: {fs_info_dict.pop('Filesystem Type')}"
                )
            if "Volume Label" in fs_info_dict:
                fs_info_lines.append(
                    f"Volume Label: {fs_info_dict.pop('Volume Label')}"
                )

            for key, value in fs_info_dict.items():
                fs_info_lines.append(f"{key}: {value}")

            fs_details = "\n".join(fs_info_lines)

            space_info = summary.space
            if space_info:
                free_bytes, total_bytes = space_info
                free_kb = free_bytes / 1024
                total_kb = total_bytes / 1024
                percent_free = (
                    (free_bytes / total_bytes * 100) if total_bytes > 0 else 0
                )
                space_str = (
                    f"Free Space: {free_kb:.1f} KiB / {total_kb:.1f} KiB "
                    f"({percent_free:.1f}%)"
                )
            else:
                space_str = "Free Space: N/A"
                self.logger.warning(
                    "Could not retrieve filesystem free space information."
                )

            info = f"{fs_details}\n{space_str}"
            self.parent.filesystem_info.setText(info)
            self.logger.debug("Filesystem info updated.")
        else:
            self.parent.filesystem_info.setText("No filesystem detected")
            self.logger.debug("No filesystem detected, display updated accordingly.")

    def update_space_info(self, summary: Optional[FilesystemSummary] = None) -> None:
        """Display allocation counts using the same snapshot as the sidebar."""
        if summary is None:
            summary = run_physical_io(
                self.parent, "Reading disk allocation", self.read_summary
            )
        self.busy_units = summary.units
        self.free_space = self.total_space = 0
        if summary.space:
            free, total = summary.space
            self.free_space = free // summary.unit_size
            self.total_space = total // summary.unit_size
        elif summary.units:
            geometry = self.parent.controller.physical_format
            self.total_space = (
                geometry.total_bytes // summary.unit_size
                if geometry
                else len(summary.units)
            )
            self.free_space = max(0, self.total_space - len(summary.units))

    def _finalize_disk_open(
        self,
        source_identifier: str,
        is_image: bool,
        drive_letter: Optional[str] = None,
        drive_size: Optional[str] = None,
        format_info: Optional[dict[str, Any]] = None,
    ) -> None:
        """
        Completes the disk opening process and updates UI.

        Args:
            source_identifier: Path or description of disk source.
            is_image: True if disk image file, False if physical.
            drive_letter: Drive letter for physical floppies.
            drive_size: Drive size for physical floppies.
            format_info: Format information for physical floppies.
        """
        self.disk_opened.emit(source_identifier)

        if is_image:
            self.status_message.emit(f"Loaded: {Path(source_identifier).name}")
        else:
            controller = self.parent.controller
            format_name, _, _ = run_physical_io(
                self.parent, "Checking detected format", controller.detect_format
            )
            format_text = f" using {format_name}" if format_name else ""
            if format_info and not format_info.get("format_name"):
                format_text += (
                    f" (Custom format: {format_info.get('cylinders')}x"
                    f"{format_info.get('heads')}x"
                    f"{format_info.get('sectors_per_track')})"
                )
            self.status_message.emit(
                f"Loaded physical floppy{format_text} "
                f'(Drive: {drive_letter}, Size: {drive_size}")'
            )
            self.logger.info(
                f"Successfully opened physical floppy on drive {drive_letter}."
            )

    def _get_format_profile(self, format_info: dict[str, Any]) -> Optional[Any]:
        """
        Retrieves a format profile from the provided format_info.

        Args:
            format_info: Dictionary containing format details.

        Returns:
            A format profile object or None if not found/created.
        """
        if "profile_name" in format_info:
            profile_name = format_info["profile_name"]
            all_formats = FilesystemRegistry.get_all_formats()
            original_profile = all_formats.get(profile_name)
            if original_profile:
                self.logger.debug(
                    f"Retrieved predefined format profile: {profile_name}"
                )
                return copy.deepcopy(original_profile)
            else:
                QMessageBox.critical(
                    self.parent,
                    "Error",
                    f"Predefined format '{profile_name}' not found.",
                )
                self.logger.error(f"Predefined format '{profile_name}' not found.")
                return None
        else:
            controller = self.parent.controller or DiskController()
            self.logger.debug(
                f"Creating custom format profile with info: {format_info}"
            )
            return controller.create_custom_profile(format_info)
