# src/fatfloppy/gui/disk_map.py
import logging
import math
from typing import Any, Optional

from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QContextMenuEvent,
    QFont,
    QFontMetricsF,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QResizeEvent,
    QTransform,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QApplication,
    QGraphicsEllipseItem,
    QGraphicsLineItem,
    QGraphicsPolygonItem,
    QGraphicsScene,
    QGraphicsSimpleTextItem,
    QGraphicsView,
    QWidget,
)

from fatfloppy.core.sectors import SectorInfo

from .managers.file_manager import _source_display_name
from .physical_io import run_physical_io

logger = logging.getLogger(__name__)

RESIZE_DEBOUNCE_MS = 100
ZOOM_STEP = 1.5
MAX_ZOOM = 16
LEGEND_X = 10
LEGEND_Y = 10
LEGEND_SQUARE_SIZE = 10
LEGEND_COLUMN_GAP = 14
LEGEND_ROW_GAP = 4
LEGEND_TEXT_OFFSET = 5
DISK_RADIUS_INNER_MULTIPLIER = 0.1
DISK_RADIUS_OUTER_MULTIPLIER = 0.45
INDEX_HOLE_RADIUS = 5
ARC_POINTS_COUNT = 20
DEFAULT_COLOR = "#BEBEBE"
ERROR_COLOR = "#8B0000"
SELECTED_FILE_COLOR = "#00FF00"
CONTROL_OUTLINE = "#FFB000"
INDEX_HOLE_COLOR = "#008B8B"


