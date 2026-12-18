# src/fatfloppy/gui/main_window.py
"""
Main window for the FatFloppy Disk Browser application.
Coordinates UI and delegates operations to specialized managers.
"""

import datetime
import logging
import os
import posixpath
import sys
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt6.QtCore import QItemSelectionModel, QSignalBlocker, Qt, QTimer, pyqtSlot
from PyQt6.QtGui import (
    QAction,
    QColor,
    QFont,
    QFontDatabase,
    QIcon,
    QKeySequence,
    QPalette,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDockWidget,
    QGraphicsView,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..core.controller import DiskController
from ..core.driver_factory import DriverFactory
from ..core.drivers import GREASEWEAZLE_AVAILABLE
from ..core.h17_recording import H17_FORMATS, h17_image_format
from ..core.mits_recording import MITS_FORMATS, mits_image_format
from ..core.northstar import NORTHSTAR_FORMATS
from ..core.utils.logging_config import get_logger
from .dialogs import recording_label
from .disk_map import DiskMapView
from .drive_diagnostics import show_drive_diagnostics
from .file_browser import DragDropTreeWidget
from .h17_write import write_h17_floppy
from .hex_viewer import HexViewer
from .managers import DiskManager, EditorManager, FileManager, SettingsManager
from .managers.file_manager import _node_source_path
from .mits_write import write_mits_floppy
from .models import FileSystemNode
from .northstar_write import image_recording as northstar_image_format
from .northstar_write import write_northstar_floppy
from .physical_io import (
    hard_sector_recording,
    lost_hard_sector_capture,
    run_physical_io,
)
from .search_dialog import SearchDialog
from .sector_browser import SectorBrowser
from .soft_sector_write import soft_sector_image_format, write_soft_sector_floppy
from .themes import get_dark_theme, get_light_theme

MAX_RECENT_FILES = 10
DEFAULT_DOCK_MIN_WIDTH = 150
DEFAULT_DOCK_MAX_WIDTH = 400
TREE_DOCK_MIN_WIDTH = 180
TREE_DOCK_MAX_WIDTH = 400
FILE_LIST_MIN_WIDTH = 260
DISK_MAP_MIN_WIDTH = 260


def image_recording(controller) -> Optional[str]:
    """Resolve the hard-sector recording a mounted image can supply."""
    if controller is None:
        return None
    return (
        northstar_image_format(controller)
        or h17_image_format(controller)
        or mits_image_format(controller)
    )


def _get_platform_font_size() -> int:
    """Returns appropriate font size for the current platform."""
    if sys.platform == "darwin":
        return 12  # macOS uses 72 PPI baseline
    else:
        return 10  # Windows/Linux use 96 PPI baseline


DEFAULT_FONT_SIZE = _get_platform_font_size()

# Damage-marker row colors: fixed mid-tones rather than palette roles.  The
# QSS themes (themes.py) swap white-on-#3c3c3c and black-on-#ffffff at
# runtime, and an item's setForeground brush overrides the QSS text color,
# so a single color must stay readable on both backgrounds.
PARTIAL_ROW_COLOR = QColor(200, 120, 0)
DMG_ROW_COLOR = QColor(200, 60, 60)
PARTIAL_TOOLTIP = (
    "Cut at end of volume — only the readable prefix is stored here; "
    "extracting from an image-backed set prompts for the next volume."
)
DMG_TOOLTIP = "Damaged on the medium — unreadable parts are zero-filled on extraction."


def _mark_damaged_row(item: QTreeWidgetItem, attributes: str) -> None:
    """
    Makes PARTIAL/DMG entries visually obvious in the browser widgets.

    Filesystem-agnostic: any filesystem whose attribute string carries the
    ``PARTIAL`` (cut at end of volume) or ``DMG`` (damaged on the medium)
    token gets the treatment — a word match on the space-separated marker
    string, never a substring.  Every column of the row is colored (orange
    for PARTIAL, red for DMG, with DMG outranking PARTIAL when both are
    present) and the name cell's tooltip explains the marker(s).

    Args:
        item: The row item to decorate.
        attributes: The entry's attribute string ("" / "-" for none).
    """
    tokens = (attributes or "").split()
    damaged = "DMG" in tokens
    partial = "PARTIAL" in tokens
    if not (damaged or partial):
        return

    color = DMG_ROW_COLOR if damaged else PARTIAL_ROW_COLOR
    for column in range(item.columnCount()):
        item.setForeground(column, color)

    tips = []
    if damaged:
        tips.append(DMG_TOOLTIP)
    if partial:
        tips.append(PARTIAL_TOOLTIP)
    item.setToolTip(0, "\n".join(tips))


ASSETS = Path(__file__).resolve().parents[1] / "assets"


class FileBrowserApp(QMainWindow):
    """
    Main application window for the FatFloppy Disk Browser.
    Coordinates UI and delegates operations to managers.
    """

    MAX_RECENT_FILES = MAX_RECENT_FILES
    logger: logging.Logger = get_logger(__name__)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """
        Initialize the main application window.

        Args:
            parent: The parent widget, defaults to None.
        """
        super().__init__(parent)

        self.root_node: Optional[FileSystemNode] = None
        self.current_node: Optional[FileSystemNode] = None
        self.current_path: str = "/"
        self.controller: Optional[DiskController] = None
        self._selected_file_paths: set[str] = set()
        self._selection_directory = "/"
        self._changing_selection = False

        self.greaseweazle_available: bool = GREASEWEAZLE_AVAILABLE
        self.extension_to_driver_map: dict[str, str] = {}
        self.file_dialog_filter: str = ""
        self._build_file_dialog_filter()

        self.app_font: QFont
        self.toolbar: QToolBar
        self.tree_dock: QDockWidget
        self.tree_widget: QTreeWidget
        self.disk_info_dock: QDockWidget
        self.physical_format_group: QGroupBox
        self.physical_format_info: QLabel
        self.filesystem_group: QGroupBox
        self.filesystem_info: QLabel
        self.file_list_dock: QDockWidget
        self.file_list: DragDropTreeWidget
        self.disk_map_dock: QDockWidget
        self.disk_map: DiskMapView
        self.disk_map_view: QGraphicsView
        self.head_action: QAction
        self.text_viewer_dock: QDockWidget
        self.text_viewer: QPlainTextEdit
        self.save_button: QPushButton
        self.discard_button: QPushButton
        self.hex_viewer_dock: QDockWidget
        self.hex_viewer: HexViewer
        self.recent_files_menu: QMenu
        self.restore_layout_action: QAction

        self._init_ui()
        self._setup_fonts()
        self._update_theme()

        self.disk_manager = DiskManager(self)
        self.file_manager = FileManager(self)
        self.editor_manager = EditorManager(self)
        self.settings_manager = SettingsManager(self, self.MAX_RECENT_FILES)

        self._connect_manager_signals()
        self._load_window_state()

        QApplication.instance().styleHints().colorSchemeChanged.connect(
            self._update_theme
        )

        self.reset_ui()
        self.logger.info("FatFloppy application initialized.")

    @pyqtSlot()
    def add_file(self) -> None:
        """Delegates to FileManager."""
        self.file_manager.add_file()

    @pyqtSlot()
    def create_directory(self) -> None:
        """Delegates to FileManager."""
        self.file_manager.create_directory()

    @pyqtSlot()
    def create_disk_image(self) -> None:
        """Delegates to DiskManager."""
        self.disk_manager.create_disk_image()

    @pyqtSlot()
    def delete_selected_items(self) -> None:
        """Delegates to FileManager."""
        self.file_manager.delete_selected_items()

    @pyqtSlot()
    def discard_changes(self) -> None:
        """Delegates to EditorManager."""
        self.editor_manager.discard_changes()

    @pyqtSlot()
    def draw_disk_map(self, *, selection_only: bool = False) -> None:
        """Draws or redraws the disk map visualization."""
        if not self.controller or lost_hard_sector_capture(self.controller):
            self.disk_map.clear()
            self.disk_map._draw_no_disk_message(
                self.app_font, self.palette().color(QPalette.ColorRole.WindowText)
            )
            return

        text_color = self.palette().color(QPalette.ColorRole.WindowText)
        map_data = self.disk_manager.get_disk_map_data()

        self.disk_map.draw_disk_map(
            map_data["controller"],
            map_data["current_head"],
            map_data["busy_units"],
            map_data["free_space"],
            map_data["total_space"],
            self.app_font,
            text_color,
            selected_file_units=map_data["selected_file_units"],
            selected_control_units=map_data["selected_control_units"],
            selected_file_path=map_data["selected_file_path"],
            selection_only=selection_only,
        )

        if (
            self.controller
            and self.controller.physical_format
            and self.controller.physical_format.heads > 1
        ):
            self.head_action.setText(
                f"Switch Head (Current: {self.disk_manager.current_head})"
            )

        self.logger.debug(f"Disk map drawn for head {self.disk_manager.current_head}.")

    @pyqtSlot()
    def extract_selected_items(self) -> None:
        """Delegates to FileManager."""
        self.file_manager.extract_selected_items()

    def import_multiple_paths(
        self, file_paths: list[str], target_path: str, auto_name: bool = True
    ) -> None:
        """
        Delegates to FileManager.

        Args:
            file_paths: List of local paths to import.
            target_path: Target path on disk image.
            auto_name: Whether to auto-generate names.
        """
        self.file_manager.import_multiple_paths(file_paths, target_path, auto_name)

    @pyqtSlot()
    def open_disk_image_file(self) -> None:
        """Delegates to DiskManager."""
        self.disk_manager.open_disk_image_file()

    @pyqtSlot()
    def open_physical_floppy(self) -> None:
        """Delegates to DiskManager."""
        self.disk_manager.open_physical_floppy()

    def refresh_filesystem_ui(self, preserve_path: Optional[str] = None) -> None:
        """
        Refreshes filesystem UI elements.

        Args:
            preserve_path: Path to navigate to after refresh, or None for root.
        """
        self.logger.info(f"Refreshing filesystem UI (preserve_path: {preserve_path}).")
        self.sectors.locations.reset()
        self.sectors.clear()
        if lost_hard_sector_capture(self.controller):
            self.editor_manager.clear_hex_viewer_state()
            if self.editor_manager.has_unsaved_changes():
                self.text_viewer.setReadOnly(True)
                self.save_button.setEnabled(False)
                self.save_action.setEnabled(False)
            else:
                self.editor_manager.clear_text_viewer_state()

        def read_browser_data():
            return self._build_fs_tree(), self.disk_manager.read_summary()

        self.root_node, summary = run_physical_io(
            self, "Reading folders and disk allocation", read_browser_data
        )
        with QSignalBlocker(self.tree_widget):
            self._populate_tree_widget()

        if preserve_path:
            self._navigate_to_path(preserve_path)
        else:
            self.current_node = self.root_node
            self.current_path = "/"
            self._select_tree_item_by_path("/")
            self.update_file_list()

        self._update_media_actions()
        self.search.invalidate()
        self.disk_manager.update_space_info(summary)
        self.disk_manager.update_detected_format_info()
        self.disk_manager.update_geometry_info()
        self.disk_manager.update_filesystem_info(summary)
        # A saved file may have moved or changed size. Model refresh restores
        # surviving rows with selection signals blocked, so re-resolve the
        # accepted selection against the committed allocation table here.
        if self._changing_selection:
            # A save during a selection change also alters sector ownership.
            self.disk_map.clear()
        else:
            self.disk_manager.update_file_selection(self._selected_map_path())
        self.statusBar().showMessage(f"Current path: {self.current_path}")
        self.logger.debug("Filesystem UI refresh complete.")

    def _close_current_disk(self) -> bool:
        """Never retry a failed track write as a side effect of closing the window."""
        controller = self.controller
        if not controller:
            return True
        discard = False
        if controller.pending_physical_writes is True:
            choice = QMessageBox.warning(
                self,
                "Pending floppy writes",
                "Some changes have not reached the floppy.\n\n"
                "Retry only with the original disk still inserted. Discard releases "
                "the drive without writing any more tracks. Neither option can "
                "undo a partial write. Cancel keeps the disk open.",
                QMessageBox.StandardButton.Retry
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if choice not in (
                QMessageBox.StandardButton.Retry,
                QMessageBox.StandardButton.Discard,
            ):
                return False
            discard = choice == QMessageBox.StandardButton.Discard
        try:

            def close():
                if discard:
                    controller.close_disk(discard_pending_physical_writes=True)
                else:
                    controller.close_disk()

            run_physical_io(self, "Closing disk", close)
            return True
        except Exception as exc:
            self.logger.exception("Could not close the current disk.")
            QMessageBox.critical(self, "Close Error", str(exc))
            return False

    def reset_ui(self, *, confirm_changes: bool = True) -> bool:
        """Close the current disk and clear the UI only after authorization.

        Disk transitions that already obtained the editor decision pass
        confirm_changes=False so a Discard decision is not prompted twice.
        """
        if confirm_changes and not self.editor_manager.confirm_pending_changes():
            return False
        self.logger.info("Resetting UI to initial state.")
        if not self._close_current_disk():
            return False
        self.controller = None
        self.sectors.locations.reset()
        self.sectors.clear()
        self._update_media_actions()
        self.search.invalidate()
        self.root_node = None
        self.current_node = None
        self.current_path = "/"
        self._selected_file_paths = set()
        self._selection_directory = "/"
        # Clear editor state before model-reset signals can request a decision.
        self.editor_manager.clear_text_viewer_state()
        self.editor_manager.clear_hex_viewer_state()

        self.disk_manager.current_head = 0
        self.disk_manager.busy_units = []
        self.disk_manager.free_space = 0
        self.disk_manager.total_space = 0
        self.disk_manager.clear_file_selection()

        self.tree_widget.clear()
        self.file_list.clear()
        self.detected_format_info.setText("No disk image loaded")
        self.physical_format_info.setText("No disk image loaded")
        self.filesystem_info.setText("No filesystem detected")
        self.draw_disk_map()
        self.head_action.setEnabled(False)
        self.head_action.setText("Switch Head")
        self.statusBar().showMessage("Ready")

        self.disk_map_dock.raise_()
        self.logger.debug("UI reset complete.")
        return True

    @pyqtSlot()
    def save_as_disk_image(self) -> None:
        """Delegates to DiskManager."""
        self.disk_manager.save_as_disk_image()

    @pyqtSlot()
    def save_file(self) -> bool:
        """
        Delegates to EditorManager.

        Returns:
            True if save succeeded or no changes, False otherwise.
        """
        return self.editor_manager.save_file()

    @pyqtSlot()
    def select_directory(self) -> None:
        """Follow mouse and keyboard navigation, ignoring resets and path restores."""
        selected = self.tree_widget.selectedItems()
        if not selected or selected[0].node is self.current_node:
            return
        item = selected[0]
        self.logger.debug(f"Directory '{item.text(0)}' selected in tree.")
        path = self._build_path_from_node(item.node)
        if self._navigate_to_path(path):
            self.statusBar().showMessage(f"Viewing: {self.current_path}")

    @pyqtSlot()
    def toggle_head(self) -> None:
        """Delegates to DiskManager."""
        self.sectors.clear()
        self.disk_manager.toggle_head()

    def update_file_list(self) -> None:
        """Refresh rows without treating model resets as user selection changes."""
        paths = (
            self._selected_file_paths
            if self._selection_directory == self.current_path
            else set()
        )
        with QSignalBlocker(self.file_list.selectionModel()):
            self.file_list.clear()
            if self.current_node:
                for child in self.current_node.children:
                    # Flat catalogs can use either dot name for an ordinary file.
                    if not child.is_dir or child.name not in (".", ".."):
                        item = QTreeWidgetItem(
                            self.file_list,
                            [
                                child.name,
                                str(child.size) if not child.is_dir else "",
                                child.modified,
                                child.attributes,
                            ],
                        )
                        item.node = child
                        _mark_damaged_row(item, child.attributes)
        self._restore_file_selection(paths)
        self._selection_directory = self.current_path
        self.logger.debug(f"File list updated for path: {self.current_path}")

    def _restore_file_selection(
        self, paths: set[str], *, keep_current: bool = False
    ) -> None:
        """Restore accepted selection after Cancel or a browser model refresh."""
        with QSignalBlocker(self.file_list.selectionModel()):
            current = self.file_list.currentItem() if keep_current else None
            self.file_list.clearSelection()
            focus = None
            for index in range(self.file_list.topLevelItemCount()):
                item = self.file_list.topLevelItem(index)
                if _node_source_path(self.current_path, item.node) in paths:
                    item.setSelected(True)
                    if focus is None or item is current:
                        focus = item
            self.file_list.setCurrentItem(
                focus, 0, QItemSelectionModel.SelectionFlag.NoUpdate
            )
        self._selected_file_paths = {
            _node_source_path(self.current_path, item.node)
            for item in self.file_list.selectedItems()
        }

    @pyqtSlot()
    def view_file_content(self) -> None:
        """Delegates to EditorManager."""
        self.editor_manager.view_file_content()

    def closeEvent(self, event) -> None:  # noqa: N802
        """
        Handles window close event.

        Args:
            event: The close event.
        """
        if (
            getattr(self, "_disk_worker_active", False)
            or not self.editor_manager.confirm_pending_changes()
            or not self._close_current_disk()
        ):
            event.ignore()
            return

        self.settings_manager.save_window_state()
        event.accept()

    def _build_file_dialog_filter(self) -> None:
        """
        Dynamically builds file dialog filter string from discovered drivers.
        """
        self.logger.debug("Building file dialog filter from discovered drivers.")
        self.extension_to_driver_map = DriverFactory.get_extension_map()

        all_extensions = sorted(self.extension_to_driver_map.keys())

        driver_to_exts: dict[str, list[str]] = {}
        for ext, driver_type in self.extension_to_driver_map.items():
            driver_to_exts.setdefault(driver_type, []).append(f"*{ext}")

        filters = []
        all_ext_str = " ".join(f"*{ext}" for ext in all_extensions)
        filters.append(f"All Supported Images ({all_ext_str})")

        for driver_type, exts in sorted(driver_to_exts.items()):
            exts_str = " ".join(exts)
            desc = getattr(
                DriverFactory.get_driver_class(driver_type),
                "driver_description",
                f"{driver_type} Files",
            )
            filters.append(f"{desc} ({exts_str})")

        filters.append("All Files (*)")
        self.file_dialog_filter = ";;".join(filters)
        self.logger.info(f"Generated file dialog filter: {self.file_dialog_filter}")

    def _build_fs_tree(self) -> Optional[FileSystemNode]:
        """
        Builds hierarchical representation of disk's filesystem.

        Returns:
            Root FileSystemNode of the tree, or None if no controller.
        """
        if not self.controller:
            return None

        self.logger.debug("Building filesystem tree.")
        root_node = FileSystemNode("Root", is_dir=True, attributes="-")
        node_dict: dict[str, FileSystemNode] = {"/": root_node}

        all_directories_to_scan: list[str] = ["/"]
        scanned_directories: list[str] = []
        directory_contents: dict[str, list[dict[str, Any]]] = {}

        while all_directories_to_scan:
            current_dir_path = all_directories_to_scan.pop(0)
            if current_dir_path in scanned_directories:
                continue
            scanned_directories.append(current_dir_path)

            try:
                items = self.controller.list_directory(current_dir_path)
                directory_contents[current_dir_path] = items
                for item in items:
                    if item["is_dir"] and item["name"] not in [".", ".."]:
                        # Virtual disk paths must be joined with posix semantics,
                        # not resolved against the host filesystem (audit
                        # main_window.py:446).
                        next_dir_path = posixpath.normpath(
                            posixpath.join(current_dir_path, item["name"])
                        )
                        if (
                            next_dir_path not in scanned_directories
                            and next_dir_path not in all_directories_to_scan
                        ):
                            all_directories_to_scan.append(next_dir_path)
            except Exception as e:
                self.logger.error(
                    f"Error listing directory {current_dir_path} during tree build: {e}"
                )

        # Build nodes for every discovered directory (shallowest first so each
        # parent exists before its children). The previous code iterated
        # node_dict, which only held the root, so subdirectories and their files
        # were never added to the tree (audit main_window.py:459).
        sorted_dir_paths = sorted(scanned_directories, key=lambda p: p.count("/"))
        for dir_path in sorted_dir_paths:
            if dir_path == "/":
                continue

            parts = dir_path.strip("/").split("/")
            parent_path = posixpath.normpath("/" + "/".join(parts[:-1]))
            dir_name = parts[-1]

            parent_node = node_dict.get(parent_path)
            if not parent_node:
                self.logger.warning(
                    f"Parent node for '{dir_path}' not found. Skipping."
                )
                continue

            dir_info_found = None
            for item in directory_contents.get(parent_path, []):
                if item["is_dir"] and item["name"] == dir_name:
                    dir_info_found = item
                    break

            if not dir_info_found:
                self.logger.warning(
                    f"Directory info not found for '{dir_path}'. Skipping."
                )
                continue

            node = FileSystemNode(
                name=dir_name,
                size=0,
                is_dir=True,
                modified=(
                    dir_info_found["datetime"].strftime("%Y-%m-%d %H:%M:%S")
                    if isinstance(dir_info_found["datetime"], datetime.datetime)
                    else str(dir_info_found["datetime"])
                ),
                attributes=dir_info_found["attributes"],
                parent=parent_node,
                path=dir_info_found.get("path"),
            )
            parent_node.appendChild(node)
            node_dict[dir_path] = node

        for dir_path, items in directory_contents.items():
            parent_node = node_dict.get(dir_path)
            if not parent_node:
                continue

            for item in items:
                if not item["is_dir"]:
                    node = FileSystemNode(
                        name=item["name"],
                        size=item["size"],
                        is_dir=False,
                        modified=(
                            item["datetime"].strftime("%Y-%m-%d %H:%M:%S")
                            if isinstance(item["datetime"], datetime.datetime)
                            else str(item["datetime"])
                        ),
                        attributes=item["attributes"],
                        parent=parent_node,
                        path=item.get("path"),
                    )
                    parent_node.appendChild(node)

        self.logger.debug("Filesystem tree built successfully.")
        return root_node

    def _build_full_path(self, name: str) -> str:
        """
        Constructs full path from current path and item name.

        Args:
            name: Item name.

        Returns:
            Full path string.
        """
        path = self.current_path
        if path != "/":
            path += "/"
        return posixpath.normpath(path + name)

    def _build_path_from_node(self, node: FileSystemNode) -> str:
        """
        Constructs full filesystem path from a FileSystemNode.

        Args:
            node: The FileSystemNode to get the path for.

        Returns:
            The full path string.
        """
        path_parts: list[str] = []
        curr = node
        while curr and curr.parent:
            path_parts.insert(0, curr.name)
            curr = curr.parent
        return "/" + "/".join(path_parts) if path_parts else "/"

    @pyqtSlot(str, str)
    def _show_operation_error(self, title: str, message: str) -> None:
        """Keep a failed transfer visible after the details dialog is dismissed."""
        summary = message.partition("\n")[0]
        self.statusBar().showMessage(f"{title} — {summary}")
        QMessageBox.critical(self, title, message)

    def _connect_manager_signals(self) -> None:
        """Connects manager signals to UI updates."""
        self.disk_manager.disk_opened.connect(self._on_disk_opened)
        self.disk_manager.disk_closed.connect(self.reset_ui)
        self.disk_manager.status_message.connect(
            lambda msg: self.statusBar().showMessage(msg)
        )
        self.disk_manager.error_occurred.connect(self._show_operation_error)
        self.disk_manager.map_update_needed.connect(self.draw_disk_map)

        self.file_manager.operation_complete.connect(
            lambda msg: self.statusBar().showMessage(msg)
        )
        self.file_manager.refresh_needed.connect(self.refresh_filesystem_ui)
        self.file_manager.error_occurred.connect(self._show_operation_error)

        self.editor_manager.modified_changed.connect(self.save_action.setEnabled)
        self.editor_manager.modified_changed.connect(self.save_copy_action.setEnabled)
        self.save_copy_action.triggered.connect(self.editor_manager.save_copy)
        self.editor_manager.refresh_needed.connect(self.refresh_filesystem_ui)
        self.editor_manager.error_occurred.connect(self._show_operation_error)

        self.settings_manager.recent_files_changed.connect(
            lambda: self.settings_manager.update_recent_files_menu(
                self.recent_files_menu
            )
        )
        self.settings_manager.open_file_requested.connect(
            self.disk_manager.open_disk_image_by_path
        )

        self.text_viewer.textChanged.connect(self.editor_manager.on_text_editor_changed)

    def _connect_signals_slots(self) -> None:
        """Connects UI signals to slots."""
        self.file_list.selection_ready.connect(self._on_file_list_selection_changed)
        self.statusBar().showMessage("Ready")

    def _create_disk_info_dock(self) -> None:
        """Creates disk information dock."""
        self.disk_info_dock = QDockWidget("Disk Information", self)
        self.disk_info_dock.setObjectName("DiskInfoDock")

        disk_info_widget = QWidget()
        disk_info_layout = QVBoxLayout(disk_info_widget)
        disk_info_layout.setContentsMargins(5, 5, 5, 5)
        disk_info_layout.setSpacing(6)

        self.detected_format_group = QGroupBox("Detected Format")
        self.detected_format_info = QLabel("No disk image loaded")
        self.detected_format_info.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.detected_format_info.setWordWrap(True)
        self.detected_format_info.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
        )
        detected_format_layout = QVBoxLayout(self.detected_format_group)
        detected_format_layout.addWidget(self.detected_format_info)
        self.detected_format_group.setLayout(detected_format_layout)

        self.physical_format_group = QGroupBox("Disk Geometry")
        self.physical_format_info = QLabel("No disk image loaded")
        self.physical_format_info.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.physical_format_info.setWordWrap(True)
        self.physical_format_info.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
        )

        geometry_layout = QVBoxLayout(self.physical_format_group)
        geometry_layout.addWidget(self.physical_format_info)
        self.physical_format_group.setLayout(geometry_layout)

        self.filesystem_group = QGroupBox("Filesystem")
        self.filesystem_info = QLabel("No filesystem detected")
        self.filesystem_info.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.filesystem_info.setWordWrap(True)
        self.filesystem_info.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
        )

        filesystem_layout = QVBoxLayout(self.filesystem_group)
        filesystem_layout.addWidget(self.filesystem_info)
        self.filesystem_group.setLayout(filesystem_layout)

        disk_info_layout.addWidget(self.detected_format_group)
        disk_info_layout.addWidget(self.physical_format_group)
        disk_info_layout.addWidget(self.filesystem_group)
        disk_info_layout.addStretch(1)

        disk_info_widget.setLayout(disk_info_layout)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(disk_info_widget)
        self.disk_info_dock.setWidget(scroll)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.disk_info_dock)

    def _create_disk_map_dock(self) -> None:
        """Creates disk map dock."""
        self.disk_map_dock = QDockWidget("Disk Map", self)
        self.disk_map_dock.setObjectName("DiskMapDock")

        self.disk_map = DiskMapView(self)
        self.disk_map_view = self.disk_map.view

        disk_map_container = QWidget()
        disk_map_layout = QVBoxLayout(disk_map_container)
        disk_map_layout.setContentsMargins(0, 0, 0, 0)
        disk_map_layout.setSpacing(0)

        disk_map_toolbar = QToolBar("Disk Map Tools")
        disk_map_toolbar.setIconSize(self.toolbar.iconSize())
        disk_map_toolbar.setMovable(False)
        disk_map_toolbar.setStyleSheet("QToolBar { border: none; }")

        self.head_action = QAction("Switch Head", self)
        self.head_action.setToolTip("Switch sides when the map shows one at a time")
        self.head_action.triggered.connect(self.toggle_head)
        self.head_action.setEnabled(False)

        disk_map_toolbar.addAction(self.head_action)
        self.sectors = SectorBrowser(self, disk_map_toolbar)
        disk_map_layout.addWidget(disk_map_toolbar)
        disk_map_layout.addWidget(self.disk_map_view)

        self.disk_map_dock.setWidget(disk_map_container)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.disk_map_dock)

    def _create_docks(self) -> None:
        """Creates all dockable widgets."""
        self._create_tree_dock()
        self._create_disk_info_dock()
        self._create_file_list_dock()
        self._create_disk_map_dock()
        self._create_text_editor_dock()
        self._create_hex_viewer_dock()
        self.addDockWidget(
            Qt.DockWidgetArea.RightDockWidgetArea, self.sectors.inspector
        )
        self.sectors.inspector.hide()
        self.logger.debug("Docks created.")

    def _activate_current_entry(self) -> None:
        item = self.file_list.currentItem()
        if item and item.isSelected():
            self._on_file_double_clicked(item, 0)

    def _go_to_parent(self) -> None:
        if self.current_path != "/":
            self._navigate_to_path(posixpath.dirname(self.current_path) or "/")

    def _create_file_list_dock(self) -> None:
        """Creates file list dock."""
        self.file_list_dock = QDockWidget("Files", self)
        self.file_list_dock.setObjectName("FileListDock")

        self.file_list = DragDropTreeWidget(self)
        self.file_list.itemDoubleClicked.connect(self._on_file_double_clicked)
        self.file_list.setHeaderLabels(["Name", "Size", "Date/Time", "Attr"])
        self.file_list.setRootIsDecorated(False)
        for key, handler in (
            ("Return", self._activate_current_entry),
            ("F3", self.view_file_content),
            ("Alt+Up", self._go_to_parent),
            ("Backspace", self._go_to_parent),
        ):
            shortcut = QShortcut(QKeySequence(key), self.file_list)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(handler)
        for column, label in enumerate(("Size", "Date/Time", "Attributes"), start=1):
            action = self.columns_menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(column != 2)
            self.file_list.setColumnHidden(column, not action.isChecked())
            action.toggled.connect(
                lambda checked, n=column: self.file_list.setColumnHidden(n, not checked)
            )
        self.file_list.setDragEnabled(True)
        self.file_list.setAcceptDrops(True)
        self.file_list.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.file_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )

        self.file_list_dock.setWidget(self.file_list)

        header = self.file_list.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)

        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.file_list_dock)

    def _create_hex_viewer_dock(self) -> None:
        """Creates hex viewer dock."""
        self.hex_viewer_dock = QDockWidget("Hex Viewer", self)
        self.hex_viewer_dock.setObjectName("HexViewerDock")

        hex_viewer_widget = QWidget()
        hex_viewer_layout = QVBoxLayout(hex_viewer_widget)
        hex_viewer_layout.setContentsMargins(2, 2, 2, 2)
        hex_viewer_layout.setSpacing(4)

        self.hex_viewer = HexViewer(self.hex_viewer_dock)

        hex_viewer_layout.addWidget(self.hex_viewer)
        hex_viewer_widget.setLayout(hex_viewer_layout)
        self.hex_viewer_dock.setWidget(hex_viewer_widget)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.hex_viewer_dock)

    def _create_menus(self) -> None:
        """Creates application menu bar."""
        menu_bar = self.menuBar()
        file_menu = menu_bar.addMenu("File")

        create_image_action = QAction("Create Disk Image", self)
        create_image_action.triggered.connect(self.create_disk_image)
        file_menu.addAction(create_image_action)

        open_image_action = QAction("Open Disk Image File", self)
        open_image_action.setToolTip("Open a disk image file (.ima, .img, .imd)")
        open_image_action.triggered.connect(self.open_disk_image_file)
        open_image_action.setShortcut(QKeySequence.StandardKey.Open)
        file_menu.addAction(open_image_action)
        save_action = file_menu.addAction("Save File Changes")
        save_action.setShortcut(QKeySequence.StandardKey.Save)
        save_action.triggered.connect(self.save_file)
        save_action.setEnabled(False)
        self.save_action = save_action
        self.save_copy_action = file_menu.addAction("Save Edited File to Computer…")
        self.save_copy_action.setEnabled(False)

        self.recent_files_menu = QMenu("Recent Files", self)
        file_menu.addMenu(self.recent_files_menu)

        save_as_action = QAction("Save As...", self)
        save_as_action.setToolTip(
            "Save current disk image to a different format or location"
        )
        save_as_action.triggered.connect(self.save_as_disk_image)
        save_as_action.setShortcut(QKeySequence.StandardKey.SaveAs)
        file_menu.addAction(save_as_action)
        self.save_as_action = save_as_action
        self.choose_profile_action = QAction("Reopen with profile…", self)
        self.choose_profile_action.triggered.connect(
            lambda: self.disk_manager.choose_profile()
        )
        file_menu.addAction(self.choose_profile_action)

        file_menu.addSeparator()

        open_floppy_action = QAction("Open Physical Floppy", self)
        open_floppy_action.triggered.connect(self.open_physical_floppy)
        if not self.greaseweazle_available:
            open_floppy_action.setEnabled(False)
            self.logger.info(
                "Greaseweazle not available, 'Open Physical Floppy' disabled."
            )
        file_menu.addAction(open_floppy_action)
        self.drive_diagnostics_action = file_menu.addAction("Drive Diagnostics…")
        self.drive_diagnostics_action.setStatusTip(
            "Check speed, index, write protection and short seeks without writing"
        )
        self.drive_diagnostics_action.setEnabled(self.greaseweazle_available)
        self.drive_diagnostics_action.triggered.connect(
            lambda: show_drive_diagnostics(self)
        )
        self.write_soft_sector_action = file_menu.addAction("Write Soft-Sector Floppy…")
        self.write_soft_sector_action.setStatusTip(
            "Write and verify the complete image, including boot and unused sectors"
        )
        self.write_soft_sector_action.setEnabled(False)
        self.write_soft_sector_action.triggered.connect(
            lambda: write_soft_sector_floppy(self)
        )
        self.write_northstar_action = file_menu.addAction("Write North Star Floppy…")
        self.write_northstar_action.setStatusTip(
            "Write and verify a North Star image on a 10-sector hard-sectored floppy"
        )
        self.write_northstar_action.setEnabled(False)
        self.write_northstar_action.triggered.connect(
            lambda: write_northstar_floppy(self)
        )
        self.write_h17_action = file_menu.addAction("Write Heathkit H17 Floppy…")
        self.write_h17_action.setStatusTip(
            "Write and verify a Heathkit H17 image on a 10-sector hard-sectored floppy"
        )
        self.write_h17_action.setEnabled(False)
        self.write_h17_action.triggered.connect(lambda: write_h17_floppy(self))
        self.write_mits_action = file_menu.addAction("Write MITS Altair Floppy…")
        self.write_mits_action.setStatusTip(
            "Write and verify a complete 8-inch or Mini Disk DSK image on a hard-sectored floppy"
        )
        self.write_mits_action.setEnabled(False)
        self.write_mits_action.triggered.connect(lambda: write_mits_floppy(self))
        self.close_disk_action = QAction("Close Disk", self)
        self.close_disk_action.setShortcut(QKeySequence.StandardKey.Close)
        self.close_disk_action.setStatusTip(
            "Close the disk and release the drive before changing media"
        )
        self.close_disk_action.triggered.connect(lambda: self.reset_ui())
        file_menu.addAction(self.close_disk_action)

        file_menu.addSeparator()

        exit_action = QAction("Exit", self)
        exit_action.setMenuRole(QAction.MenuRole.QuitRole)
        exit_action.triggered.connect(self.close)
        file_menu.addAction(exit_action)

        view_menu = menu_bar.addMenu("&View")
        self.view_menu = view_menu
        self.columns_menu = view_menu.addMenu("File Columns")

        save_layout_action = QAction("Save Current Layout", self)
        save_layout_action.triggered.connect(self._save_current_layout)
        view_menu.addAction(save_layout_action)

        reset_layout_action = QAction("Reset to Default Layout", self)
        reset_layout_action.triggered.connect(self._reset_layout)
        view_menu.addAction(reset_layout_action)

        view_menu.addSeparator()

        from PyQt6.QtCore import QSettings

        settings = QSettings("FatFloppy", "FatFloppy")

        self.restore_layout_action = QAction("Restore Custom Layout on Startup", self)
        self.restore_layout_action.setCheckable(True)
        self.restore_layout_action.setChecked(
            settings.value("window/restore_dock_layout", False, type=bool)
        )
        self.restore_layout_action.triggered.connect(self._toggle_restore_layout)
        view_menu.addAction(self.restore_layout_action)

        self.logger.debug("Menus created.")

    def _create_text_editor_dock(self) -> None:
        """Creates text editor dock."""
        self.text_viewer_dock = QDockWidget("Text Editor", self)
        self.text_viewer_dock.setObjectName("TextEditorDock")

        text_viewer_widget = QWidget()
        text_viewer_layout = QVBoxLayout(text_viewer_widget)
        text_viewer_layout.setContentsMargins(2, 2, 2, 2)
        text_viewer_layout.setSpacing(4)

        self.text_viewer = QPlainTextEdit()
        self.text_viewer.setReadOnly(False)

        button_layout = QHBoxLayout()
        button_layout.setSpacing(6)

        self.save_button = QPushButton("Save Changes")
        self.save_button.clicked.connect(self.save_file)
        self.save_button.setEnabled(False)

        self.discard_button = QPushButton("Discard Changes")
        self.discard_button.clicked.connect(self.discard_changes)
        self.discard_button.setEnabled(False)

        button_layout.addStretch(0)
        button_layout.addWidget(self.discard_button)
        button_layout.addWidget(self.save_button)
        button_layout.addStretch(0)

        text_viewer_layout.addWidget(self.text_viewer)
        text_viewer_layout.addLayout(button_layout)

        text_viewer_widget.setLayout(text_viewer_layout)
        self.text_viewer_dock.setWidget(text_viewer_widget)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.text_viewer_dock)

    def _create_toolbars(self) -> None:
        """Creates main toolbar."""
        self.toolbar = QToolBar("Main Toolbar", self)
        self.toolbar.setObjectName("MainToolbar")
        self.toolbar.setMovable(False)
        self.toolbar.setFloatable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, self.toolbar)

        create_image_action = QAction("Create Image", self)
        create_image_action.setToolTip("Create a new blank disk image")
        create_image_action.triggered.connect(self.create_disk_image)
        self.toolbar.addAction(create_image_action)

        open_image_action = QAction("Open Image", self)
        open_image_action.setToolTip("Open a disk image file")
        open_image_action.triggered.connect(self.open_disk_image_file)
        self.toolbar.addAction(open_image_action)

        open_floppy_action = QAction("Open Floppy", self)
        open_floppy_action.setToolTip("Open a physical floppy drive")
        open_floppy_action.triggered.connect(self.open_physical_floppy)
        if not self.greaseweazle_available:
            open_floppy_action.setEnabled(False)
        self.toolbar.addAction(open_floppy_action)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.toolbar.addWidget(spacer)

        view_action = self.view_action = QAction("View File", self)
        view_action.setToolTip("View selected file content")
        view_action.triggered.connect(self.view_file_content)
        self.toolbar.addAction(view_action)

        add_file_action = QAction("Add File", self)
        add_file_action.setToolTip("Add a file to current directory")
        add_file_action.triggered.connect(self.add_file)
        self.toolbar.addAction(add_file_action)

        extract_action = QAction("Extract", self)
        extract_action.setToolTip("Extract selected item(s) to local filesystem")
        extract_action.triggered.connect(self.extract_selected_items)
        self.toolbar.addAction(extract_action)

        delete_action = QAction("Delete", self)
        delete_action.setToolTip("Delete selected file(s) or directory")
        delete_action.triggered.connect(self.delete_selected_items)
        self.toolbar.addAction(delete_action)
        self.delete_action = delete_action

        create_dir_action = QAction("New Folder", self)
        create_dir_action.setToolTip("Create a new directory in current location")
        create_dir_action.triggered.connect(self.create_directory)
        self.toolbar.addAction(create_dir_action)

        self.write_actions = (add_file_action, delete_action, create_dir_action)
        self.new_folder_action = create_dir_action
        self.read_actions = (view_action, extract_action)

        self.addToolBarBreak()
        media = QToolBar("Current disk", self)
        media.setObjectName("MediaToolbar")
        media.setMovable(False)
        self.addToolBar(media)
        self.media_label = QLabel()
        self.media_label.setTextFormat(Qt.TextFormat.PlainText)
        self.media_label.setMargin(5)
        self.media_label.setMinimumWidth(150)
        self.media_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        media.addWidget(self.media_label)
        self.access_label = QLabel()
        self.access_label.setMargin(5)
        self.access_label.setTextFormat(Qt.TextFormat.PlainText)
        media.addWidget(self.access_label)
        media.addAction(self.choose_profile_action)
        self.logger.debug("Toolbars created.")

    def _update_delete_action(self) -> None:
        reason = self.file_manager.deletion_block_reason()
        action = self.delete_action
        action.setEnabled(not reason)
        action.setToolTip(reason or "Delete selected file(s) or directory")
        action.setStatusTip(action.toolTip())

    def _update_media_actions(self) -> None:
        """Use the same edit policy for toolbar actions, drops and editor state."""
        c = self.controller
        driver = c.driver if c else None
        fs = c.filesystem if c else None
        reason = c.write_block_reason if c else "No disk loaded"
        for action in self.write_actions:
            action.setEnabled(not reason)
            action.setStatusTip(reason or action.toolTip())
        self._update_delete_action()
        for action in self.read_actions:
            action.setEnabled(bool(fs))
        self.file_list.setAcceptDrops(not reason)
        self.sectors.update_actions()
        self.search.action.setEnabled(self.sectors.go_action.isEnabled())
        lost_capture = lost_hard_sector_capture(c)
        self.save_as_action.setEnabled(
            bool(driver) and c.pending_physical_writes is not True and not lost_capture
        )
        recording = image_recording(c) if self.greaseweazle_available else None
        self.drive_diagnostics_action.setEnabled(
            self.greaseweazle_available
            and not (driver and driver.driver_category == "physical")
        )
        self.write_soft_sector_action.setEnabled(
            bool(driver and self.greaseweazle_available and soft_sector_image_format(c))
        )
        self.write_northstar_action.setEnabled(recording in NORTHSTAR_FORMATS)
        self.write_h17_action.setEnabled(recording in H17_FORMATS)
        self.write_mits_action.setEnabled(recording in MITS_FORMATS)
        self.close_disk_action.setEnabled(bool(driver))
        self.choose_profile_action.setEnabled(
            bool(driver and driver.driver_category == "physical")
            or bool(self.disk_manager.profile_choices())
        )
        if not driver:
            self.media_label.setText("Open a disk image or create a blank disk")
            self.media_label.setToolTip("")
            self.access_label.clear()
            self.setWindowTitle("FatFloppy Disk Browser")
            return
        fs_name = fs.filesystem_type if fs else "No filesystem"
        directory_support = fs_name == "FAT12" or (
            fs_name == "CBMDOS"
            and getattr(getattr(fs, "layout", None), "variant", None) == "1581"
            and self.current_path == "/"
        )
        self.new_folder_action.setEnabled(not reason and directory_support)
        path = getattr(driver, "file_path", None)
        source = Path(path).name if path else f"Drive {getattr(driver, 'drive', '')}"
        capture = hard_sector_recording(driver)
        if lost_capture:
            layout = "Reopen to check the disk"
        elif capture:
            layout = recording_label(capture)
        else:
            layout = c._cached_format_name or "Inferred layout"
        self.setWindowTitle(f"{source} — FatFloppy")
        medium = driver.driver_type
        if driver.driver_category == "physical":
            medium = "Greaseweazle"
            if getattr(driver, "double_step", False) is True:
                medium += " · Double step"
        self.media_label.setText(f"{source}  ·  {medium}  ·  {fs_name}  ·  {layout}")
        self.media_label.setToolTip(str(path or source) + "\n" + layout)
        if reason:
            access = (
                "Layout uncertain · Read-only" if "Ambiguous" in reason else "Read-only"
            )
        elif path:
            access = "Writable · Changes update the image"
        else:
            access = "Writes enabled · Physical disk"
        self.access_label.setText(access)
        self.access_label.setToolTip(reason or access)

    def _create_tree_dock(self) -> None:
        """Creates directory tree dock."""
        self.tree_dock = QDockWidget("Directory Tree", self)
        self.tree_dock.setObjectName("TreeDock")
        self.tree_widget = QTreeWidget()
        self.tree_widget.setHeaderLabel("Directories")
        # Let Qt finish selecting a row before Cancel restores the prior
        # selection or Save rebuilds the tree. Coalesce rapid changes so a
        # modal save prompt cannot cause a second prompt for the same move.
        self._directory_change = QTimer(self.tree_widget)
        self._directory_change.setSingleShot(True)
        self._directory_change.timeout.connect(self.select_directory)
        self.tree_widget.itemSelectionChanged.connect(self._directory_change.start)
        self.tree_dock.setWidget(self.tree_widget)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.tree_dock)

    def _init_ui(self) -> None:
        """Initializes main UI components."""
        from PyQt6.QtCore import QSettings

        settings = QSettings("FatFloppy", "FatFloppy")
        restore_dock_layout = settings.value(
            "window/restore_dock_layout", False, type=bool
        )

        self._init_window_settings()
        self._create_menus()
        self._create_toolbars()
        self._create_docks()
        self.search = SearchDialog(self)

        if not restore_dock_layout:
            self._setup_dock_layout()

        self._connect_signals_slots()
        self.logger.debug("UI components initialized.")

    def _init_window_settings(self) -> None:
        """Sets up initial window title and geometry."""
        self.setWindowTitle("FatFloppy Disk Browser")
        self.setGeometry(100, 100, 1200, 800)
        self.setDockNestingEnabled(True)

    def _load_window_state(self) -> None:
        """Loads and restores window geometry and dock positions."""
        self.settings_manager.load_window_state()

    def _navigate_to_path(self, path: str) -> bool:
        """Navigate only after any editor changes are saved or discarded."""
        if (
            path != self.current_path
            and not self.editor_manager.confirm_pending_changes()
        ):
            self._select_tree_item_by_path(self.current_path)
            return False

        current = self.root_node
        found = True
        if path != "/":
            for part in path.strip("/").split("/"):
                current = (
                    next(
                        (
                            child
                            for child in current.children
                            if child.is_dir and child.name == part
                        ),
                        None,
                    )
                    if current
                    else None
                )
                if current is None:
                    found = False
                    current = self.root_node
                    path = "/"
                    break

        if path != self.current_path:
            self.editor_manager.clear_text_viewer_state()
            self.editor_manager.clear_hex_viewer_state()
            self.disk_manager.clear_file_selection()
        self.current_node = current
        self.current_path = path
        self._update_media_actions()
        self.update_file_list()
        self._select_tree_item_by_path(path)
        return found

    def _on_disk_opened(self, source_identifier: str) -> None:
        """
        Handles disk opened signal from DiskManager.

        Args:
            source_identifier: Description of opened disk.
        """
        self.refresh_filesystem_ui()

        if self.controller and self.controller.physical_format:
            if self.controller.physical_format.heads > 1:
                self.head_action.setEnabled(True)
                self.head_action.setText(
                    f"Switch Head (Current: {self.disk_manager.current_head})"
                )
            else:
                self.head_action.setEnabled(False)
                geometry = self.controller.physical_format
                self.head_action.setText(
                    f"{geometry.cylinders} logical tracks"
                    if geometry.logical_view_sides
                    else "Single-sided disk"
                )

        if Path(source_identifier).exists():
            self.settings_manager.add_to_recent_files(source_identifier)

    @pyqtSlot(QTreeWidgetItem, int)
    def _on_file_double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        """
        Handles double-click on file list item.

        Args:
            item: The item that was double-clicked.
            _column: The column that was double-clicked.
        """
        if not hasattr(item, "node"):
            return

        node = item.node

        if node.is_dir:
            new_path = self._build_full_path(node.name)
            self._navigate_to_path(new_path)
            self.logger.debug(f"Navigated to directory: {new_path}")
        else:
            self.view_file_content()

    def _selected_map_path(self) -> Optional[str]:
        """Return a single selected file's operation path, or clear the map."""
        items = self.file_list.selectedItems()
        if len(items) != 1:
            return None
        node = getattr(items[0], "node", None)
        if not node or node.is_dir:
            return None
        return _node_source_path(self.current_path, node)

    @pyqtSlot()
    def _on_file_list_selection_changed(self) -> None:
        """Handles changes in file list selection."""
        selected_paths = {
            _node_source_path(self.current_path, item.node)
            for item in self.file_list.selectedItems()
            if hasattr(item, "node")
        }
        # A synchronous save can refresh the model inside this decision.
        # Defer its map update until the requested selection has been restored.
        self._changing_selection = True
        try:
            accepted = self.editor_manager.confirm_pending_changes()
        finally:
            self._changing_selection = False
        if not accepted:
            self._restore_file_selection(self._selected_file_paths)
            return
        # Keep extraction order stable even after Save rebuilds the rows,
        # and preserve the moving end of a Shift+arrow selection.
        self._restore_file_selection(selected_paths, keep_current=True)
        self._update_delete_action()
        self._selection_directory = self.current_path

        self.editor_manager.clear_text_viewer_state()
        self.editor_manager.clear_hex_viewer_state()
        self.disk_map_dock.raise_()
        self.disk_manager.update_file_selection(self._selected_map_path(), redraw=False)
        self.draw_disk_map(selection_only=True)

    def _populate_tree_widget(self) -> None:
        """Populates QTreeWidget from internal FileSystemNode tree."""
        self.tree_widget.clear()
        if not self.root_node:
            self.logger.debug("No root node to populate tree widget.")
            return

        root_item = QTreeWidgetItem(self.tree_widget, ["/"])
        root_item.node = self.root_node
        self._recursive_populate_tree_widget(self.root_node, root_item)
        self.tree_widget.expandAll()
        self.logger.debug("Tree widget populated.")

    def _recursive_populate_tree_widget(
        self, node: FileSystemNode, parent_item: QTreeWidgetItem
    ) -> None:
        """
        Recursively populates QTreeWidget with directory nodes.

        Args:
            node: Current FileSystemNode to process.
            parent_item: QTreeWidgetItem corresponding to parent node.
        """
        if not node:
            return

        for child in node.children:
            if child.is_dir:
                child_item = QTreeWidgetItem(parent_item, [child.name])
                child_item.node = child
                _mark_damaged_row(child_item, child.attributes)
                self._recursive_populate_tree_widget(child, child_item)

    def _reset_layout(self) -> None:
        """Wrapper to delegate to SettingsManager."""
        self.settings_manager.reset_layout()

    def _run_threaded_operation(
        self,
        operation: Callable,
        operation_name: str,
        on_success: Optional[Callable] = None,
        on_error: Optional[Callable] = None,
        cancelable: bool = False,
        *args,
        progress_delay_ms: int = 0,
        keep_completed_result: bool = False,
        **kwargs,
    ) -> None:
        """
        Runs a disk operation in background thread with progress dialog.

        Args:
            operation: Function to run in background.
            operation_name: Name for progress dialog.
            on_success: Callback for successful completion.
            on_error: Callback for errors.
            cancelable: Whether operation can be cancelled.
            progress_delay_ms: Brief grace period for fast image reads.
            keep_completed_result: Deliver an already-published result if Cancel
                arrived after the operation's last cancellation point.
            *args, **kwargs: Arguments for the operation.
        """
        from .progress_dialog import ProgressDialog
        from .worker import DiskOperationWorker

        progress = ProgressDialog(
            title=operation_name,
            message=f"{operation_name}...",
            cancelable=cancelable,
            parent=self,
        )

        worker = DiskOperationWorker(operation, *args, **kwargs)
        worker.progress.connect(progress.update_progress)
        worker.drive_activity.connect(progress.update_drive_activity)

        # Connect before start so completion cannot race the modal event loop.
        worker.finished.connect(progress.accept)
        if cancelable:
            progress.cancellation_requested.connect(worker.cancel)
        self._disk_worker_active = True
        try:
            worker.start()
            # A native sheet can take much longer than the scan itself. Wait only
            # until completion or the short timeout, without admitting input that
            # could replace the medium before the dialog becomes modal.
            if not progress_delay_ms or not worker.wait(progress_delay_ms):
                progress.exec()
                worker.wait()
        finally:
            self._disk_worker_active = False
        progress.deleteLater()
        if progress.was_cancelled() and not (
            keep_completed_result and worker.result is not None
        ):
            return
        if worker.error is not None:
            if on_error:
                on_error(worker.error)
            else:
                QMessageBox.critical(
                    self, "Error", f"{operation_name} failed: {worker.error}"
                )
                self.logger.error(
                    "Threaded operation %s failed: %s", operation_name, worker.error
                )
        elif on_success:
            on_success(worker.result)

    def _save_current_layout(self) -> None:
        """Wrapper to delegate to SettingsManager."""
        self.settings_manager.save_current_layout()

    def _select_tree_item_by_path(self, path: str) -> None:
        """
        Selects corresponding item in directory tree widget for given path.

        Args:
            path: Path string to select.
        """
        if path == "/":
            if self.tree_widget.topLevelItemCount() > 0:
                self.tree_widget.setCurrentItem(self.tree_widget.topLevelItem(0))
            return

        parts = path.strip("/").split("/")
        if self.tree_widget.topLevelItemCount() == 0:
            return

        current_tree_item = self.tree_widget.topLevelItem(0)

        for part in parts:
            found = False
            for i in range(current_tree_item.childCount()):
                child_item = current_tree_item.child(i)
                if hasattr(child_item, "node") and child_item.node.name == part:
                    current_tree_item = child_item
                    found = True
                    break
            if not found:
                self.logger.warning(f"Tree item for path part '{part}' not found.")
                return

        self.tree_widget.setCurrentItem(current_tree_item)
        self.logger.debug(f"Tree item selected for path: {path}")

    def _setup_dock_layout(self) -> None:
        """Arranges dockable widgets."""
        self.splitDockWidget(
            self.tree_dock, self.disk_info_dock, Qt.Orientation.Vertical
        )
        self.splitDockWidget(
            self.file_list_dock, self.disk_map_dock, Qt.Orientation.Horizontal
        )

        self.splitDockWidget(
            self.file_list_dock, self.sectors.inspector, Qt.Orientation.Vertical
        )
        self.tabifyDockWidget(self.disk_map_dock, self.text_viewer_dock)
        self.tabifyDockWidget(self.text_viewer_dock, self.hex_viewer_dock)
        self.disk_map_dock.raise_()

        self.resizeDocks(
            [self.tree_dock, self.file_list_dock],
            [270, 900],
            Qt.Orientation.Horizontal,
        )
        self.resizeDocks(
            [self.file_list_dock, self.disk_map_dock],
            [400, 500],
            Qt.Orientation.Horizontal,
        )
        self.resizeDocks(
            [self.tree_dock, self.disk_info_dock], [220, 480], Qt.Orientation.Vertical
        )

        self.tree_dock.setMinimumWidth(TREE_DOCK_MIN_WIDTH)
        self.tree_dock.setMaximumWidth(TREE_DOCK_MAX_WIDTH)
        self.disk_info_dock.setMinimumWidth(DEFAULT_DOCK_MIN_WIDTH)
        self.disk_info_dock.setMaximumWidth(DEFAULT_DOCK_MAX_WIDTH)
        self.file_list_dock.setMinimumWidth(FILE_LIST_MIN_WIDTH)
        self.disk_map_dock.setMinimumWidth(DISK_MAP_MIN_WIDTH)

        from PyQt6.QtCore import QSettings

        settings = QSettings("FatFloppy", "FatFloppy")
        if not settings.contains("window/default_state"):
            settings.setValue("window/default_state", self.saveState())
            self.logger.debug("Saved default dock layout state")

        self.logger.debug("Dock layout configured.")

    def _setup_fonts(self) -> None:
        """Configures and sets fonts for UI elements."""
        custom_font_loaded = False

        font_path = ASSETS / "fonts" / "JetBrainsMono-Regular.ttf"

        self.logger.debug(f"Looking for font at: {font_path}")
        self.logger.debug(f"Font file exists: {font_path.exists()}")

        if font_path.exists():
            font_id = QFontDatabase.addApplicationFont(str(font_path))
            self.logger.debug(f"Font ID returned: {font_id}")

            if font_id != -1:
                font_families = QFontDatabase.applicationFontFamilies(font_id)
                self.logger.debug(f"Font families available: {font_families}")

                if font_families:
                    family_name = font_families[0]
                    self.app_font = QFont(family_name)
                    self.app_font.setPointSize(DEFAULT_FONT_SIZE)
                    custom_font_loaded = True
                    self.logger.info(f"Successfully loaded custom font: {family_name}")
                else:
                    self.logger.warning(
                        f"Font loaded but no families returned from {font_path}"
                    )
            else:
                self.logger.warning(f"Failed to load font from {font_path}")
        else:
            self.logger.warning(f"Custom font file not found at {font_path}")

        if not custom_font_loaded:
            self.app_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
            self.app_font.setPointSize(DEFAULT_FONT_SIZE)
            self.logger.info(f"Using system monospace font: {self.app_font.family()}")

        # Keep system-sized labels and controls, and align bytes and filenames
        # with a fixed-width face without changing other application windows.
        self.file_list.setFont(self.app_font)
        self.text_viewer.setFont(self.app_font)
        self.hex_viewer.setFont(self.app_font)
        self.sectors.inspector.set_dump_font(self.app_font)

        self.logger.info(
            f"Final font in use: {self.app_font.family()}, "
            f"Size: {self.app_font.pointSize()}"
        )

    def _toggle_restore_layout(self, checked: bool) -> None:
        """Wrapper to delegate to SettingsManager."""
        self.settings_manager.toggle_restore_layout(checked)

    @pyqtSlot()
    def _update_theme(self) -> None:
        """Updates application theme based on system color scheme."""
        scheme = QApplication.styleHints().colorScheme()
        use_dark = scheme == Qt.ColorScheme.Dark or (
            scheme == Qt.ColorScheme.Unknown
            and QApplication.palette().window().color().lightness() < 128
        )
        self.setStyleSheet(get_dark_theme() if use_dark else get_light_theme())
        if hasattr(self, "disk_manager"):
            self.draw_disk_map()


