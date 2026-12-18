"""F46: selected-file colors and tooltips use filesystem allocation identities."""

import os
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtGui import QColor, QFontMetricsF
from PyQt6.QtWidgets import QApplication, QGraphicsSimpleTextItem, QMessageBox, QWidget

from fatfloppy.core.controller import DiskController
from fatfloppy.core.physical_format import PhysicalFormat, TrackFormat
from fatfloppy.gui.disk_map import LEGEND_X, DiskMapView
from fatfloppy.gui.main_window import FileBrowserApp

from .disk_map_fixtures import fat_oracle, rendered_sectors


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    settings_type = QtCore.QSettings
    settings = settings_type(
        str(tmp_path / "settings.ini"), settings_type.Format.IniFormat
    )
    monkeypatch.setattr(QtCore, "QSettings", lambda *_: settings)
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.QSettings", lambda *_: settings
    )
    for method in ("critical", "information", "warning"):
        monkeypatch.setattr(
            QMessageBox, method, lambda *_: QMessageBox.StandardButton.Ok
        )
    w = FileBrowserApp()
    yield w
    w.editor_manager.text_editor_modified = False
    w.file_list._cleanup_temp_dir()
    w.close()
    w.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("profile", ["ibm_5.25_160k", "ibm_3.5_720k"])
@pytest.mark.parametrize("name", ["FIRST.BIN", "THIRD.BIN"])
@pytest.mark.parametrize("length", [512, 2048])
def test_fat_selection_matches_raw_cluster_ownership(
    window, tmp_path, profile, name, length
):
    path = tmp_path / "selected.img"
    controller = DiskController()
    window.controller = controller
    assert controller.format_disk_media(profile, file_path=str(path), disk_type="IMG")
    payloads = {
        "FIRST.BIN": b"A" * length,
        "SECOND.BIN": b"B" * 512,
        "THIRD.BIN": b"C" * length,
    }
    for filename, payload in payloads.items():
        assert controller.write_file("/" + filename, payload)
    controller.flush()
    before = path.read_bytes()
    _reserved, _spf, _root, first_data, files = fat_oracle(before)
    for filename, payload in payloads.items():
        assert files[filename][2] == controller.read_file("/" + filename) == payload
    window.refresh_filesystem_ui()
    item = next(
        window.file_list.topLevelItem(i)
        for i in range(window.file_list.topLevelItemCount())
        if window.file_list.topLevelItem(i).text(0) == name
    )
    window.file_list.setCurrentItem(
        item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
    )
    assert window.disk_manager.selected_file_path == "/" + name
    clusters, expected_lbas, _payload = files[name]
    assert window.disk_manager.selected_file_units == clusters
    selected = {}
    for head in range(controller.physical_format.heads):
        rendered = rendered_sectors(
            window.disk_map,
            controller,
            head,
            window.disk_manager.selected_file_units,
            window.disk_manager.selected_file_path,
        )
        for lba, color, tooltip in rendered.values():
            if lba < first_data:
                assert "Unit:" not in tooltip
            if "★ Selected File:" in tooltip:
                assert color == "#00ff00"
                selected[lba] = tooltip
    assert set(selected) == set(expected_lbas)
    sectors_per_cluster = before[13]
    for lba, tooltip in selected.items():
        expected_cluster = (lba - first_data) // sectors_per_cluster + 2
        assert f"Unit: {expected_cluster}\n" in tooltip
        assert f"★ Selected File: {name}" in tooltip
    window.file_list.clearSelection()
    assert window.disk_manager.selected_file_units == []
    assert not any(
        "★ Selected File:" in item.toolTip() for item in window.disk_map.scene.items()
    )
    assert path.read_bytes() == before


