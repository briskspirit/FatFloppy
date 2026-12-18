# src/fatfloppy/gui/managers/editor_manager.py
"""
Manages text and hex editor operations for viewing and editing files.
"""

import logging
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QFileDialog, QMainWindow, QMessageBox

from fatfloppy.core.filesystems.hdos_fs import HDOS_BYTES_PER_SECTOR

from ..extraction import Extraction, _sanitize_local_name
from ..hex_viewer import HexViewer, format_hex_dump
from ..physical_io import lost_hard_sector_capture
from .file_manager import _node_source_path, _source_display_name


class EditorManager(QObject):
    """Handles text and hex viewer/editor operations for the GUI application."""

    content_loaded = pyqtSignal(str, str, str)
    modified_changed = pyqtSignal(bool)
    save_complete = pyqtSignal(str)
    refresh_needed = pyqtSignal(str)
    error_occurred = pyqtSignal(str, str)

    def __init__(self, parent: "QMainWindow") -> None:
        """
        Initialize the editor manager.

        Args:
            parent: The main window that owns this manager.
        """
        super().__init__(parent)
        self.parent = parent
        self.logger: logging.Logger = parent.logger

        self.current_file_path: Optional[str] = None
        self.text_editor_modified: bool = False
        self.original_text_content: Optional[str] = None
        self._original_bytes: Optional[bytes] = None
        self.current_hex_file_path: Optional[str] = None
        self._text_encoding = "cp437"
        self._line_ending = "\r\n"
        self._cpm_padding = b""
        self._cpm_record_padded = False
        self._padding_sector_size = 0

    def clear_hex_viewer_state(self) -> None:
        """Clears the hex viewer content and resets its state."""
        self.parent.hex_viewer.clear()
        self.current_hex_file_path = None
        self.parent.hex_viewer_dock.setWindowTitle("Hex Viewer")
        self.logger.debug("Hex viewer state cleared.")

    def clear_text_viewer_state(self) -> None:
        """Clears the text viewer content and resets its state."""
        self.parent.text_viewer.blockSignals(True)
        self.parent.text_viewer.clear()
        self.parent.text_viewer.blockSignals(False)
        # No open file means there is nowhere to save typed text.
        self.parent.text_viewer.setReadOnly(True)
        self.parent.text_viewer.setPlaceholderText(
            "Double-click a file or choose View File to open it."
        )
        self.parent.text_viewer.setToolTip("")
        self.original_text_content = None
        self._original_bytes = None
        self.current_file_path = None
        self.text_editor_modified = False
        self.parent.save_button.setEnabled(False)
        self.parent.discard_button.setEnabled(False)
        self.modified_changed.emit(False)
        self.parent.text_viewer_dock.setWindowTitle("Text Viewer")
        self.logger.debug("Text viewer state cleared.")

    def discard_changes(self) -> None:
        """
        Discards unsaved changes in the text editor and reverts to original content.
        """
        if self.original_text_content is not None and self.text_editor_modified:
            self.logger.info(f"Discarding changes for {self.current_file_path}")
            reply = QMessageBox.question(
                self.parent,
                "Discard Changes",
                "Are you sure you want to discard all changes?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )

            if reply == QMessageBox.StandardButton.Yes:
                if lost_hard_sector_capture(self.parent.controller):
                    self.clear_text_viewer_state()
                    return
                self.parent.text_viewer.blockSignals(True)
                self.parent.text_viewer.setPlainText(self.original_text_content)
                self.parent.text_viewer.blockSignals(False)

                self.text_editor_modified = False
                self.parent.save_button.setEnabled(False)
                self.parent.discard_button.setEnabled(False)
                self.modified_changed.emit(False)
                self.parent.statusBar().showMessage(
                    f"Changes to {_source_display_name(self.parent.controller, self.current_file_path)} discarded."
                )
                self.logger.info(
                    f"Changes to {self.current_file_path} successfully discarded."
                )
            else:
                self.logger.debug("Discard changes cancelled by user.")
        else:
            self.parent.save_button.setEnabled(False)
            self.parent.discard_button.setEnabled(False)
            self.logger.debug(
                "Discard changes requested, but no modifications or no original "
                "content."
            )

    def has_unsaved_changes(self) -> bool:
        """
        Checks if there are unsaved changes in the editor.

        Returns:
            True if there are unsaved changes.
        """
        return self.text_editor_modified

    def confirm_pending_changes(self) -> bool:
        """Authorize replacing the editor only after Save, Discard, or Cancel.

        Discard authorizes the caller's transition without clearing the buffer:
        if opening the replacement fails, the existing edits remain available.
        """
        if not self.has_unsaved_changes():
            return True
        name = (
            _source_display_name(self.parent.controller, self.current_file_path)
            if self.current_file_path
            else "this file"
        )
        rescue = lost_hard_sector_capture(self.parent.controller)
        reply = QMessageBox.question(
            self.parent,
            "Unsaved Changes",
            f"Save a copy of the edits to {name} on your computer before continuing?"
            if rescue
            else f"Do you want to save changes to {name}?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Save:
            return self.save_copy() if rescue else self.save_file()
        return reply == QMessageBox.StandardButton.Discard

    def on_text_editor_changed(self) -> None:
        """Handles changes in the text editor's content."""
        if self.original_text_content is not None:
            current_text = self._editor_text()
            is_modified = current_text != self.original_text_content
            self.text_editor_modified = is_modified
            self.parent.save_button.setEnabled(is_modified)
            self.parent.discard_button.setEnabled(is_modified)
            self.modified_changed.emit(is_modified)
            self.logger.debug(f"Text editor modified status: {is_modified}")
        else:
            self.text_editor_modified = False
            self.parent.save_button.setEnabled(False)
            self.parent.discard_button.setEnabled(False)
            self.logger.debug("Text editor changed, but no original content set.")

    def _editor_text(self) -> str:
        """Keep inserted NBSP characters while normalizing Qt line separators."""
        # toPlainText() silently changes NBSP into a regular space. The raw
        # document preserves it, so dirty tracking and encoding see the edit.
        return (
            self.parent.text_viewer.document()
            .toRawText()
            .replace("\u2029", "\n")
            .replace("\u2028", "\n")
        )

    def save_copy(self) -> bool:
        """Rescue edited bytes without changing the mount or clearing pending edits."""
        if not self.current_file_path or not self.text_editor_modified:
            return False
        try:
            controller = self.parent.controller
            name = _source_display_name(controller, self.current_file_path)
            data = self._encode_text(self._editor_text())
            path, _ = QFileDialog.getSaveFileName(
                self.parent, "Save Edited File to Computer", _sanitize_local_name(name)
            )
            if not path:
                return False
            Extraction(controller).save_editor_copy(
                self.current_file_path, Path(path), data
            )
        except Exception as error:
            self.error_occurred.emit("Save Copy Failed", str(error))
            return False
        self.parent.statusBar().showMessage(
            f"Saved a copy to {path}. Changes to the disk are still pending."
        )
        return True

    def save_file(self) -> bool:
        """
        Saves changes from the text editor to the currently viewed file.

        Returns:
            True if the file was saved successfully or no changes were present,
            False otherwise.
        """
        if not self.current_file_path or not self.text_editor_modified:
            if not self.text_editor_modified:
                self.parent.statusBar().showMessage("No changes to save.")
                self.logger.debug(
                    f"Save requested for {self.current_file_path} but no changes "
                    f"detected."
                )
                return True
            else:
                QMessageBox.warning(
                    self.parent, "Warning", "No file context for saving."
                )
                self.logger.warning("Save requested without a current file context.")
                return False

        self.logger.info(f"Saving changes to {self.current_file_path}")

        if not self.parent.controller or not self.parent.controller.filesystem:
            self.error_occurred.emit("Save Error", "No disk is open. Cannot save file.")
            self.logger.error("Save requested but no filesystem is active.")
            return False

        try:
            current_text = self._editor_text()
            content_bytes = self._encode_text(current_text)

            file_path = self.current_file_path
            current_path = self.parent.current_path

            def on_save_success(saved_text):
                self.original_text_content = saved_text
                self._original_bytes = content_bytes
                self.text_editor_modified = False
                self.parent.save_button.setEnabled(False)
                self.parent.discard_button.setEnabled(False)
                self.modified_changed.emit(False)
                self.refresh_needed.emit(current_path)
                self._refresh_saved_hex(file_path)
                self.save_complete.emit(saved_text)
                self.logger.info(f"Successfully saved {file_path}")

            return self.parent.file_manager.save_file(
                file_path,
                content_bytes,
                current_text,
                on_save_success,
                expected=self._original_bytes,
            )

        except UnicodeEncodeError as e:
            self.error_occurred.emit(
                "Encoding Error",
                f"Text contains characters not supported by the target encoding: {e}",
            )
            self.logger.error(
                f"Encoding error when saving {self.current_file_path}: {e}"
            )
            return False
        except Exception as e:
            self.error_occurred.emit(
                "Error",
                f"Failed to save file: {e}\n"
                "Use File > Save Edited File to Computer… to keep a separate copy.",
            )
            self.logger.exception(f"Unexpected error saving {self.current_file_path}.")
            return False

    def _refresh_saved_hex(self, file_path: str) -> None:
        """Read committed bytes without leaving an obsolete preview on failure."""
        controller = self.parent.controller
        filename = _source_display_name(controller, file_path)
        self.clear_hex_viewer_state()

        def read_saved():
            data = controller.read_stored_file(file_path)
            if data is None:
                raise OSError("The saved file could not be read.")
            return data

        def show_saved(data):
            self._original_bytes = data
            self._load_hex_viewer(file_path, filename, data, raise_dock=False)

        def preview_error(error):
            self.error_occurred.emit(
                "Hex Preview Error",
                f"{filename} was saved, but its hex preview could not be refreshed: {error}",
            )
            self.logger.warning(f"Could not refresh saved hex preview: {error}")

        try:
            if controller.driver and controller.driver.driver_category == "physical":
                self.parent._run_threaded_operation(
                    read_saved,
                    f"Reading saved {filename}",
                    on_success=show_saved,
                    on_error=preview_error,
                    cancelable=False,
                )
            else:
                show_saved(read_saved())
        except Exception as error:
            preview_error(error)

    def _encode_text(self, text: str) -> bytes:
        """Restore the reversible presentation choices recorded when loading."""
        data = text.replace("\n", self._line_ending).encode(self._text_encoding)
        if self._padding_sector_size:
            # HDOS and North Star DOS store whole sectors. Rebuild the exact
            # bytes used by the writer so a second edit can verify the first.
            return data + bytes(-len(data) % self._padding_sector_size)
        if self._cpm_record_padded:
            # CP/M text ends in SUB padding up to a 128-byte record. Recompute
            # that padding after edits rather than appending the old byte count.
            size = ((max(1, len(data)) + 127) // 128) * 128
            return data.ljust(size, b"\x1a")
        return data + self._cpm_padding

    def _text_payload(self, data: bytes) -> bytes:
        """Hide record padding in text only. Edits require an exact round trip."""
        if self._text_sector_size():
            # An all-zero sector still belongs in the binary preview.
            return data.rstrip(b"\x00") or data
        return data.rstrip(b"\x1a") if self._is_cpm() else data

    def _text_sector_size(self) -> int:
        fs = getattr(self.parent.controller, "filesystem", None)
        kind = getattr(fs, "filesystem_type", None)
        if kind == "HDOS":
            return HDOS_BYTES_PER_SECTOR
        if kind == "NSDOS":
            return fs.allocation_unit_size
        return 0

    def _native_preview_reason(self, path: str) -> str:
        fs = getattr(self.parent.controller, "filesystem", None)
        kind = getattr(fs, "filesystem_type", None)
        if kind not in ("ALTAIR", "NSDOS"):
            return ""
        entry = fs.catalog.files.get(fs.display_name(path))
        if not entry:
            return "This file is no longer in the catalog."
        if kind == "NSDOS":
            reason = fs.file_write_block_reason(path)
            if reason:
                return reason
            if entry.kind not in ("FILE", "EDIT", "XEK"):
                return f"North Star {entry.kind} files can only be previewed here."
        elif entry.kind == "RANDOM":
            return "Altair random files have a fixed record layout."
        return ""

    def _is_cpm(self) -> bool:
        filesystem = getattr(self.parent.controller, "filesystem", None)
        # Display metadata may revalidate sectors. Preview rendering is on
        # the GUI thread and only needs the mounted plugin's identifier.
        return getattr(filesystem, "filesystem_type", None) == "CPM"

    def view_file_content(self) -> None:
        """Views the selected file in appropriate viewer (text or hex)."""
        selected_items = self.parent.file_list.selectedItems()
        if len(selected_items) != 1:
            QMessageBox.information(
                self.parent, "Info", "Please select a single file to view."
            )
            return

        item = selected_items[0]
        if not hasattr(item, "node"):
            QMessageBox.warning(self.parent, "Warning", "Invalid item selected.")
            return

        node = item.node
        if node.is_dir:
            QMessageBox.information(
                self.parent, "Info", "Cannot view directory contents."
            )
            return

        file_path = _node_source_path(getattr(self.parent, "current_path", "/"), node)
        # Capture the node before saving, which can rebuild the browser model.
        if not self.confirm_pending_changes():
            return

        is_physical = (
            self.parent.controller.driver
            and self.parent.controller.driver.driver_category == "physical"
        )

        filesystem = getattr(self.parent.controller, "filesystem", None)
        kind = getattr(filesystem, "filesystem_type", None)
        flags = getattr(node, "attributes", "") or ""
        protected = (
            (kind == "FAT12" and "R" in flags)
            or (kind == "CPM" and "R" in flags.split("-"))
            or (kind == "HDOS" and "W" in flags)
        )

        def on_read_success(content_bytes):
            self._display_in_viewers(
                file_path, node.name, content_bytes, protected=protected
            )

        if is_physical:
            self.parent.file_manager.read_file_threaded(file_path, on_read_success)
        else:
            try:
                content_bytes = self.parent.controller.read_stored_file(file_path)
                if content_bytes is None:
                    QMessageBox.warning(
                        self.parent, "Warning", f"Could not read file: {node.name}"
                    )
                    return

                on_read_success(content_bytes)
            except Exception as e:
                self.error_occurred.emit("Error", f"Error reading file: {str(e)}")

    def _display_in_viewers(
        self,
        file_path: str,
        filename: str,
        content_bytes: bytes,
        *,
        protected: bool = False,
    ) -> None:
        """
        Loads the file into BOTH the text and hex viewers.

        The text/binary guess from _is_text_file() only decides which dock is
        raised; the other viewer is populated all the same (exactly as if it
        had been opened directly, just not popped in front), so the user can
        simply switch tabs when the guess is wrong.

        Binary-guessed files use a read-only text preview. Text-guessed files
        are editable only if the rendered text can recreate the original
        bytes, including line endings and CP/M or HDOS padding. The hex viewer
        is always read-only.

        Args:
            file_path: Path to the file on the disk image.
            filename: Display name of the file.
            content_bytes: File content as bytes.
        """
        listing = None
        fs = getattr(self.parent.controller, "filesystem", None)
        if getattr(fs, "filesystem_type", None) == "ALTAIR":
            from fatfloppy.core.altair_basic import basic_listing

            listing = basic_listing(content_bytes)
        is_text = listing is not None or self._is_text_file(
            self._text_payload(content_bytes)
        )
        self._load_hex_viewer(
            file_path, filename, content_bytes, raise_dock=not is_text
        )
        self._load_text_editor(
            file_path,
            filename,
            content_bytes,
            read_only=not is_text,
            protected=protected,
            raise_dock=is_text,
            basic_preview=listing,
        )

    def _is_text_file(self, content: bytes, check_bytes: int = 4096) -> bool:
        """
        Heuristically checks if the given bytes content is likely a text file.

        Args:
            content: The bytes content of the file.
            check_bytes: The number of bytes to sample for the check.

        Returns:
            True if likely a text file, False otherwise.
        """
        sample = content[:check_bytes]
        if not sample:
            return True

        try:
            text = sample.decode("cp437")
            non_printable = sum(
                1 for c in text if not (c.isprintable() or c in "\r\n\t")
            )
            if len(text) > 0 and (non_printable / len(text)) > 0.1:
                percentage = (non_printable / len(text)) * 100
                self.logger.debug(
                    f"File detected as binary: {percentage:.2f}% non-printable "
                    f"characters."
                )
                return False
            return True
        except UnicodeDecodeError:
            self.logger.debug(
                "File detected as binary: UnicodeDecodeError during CP437 decode."
            )
            return False

    def _load_hex_viewer(
        self,
        file_path: str,
        filename: str,
        content_bytes: bytes,
        raise_dock: bool = True,
    ) -> None:
        """
        Loads file content into the hex viewer.

        Args:
            file_path: Path to the file on disk image.
            filename: Display name of the file.
            content_bytes: File content as bytes.
            raise_dock: Whether to raise the hex viewer dock after loading.
        """
        try:
            viewer = self.parent.hex_viewer
            if isinstance(viewer, HexViewer):
                viewer.set_bytes(content_bytes)
            else:
                # Editors embedded with a plain Qt text widget still get
                # precisely the same hexadecimal representation.
                viewer.setPlainText(format_hex_dump(content_bytes))
            self.current_hex_file_path = file_path
            self.parent.hex_viewer_dock.setWindowTitle(
                f"Hex Viewer - {filename} ({len(content_bytes)} bytes)"
            )
            if raise_dock:
                self.parent.hex_viewer_dock.show()
                self.parent.hex_viewer_dock.raise_()
            self.logger.info(f"Loaded '{filename}' into hex viewer.")
        except Exception as e:
            self.logger.error(f"Error loading hex viewer: {e}", exc_info=True)
            QMessageBox.warning(
                self.parent, "Warning", f"Could not display hex view: {str(e)}"
            )

    def _load_text_editor(
        self,
        file_path: str,
        filename: str,
        content_bytes: bytes,
        read_only: bool = False,
        raise_dock: bool = True,
        protected: bool = False,
        basic_preview: Optional[str] = None,
    ) -> None:
        """
        Loads file content into the text editor.

        Args:
            file_path: Path to the file on disk image.
            filename: Display name of the file.
            content_bytes: File content as bytes.
            read_only: Force a read-only preview with the save path disabled.
                Lossy text rendering also makes the preview read-only even
                when the caller did not request it.
            raise_dock: Whether to raise the text editor dock after loading.
        """
        try:
            is_cpm = self._is_cpm()
            self._text_encoding = "ascii" if is_cpm else "cp437"
            text_bytes = self._text_payload(content_bytes)
            self._padding_sector_size = self._text_sector_size()
            self._cpm_padding = content_bytes[len(text_bytes) :] if is_cpm else b""
            self._cpm_record_padded = bool(
                self._cpm_padding and len(content_bytes) % 128 == 0
            )
            reason = "This file appears to contain binary data." if read_only else ""
            if basic_preview is not None:
                content_text = basic_preview
            elif is_cpm:
                cleaned_bytes = bytes(b & 0x7F for b in text_bytes)
                content_text = cleaned_bytes.decode("ascii", errors="replace")
                if cleaned_bytes != text_bytes:
                    reason = (
                        "High-bit CP/M text cannot be edited without changing bytes."
                    )
            else:
                content_text = text_bytes.decode("cp437")

            crlf_count = content_text.count("\r\n")
            lone_lf_count = content_text.count("\n") - crlf_count
            lone_cr_count = content_text.count("\r") - crlf_count
            endings = [
                ending
                for ending, count in (
                    ("\r\n", crlf_count),
                    ("\n", lone_lf_count),
                    ("\r", lone_cr_count),
                )
                if count
            ]
            self._line_ending = endings[0] if endings else "\r\n"
            if len(endings) > 1:
                reason = "Mixed line endings cannot be preserved by this text editor."
            content_text = content_text.replace("\r\n", "\n").replace("\r", "\n")

            self.parent.text_viewer.blockSignals(True)
            self.parent.text_viewer.setPlainText(content_text)
            self.parent.text_viewer.blockSignals(False)
            displayed_text = self.parent.text_viewer.toPlainText()
            if not reason and self._encode_text(displayed_text) != content_bytes:
                reason = "The text display changes original bytes; use the hex viewer."
            reason = self._native_preview_reason(file_path) or reason
            if protected:
                reason = "This file is write-protected by its directory attributes."
            block_reason = getattr(self.parent.controller, "write_block_reason", None)
            if isinstance(block_reason, str) and block_reason:
                reason = block_reason
            if basic_preview is not None:
                reason = (
                    "Decoded Altair BASIC listing. Hex, Find and extraction use "
                    "the original tokenized bytes."
                )
            read_only = bool(reason)
            self.parent.text_viewer.setPlaceholderText("")
            self.parent.text_viewer.setReadOnly(read_only)
            self.parent.text_viewer.setToolTip(reason)
            if read_only:
                # Binary preview: keep the save path inert. With no original
                # content recorded, on_text_editor_changed() can never mark
                # the editor modified, and save_file() refuses to write.
                self.original_text_content = None
                title = "Altair BASIC" if basic_preview is not None else "Text Viewer"
                self.parent.text_viewer_dock.setWindowTitle(
                    f"{title} - {filename} (read-only)"
                )
            else:
                self.original_text_content = displayed_text
                self.parent.text_viewer_dock.setWindowTitle(f"Text Editor - {filename}")
            self.modified_changed.emit(False)
            self._original_bytes = content_bytes
            self.current_file_path = file_path
            self.text_editor_modified = False
            self.parent.save_button.setEnabled(False)
            self.parent.discard_button.setEnabled(False)
            if raise_dock:
                self.parent.text_viewer_dock.show()
                self.parent.text_viewer_dock.raise_()
            self.logger.info(
                f"Loaded '{filename}' into text editor"
                f"{' (read-only preview)' if read_only else ''}."
            )
        except Exception as e:
            self.logger.error(f"Error loading text editor: {e}", exc_info=True)
            QMessageBox.warning(
                self.parent, "Warning", f"Could not display as text: {str(e)}"
            )