class ResizableGraphicsView(QGraphicsView):
    """Interactive sector view. User gestures emit signals, programmatic changes are silent."""

    sectorSelected = pyqtSignal(int)  # noqa: N815
    sectorActivated = pyqtSignal(int)  # noqa: N815
    sectorContextRequested = pyqtSignal(int, QPoint)  # noqa: N815

    def __init__(self, scene: QGraphicsScene, parent: Optional[QWidget] = None):
        """
        Initialize the resizable graphics view.

        Args:
            scene: The graphics scene to display.
            parent: The parent widget.
        """
        super().__init__(scene, parent)
        self.app = parent
        self.selected_lba: Optional[int] = None
        self._sectors: dict[int, QGraphicsPolygonItem] = {}
        self._tracks: dict[int, list[int]] = {}
        self._press: Optional[QPoint] = None
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self._delayed_redraw)
        self.setSceneRect(0, 0, self.width() - 2, self.height() - 2)

    def _sector_center(self, lba: int) -> QPointF:
        # A wedge's bounding box center may be inside the hole. Take a point
        # halfway between corresponding vertices of its two opposing arcs.
        points = self._sectors[lba].polygon()
        i = len(points) // 4
        return (points[i] + points[len(points) - i - 1]) / 2

    def zoom_in(self) -> None:
        self._zoom(ZOOM_STEP)

    def zoom_out(self) -> None:
        self._zoom(1 / ZOOM_STEP)

    def reset_zoom(self) -> None:
        self._press = None
        self.setDragMode(self.DragMode.NoDrag)
        self.resetTransform()

    def _zoom(self, factor: float, anchor: Optional[QPoint] = None) -> None:
        """Scale existing scene items, keeping the pointer's disk location fixed."""
        if not self._sectors:
            return
        scale = min(MAX_ZOOM, self.transform().m11() * factor)
        if scale <= 1:
            self.reset_zoom()
            return
        if anchor is None:
            anchor = self.viewport().rect().center()
            focus = (
                self._sector_center(self.selected_lba)
                if self.selected_lba is not None
                else self.mapToScene(anchor)
            )
        else:
            focus = self.mapToScene(anchor)
        self.setTransform(QTransform.fromScale(scale, scale))
        self._pan(anchor - self.mapFromScene(focus))
        self.setDragMode(self.DragMode.ScrollHandDrag)

    def _pan(self, pixels: QPoint) -> None:
        horizontal, vertical = self.horizontalScrollBar(), self.verticalScrollBar()
        horizontal.setValue(horizontal.value() - pixels.x())
        vertical.setValue(vertical.value() - pixels.y())

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        pixels = event.pixelDelta()
        if (
            not pixels.isNull()
            and not event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            # High-resolution trackpad scrolls pan in viewport pixels.
            self._pan(pixels)
        else:
            delta = event.angleDelta().y() or pixels.y()
            self._zoom(
                ZOOM_STEP ** max(-4, min(delta / 120, 4)), event.position().toPoint()
            )
        event.accept()

    def viewportEvent(self, event) -> bool:  # noqa: N802
        if (
            event.type() == QEvent.Type.NativeGesture
            and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture
        ):
            self._zoom(1 + event.value(), event.position().toPoint())
            return True
        return super().viewportEvent(event)

    def clear_sectors(self) -> None:
        self._sectors.clear()
        self._tracks.clear()

    def register_sector(
        self, item: QGraphicsPolygonItem, lba: int, cylinder: int
    ) -> None:
        """Record only visible sectors, including those without a filesystem unit."""
        item.setData(0, lba)
        self._sectors[lba] = item
        self._tracks.setdefault(cylinder, []).append(lba)

    def sector_description(self, lba: int) -> str:
        item = self._sectors.get(lba)
        return (item.data(1) or "") if item is not None else ""

    def _sector_at(self, point: QPoint) -> Optional[int]:
        # Grid lines can sit above a polygon. Test the fill, excluding the
        # pen that overlaps the neighbouring track on densely packed disks.
        scene_point = self.mapToScene(point)
        for item in self.items(point):
            if isinstance(item, QGraphicsPolygonItem) and item.polygon().containsPoint(
                scene_point, Qt.FillRule.OddEvenFill
            ):
                return item.data(0)
        return None

    def select_sector(
        self, lba: Optional[int], *, notify: bool = False, reveal: bool = False
    ) -> None:
        if lba not in self._sectors:
            lba = None
        elif reveal and self.transform().m11() > 1:
            point = self._sector_center(lba)
            if not self.viewport().rect().contains(self.mapFromScene(point)):
                self.centerOn(point)
        if self.selected_lba == lba:
            return
        for address in (self.selected_lba, lba):
            item = self._sectors.get(address)
            if item is not None:
                bounds = self.mapFromScene(item.sceneBoundingRect()).boundingRect()
                # The locator dot can extend beyond a narrow track.
                self.viewport().update(bounds.adjusted(-6, -6, 6, 6))
        self.selected_lba = lba
        if notify:
            self.sectorSelected.emit(-1 if lba is None else lba)

    def drawForeground(self, painter, rect):  # noqa: N802
        """Draw above the grid without replacing the file or damage brushes."""
        super().drawForeground(painter, rect)
        item = self._sectors.get(self.selected_lba)
        if item is None:
            return
        painter.save()
        # Cosmetic pens use device pixels. Keep their visible widths constant
        # across both high-density screens and different map zoom levels.
        ratio = painter.device().devicePixelRatioF()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # Keep a control sector's amber outline visible under the cursor.
        accent = item.pen().color()
        if accent != QColor(CONTROL_OUTLINE):
            accent = QColor(Qt.GlobalColor.white)
        for color, width in ((Qt.GlobalColor.black, 3), (accent, 1)):
            pen = QPen(color, width * ratio)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawPolygon(item.polygon())

        center = painter.worldTransform().map(self._sector_center(self.selected_lba))
        painter.resetTransform()
        painter.setPen(QPen(Qt.GlobalColor.black, 1.5))
        painter.setBrush(Qt.GlobalColor.white)
        painter.drawEllipse(center, 3.5, 3.5)
        painter.restore()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self.dragMode() == self.DragMode.NoDrag:
                self.select_sector(self._sector_at(event.pos()), notify=True)
                event.accept()
                return
            self._press = event.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if (
            self._press is not None
            and (event.pos() - self._press).manhattanLength()
            >= QApplication.startDragDistance()
        ):
            self._press = None
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and self._press is not None:
            self._press = None
            self.select_sector(self._sector_at(event.pos()), notify=True)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            lba = self._sector_at(event.pos())
            if lba is not None:
                self.select_sector(lba, notify=True)
                self.sectorActivated.emit(lba)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802
        if event.reason() == QContextMenuEvent.Reason.Keyboard:
            lba = self.selected_lba
        else:
            lba = self._sector_at(event.pos())
        if lba is None:
            event.ignore()
            return
        self.select_sector(lba, notify=True)
        self.sectorContextRequested.emit(lba, event.globalPos())
        event.accept()

    def _adjacent_sector(self, key: int) -> int:
        if self.selected_lba not in self._sectors:
            return next(iter(self._sectors))
        step = -1 if key in (Qt.Key.Key_Left, Qt.Key.Key_Up) else 1
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            visible = list(self._sectors)
            index = visible.index(self.selected_lba) + step
            return visible[max(0, min(index, len(visible) - 1))]

        # Preserve the logical index across cylinders, clamped on shorter
        # tracks. Missing cylinders and the opposite side are never targets.
        rows = list(self._tracks.values())
        row = next(i for i, track in enumerate(rows) if self.selected_lba in track)
        column = rows[row].index(self.selected_lba)
        target = rows[max(0, min(row + step, len(rows) - 1))]
        return target[min(column, len(target) - 1)]

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        key = event.key()
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_in()
        elif key == Qt.Key.Key_Minus:
            self.zoom_out()
        elif key == Qt.Key.Key_Home:
            self.reset_zoom()
        elif key == Qt.Key.Key_Escape:
            self.select_sector(None, notify=True)
        elif (
            key in (Qt.Key.Key_Enter, Qt.Key.Key_Return)
            and self.selected_lba is not None
        ):
            self.sectorActivated.emit(self.selected_lba)
        elif self._sectors and key in (
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
        ):
            self.select_sector(self._adjacent_sector(key), notify=True, reveal=True)
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        """
        Handle resize events with debouncing.

        Args:
            event: The resize event.
        """
        old = self.sceneRect()
        focus = self.mapToScene(old.center().toPoint())
        super().resizeEvent(event)
        self.setSceneRect(0, 0, self.width() - 2, self.height() - 2)
        if self.transform().m11() > 1 and not old.isEmpty():
            self.centerOn(
                focus.x() * self.sceneRect().width() / old.width(),
                focus.y() * self.sceneRect().height() / old.height(),
            )
        self._resize_timer.start(RESIZE_DEBOUNCE_MS)

    def _delayed_redraw(self) -> None:
        """Trigger a delayed redraw after resize completes."""
        if hasattr(self.app, "draw_disk_map"):
            self.app.draw_disk_map()


class DiskMapView:
    """
    Manages the visualization of a floppy disk's logical layout.

    Sectors are drawn sequentially (0, 1, 2, ...) around the disk,
    representing the logical block addressing scheme.
    """

    def __init__(self, parent: QWidget) -> None:
        """
        Initializes the DiskMapView.

        Args:
            parent: The parent widget.
        """
        self.parent = parent
        self.scene = QGraphicsScene()
        self.view = ResizableGraphicsView(self.scene, parent)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._unit_items: dict[int, list[tuple[QGraphicsPolygonItem, QBrush, str]]] = {}
        self._selected_units: set[int] = set()
        self._selected_controls: set[int] = set()
        self._damage_brushes: dict[str, QBrush] = {}
        self._selection_legend = ()
        self._control_legend = ()
        self._scene_key = None

    @property
    def selected_lba(self) -> Optional[int]:
        return self.view.selected_lba

    def select_sector(self, lba: Optional[int]) -> None:
        """Follow an external selection without feeding back a user gesture."""
        self.view.select_sector(lba, reveal=True)

    def clear(self) -> None:
        self.view.reset_zoom()
        self.select_sector(None)
        self._clear_items()

    def _clear_items(self) -> None:
        """Drop references to Qt items before the scene deletes them."""
        self.view.clear_sectors()
        self._unit_items.clear()
        self._selected_units.clear()
        self._selected_controls.clear()
        self._selection_legend = ()
        self._control_legend = ()
        self._scene_key = None
        self.scene.clear()

    def draw_disk_map(
        self,
        controller: Any,
        current_head: int,
        _busy_units: Any,
        free_space: int,
        total_space: int,
        app_font: QFont,
        text_color: QColor,
        selected_file_units: Optional[list[int]] = None,
        selected_file_path: Optional[str] = None,
        *,
        selected_control_units: Optional[list[int]] = None,
        selection_only: bool = False,
    ) -> None:
        """
        Draws the entire disk map visualization onto the scene.

        Args:
            controller: The main application controller holding disk state.
            current_head: The disk head currently being visualized.
            _busy_units: Information about busy allocation units (unused).
            free_space: The amount of free space on the disk.
            total_space: The total space on the disk.
            app_font: The font to use for text rendering.
            text_color: The color for text rendering.
            selected_file_units: Optional list of allocation units for selected file.
            selected_control_units: Supporting metadata units to outline separately.
            selected_file_path: Optional path of the selected file for tooltip.
            selection_only: Reuse the scene if only the file selection changed.
        """
        # This draw already uses the current size, superseding any queued resize.
        self.view._resize_timer.stop()
        if not controller or not controller.disk or not controller.physical_format:
            self.clear()
            self._draw_no_disk_message(app_font, text_color)
            return

        geometry = controller.physical_format
        if current_head >= geometry.heads:
            self.clear()
            self._draw_message(
                f"Invalid head selected: {current_head}", app_font, text_color
            )
            return

        scene_key = (
            id(controller.disk),
            id(controller.filesystem),
            id(geometry),
            current_head,
            self.view.size(),
            free_space,
            total_space,
            QFont(self.view.font()),
            QColor(text_color),
        )
        if not selection_only or self._scene_key != scene_key:
            resized = (
                self._scene_key is not None and self._scene_key[4] != self.view.size()
            )
            self._clear_items()
            layout_info = run_physical_io(
                self.parent,
                "Reading disk layout",
                lambda: self._get_layout_info(controller.filesystem),
            )
            # Match the dock controls and respect the system font size.
            label_font = self.view.font()
            top = self._draw_legend(layout_info, label_font, text_color)
            bottom = self._draw_stats(
                current_head,
                free_space,
                total_space,
                label_font,
                text_color,
                all_tracks=bool(geometry.logical_view_sides),
            )
            self._draw_sectors(controller, current_head, layout_info, top, bottom)
            self.view.select_sector(self.selected_lba, reveal=resized)
            self._scene_key = scene_key

        name = (
            _source_display_name(controller, selected_file_path)
            if selected_file_path
            else None
        )
        self._highlight_units(
            set(selected_file_units or ()), name, set(selected_control_units or ())
        )

    def _damage_brush(self, color: str) -> QBrush:
        """Keep damage visible even when the sector is selected."""
        if color not in self._damage_brushes:
            tile = QPixmap(6, 6)
            tile.fill(QColor(color))
            painter = QPainter(tile)
            painter.setPen(QColor("black"))
            painter.drawLine(0, 5, 5, 0)
            painter.drawLine(0, 0, 5, 5)
            painter.end()
            brush = QBrush(QColor(color))
            brush.setTexture(tile)
            self._damage_brushes[color] = brush
        return self._damage_brushes[color]

    def _highlight_units(
        self, units: set[int], name: Optional[str], controls: Optional[set[int]] = None
    ) -> None:
        """Update the old and new file's polygons without rebuilding the disk."""
        controls = (controls or set()) - units
        for unit in self._selected_controls - controls:
            for polygon, _, tooltip in self._unit_items.get(unit, ()):
                polygon.setPen(QPen(Qt.GlobalColor.black, 0.5))
                polygon.setZValue(0)
                polygon.setToolTip(tooltip)
        for unit in self._selected_units - units:
            for polygon, brush, tooltip in self._unit_items.get(unit, ()):
                polygon.setBrush(brush)
                polygon.setToolTip(tooltip)

        highlight = QBrush(QColor(SELECTED_FILE_COLOR))
        for unit in units:
            for polygon, brush, tooltip in self._unit_items.get(unit, ()):
                damaged = brush.style() == Qt.BrushStyle.TexturePattern
                polygon.setBrush(
                    self._damage_brush(SELECTED_FILE_COLOR) if damaged else highlight
                )
                polygon.setToolTip(
                    f"{tooltip}\n★ Selected File: {name}" if name else tooltip
                )
        # Leave metadata and damage brushes intact. Raise the outline above
        # the track grid and keep its width constant when zooming.
        if controls:
            pen = QPen(QColor(CONTROL_OUTLINE), 1.5 * self.view.devicePixelRatioF())
            pen.setCosmetic(True)
            label = self._control_legend[1].text() if self._control_legend else "Index"
            for unit in controls:
                for polygon, _, tooltip in self._unit_items.get(unit, ()):
                    polygon.setPen(pen)
                    polygon.setZValue(1)
                    polygon.setToolTip(f"{tooltip}\n{label}: {name}")
        self._selected_controls = controls
        self._selected_units = units
        for item in self._control_legend:
            item.setVisible(bool(controls))
        for item in self._selection_legend:
            item.setVisible(bool(units))

    @staticmethod
    def generate_arc_points(
        x0: float,
        y0: float,
        radius: float,
        theta_start: float,
        theta_end: float,
        num_points: int,
    ) -> list[QPointF]:
        """
        Generates a list of points along an arc.

        Args:
            x0, y0: The center coordinates of the arc.
            radius: The radius of the arc.
            theta_start, theta_end: The start and end angles in radians.
            num_points: The number of points to generate for the arc.

        Returns:
            A list of QPointF objects representing the arc.
        """
        points = []
        num_points = max(2, num_points)
        delta_theta = (theta_end - theta_start) / (num_points - 1)
        for i in range(num_points):
            theta = theta_start + i * delta_theta
            x = x0 + radius * math.cos(theta)
            y = y0 + radius * math.sin(theta)
            points.append(QPointF(x, y))
        return points

    def _sector_appearance(
        self,
        lba: int,
        cylinder: int,
        head: int,
        logical_index: int,
        physical_sector_id: int,
        info: Optional[SectorInfo],
        layout_info: dict[str, Any],
    ) -> tuple[Optional[int], QBrush, str, str]:
        """Resolve the base appearance once, independently of the selection."""
        color = DEFAULT_COLOR
        description = "Unknown"
        damaged = False
        get_type = layout_info.get("get_sector_type")
        if get_type:
            try:
                sector_type = get_type(lba)
                damaged = sector_type == "damaged"
                color = layout_info.get("type_color_map", {}).get(
                    sector_type, DEFAULT_COLOR
                )
                for label, legend_color in layout_info.get("legend", ()):
                    if color == legend_color:
                        description = label
                        break
            except Exception as exc:
                (self._get_app_logger() or logger).error(
                    "Error getting sector type for LBA %d: %s", lba, exc
                )
                color = ERROR_COLOR
                damaged = True
                description = "Unavailable"

        unit = self._get_allocation_unit(lba, layout_info)
        tooltip = (
            f"LBA: {lba}\nC:{cylinder} H:{head} PhysSec:{physical_sector_id}"
            f" (physical sector ID)\nLogical index on track: {logical_index}"
            f"\nType: {description}"
        )
        if info is not None:
            tooltip += f"\n{info.size:,} bytes · {info.status}"
            if info.detail:
                tooltip += f"\n{info.detail}"
            damaged |= not info.readable or "damaged" in info.flags
        if unit is not None:
            tooltip += f"\nUnit: {unit}"
        brush = self._damage_brush(color) if damaged else QBrush(QColor(color))
        return unit, brush, tooltip, description

    def _draw_legend(
        self, layout_info: dict[str, Any], font: QFont, color: QColor
    ) -> float:
        """Wrap measured labels above the disk and return their lower edge."""
        legend_items = list(layout_info.get("legend", []))
        metrics = QFontMetricsF(font)
        row_height = max(LEGEND_SQUARE_SIZE, metrics.height())
        x, y = LEGEND_X, LEGEND_Y
        if not legend_items:
            self._draw_message(
                "Filesystem layout unknown", font, color, pos=QPointF(x, y)
            )
            return y + row_height

        # Reserve the selection swatch even while hidden. Selecting a file
        # must not change the disk size or shift existing labels.
        selection_index = len(legend_items)
        control_label = layout_info.get("control_label")
        legend_items.append(
            (
                "★ Selected data" if control_label else "★ Selected File",
                SELECTED_FILE_COLOR,
            )
        )
        if control_label:
            legend_items.append((control_label, CONTROL_OUTLINE))
        damage_color = layout_info.get("type_color_map", {}).get("damaged")
        text_offset = LEGEND_SQUARE_SIZE + LEGEND_TEXT_OFFSET
        for i, (label, color_hex) in enumerate(legend_items):
            text_item = self.scene.addSimpleText(label, font)
            text_item.setBrush(QBrush(color))
            text_rect = text_item.boundingRect()
            width = text_offset + text_rect.width()
            if x > LEGEND_X and x + width > self.view.width() - LEGEND_X:
                x = LEGEND_X
                y += row_height + LEGEND_ROW_GAP
            text_item.setPos(x + text_offset, y + (row_height - text_rect.height()) / 2)
            rect_item = self.scene.addRect(
                x,
                y + (row_height - LEGEND_SQUARE_SIZE) / 2,
                LEGEND_SQUARE_SIZE,
                LEGEND_SQUARE_SIZE,
                QPen(Qt.GlobalColor.black, 0.5),
            )
            if i == selection_index:
                rect_item.setBrush(QBrush(QColor(SELECTED_FILE_COLOR)))
                self._selection_legend = (rect_item, text_item)
            elif i == selection_index + 1:
                rect_item.setPen(QPen(QColor(CONTROL_OUTLINE), 2))
                self._control_legend = (rect_item, text_item)
            elif color_hex == damage_color:
                rect_item.setBrush(self._damage_brush(color_hex))
            else:
                rect_item.setBrush(QBrush(QColor(color_hex)))
            x += width + LEGEND_COLUMN_GAP
        return y + row_height

    def _draw_message(
        self, message: str, font: QFont, color: QColor, pos: Optional[QPointF] = None
    ) -> None:
        """
        Draws a simple text message on the scene.

        Args:
            message: The message to display.
            font: Font to use for the message.
            color: Color to use for the message.
            pos: Optional position for the message.
        """
        text_item = QGraphicsSimpleTextItem(message)
        text_item.setFont(font)
        text_item.setBrush(QBrush(color))
        if pos:
            text_item.setPos(pos)
        else:
            text_rect = text_item.boundingRect()
            center_x = (self.view.width() - text_rect.width()) / 2
            center_y = (self.view.height() - text_rect.height()) / 2
            text_item.setPos(center_x, center_y)
        self.scene.addItem(text_item)

    def _draw_no_disk_message(self, font: QFont, color: QColor) -> None:
        """
        Displays a message when no disk is loaded.

        Args:
            font: Font to use for the message.
            color: Color to use for the message.
        """
        self._draw_message("No disk loaded or geometry unknown", font, color)

    def _draw_sectors(
        self,
        controller: Any,
        current_head: int,
        layout_info: dict[str, Any],
        top: float,
        bottom: float,
    ) -> None:
        """
        Draws the cylinders and sectors of the disk in logical order.

        Args:
            controller: The current disk controller.
            current_head: The current head being visualized.
            layout_info: Dictionary containing layout information.
            top, bottom: Space between the legend and the footer.
        """
        view_width, view_height = self.view.width(), max(1, bottom - top)
        x0, y0 = view_width / 2, top + view_height / 2
        r_min = min(view_width, view_height) * DISK_RADIUS_INNER_MULTIPLIER
        r_max = min(view_width, view_height) * DISK_RADIUS_OUTER_MULTIPLIER
        geometry = controller.physical_format
        num_cylinders = max(1, geometry.cylinders)

        for c in range(num_cylinders):
            try:
                sectors_per_track = geometry.get_sectors_per_track(c, current_head)
            except ValueError:
                continue
            if sectors_per_track <= 0:
                continue

            current_lba = geometry.sector_lba(c, current_head, 0)
            angle_per_sector_deg = 360.0 / sectors_per_track
            r_outer = r_max - (r_max - r_min) * c / num_cylinders
            r_inner = r_max - (r_max - r_min) * (c + 1) / num_cylinders

            for i in range(sectors_per_track):
                self._draw_single_sector(
                    c,
                    current_head,
                    i,
                    current_lba,
                    sectors_per_track,
                    angle_per_sector_deg,
                    r_inner,
                    r_outer,
                    x0,
                    y0,
                    controller,
                    layout_info,
                )
                current_lba += 1

            for sector_idx in range(sectors_per_track):
                theta = math.radians(sector_idx * angle_per_sector_deg)
                p1 = QPointF(
                    x0 + r_inner * math.cos(theta), y0 + r_inner * math.sin(theta)
                )
                p2 = QPointF(
                    x0 + r_outer * math.cos(theta), y0 + r_outer * math.sin(theta)
                )
                line = QGraphicsLineItem(p1.x(), p1.y(), p2.x(), p2.y())
                line.setPen(QPen(Qt.GlobalColor.black, 0.5))
                self.scene.addItem(line)

        for c_idx in range(1, num_cylinders):
            r = r_max - (r_max - r_min) * c_idx / num_cylinders
            ellipse = QGraphicsEllipseItem(x0 - r, y0 - r, 2 * r, 2 * r)
            ellipse.setPen(QPen(Qt.GlobalColor.black, 0.5))
            ellipse.setBrush(QBrush(Qt.BrushStyle.NoBrush))
            self.scene.addItem(ellipse)

        if num_cylinders > 0:
            r_inner_final = r_max - (r_max - r_min)
            index_hole_x = x0 + r_inner_final - INDEX_HOLE_RADIUS
            index_hole_y = y0 - INDEX_HOLE_RADIUS
            index_hole = QGraphicsEllipseItem(
                index_hole_x, index_hole_y, 2 * INDEX_HOLE_RADIUS, 2 * INDEX_HOLE_RADIUS
            )
            index_hole.setBrush(QBrush(QColor(INDEX_HOLE_COLOR)))
            index_hole.setPen(QPen(Qt.GlobalColor.black, 0.5))
            self.scene.addItem(index_hole)

    def _draw_single_sector(
        self,
        c: int,
        h: int,
        logical_index: int,
        lba: int,
        _sectors_per_track: int,
        angle_per_sector_deg: float,
        r_inner: float,
        r_outer: float,
        x0: float,
        y0: float,
        controller: Any,
        layout_info: dict[str, Any],
    ) -> None:
        """
        Draws a single sector polygon with color and tooltip.

        Args:
            c: Cylinder number
            h: Head number
            logical_index: Logical position on this track (0-based)
            lba: The logical block address of this sector
            _sectors_per_track: Number of sectors on this track (unused)
            angle_per_sector_deg: Angle per sector in degrees
            r_inner, r_outer: Inner and outer radii
            x0, y0: Center coordinates
            controller: The current disk controller
            layout_info: Layout information dictionary
        """
        try:
            describe = getattr(controller.disk, "sector_info", None)
            info = describe(lba) if describe else None
            if info is None:
                track_format = controller.physical_format.get_track_format(c, h)
                physical_sector_id = track_format.logical_to_physical_sector(
                    logical_index
                )
            else:
                physical_sector_id = info.sector_id

            unit, brush, tooltip, description = self._sector_appearance(
                lba, c, h, logical_index, physical_sector_id, info, layout_info
            )

            theta_start = math.radians(logical_index * angle_per_sector_deg)
            theta_end = math.radians((logical_index + 1) * angle_per_sector_deg)

            inner_points = DiskMapView.generate_arc_points(
                x0, y0, r_inner, theta_start, theta_end, ARC_POINTS_COUNT
            )
            outer_points = DiskMapView.generate_arc_points(
                x0, y0, r_outer, theta_end, theta_start, ARC_POINTS_COUNT
            )

            polygon = QGraphicsPolygonItem(QPolygonF(inner_points + outer_points))
            polygon.setBrush(brush)
            polygon.setPen(QPen(Qt.GlobalColor.black, 0.5))
            polygon.setToolTip(tooltip)
            polygon.setData(1, description)
            self.scene.addItem(polygon)
            self.view.register_sector(polygon, lba, c)
            if unit is not None:
                self._unit_items.setdefault(unit, []).append((polygon, brush, tooltip))

        except Exception as e:
            app_logger = self._get_app_logger()
            log_msg = (
                f"Error drawing sector C:{c} H:{h} logical:{logical_index} "
                f"LBA:{lba}: {e}"
            )
            if app_logger:
                app_logger.error(log_msg, exc_info=True)
            else:
                logger.error(log_msg, exc_info=True)

    def _draw_stats(
        self,
        current_head: int,
        free_space: int,
        total_space: int,
        font: QFont,
        color: QColor,
        *,
        all_tracks: bool = False,
    ) -> float:
        """Fit the disk statistics and address hint below the sector plot."""
        head = "All tracks" if all_tracks else f"Head {current_head}"
        lines = [head]
        metrics = QFontMetricsF(font)
        available = self.view.width() - 2 * LEGEND_X

        def wrap(*phrases: str) -> list[str]:
            rows = [phrases[0]]
            for phrase in phrases[1:]:
                candidate = f"{rows[-1]} · {phrase}"
                if metrics.horizontalAdvance(candidate) <= available:
                    rows[-1] = candidate
                else:
                    rows.append(phrase)
            return rows

        if total_space:
            used = total_space - free_space
            stats = f"{used:,} of {total_space:,} units used · {free_space:,} free"
            combined = f"{head} · {stats}"
            if metrics.horizontalAdvance(combined) <= available:
                lines = [combined]
            else:
                lines = wrap(head, f"{total_space:,} units")
                lines.extend(wrap(f"{used:,} used", f"{free_space:,} free"))
        lines.extend(wrap("Logical order", "Hover for IDs", "Double-click to inspect"))
        y = self.view.height() - 8
        for line in reversed(lines):
            item = self.scene.addSimpleText(line, font)
            item.setBrush(QBrush(color))
            bounds = item.boundingRect()
            y -= bounds.height() + 2
            item.setPos((self.view.width() - bounds.width()) / 2, y)
        return y

    def _get_app_logger(self) -> Optional[logging.Logger]:
        """
        Safely retrieves the logger from the parent's controller.

        Returns:
            The logger instance or None if unavailable.
        """
        try:
            return self.parent.controller.logger
        except AttributeError:
            return None

    def _get_layout_info(self, filesystem: Optional[Any]) -> dict[str, Any]:
        """
        Retrieves disk layout information from the filesystem object.

        Args:
            filesystem: The filesystem object.

        Returns:
            Dictionary containing layout information or default structure.
        """
        if filesystem and hasattr(filesystem, "get_disk_map_layout"):
            return filesystem.get_disk_map_layout()
        return {
            "legend": [("Unknown/Data", DEFAULT_COLOR)],
            "get_sector_type": lambda _lba: "unknown",
            "allocation_unit_size_sectors": 1,
            "first_data_sector": 0,
            "type_color_map": {"unknown": DEFAULT_COLOR},
        }

    def _get_allocation_unit(
        self, lba: int, layout_info: Optional[dict[str, Any]]
    ) -> Optional[int]:
        """Resolve the same allocation identity used by file selection.

        A filesystem callback can map nonzero or noncontiguous allocation
        schemes. Its None result is authoritative; older layouts retain their
        zero-based numeric conversion when no callback is supplied.
        """
        if not layout_info or lba < 0:
            return None
        try:
            get_unit = layout_info.get("get_allocation_unit")
            if callable(get_unit):
                return get_unit(lba)
            size = layout_info.get("allocation_unit_size_sectors", 1)
            first = layout_info.get("first_data_sector", 0)
            if lba >= first and size > 0:
                return (lba - first) // size
        except Exception as exc:
            app_logger = self._get_app_logger() or logger
            app_logger.warning(f"Cannot determine allocation unit for LBA {lba}: {exc}")
        return None