def run_gui() -> None:
    """Initializes and runs the FatFloppy GUI application."""
    import sys

    if sys.platform == "darwin":
        os.environ["RESOURCE_NAME"] = "FatFloppy"

    app = QApplication(sys.argv)

    app.setApplicationName("FatFloppy")
    app.setApplicationVersion(__version__)
    app.setApplicationDisplayName("FatFloppy")
    app.setOrganizationName("FatFloppy")
    app.setOrganizationDomain("fatfloppy.local")

    if sys.platform == "darwin":
        app.setDesktopFileName("FatFloppy")
    elif sys.platform == "linux":
        # Help GNOME/Wayland group the app and pick icon from desktop file
        # Use just the name without .desktop extension
        app.setDesktopFileName("fatfloppy")

    icon_path = ASSETS / "icons" / "fatfloppy_icon.png"
    if icon_path.exists():
        app_icon = QIcon(str(icon_path))
        app.setWindowIcon(app_icon)
    else:
        FileBrowserApp.logger.warning(f"Application icon not found at: {icon_path}")

    window = FileBrowserApp()
    window.show()

    window.settings_manager.update_recent_files_menu(window.recent_files_menu)

    # Use Qt's filtered arguments so platform switches cannot become filenames.
    args = app.arguments()[1:]
    if len(args) == 1 and Path(args[0]).is_file():
        window.disk_manager.open_disk_image_by_path(str(Path(args[0]).absolute()))

    sys.exit(app.exec())
