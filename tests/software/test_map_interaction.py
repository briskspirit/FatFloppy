"""Mouse, keyboard and programmatic interaction with the actual map viewport."""

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import (
    QColor,
    QContextMenuEvent,
    QFont,
    QImage,
    QNativeGestureEvent,
    QPainter,
    QPointingDevice,
    QWheelEvent,
)
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QGraphicsPolygonItem, QWidget

from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat
from fatfloppy.core.sectors import SectorInfo
from fatfloppy.gui.disk_map import DiskMapView


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def disk_map(app):
    parent = QWidget()
    parent.resize(640, 640)
    display = DiskMapView(parent)
    display.view.resize(parent.size())
    parent.show()
    app.processEvents()

    # Two sides, missing C1/H0, nonsequential physical IDs and shorter inner
    # tracks. Visible side zero has LBAs 0,1,2,3 and 8,9.
    tracks = [(0, 0, [7, 4, 6, 5]), (0, 1, [1, 2]), (1, 1, [1, 2]), (2, 0, [5, 4])]
    geometry = PhysicalFormat(
        3,
        2,
        300,
        False,
        128,
        [
            TrackFormat(
                c,
                c,
                h,
                h,
                len(ids),
                "FM",
                250,
                bytes_per_sector=128,
                sector_translation_table=ids,
            )
            for c, h, ids in tracks
        ],
    )
    parent.controller = SimpleNamespace(
        disk=object(), physical_format=geometry, filesystem=None
    )
    redraw(display)
    yield display
    parent.close()
    parent.deleteLater()
    app.processEvents()


def redraw(display, head=0, **kwargs):
    display.draw_disk_map(
        display.parent.controller, head, None, 0, 0, QFont(), QColor("black"), **kwargs
    )


def polygons(display):
    return {
        item.data(0): item
        for item in display.scene.items()
        if isinstance(item, QGraphicsPolygonItem)
    }


def sector_point(display, lba):
    # Halfway between the two arcs, well inside the curved wedge.
    points = polygons(display)[lba].polygon()
    mid = len(points) // 4
    return display.view.mapFromScene((points[mid] + points[len(points) - mid - 1]) / 2)


def test_mouse_selects_unknown_layout_and_activates_once(disk_map):
    display = disk_map
    view = display.view
    selected, activated = [], []
    view.sectorSelected.connect(selected.append)
    view.sectorActivated.connect(activated.append)
    items = polygons(display)
    assert set(items) == {0, 1, 2, 3, 8, 9}
    assert "PhysSec:7 " in items[0].toolTip()
    assert "Unknown/Data" in items[0].toolTip()
    origin = sector_point(display, 0)
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=origin)
    assert display.selected_lba == 0
    QTest.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=origin)
    assert activated == [0]
    QTest.mouseDClick(
        view.viewport(), Qt.MouseButton.LeftButton, pos=sector_point(display, 9)
    )
    assert activated == [0, 9]
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(3, 3))
    assert display.selected_lba is None
    assert selected == [0, 9, -1]
    assert polygons(display) == items


def test_native_menu_targets_clicked_or_keyboard_sector(disk_map):
    display = disk_map
    view = display.view
    requests = []
    view.sectorContextRequested.connect(lambda *args: requests.append(args))
    point = sector_point(display, 8)
    for reason, pos in (
        (QContextMenuEvent.Reason.Mouse, point),
        (QContextMenuEvent.Reason.Keyboard, QPoint(1, 1)),
        (QContextMenuEvent.Reason.Mouse, QPoint(1, 1)),
    ):
        event = QContextMenuEvent(reason, pos, view.viewport().mapToGlobal(pos))
        QApplication.sendEvent(view.viewport(), event)
    assert display.selected_lba == 8
    assert requests[0] == (8, view.viewport().mapToGlobal(point))
    assert [lba for lba, _ in requests] == [8, 8]