@pytest.mark.parametrize("extension", ["h8d", "h17disk"])
def test_hdos_map_highlights_one_based_groups(window, extension):
    path = (
        Path(__file__).parents[1] / "resources" / "HDOS" / f"HDOS_2-0_TEST.{extension}"
    )
    controller = window.controller = DiskController()
    assert controller.open_disk(str(path))
    window.refresh_filesystem_ui()
    sectors = window.disk_map.view._sectors
    assert "Unit:" not in sectors[0].toolTip()
    assert "Unit: 1" in sectors[2].toolTip().splitlines()
    assert window.file_list.topLevelItemCount() == 61
    for row in range(window.file_list.topLevelItemCount()):
        item = window.file_list.topLevelItem(row)
        name = item.node.name
        window.file_list.setCurrentItem(
            item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
        )
        expected = {
            span.lba for span in controller.filesystem.iter_file_spans("/" + name)
        }
        if name == "BOOT.ABS":
            assert expected == {16, 17, 18, 19}
        assert {
            lba
            for lba, sector in sectors.items()
            if sector.brush().color().name() == "#00ff00"
        } == expected
        assert {
            lba
            for lba, sector in sectors.items()
            if f"★ Selected File: {name}" in sector.toolTip()
        } == expected


def test_cbm_absolute_sector_selection_remains_correct(app, tmp_path):
    del app
    path = tmp_path / "selected.d64"
    c = DiskController()
    try:
        assert c.format_disk_media("cbm_1541_d64", file_path=str(path), disk_type="CBM")
        payload = bytes(range(256)) * 4
        assert c.write_file("/OWNER", payload)
        c.flush()
        before = path.read_bytes()
        # D64 directory and chain addresses, independently decoded from raw bytes.
        counts = [21] * 17 + [19] * 7 + [18] * 6 + [17] * 5
        starts = [sum(counts[:track]) for track in range(35)]
        directory = before[(starts[17] + 1) * 256 : (starts[17] + 2) * 256]
        assert directory[5:10] == b"OWNER"
        track, sector = directory[3:5]
        expected = set()
        while track:
            lba = starts[track - 1] + sector
            assert lba not in expected
            expected.add(lba)
            track, sector = before[lba * 256 : lba * 256 + 2]
        units = c.get_file_allocation_units("/OWNER")
        assert set(units) == expected
        assert c.read_file("/OWNER") == payload
        parent = QWidget()
        view = DiskMapView(parent)
        rendered = rendered_sectors(view, c, units=units, path="/OWNER")
        selected = {
            lba
            for lba, color, tip in rendered.values()
            if color == "#00ff00" and "★ Selected File: OWNER" in tip
        }
        assert selected == expected
        assert path.read_bytes() == before
    finally:
        c.close_disk()


def render_layout(layout, units):
    geometry = PhysicalFormat(
        cylinders=1,
        heads=1,
        rpm=300,
        heads_inverted=False,
        bytes_per_sector=128,
        track_formats=[TrackFormat(0, 0, 0, 0, 8, "FM", 250, bytes_per_sector=128)],
    )
    controller = SimpleNamespace(
        disk=object(),
        physical_format=geometry,
        filesystem=SimpleNamespace(get_disk_map_layout=lambda: layout),
    )
    parent = QWidget()
    view = DiskMapView(parent)
    return rendered_sectors(view, controller, units=units, path="/OWNER")


def layout_base(first=0, size=1):
    return {
        "legend": [("Data", "#123456")],
        "type_color_map": {"data": "#123456"},
        "get_sector_type": lambda _lba: "data",
        "first_data_sector": first,
        "allocation_unit_size_sectors": size,
    }


@pytest.mark.parametrize(
    "kind,expected", [("nonlinear", {2, 4}), ("none", set()), ("error", set())]
)
def test_callback_owns_unit_identity_and_none_is_not_a_fallback(app, kind, expected):
    del app
    layout = layout_base()

    def unit(lba):
        if kind == "error":
            raise OSError("allocation identity unavailable")
        return {2: 0, 4: 0}.get(lba) if kind == "nonlinear" else None

    layout["get_allocation_unit"] = unit
    rendered = render_layout(layout, [0])
    assert len(rendered) == 8  # Missing/error identities do not hide the sector.
    selected = {
        lba for lba, _color, tip in rendered.values() if "★ Selected File:" in tip
    }
    assert selected == expected
    for lba, color, tip in rendered.values():
        assert color == ("#00ff00" if lba in expected else "#123456")
        assert ("Unit: 0" in tip) == (lba in expected)


