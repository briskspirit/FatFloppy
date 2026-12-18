# src/fatfloppy/gui/managers/file_manager.py
"""
Manages file operations including import, export, deletion, and editing.
"""

import logging
from functools import partial
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QFileDialog, QInputDialog, QMainWindow, QMessageBox

from fatfloppy.core.filesystems.fs_base import (
    default_suggest_host_name,
    default_suggest_import_name,
)

from ..extraction import (
    Extraction,
    Output,
    _host_extraction_path,
    _source_child_path,
)
from ..extraction import (
    _safe_local_join as _safe_local_join,
)
from ..extraction import (
    _sanitize_local_name as _sanitize_local_name,
)
from ..extraction import (
    _unique_host_name as _unique_host_name,
)
from ..physical_io import lost_hard_sector_capture, run_physical_io


def _active_filesystem(manager):
    """
    Returns the manager's open filesystem, or None when nothing is loaded.

    Tolerates a missing controller/filesystem (no disk open) and even an
    unbound call with manager=None (the test suite pins the no-filesystem
    fallback by calling naming methods unbound).

    Args:
        manager: A FileManager instance, or None.

    Returns:
        The active Filesystem, or None.
    """
    parent = getattr(manager, "parent", None)
    controller = getattr(parent, "controller", None)
    return getattr(controller, "filesystem", None)


def _source_display_name(controller, path: str) -> str:
    """Keep filesystem operation addresses out of labels and host filenames."""
    filesystem = getattr(controller, "filesystem", None)
    formatter = getattr(filesystem, "display_name", None)
    if formatter is not None:
        name = formatter(path)
        if isinstance(name, str):
            return name
    return Path(path).name


def _node_source_path(directory: str, node) -> str:
    """Use the filesystem's operation address, with opaque-name fallback."""
    return getattr(node, "path", None) or _source_child_path(directory, node.name)


def _stop_physical_writes(controller) -> bool:
    """Do not continue after an unverified change or a failed track flush."""
    driver = getattr(controller, "driver", None)
    return lost_hard_sector_capture(controller) or (
        getattr(driver, "driver_category", None) == "physical"
        and getattr(driver, "dirty", False) is True
    )


def _save_physical_file(controller, path: str, data: bytes) -> None:
    """Require the same filesystem-specific address for binary and text saves."""
    destination = controller.filesystem.resolve_save_path(path)
    if not controller.write_file(destination, data):
        raise OSError("Write operation failed")


def _write_failure_message(
    controller, message: str, skipped: Optional[list[str]] = None
) -> str:
    """Keep the drive error even when the filesystem only returns False."""
    if not _stop_physical_writes(controller):
        return message
    error = getattr(controller.driver, "last_write_error", None)
    if isinstance(error, str) and error and error not in message:
        message += "\n" + error
    if lost_hard_sector_capture(controller):
        if "Reopen" not in message:
            message += "\n\nReopen the disk to check its contents."
    else:
        message += "\n\nThe drive has pending writes. Keep the original disk inserted."
    if skipped:
        message += "\nSkipped:\n" + "\n".join(skipped)
    return message