def test_arrows_stay_on_visible_side_and_skip_missing_cylinders(disk_map):
    view = disk_map.view
    selected, activated = [], []
    view.sectorSelected.connect(selected.append)
    view.sectorActivated.connect(activated.append)
    QTest.keyClick(view, Qt.Key.Key_Right)
    assert selected == [0]
    disk_map.select_sector(3)
    assert selected == [0]  # silent programmatic navigation
    for key in (
        Qt.Key.Key_Right,
        Qt.Key.Key_Left,
        Qt.Key.Key_Down,
        Qt.Key.Key_Right,
        Qt.Key.Key_Return,
        Qt.Key.Key_Up,
        Qt.Key.Key_Enter,
        Qt.Key.Key_Escape,
        Qt.Key.Key_Escape,
    ):
        QTest.keyClick(view, key)
    assert selected == [0, 8, 3, 9, 1, -1]
    assert activated == [9, 1]
    assert disk_map.selected_lba is None


def test_outline_preserves_file_highlight_damage_and_grid(disk_map):
    controller = disk_map.parent.controller
    geometry = controller.physical_format

    def describe(lba):
        c, h, index = geometry.sector_chs(lba)
        flags = frozenset({"damaged"}) if lba == 0 else frozenset()
        return SectorInfo(lba, c, h, index, index + 1, 128, flags)

    controller.disk = SimpleNamespace(sector_info=describe)
    redraw(disk_map, selected_file_units=[0], selected_file_path="/FILE")
    items = polygons(disk_map)
    target = items[0]
    brush = target.brush()
    assert brush.style() == Qt.BrushStyle.TexturePattern
    assert brush.color().name() == "#00ff00"
    before = disk_map.view.viewport().grab().toImage()
    disk_map.select_sector(0)
    assert disk_map.view.viewport().grab().toImage() != before
    assert target.brush() == brush
    assert target.pen().color().name() == "#000000"
    assert "Selected File: FILE" in target.toolTip()
    disk_map.select_sector(None)
    assert disk_map.view.viewport().grab().toImage() == before
    disk_map.select_sector(0)
    redraw(disk_map, selection_only=True)
    assert polygons(disk_map) == items
    assert disk_map.selected_lba == 0
    assert target.brush().style() == Qt.BrushStyle.TexturePattern
    assert "Selected File" not in target.toolTip()


def test_refresh_keeps_selection_until_clear_or_side_change(disk_map):
    selected = []
    disk_map.view.sectorSelected.connect(selected.append)
    disk_map.select_sector(8)
    disk_map.parent.controller.disk = object()  # image commits swap disk objects
    redraw(disk_map)
    assert disk_map.selected_lba == 8
    redraw(disk_map, head=1)
    assert disk_map.selected_lba is None
    assert set(polygons(disk_map)) == {4, 5, 6, 7}
    disk_map.select_sector(4)
    disk_map.clear()
    assert disk_map.selected_lba is None
    QTest.keyClick(disk_map.view, Qt.Key.Key_Right)
    assert not selected
    assert not polygons(disk_map)


def test_toolbar_zoom_uses_selected_sector_and_reuses_items(disk_map):
    view = disk_map.view
    items = polygons(disk_map)
    original = sector_point(disk_map, 0)
    disk_map.select_sector(0)
    for _ in range(4):
        view.zoom_in()
    center = view.viewport().rect().center()
    assert (sector_point(disk_map, 0) - center).manhattanLength() <= 3
    assert view.transform().m11() > 1
    assert polygons(disk_map) == items
    view.zoom_out()
    assert (sector_point(disk_map, 0) - center).manhattanLength() <= 3
    for _ in range(20):
        view.zoom_in()
    maximum = view.transform().m11()
    view.zoom_in()
    assert view.transform().m11() == maximum
    view.reset_zoom()
    assert sector_point(disk_map, 0) == original
    assert disk_map.selected_lba == 0
    view.zoom_out()
    assert view.transform().isIdentity()
    assert polygons(disk_map) == items