@pytest.mark.parametrize("callback_none", [False, True])
@pytest.mark.parametrize(
    "first,size,units,expected",
    [(0, 1, [0, 3], {0, 3}), (2, 2, [0, 2], {2, 3, 6, 7}), (2, 0, [0], set())],
)
def test_legacy_numeric_layouts_keep_zero_based_and_absolute_units(
    app, callback_none, first, size, units, expected
):
    del app
    # Existing layouts without callbacks retain their numeric convention. A
    # zero-based block identity may be 0; absolute-sector schemes use base 0.
    layout = layout_base(first, size)
    if callback_none:
        layout["get_allocation_unit"] = None
    rendered = render_layout(layout, units)
    selected = {
        lba for lba, _color, tip in rendered.values() if "★ Selected File:" in tip
    }
    assert selected == expected
    assert all(
        color == ("#00ff00" if lba in expected else "#123456")
        for lba, color, _tip in rendered.values()
    )


def _selected_lbas(window):
    return {
        int(item.toolTip().splitlines()[0].split()[-1])
        for item in window.disk_map.scene.items()
        if "★ Selected File:" in item.toolTip()
    }


def test_highlight_tracks_committed_allocation_and_disappears_on_delete(
    window, tmp_path
):
    path = tmp_path / "refresh.img"
    controller = DiskController()
    window.controller = controller
    assert controller.format_disk_media("ibm_5.25_160k", file_path=str(path))
    assert controller.write_file("/NOTE.TXT", b"short")
    assert controller.write_file("/OTHER.TXT", b"keep")
    window.refresh_filesystem_ui()
    item = next(
        window.file_list.topLevelItem(i)
        for i in range(window.file_list.topLevelItemCount())
        if window.file_list.topLevelItem(i).node.name == "NOTE.TXT"
    )
    window.file_list.setCurrentItem(
        item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
    )
    window.view_file_content()
    window.text_viewer.setPlainText("n" * 2500)
    assert window.save_file()

    _, _, _, _, files = fat_oracle(path.read_bytes())
    clusters, expected_lbas, data = files["NOTE.TXT"]
    assert data == b"n" * 2500
    assert window.disk_manager.selected_file_path == "/NOTE.TXT"
    assert window.disk_manager.selected_file_units == clusters
    assert _selected_lbas(window) == set(expected_lbas)

    assert controller.delete_item("/NOTE.TXT")
    window.refresh_filesystem_ui("/")
    assert not window.file_list.selectedItems()
    assert window.disk_manager.selected_file_path is None
    assert window.disk_manager.selected_file_units == []
    assert not _selected_lbas(window)


@pytest.mark.parametrize("save_pending", [False, True])
def test_one_map_draw_per_accepted_selection(
    window, tmp_path, monkeypatch, save_pending
):
    controller = DiskController()
    window.controller = controller
    assert controller.format_disk_media(
        "ibm_5.25_160k", file_path=str(tmp_path / "draw.img")
    )
    assert controller.write_file("/A.TXT", b"alpha")
    assert controller.write_file("/B.TXT", b"beta")
    window.refresh_filesystem_ui()
    calls = []
    draw = window.disk_map.draw_disk_map

    def record(*args, **kwargs):
        calls.append(kwargs["selected_file_path"])
        draw(*args, **kwargs)

    monkeypatch.setattr(window.disk_map, "draw_disk_map", record)
    flag = QItemSelectionModel.SelectionFlag.ClearAndSelect
    window.file_list.setCurrentItem(window.file_list.topLevelItem(0), 0, flag)
    if save_pending:
        window.view_file_content()
        window.text_viewer.setPlainText("new text")
        for method in ("question", "warning"):
            monkeypatch.setattr(
                QMessageBox, method, lambda *_: QMessageBox.StandardButton.Save
            )
    window.file_list.setCurrentItem(window.file_list.topLevelItem(1), 0, flag)
    window.file_list.clearSelection()
    assert calls == ["/A.TXT", "/B.TXT", None]
    if save_pending:
        assert controller.read_file("/A.TXT") == b"new text"