class FileManager(QObject):
    """Handles all file-related operations for the GUI application."""

    operation_complete = pyqtSignal(str)
    refresh_needed = pyqtSignal(str)
    error_occurred = pyqtSignal(str, str)

    def __init__(self, parent: "QMainWindow") -> None:
        """
        Initialize the file manager.

        Args:
            parent: The main window that owns this manager.
        """
        super().__init__(parent)
        self.parent = parent
        self.logger: logging.Logger = parent.logger

    def _show_write_failure(self, title: str, error) -> None:
        controller = self.parent.controller
        if lost_hard_sector_capture(controller):
            self.refresh_needed.emit("/")
        QMessageBox.warning(
            self.parent, title, _write_failure_message(controller, str(error))
        )

    def add_file(self) -> None:
        """
        Opens a file dialog to select a local file and adds it to current directory.
        """
        if not self.parent.controller or not self.parent.current_node:
            QMessageBox.warning(
                self.parent,
                "Warning",
                "No disk image loaded or no current directory selected.",
            )
            return

        file_path, _ = QFileDialog.getOpenFileName(self.parent, "Select File to Add")
        if not file_path:
            self.logger.debug("Add File dialog cancelled.")
            return

        self.import_multiple_paths(
            [file_path], self.parent.current_path, auto_name=False
        )

    def create_directory(self) -> None:
        """Prompts the user for a directory name and creates a new directory."""
        if not self.parent.controller or not self.parent.current_node:
            QMessageBox.warning(
                self.parent,
                "Warning",
                "No disk image loaded or no current directory selected.",
            )
            return

        current_path = self.parent.current_path
        hint = self._name_hint()
        dir_name, ok = QInputDialog.getText(
            self.parent, "Create New Directory", f"Enter directory name ({hint}):"
        )
        if not ok or not dir_name:
            self.logger.debug("Create Directory dialog cancelled or no name entered.")
            return

        full_path = f"{current_path}/{dir_name}".replace("//", "/")
        self.logger.info(f"Attempting to create directory: {full_path}")

        is_physical = (
            self.parent.controller.driver
            and self.parent.controller.driver.driver_category == "physical"
        )

        if is_physical:

            def create_dir_op(progress_callback=None):
                if progress_callback:
                    progress_callback(0, 1, f"Creating {dir_name}...")

                success = self.parent.controller.create_directory(full_path)
                if not success:
                    raise Exception(f"Failed to create directory {dir_name}")

                if progress_callback:
                    progress_callback(1, 1, "Complete")
                return True

            def on_create_success(_):
                self.refresh_needed.emit(current_path)
                self.operation_complete.emit(
                    f"Created directory {dir_name} in {current_path}"
                )
                self.logger.info(f"Successfully created directory: {full_path}")

            def on_create_error(exception):
                self._show_write_failure("Warning", exception)
                self.logger.warning(f"Failed to create directory {full_path}.")

            self.parent._run_threaded_operation(
                create_dir_op,
                f"Creating directory {dir_name}",
                on_success=on_create_success,
                on_error=on_create_error,
                cancelable=False,
            )
        else:
            try:
                success = self.parent.controller.create_directory(full_path)
                if success:
                    self.refresh_needed.emit(current_path)
                    self.operation_complete.emit(
                        f"Created directory {dir_name} in {current_path}"
                    )
                    self.logger.info(f"Successfully created directory: {full_path}")
                else:
                    QMessageBox.warning(
                        self.parent,
                        "Warning",
                        f"Failed to create directory {dir_name}. It might "
                        f"already exist or name is invalid.",
                    )
                    self.logger.warning(f"Failed to create directory {full_path}.")
            except Exception as e:
                self.error_occurred.emit(
                    "Error", f"Failed to create directory: {str(e)}"
                )
                self.logger.exception(f"Error creating directory {full_path}.")

    def replacement_block_reason(self, node) -> Optional[str]:
        """An external file can replace a preview, but never pending edits."""
        c = self.parent.controller
        if reason := c.write_block_reason:
            return reason
        if self.parent.editor_manager.has_unsaved_changes():
            return "Save or discard the text changes before replacing a file."
        fs = c.filesystem
        if fs.filesystem_type == "NSDOS":
            return fs.file_write_block_reason(node.path)
        if fs.filesystem_type == "CPM" and "R" in node.attributes.split("-"):
            return "This CP/M file is read-only."
        return None

    def replace_from_computer(self, node) -> None:
        """Replace one existing S-100 file with stored bytes, keeping its identity."""
        reason = self.replacement_block_reason(node)
        if reason:
            QMessageBox.warning(self.parent, "Cannot Replace", reason)
            return
        c = self.parent.controller
        fs = c.filesystem
        path = node.path
        physical = c.driver.driver_category == "physical"
        source, _ = QFileDialog.getOpenFileName(self.parent, "Select Replacement File")
        if not source:
            return
        try:
            # A host file larger than the whole disk cannot possibly fit.
            limit = c.physical_format.total_bytes
            with Path(source).open("rb") as stream:
                data = stream.read(limit + 1)
            if len(data) > limit:
                raise OSError("The selected file is larger than the entire disk.")
            if c is not self.parent.controller or c.filesystem is not fs:
                raise OSError("The active disk changed. Select the file again.")
            original = run_physical_io(
                self.parent, f"Reading {node.name}", partial(c.read_stored_file, path)
            )
            if original is None:
                raise OSError("The original file could not be read.")
            notice = (
                "This writes directly to the physical floppy."
                if physical
                else "This updates the disk image immediately."
            )
            answer = QMessageBox.question(
                self.parent,
                "Replace File",
                f"Replace {path} ({len(original):,} stored bytes) with "
                f"{Path(source).name} ({len(data):,} bytes)?\n\n"
                f"{notice} The file keeps its "
                "name and type. Supply bytes in the original computer's format.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            if c is not self.parent.controller or c.filesystem is not fs:
                raise OSError("The active disk changed. Select the file again.")

            def replace():
                if c.read_stored_file(path) != original:
                    raise OSError("The active file changed. Select the file again.")
                if physical:
                    _save_physical_file(c, path, data)
                elif not c.save_file_to_image(path, data):
                    raise OSError("The image could not be updated.")

            run_physical_io(self.parent, f"Replacing {node.name}", replace)
        except (OSError, ValueError) as exc:
            self._show_write_failure("Replacement Failed", exc)
            return
        editor = self.parent.editor_manager
        editor.clear_text_viewer_state()
        editor.clear_hex_viewer_state()
        self.refresh_needed.emit(self.parent.current_path)
        self.parent.view_file_content()
        self.operation_complete.emit(f"Replaced {node.name}")

    def deletion_block_reason(self) -> Optional[str]:
        """Check the whole selection before any individual deletion commits."""
        controller = self.parent.controller
        if not controller:
            return "No disk loaded"
        reason = getattr(controller, "write_block_reason", None)
        if isinstance(reason, str) and reason:
            return reason
        fs = _active_filesystem(self)
        if getattr(fs, "filesystem_type", None) == "NSDOS":
            paths = [
                _node_source_path(self.parent.current_path, item.node)
                for item in self.parent.file_list.selectedItems()
            ]
            return fs.delete_block_reason(paths)
        return None

    def delete_selected_items(self) -> None:
        """Deletes selected files or directories from the disk image."""
        selected_items = self.parent.file_list.selectedItems()
        if not selected_items or not self.parent.controller:
            QMessageBox.warning(
                self.parent,
                "No Selection",
                "No items selected or no disk loaded to delete.",
            )
            return

        reason = self.deletion_block_reason()
        if reason:
            QMessageBox.warning(self.parent, "Cannot Delete", reason)
            return

        paths_to_delete: list[str] = [
            _node_source_path(self.parent.current_path, item.node)
            for item in selected_items
        ]
        display_names = dict(
            zip(paths_to_delete, (item.node.name for item in selected_items))
        )
        self.logger.info(
            f"Attempting to delete {len(paths_to_delete)} item(s): {paths_to_delete}"
        )

        if len(paths_to_delete) == 1:
            msg = f"Are you sure you want to delete '{display_names[paths_to_delete[0]]}'?"
        else:
            msg = f"Are you sure you want to delete {len(paths_to_delete)} items?"

        reply = QMessageBox.question(
            self.parent,
            "Confirm Deletion",
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            self.logger.debug("Deletion cancelled by user.")
            return

        editor = getattr(self.parent, "editor_manager", None)
        affected = []
        if editor and editor.current_file_path:
            affected = [
                path
                for item, path in zip(selected_items, paths_to_delete)
                if editor.current_file_path == path
                or (
                    item.node.is_dir and editor.current_file_path.startswith(path + "/")
                )
            ]
            if affected and not editor.confirm_pending_changes():
                return

        def invalidate_deleted(failures):
            if any(path not in failures for path in affected):
                editor.clear_text_viewer_state()
                editor.clear_hex_viewer_state()
                editor.modified_changed.emit(False)

        current_path = self.parent.current_path
        is_physical = (
            self.parent.controller.driver
            and self.parent.controller.driver.driver_category == "physical"
        )

        if is_physical:

            def delete_op(progress_callback=None):
                failures: dict[str, str] = {}
                total = len(paths_to_delete)

                for idx, path in enumerate(paths_to_delete):
                    if progress_callback:
                        progress_callback(
                            idx, total, f"Deleting {display_names[path]}..."
                        )

                    try:
                        if self.parent.controller.delete_item_recursive(path):
                            continue
                        failures[path] = display_names[path]
                        self.logger.warning(f"Failed to delete item: {path}")
                    except Exception as e:
                        failures[path] = f"{display_names[path]}: {e}"
                        self.logger.error(
                            f"Error deleting item {path}: {e}", exc_info=True
                        )
                    if _stop_physical_writes(self.parent.controller):
                        return failures, paths_to_delete[idx + 1 :]

                if progress_callback:
                    progress_callback(total, total, "Complete")
                return failures, []

            def on_delete_success(result):
                failures, skipped = result
                unchanged = [*failures, *skipped]
                invalidate_deleted(unchanged)
                self.refresh_needed.emit(current_path)

                if not failures:
                    self.operation_complete.emit(
                        f"Deleted {len(paths_to_delete)} item(s)"
                    )
                    self.logger.info(
                        f"Successfully deleted {len(paths_to_delete)} item(s)."
                    )
                else:
                    failed_msg = "Failed to delete:\n" + "\n".join(failures.values())
                    status = (
                        f"Deleted {len(paths_to_delete) - len(unchanged)} "
                        f"item(s), {len(failures)} failed"
                    )
                    if skipped:
                        status += f", {len(skipped)} skipped"
                    failed_msg = _write_failure_message(
                        self.parent.controller,
                        failed_msg,
                        [display_names[path] for path in skipped],
                    )
                    QMessageBox.warning(self.parent, "Deletion Failed", failed_msg)
                    self.operation_complete.emit(status + ".")
                    self.logger.warning(status)

            self.parent._run_threaded_operation(
                delete_op,
                f"Deleting {len(paths_to_delete)} item(s)",
                on_success=on_delete_success,
                cancelable=False,
            )
        else:
            failed_paths: list[str] = []
            for path in paths_to_delete:
                try:
                    success = self.parent.controller.delete_item_recursive(path)
                    if not success:
                        failed_paths.append(path)
                        self.logger.warning(f"Failed to delete item: {path}")
                except Exception as e:
                    failed_paths.append(path)
                    self.logger.error(f"Error deleting item {path}: {e}", exc_info=True)

            invalidate_deleted(failed_paths)
            self.refresh_needed.emit(current_path)

            if not failed_paths:
                self.operation_complete.emit(f"Deleted {len(paths_to_delete)} item(s)")
                self.logger.info(
                    f"Successfully deleted {len(paths_to_delete)} item(s)."
                )
            else:
                failed_msg = "Failed to delete:\n" + "\n".join(
                    display_names[path] for path in failed_paths
                )
                QMessageBox.warning(self.parent, "Deletion Failed", failed_msg)
                self.operation_complete.emit(
                    f"Deleted {len(paths_to_delete) - len(failed_paths)} "
                    f"item(s), {len(failed_paths)} failed."
                )
                self.logger.warning(
                    f"Deletion completed with {len(failed_paths)} failures."
                )

    def extract_selected_items(self) -> None:
        """
        Extracts selected files or directories from disk image to local filesystem.
        """
        selected_items = self.parent.file_list.selectedItems()
        if not selected_items or not self.parent.controller:
            QMessageBox.warning(
                self.parent,
                "No Selection",
                "No items selected or no disk loaded to extract.",
            )
            return

        nodes = [item.node for item in selected_items]
        single = len(nodes) == 1 and not nodes[0].is_dir
        if single:
            destination, _ = QFileDialog.getSaveFileName(
                self.parent, "Save File", self._host_name(nodes[0].name)
            )
        else:
            destination = QFileDialog.getExistingDirectory(
                self.parent, "Select Directory to Extract To"
            )
        if not destination:
            return

        # Snapshot identities before attaching another volume can refresh the tree.
        controller = self.parent.controller
        used: set[str] = set()
        try:
            outputs = [
                Output(
                    _node_source_path(self.parent.current_path, node),
                    Path(
                        destination
                        if single
                        else _host_extraction_path(
                            destination, node.name, used, _active_filesystem(self)
                        )
                    ),
                    node.is_dir,
                    replace=single and Path(destination).exists(),
                )
                for node in nodes
            ]
        except (OSError, ValueError, RuntimeError) as exc:
            self.error_occurred.emit("Extraction stopped", str(exc))
            return

        runner = getattr(self.parent, "_run_threaded_operation", None)
        physical = controller.driver and controller.driver.driver_category == "physical"
        interactive = getattr(controller.filesystem, "supports_volume_attach", False)
        # Apollo backup sets may prompt for another volume while reading.
        if runner and (physical or (not single and not interactive)):
            plan = tuple(outputs)

            def extract(progress_callback=None):
                return Extraction(controller).run(plan, progress_callback)

            runner(
                extract,
                f"Extracting {len(nodes)} item(s)",
                on_success=lambda result: self._report_transfer(
                    controller, plan, result
                ),
                cancelable=False,
            )
        else:
            self._transfer(outputs)

    def _transfer(self, outputs, progress_callback=None):
        controller = self.parent.controller
        result = Extraction(controller, self._maybe_attach_volumes_for).run(
            outputs, progress_callback
        )
        return self._report_transfer(controller, outputs, result)

    def _report_transfer(self, controller, outputs, result):
        if result.errors or result.partial:
            self.error_occurred.emit("Extraction incomplete", result.summary())
            return False
        if len(outputs) == 1 and not outputs[0].directory:
            output = outputs[0]
            self.operation_complete.emit(
                f"Extracted {_source_display_name(controller, output.source)} to {output.path.name}"
            )
        else:
            self.operation_complete.emit(result.summary())
        return True

    def import_multiple_paths(
        self, file_paths: list[str], target_path: str, auto_name: bool = True
    ) -> None:
        """
        Imports multiple files/directories at once with progress tracking.

        Args:
            file_paths: List of local file/directory paths to import.
            target_path: Target path on the disk image.
            auto_name: If True, generates unique names automatically. If False,
                       prompts for name.
        """
        if not file_paths:
            return
        controller = self.parent.controller
        if not controller or controller.write_block_reason:
            QMessageBox.warning(
                self.parent,
                "Import Failed",
                controller.write_block_reason if controller else "No disk mounted",
            )
            return

        if len(file_paths) == 1 and Path(file_paths[0]).is_file() and not auto_name:
            local_path = file_paths[0]
            hint = self._name_hint()
            base_name = self._format_83_filename(Path(local_path).name)
            prompt = f"Enter file name for {base_name} ({hint}):"
            suggested = base_name
            while True:
                new_name, ok = QInputDialog.getText(
                    self.parent, "File Name", prompt, text=suggested
                )
                if not ok or not new_name:
                    self.logger.debug("File name input cancelled for import.")
                    return
                suggested = new_name

                # Let resolve_import_path check the actual on-disk name
                # in the same worker that performs the write. A second GUI
                # listing can block on a seek and misses filesystem aliases.
                if controller is not self.parent.controller:
                    QMessageBox.warning(
                        self.parent, "Import Failed", "The active disk changed."
                    )
                    return
                try:
                    run_physical_io(
                        self.parent,
                        f"Importing {new_name}",
                        partial(
                            self._add_file_to_disk, local_path, new_name, target_path
                        ),
                    )
                except Exception as e:
                    if isinstance(e, (ValueError, FileExistsError)) and not (
                        _stop_physical_writes(controller)
                    ):
                        # Retry invalid names only before a write is pending.
                        self.logger.warning(f"Name '{new_name}' rejected: {e}")
                        prompt = f"{e}\nEnter file name ({hint}):"
                        continue
                    self.logger.error(f"Write error for '{new_name}': {e}")
                    self._show_write_failure("Write Error", e)
                    return
                self.logger.info(f"Imported 1 item to '{target_path}'.")
                self.refresh_needed.emit(target_path)
                self.operation_complete.emit(f"Imported 1 item to '{target_path}'")
                return

        sources = tuple(Path(local_path) for local_path in file_paths)

        def transfer(progress_callback=None):
            if progress_callback:
                progress_callback(0, 0, "Checking destination names…")
            # Plan the whole batch from one complete catalog snapshot. Each
            # import still checks for collisions again before writing.
            existing = {
                item["name"] for item in controller.list_directory_strict(target_path)
            }
            failures = []
            plan = []
            for source in sources:
                try:
                    directory = source.is_dir()
                    if not source.name or not (directory or source.is_file()):
                        raise OSError("Select an accessible file or folder")
                    new_name = self._generate_unique_83_name(
                        source.name,
                        target_path,
                        is_dir=directory,
                        existing_names=existing,
                    )
                except Exception as exc:
                    failures.append(f"{source}: {exc}")
                    continue
                plan.append((str(source), new_name, directory))
                existing.add(new_name)

            count = 0
            total = len(plan)
            for index, (local_path, dest_name, directory) in enumerate(plan):
                if progress_callback:
                    progress_callback(index, total, f"Importing {dest_name}...")
                try:
                    if not directory:
                        self._add_file_to_disk(local_path, dest_name, target_path)
                    elif not controller.import_directory(
                        Path(local_path), _source_child_path(target_path, dest_name)
                    ):
                        raise OSError(f"Could not create {dest_name}")
                    count += 1
                except Exception as exc:
                    self.logger.exception("Failed to import %s", dest_name)
                    failures.append(f"{dest_name}: {exc}")
                    if _stop_physical_writes(controller):
                        skipped = [name for _, name, _ in plan[index + 1 :]]
                        return count, failures, skipped
            if progress_callback and total:
                progress_callback(total, total)
            return count, failures, []

        def finish(result):
            count, failures, skipped = result
            self.refresh_needed.emit(target_path)
            word = "item" if count == 1 else "items"
            status = f"Imported {count} {word} to '{target_path}'"
            if failures:
                status += f", {len(failures)} failed"
                if skipped:
                    status += f", {len(skipped)} skipped"
                message = _write_failure_message(
                    controller, "\n".join(failures), skipped
                )
                QMessageBox.warning(
                    self.parent, "Import Failed", status + "\n" + message
                )
            self.operation_complete.emit(status)

        def failed(exc):
            QMessageBox.warning(self.parent, "Import Failed", str(exc))

        runner = getattr(self.parent, "_run_threaded_operation", None)
        physical = controller.driver and controller.driver.driver_category == "physical"
        if runner and (physical or len(sources) > 1 or sources[0].is_dir()):
            runner(
                transfer,
                f"Importing {len(sources)} item(s)",
                on_success=finish,
                on_error=failed,
                cancelable=False,
            )
        else:
            try:
                result = transfer()
            except Exception as exc:
                failed(exc)
            else:
                finish(result)

    def read_file_threaded(self, path: str, on_success: Callable) -> None:
        """
        Reads a file from disk in a background thread.

        Args:
            path: Path to the file on the disk image.
            on_success: Callback to handle successful read (receives content bytes).
        """

        filename = _source_display_name(self.parent.controller, path)

        def operation():
            return self.parent.controller.read_stored_file(path)

        def success_handler(content):
            if content is not None:
                on_success(content)
            else:
                QMessageBox.warning(
                    self.parent, "Warning", f"Could not read file: {filename}"
                )

        self.parent._run_threaded_operation(
            operation,
            f"Reading {filename}",
            on_success=success_handler,
            cancelable=False,
        )

    def save_file(
        self,
        file_path: str,
        content_bytes: bytes,
        original_text: str,
        on_success: Callable,
        *,
        expected: Optional[bytes] = None,
    ) -> bool:
        """
        Saves file content to the disk image.

        Args:
            file_path: Path to the file on the disk image.
            content_bytes: Content to write.
            original_text: Original text content (for editor state update).
            on_success: Callback for successful save.

        Returns:
            True only after the write succeeds and its completion callback runs.
            False if the controller or background operation reports failure.
        """
        filename = _source_display_name(self.parent.controller, file_path)
        is_physical = (
            self.parent.controller.driver
            and self.parent.controller.driver.driver_category == "physical"
        )

        def verify_current_entry():
            if expected is None:
                return
            fs = self.parent.controller.filesystem
            read = getattr(fs, "read_file_raw", fs.read_file)
            if read(file_path) != expected:
                raise OSError(
                    f"{filename} changed since it was opened. Reopen the file before saving."
                )

        if is_physical:
            saved = False

            def save_op():
                verify_current_entry()
                _save_physical_file(self.parent.controller, file_path, content_bytes)
                return original_text

            def on_save_success(saved_text):
                nonlocal saved
                self.operation_complete.emit(f"Saved changes to {filename}")
                on_success(saved_text)
                saved = True

            def on_save_error(exception):
                self._show_write_failure(
                    "Save Failed", f"Could not write changes: {exception}"
                )
                self.logger.warning(f"Failed to write file data for {file_path}")

            self.parent._run_threaded_operation(
                save_op,
                f"Saving {filename}",
                on_success=on_save_success,
                on_error=on_save_error,
                cancelable=False,
            )
            return saved
        else:
            verify_current_entry()
            if self.parent.controller.save_file_to_image(file_path, content_bytes):
                self.operation_complete.emit(f"Saved changes to {filename}")
                on_success(original_text)
                self.logger.info(f"Successfully saved {file_path}")
                return True
            else:
                QMessageBox.warning(
                    self.parent,
                    "Save Failed",
                    f"Could not write changes to {filename}",
                )
                self.logger.warning(f"Failed to write file data for {file_path}")
                return False

    def write_file_threaded(self, path: str, data: bytes, on_success: Callable) -> None:
        """
        Writes a file to disk in a background thread.

        Args:
            path: Path to the file on the disk image.
            data: Data to write.
            on_success: Callback to handle successful write.
        """

        def operation():
            success = self.parent.controller.write_file(path, data)
            if not success:
                raise Exception("Write operation returned False")
            return success

        self.parent._run_threaded_operation(
            operation,
            f"Writing {_source_display_name(self.parent.controller, path)}",
            on_success=on_success,
            cancelable=False,
        )

    def _add_file_to_disk(self, file_path: str, dest_name: str, dest_path: str) -> None:
        """
        Reads a local file and writes it to the disk image.

        Args:
            file_path: Path to the local file.
            dest_name: Name of the file on the disk image (8.3 format).
            dest_path: Path to the directory on the disk image.
        """
        self.logger.info(
            f"Adding local file '{file_path}' as '{dest_name}' to '{dest_path}'."
        )
        file_data = Path(file_path).read_bytes()
        if (
            not file_data
            and getattr(_active_filesystem(self), "filesystem_type", None) == "NSDOS"
        ):
            # ValueError would incorrectly prompt for another filename.
            raise OSError("North Star DOS requires at least one byte of file data.")

        success = self.parent.controller.import_file(dest_path, dest_name, file_data)
        if not success:
            raise OSError(f"Failed to write file {dest_name}")
        self.logger.info(f"Successfully added file {dest_name}.")

    def _extract_directory(
        self, source_dir_path: str, local_dir_path: str, progress_callback=None
    ) -> None:
        """Allow a caller-supplied root, but never replace its children."""
        self._transfer(
            [Output(source_dir_path, Path(local_dir_path), True, allow_root=True)],
            progress_callback,
        )

    def _maybe_attach_volumes_for(self, source_path: str) -> None:
        """
        Offers to stitch the next volume(s) of a backup set before extraction.

        For filesystems advertising ``supports_volume_attach`` (Apollo wbak),
        an entry cut at end-of-volume gets an "insert next volume" prompt:
        Yes opens a file dialog and feeds the chosen image to
        ``filesystem.attach_volume``; a ``ValueError`` (wrong volume) is shown
        and the prompt loops.  No/Cancel extracts the available prefix
        exactly as before.

        The loop keys on the entry being PARTIAL **and** its tree having a
        matching pending continuation -- never on the PARTIAL flag alone:
        a stitched tree can complete while the file stays short (bytes were
        never written to the set), and prompting must stop then.
        Filesystems without the capability flag return immediately.

        Physical-category drivers also return immediately: _extract_file
        runs on a worker thread for physical disks (see the audit note in
        its body) and modal dialogs are GUI-thread-only.  The Apollo wbak
        filesystem mounts over the Greaseweazle driver too (the
        apollo_1.2m_wbak profile), so the capability flag alone cannot
        gate this; a cut entry read from physical media extracts the
        available prefix silently, exactly like drag-out.

        Args:
            source_path: The full on-disk path of the entry about to be read.
        """
        fs = _active_filesystem(self)
        if not getattr(fs, "supports_volume_attach", False):
            return
        driver = getattr(self.parent.controller, "driver", None)
        if driver is not None and driver.driver_category == "physical":
            self.logger.info(
                f"Physical disk: skipping the next-volume prompt for "
                f"{source_path} (worker thread); extracting the available prefix"
            )
            return
        parent_path, _, name = source_path.rstrip("/").rpartition("/")
        key = name.lower()
        while True:
            try:
                entry = next(
                    (
                        info
                        for info in fs.list_directory(parent_path or "/")
                        if info.name.lower() == key
                    ),
                    None,
                )
            except OSError:
                return  # unresolvable path: let the read itself report it
            if entry is None or entry.is_dir:
                return
            extra = entry.extra_data or {}
            if not extra.get("partial"):
                return
            spec = next(
                (
                    s
                    for s in fs.pending_continuations()
                    if s.file_id == extra.get("tree_id")
                    and s.sequence == extra.get("sequence")
                    and s.next_section == extra.get("section", -1) + 1
                ),
                None,
            )
            if spec is None:
                return  # tree complete: the short prefix is all the set holds
            # spec.expectation() is the same helper attach_volume's
            # wrong-volume rejection uses, so the prompt names exactly
            # what a rejection would demand (tree, seq, section, set uid)
            # and the two texts can never drift.
            reply = QMessageBox.question(
                self.parent,
                "Insert Next Volume",
                f"'{entry.name}' is cut at the end of volume "
                f"{spec.volume_id}. The backup set continues with "
                f"{spec.expectation()} on the next volume. "
                f"Open the next volume image?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.logger.info(
                    f"Next-volume prompt declined for {source_path}; "
                    "extracting the available prefix"
                )
                return
            volume_path, _ = QFileDialog.getOpenFileName(
                self.parent,
                f"Open Next Volume: {spec.expectation()}",
                "",
                "Volume images (*.img *.afd)",
            )
            if not volume_path:
                self.logger.info(
                    f"Next-volume dialog cancelled for {source_path}; "
                    "extracting the available prefix"
                )
                return
            try:
                fs.attach_volume(Path(volume_path).read_bytes())
            except (OSError, ValueError) as e:
                self.logger.warning(f"Volume attach rejected: {e}")
                QMessageBox.warning(self.parent, "Wrong Volume", str(e))
                continue  # re-prompt: the user can pick another image
            self.logger.info(f"Attached volume image '{volume_path}'")
            # The attach changed what the browser shows (continuation files
            # join the listing, PARTIAL flags can clear): rebuild the view,
            # same as imports/deletions do, preserving the user's place.
            self.refresh_needed.emit(self.parent.current_path)
            # Loop: the entry is usually complete now; a 3+ volume chain
            # still has a pending continuation and prompts for the next one.

    def _extract_file(self, source_path: str, local_path: str) -> None:
        self._transfer([Output(source_path, Path(local_path), False)])

    def _format_83_filename(self, filename: str) -> str:
        """
        Suggests a valid on-disk name for a host filename.

        Kept under its legacy 8.3 name for existing callers; it now delegates
        to the active filesystem's name policy, falling back to the classic
        8.3 default when no filesystem is loaded.

        Args:
            filename: The original host filename.

        Returns:
            A valid on-disk name suggestion.
        """
        fs = _active_filesystem(self)
        if fs is None:
            return default_suggest_import_name(filename, set())
        return fs.suggest_import_name(filename, set())

    def _generate_unique_83_name(
        self,
        original_name: str,
        target_path: str,
        is_dir: bool,
        existing_names: Optional[set[str]] = None,
    ) -> str:
        """
        Generates a valid on-disk name unique within target_path.

        Kept under its legacy 8.3 name for existing callers; it now delegates
        to the active filesystem's name policy, falling back to the classic
        8.3 default when no filesystem is loaded.

        Args:
            original_name: The original name from the local filesystem.
            target_path: The directory on the disk image where the item will be
                         added.
            is_dir: True if the item is a directory, False for a file.
            existing_names: Existing and planned names for this batch.

        Returns:
            A valid, unique on-disk name.

        Raises:
            ValueError: If a unique name cannot be generated after many attempts.
        """
        if existing_names is None:
            existing_names = {
                item["name"]
                for item in self.parent.controller.list_directory_strict(target_path)
            }
        fs = _active_filesystem(self)
        if fs is None:
            return default_suggest_import_name(
                original_name, existing_names, is_dir=is_dir
            )
        return fs.suggest_import_name(original_name, existing_names, is_dir=is_dir)

    def _host_name(self, name: str) -> str:
        """
        Maps an on-disk name to a host-safe filename for extraction.

        Args:
            name: The raw on-disk filename.

        Returns:
            A host-safe filename, per the active filesystem's policy.
        """
        fs = _active_filesystem(self)
        if fs is None:
            return default_suggest_host_name(name)
        return fs.suggest_host_name(name)

    def _name_hint(self) -> str:
        """Returns the active filesystem's naming-rules hint for dialog labels."""
        fs = _active_filesystem(self)
        return fs.name_hint() if fs else "8.3 format"