def test_zoomed_navigation_reveals_keyboard_and_programmatic_targets(disk_map):
    view = disk_map.view
    selected = []
    view.sectorSelected.connect(selected.append)
    disk_map.select_sector(0)
    for _ in range(5):
        view.zoom_in()
    visible = view.viewport().rect()
    assert not visible.contains(sector_point(disk_map, 1))
    QTest.keyClick(view, Qt.Key.Key_Right)
    assert visible.contains(sector_point(disk_map, 1))
    assert not visible.contains(sector_point(disk_map, 3))
    disk_map.select_sector(3)
    assert visible.contains(sector_point(disk_map, 3))
    assert selected == [1]
    zoom = view.transform()
    redraw(disk_map)
    assert view.transform() == zoom
    view.resize(450, 350)
    redraw(disk_map)
    assert view.viewport().rect().contains(sector_point(disk_map, 3))
    assert view.transform() == zoom
    assert disk_map.selected_lba == 3
    disk_map.clear()
    assert view.transform().isIdentity()
    assert disk_map.selected_lba is None


def test_drag_pans_without_selecting_while_click_still_hits_sector(disk_map):
    view = disk_map.view
    selected = []
    view.sectorSelected.connect(selected.append)
    for _ in range(3):
        view.zoom_in()
    initial = sector_point(disk_map, 8)
    assert view.viewport().rect().contains(initial)
    end = initial + QPoint(40, -30)
    QTest.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=initial)
    QTest.mouseMove(view.viewport(), end)
    QTest.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=end)
    assert not selected
    assert (sector_point(disk_map, 8) - end).manhattanLength() <= 2
    QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=end)
    assert selected == [8]


def test_wheel_pinch_and_trackpad_pan_preserve_target(disk_map):
    view = disk_map.view
    anchor = sector_point(disk_map, 0)
    local, global_pos = QPointF(anchor), QPointF(view.viewport().mapToGlobal(anchor))

    def wheel(pixels, angle):
        event = QWheelEvent(
            local,
            global_pos,
            pixels,
            angle,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        QApplication.sendEvent(view.viewport(), event)
        assert event.isAccepted()

    wheel(QPoint(), QPoint(0, 120))
    assert (sector_point(disk_map, 0) - anchor).manhattanLength() <= 2
    zoom = view.transform().m11()
    assert zoom > 1
    gesture = QNativeGestureEvent(
        Qt.NativeGestureType.ZoomNativeGesture,
        QPointingDevice.primaryPointingDevice(),
        2,
        local,
        local,
        global_pos,
        0.5,
        QPointF(),
    )
    QApplication.sendEvent(view.viewport(), gesture)
    assert view.transform().m11() > zoom
    assert (sector_point(disk_map, 0) - anchor).manhattanLength() <= 2
    before = sector_point(disk_map, 0)
    delta = QPoint(20, -15)
    wheel(delta, QPoint())
    assert sector_point(disk_map, 0) == before + delta
    assert disk_map.selected_lba is None


@pytest.mark.parametrize("ratio", [1, 2])
@pytest.mark.parametrize("zoom", [1, 6])
def test_sector_locator_keeps_screen_size_on_retina_and_zoom(disk_map, ratio, zoom):
    view = disk_map.view
    disk_map.select_sector(0)

    def render_at(point):
        image = QImage(24 * ratio, 24 * ratio, QImage.Format.Format_RGB32)
        image.setDevicePixelRatio(ratio)
        image.fill(QColor("gray"))
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(12, 12)
        painter.scale(zoom, zoom)
        painter.translate(-point)
        view.drawForeground(painter, view.sceneRect())
        painter.end()
        return image

    dot = render_at(view._sector_center(0))
    row = [dot.pixelColor(x, 12 * ratio).lightness() for x in range(dot.width())]
    assert row[12 * ratio] == 255
    assert abs(sum(value > 150 for value in row) / ratio - 5.5) <= 1
    assert abs(sum(value < 100 for value in row) / ratio - 3) <= 1

    # The first wedge starts along the horizontal radius. Measure the
    # combined black/white outline on both sides of that boundary.
    points = polygons(disk_map)[0].polygon()
    edge = render_at((points[0] + points[len(points) - 1]) / 2)
    column = [edge.pixelColor(12 * ratio, y).lightness() for y in range(edge.height())]
    assert abs(sum(abs(value - 128) > 20 for value in column) / ratio - 3) <= 1