def test_selection_reuses_polygons_and_matches_complete_redraw(window, tmp_path):
    controller = DiskController()
    window.controller = controller
    assert controller.format_disk_media(
        "ibm_3.5_720k", file_path=str(tmp_path / "reuse.img")
    )
    assert controller.write_file("/A.TXT", b"alpha" * 256)
    assert controller.write_file("/B.TXT", b"beta" * 512)
    window.refresh_filesystem_ui()

    def polygons():
        return {
            item.toolTip().splitlines()[0]: item
            for item in window.disk_map.scene.items()
            if item.toolTip().startswith("LBA:")
        }

    def snapshot():
        return {
            address: (item.brush().color().name(), item.toolTip())
            for address, item in polygons().items()
        }

    original = polygons()
    assert original
    for row in (0, 1, 0):
        window.file_list.setCurrentItem(
            window.file_list.topLevelItem(row),
            0,
            QItemSelectionModel.SelectionFlag.ClearAndSelect,
        )
        assert polygons() == original
        assert all(
            "Type: Selected File" not in item.toolTip() for item in original.values()
        )
    incremental = snapshot()
    window.draw_disk_map()
    assert snapshot() == incremental

    # A head change invalidates the old polygons, and clearing the selection
    # must work on the new head too.
    window.toggle_head()
    assert all("H:1 " in item.toolTip() for item in polygons().values())
    window.file_list.clearSelection()
    assert not _selected_lbas(window)


def test_solid_green_selection_preserves_damage_crosshatch(app):
    del app
    layout = layout_base()
    layout["type_color_map"]["damaged"] = "#CC4444"
    layout["legend"].append(("Damaged", "#CC4444"))
    layout["get_sector_type"] = lambda lba: "damaged" if lba == 1 else "data"
    geometry = PhysicalFormat(
        1, 1, 300, False, 128, [TrackFormat(0, 0, 0, 0, 4, "FM", 250)]
    )
    controller = SimpleNamespace(
        disk=object(),
        physical_format=geometry,
        filesystem=SimpleNamespace(get_disk_map_layout=lambda: layout),
    )
    parent = QWidget()
    view = DiskMapView(parent)
    rendered_sectors(view, controller, units=[0], path="/SELECTED")
    items = {
        int(item.toolTip().splitlines()[0].split()[-1]): item
        for item in view.scene.items()
        if item.toolTip().startswith("LBA:")
    }

    def hatch(lba):
        image = items[lba].brush().texture().toImage()
        return {
            (x, y)
            for x in range(image.width())
            for y in range(image.height())
            if image.pixelColor(x, y).name() == "#000000"
        }

    for item in (items[0], view._selection_legend[0]):
        assert item.brush().style() == QtCore.Qt.BrushStyle.SolidPattern
        assert item.brush().color().name() == "#00ff00"
    damaged = hatch(1)
    assert (0, 0) in damaged and (0, 5) in damaged
    assert not hatch(2)
    assert "Type: Damaged" in items[1].toolTip()

    view._highlight_units({1}, "OTHER")
    assert not hatch(0)
    assert hatch(1) == damaged
    assert items[1].brush().color().name() == "#00ff00"
    assert "Selected File: OTHER" in items[1].toolTip()
    assert "Type: Damaged" in items[1].toolTip()

    view._highlight_units(set(), None)
    assert hatch(1) == damaged
    assert items[1].brush().color().name() == "#cc4444"
    assert "Selected File" not in items[1].toolTip()
    assert len(layout["legend"]) == 2


@pytest.mark.parametrize("compact", [False, True])
def test_legend_and_stats_stay_clear_of_disk(window, app, tmp_path, compact):
    controller = DiskController()
    window.controller = controller
    assert controller.format_disk_media(
        "ibm_3.5_1.44m", file_path=str(tmp_path / "layout.img")
    )
    assert controller.write_file("/NOTE.TXT", b"text")
    window.refresh_filesystem_ui()
    window.resize(1024, 720)
    if compact:
        # Minimum dock width and a larger system font exercise footer wrapping.
        window.disk_map_dock.setFixedWidth(260)
        font = window.disk_map.view.font()
        font.setPointSize(14)
        window.disk_map.view.setFont(font)
    window.show()
    app.processEvents()
    window.file_list.setCurrentItem(
        window.file_list.topLevelItem(0),
        0,
        QItemSelectionModel.SelectionFlag.ClearAndSelect,
    )
    window.draw_disk_map()
    view = window.disk_map
    sectors = [
        item.sceneBoundingRect()
        for item in view.scene.items()
        if item.toolTip().startswith("LBA:")
    ]
    top = min(rect.top() for rect in sectors)
    bottom = max(rect.bottom() for rect in sectors)
    assert bottom - top > 0.6 * min(view.view.width(), view.view.height())
    labels = {
        item.text(): item.sceneBoundingRect()
        for item in view.scene.items()
        if isinstance(item, QGraphicsSimpleTextItem) and item.isVisible()
    }
    assert labels["★ Selected File"].bottom() < top
    assert any("units" in text and rect.top() > bottom for text, rect in labels.items())
    assert any("Hover" in text and rect.top() > bottom for text, rect in labels.items())
    for rect in labels.values():
        assert view.view.sceneRect().contains(rect)
        assert rect.bottom() < top or rect.top() > bottom
    assert all(not a.intersects(b) for a, b in combinations(labels.values(), 2))


