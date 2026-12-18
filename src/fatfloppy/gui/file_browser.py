# src/fatfloppy/gui/file_browser.py
"""
Custom QTreeWidget with drag-and-drop functionality for importing files.
"""

import atexit
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QMimeData, QPoint, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QDrag,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QKeyEvent,
)
from PyQt6.QtWidgets import QMenu, QMessageBox, QTreeWidget, QWidget

from fatfloppy.core.northstar import is_northstar

from .extraction import Extraction, Output, _host_extraction_path
from .managers.file_manager import _node_source_path
from .physical_io import run_physical_io

DRAG_TEMP_DIR_PREFIX = "fatfloppy_drag_"
DRAG_HIGHLIGHT_STYLE = (
    # Pin a dark text colour so rows stay readable against the light highlight
    # background in dark themes (audit file_browser.py:24).
    "QTreeWidget { background-color: #E8F4F8; color: #101010; "
    "border: 2px dashed #2196F3; }"
)


class DragDropTreeWidget(QTreeWidget):
    """
    A QTreeWidget subclass that accepts dropped files from the local system.

    Supports:
    - Importing files via drag-and-drop from local filesystem
    - Exporting files via drag-out to local filesystem
    - Context menu for file operations
    """

    selection_ready = pyqtSignal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """
        Initializes the DragDropTreeWidget.

        Args:
            parent: The parent widget, which is expected to handle the file
                    import logic.
        """
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QTreeWidget.DragDropMode.DragDrop)
        self.parent_widget = parent
        self._temp_extraction_dir = None
        self._drag_dirs: set[str] = set()
        atexit.register(self._cleanup_temp_dir)

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self._handling_key = False
        self._selection_pending = False
        self.selectionModel().selectionChanged.connect(self._selection_changed)

    def _selection_changed(self) -> None:
        if self._handling_key:
            self._selection_pending = True
        else:
            self.selection_ready.emit()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        """Let Qt finish moving the selection before a prompt can restore it."""
        self._handling_key = True
        try:
            super().keyPressEvent(event)
        finally:
            self._handling_key = False
        if self._selection_pending:
            self._selection_pending = False
            self.selection_ready.emit()

    def _cleanup_temp_dir(self) -> None:
        """Keep earlier URLs alive until the OS has finished all transfers."""
        for directory in self._drag_dirs:
            shutil.rmtree(directory, ignore_errors=True)
        self._drag_dirs.clear()
        self._temp_extraction_dir = None

    def process_dropped_files(self, file_paths: list[str]) -> None:
        """
        Processes a list of dropped file paths by calling parent's import method.

        Args:
            file_paths: List of local file paths to import.
        """
        if (
            not hasattr(self.parent_widget, "controller")
            or not self.parent_widget.current_node
        ):
            QMessageBox.warning(
                self.parent_widget,
                "Warning",
                "No disk image loaded or no destination selected.",
            )
            return

        current_path = self.parent_widget.current_path

        auto_name = not (len(file_paths) == 1 and Path(file_paths[0]).is_file())
        self.parent_widget.import_multiple_paths(
            file_paths, current_path, auto_name=auto_name
        )

    def startDrag(self, _supportedActions) -> None:  # noqa: N802, N803
        """
        Handles the start of a drag operation to extract files.

        Extracts selected files to a temp directory and provides them for dragging.

        Args:
            _supportedActions: Supported drag actions (unused, required by Qt).
        """
        selected_items = self.selectedItems()
        if not selected_items:
            return

        valid_items = []
        for item in selected_items:
            if hasattr(item, "node"):
                valid_items.append(item)

        if not valid_items:
            return

        if (
            not self._temp_extraction_dir
            or self._temp_extraction_dir in self._drag_dirs
        ):
            self._temp_extraction_dir = tempfile.mkdtemp(prefix=DRAG_TEMP_DIR_PREFIX)

        self._drag_dirs.add(self._temp_extraction_dir)
        extraction = Extraction(self.parent_widget.controller)
        outputs = []
        used_names: set[str] = set()
        filesystem = getattr(
            getattr(self.parent_widget, "controller", None), "filesystem", None
        )
        for item in valid_items:
            node = item.node
            source_path = self._build_full_path_for_node(node)

            try:
                local_path = _host_extraction_path(
                    self._temp_extraction_dir, node.name, used_names, filesystem
                )
            except (OSError, ValueError, RuntimeError) as exc:
                if hasattr(self.parent_widget, "logger"):
                    self.parent_widget.logger.error(
                        f"Unsafe drag extraction destination for {source_path}: {exc}"
                    )
                continue

            outputs.append(Output(source_path, Path(local_path), node.is_dir))

        if not outputs:
            return

        # Snapshot Qt selection before entering the worker. A failure for
        # one item must not prevent dragging other successfully read files.
        def prepare_drag(progress_callback=None):
            if len(outputs) == 1:
                return [extraction.run(outputs, progress_callback)]
            results = []
            for index, output in enumerate(outputs):
                if progress_callback:
                    progress_callback(index, len(outputs), f"Reading {output.source}…")
                results.append(extraction.run([output]))
            if progress_callback:
                progress_callback(len(outputs), len(outputs))
            return results

        results = run_physical_io(
            self.parent_widget, "Preparing files for drag", prepare_drag
        )
        temp_file_paths = []
        for output, result in zip(outputs, results):
            # Dragging cannot open a modal next-volume prompt. Allow an
            # available prefix while exposing its partial status to the user.
            if result.errors or result.partial:
                if hasattr(self.parent_widget, "logger"):
                    self.parent_widget.logger.warning(result.summary())
                if hasattr(self.parent_widget, "statusBar"):
                    self.parent_widget.statusBar().showMessage(result.summary())
            if not result.errors:
                temp_file_paths.append(str(output.path))

        if not temp_file_paths:
            return

        mime_data = QMimeData()
        urls = [QUrl.fromLocalFile(path) for path in temp_file_paths]
        mime_data.setUrls(urls)

        drag = QDrag(self)
        drag.setMimeData(mime_data)
        drag.exec(Qt.DropAction.CopyAction)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        """
        Accepts drag events only if they contain file URLs from external sources.

        Args:
            event: The drag enter event.
        """
        if event.source() == self:
            event.ignore()
            return

        if event.mimeData().hasUrls():
            event.accept()
            self.setStyleSheet(DRAG_HIGHLIGHT_STYLE)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        """
        Resets the visual feedback when drag leaves the widget.

        Args:
            event: The drag leave event.
        """
        self.setStyleSheet("")
        super().dragLeaveEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # noqa: N802
        """
        Handles the movement of a drag event over the widget.

        Args:
            event: The drag move event.
        """
        if event.source() == self:
            event.ignore()
            return

        if event.mimeData().hasUrls():
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        """
        Handles the drop event.

        Args:
            event: The drop event.
        """
        self.setStyleSheet("")

        if event.source() == self:
            event.ignore()
            return

        if event.mimeData().hasUrls():
            event.setDropAction(Qt.DropAction.CopyAction)
            event.accept()
            file_paths = [url.toLocalFile() for url in event.mimeData().urls()]
            self.process_dropped_files(file_paths)
        else:
            event.ignore()

    def _build_full_path_for_node(self, node) -> str:
        """
        Builds the full disk image path for a node.

        Args:
            node: The file/directory node.

        Returns:
            The full path on the disk image.
        """
        current_path = getattr(self.parent_widget, "current_path", "/")
        return _node_source_path(current_path, node)

    def _context_delete(self) -> None:
        """Context menu handler for Delete action."""
        if hasattr(self.parent_widget, "delete_selected_items"):
            self.parent_widget.delete_selected_items()

    def _context_extract(self) -> None:
        """Context menu handler for Extract action."""
        if hasattr(self.parent_widget, "extract_selected_items"):
            self.parent_widget.extract_selected_items()

    def _context_view_file(self) -> None:
        """Context menu handler for View action."""
        if hasattr(self.parent_widget, "view_file_content"):
            self.parent_widget.view_file_content()

    def _show_context_menu(self, position: QPoint) -> None:
        """
        Shows a context menu for file operations.

        Args:
            position: The position where the context menu was requested.
        """
        item = self.itemAt(position)
        if not item or not hasattr(item, "node"):
            return

        node = item.node

        menu = QMenu(self)

        if not node.is_dir:
            view_action = QAction("View", self)
            view_action.triggered.connect(lambda: self._context_view_file())
            menu.addAction(view_action)
            menu.addSeparator()

        sectors = getattr(self.parent_widget, "sectors", None)
        if sectors is not None:
            path = _node_source_path(self.parent_widget.current_path, node)
            menu.addAction("Show on Disk", lambda: sectors.locations.show_on_disk(path))

        extract_action = QAction("Extract", self)
        extract_action.triggered.connect(lambda: self._context_extract())
        menu.addAction(extract_action)

        controller = self.parent_widget.controller
        manager = self.parent_widget.file_manager
        if (
            not node.is_dir
            and self.selectedItems() == [item]
            and (
                controller.filesystem.filesystem_type == "ALTAIR"
                or is_northstar(controller.physical_format)
            )
        ):
            replace = menu.addAction("Replace from Computer…")
            reason = manager.replacement_block_reason(node)
            replace.setEnabled(not reason)
            replace.setStatusTip(
                reason or "Replace this file using its original format"
            )
            replace.triggered.connect(lambda: manager.replace_from_computer(node))

        delete_action = QAction("Delete", self)
        reason = manager.deletion_block_reason()
        delete_action.setEnabled(not reason)
        delete_action.setStatusTip(reason or "Delete selection")
        delete_action.triggered.connect(lambda: self._context_delete())
        menu.addAction(delete_action)

        menu.exec(self.viewport().mapToGlobal(position))