def test_map_footer_wraps_each_hint_at_the_current_font_width(window):
    view = window.disk_map
    view.scene.clear()
    font = view.view.font()
    metrics = QFontMetricsF(font)
    hints = ["Logical order", "Hover for IDs", "Double-click to inspect"]
    width = max(metrics.horizontalAdvance(hint) for hint in hints)
    view.view.setFixedWidth(int(width) + 2 * LEGEND_X + 2)
    view._draw_stats(0, 0, 0, font, QColor("white"))
    labels = {item.text(): item.sceneBoundingRect() for item in view.scene.items()}
    for hint in hints:
        assert labels[hint].left() >= LEGEND_X


@pytest.mark.parametrize(
    "image,tracks,sides,capacity,free",
    [
        ("c128_tutorial.d64", 35, 1, 664, 17),
        ("1571_demo.d71", 70, 2, 1328, 643),
        ("1581_demo.d81", 80, 2, 3160, 2077),
    ],
)
def test_cbm_logical_map_and_physical_sides(
    window, image, tracks, sides, capacity, free
):
    path = Path(__file__).parents[1] / "resources" / "CBM" / image
    controller = window.controller = DiskController()
    assert controller.open_disk(str(path))
    window._on_disk_opened(str(path))
    assert f"{capacity} usable blocks" in window.detected_format_info.text()
    assert f"Blocks Free: {free}" in window.filesystem_info.text()
    assert f"Physical Sides: {sides}" in window.physical_format_info.text()
    assert f"Logical Tracks: {tracks}" in window.physical_format_info.text()
    assert "Number of Heads" not in window.physical_format_info.text()
    assert not window.head_action.isEnabled()
    assert window.head_action.text() == f"{tracks} logical tracks"
    assert controller.physical_format.heads == 1
    assert (
        len(window.disk_map.view._sectors) == controller.physical_format.total_sectors
    )
    assert any(
        isinstance(item, QGraphicsSimpleTextItem)
        and item.text().startswith("All tracks")
        for item in window.disk_map.scene.items()
    )


def test_rel_selection_outlines_index_and_keeps_payload_green(window):
    path = Path(__file__).parents[1] / "resources" / "CBM" / "1571_demo.d71"
    controller = window.controller = DiskController()
    assert controller.open_disk(str(path))
    window.refresh_filesystem_ui()
    view = window.disk_map
    sectors = view.view._sectors
    index = sectors[691]
    original = (index.pen(), index.brush(), index.toolTip(), index.zValue())
    assert not view._control_legend[1].isVisible()

    for row in range(window.file_list.topLevelItemCount()):
        item = window.file_list.topLevelItem(row)
        if item.node.name == "SYS.USERFILES":
            window.file_list.setCurrentItem(item)
            break
    assert _selected_lbas(window) == {683, 693, 699, 686, 694, 700}
    assert all(
        sectors[lba].brush().color().name() == "#00ff00"
        for lba in _selected_lbas(window)
    )
    assert window.disk_manager.selected_control_units == [691]
    assert index.brush() == original[1]
    assert index.pen().color().name() == "#ffb000"
    assert index.pen().isCosmetic()
    assert "REL index: SYS.USERFILES" in index.toolTip()
    assert all(item.isVisible() for item in view._control_legend)

    view.select_sector(691)
    window.draw_disk_map()
    index = view.view._sectors[691]
    assert index.pen().color().name() == "#ffb000"
    window.file_list.clearSelection()
    assert view.selected_lba == 691
    assert not window.disk_manager.selected_control_units
    assert not any(item.isVisible() for item in view._control_legend)
    assert (index.pen(), index.brush(), index.toolTip(), index.zValue()) == original
