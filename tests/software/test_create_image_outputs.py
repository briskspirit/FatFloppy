"""New images get a compatible container and filename as the layout changes."""

from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.dialogs import CreateImageDialog


@pytest.fixture(scope="module", autouse=True)
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def dialog(tmp_path):
    widget = CreateImageDialog()
    widget.directory_input.setText(str(tmp_path))
    yield widget
    widget.close()


def outputs(dialog):
    combo = dialog.extension_combo
    return [combo.itemData(i) for i in range(combo.count())]


@pytest.mark.parametrize("size", ["3.5", "5.25", "8", "logical"])
def test_default_for_each_size_really_formats(dialog, size):
    dialog.size_combo.setCurrentIndex(dialog.size_combo.findData(size))
    path, info, label, driver = dialog.get_selection()
    assert driver == "IMG"
    assert Path(path).name == f"{info['profile_name']}.img"
    controller = DiskController()
    assert controller.format_disk_media(info["profile_name"], label, path, driver)
    assert controller.filesystem is not None
    controller.close_disk()


@pytest.mark.parametrize(
    "size, name, output",
    [
        ("5.25", "cbm_1541_d64", (".d64", "CBM")),
        ("5.25", "cbm_1571_d71", (".d71", "CBM")),
        ("3.5", "cbm_1581_d81", (".d81", "CBM")),
        ("8", "cpm_8_mits_dsk_308k", (".dsk", "MITS_DSK")),
        ("3.5", "ibm_3.5_2.88m", (".img", "IMG")),
    ],
)
def test_profile_selects_native_extension(dialog, size, name, output):
    dialog.size_combo.setCurrentIndex(dialog.size_combo.findData(size))
    dialog.format_combo.setCurrentIndex(dialog.format_combo.findData(name))
    assert dialog.extension_combo.currentData() == output
    assert dialog.file_name_input.text() == name + output[0]
    assert not {driver for _, driver in outputs(dialog)} & {"TD0", "APOLLO"}


def test_user_name_wins_over_generated_names(dialog):
    dialog.file_name_input.setText("July.1987.IMG")
    dialog.size_combo.setCurrentIndex(dialog.size_combo.findData("5.25"))
    assert dialog.file_name_input.text() == "July.1987.IMG"
    dialog.extension_combo.setCurrentIndex(outputs(dialog).index((".imd", "IMD")))
    assert dialog.file_name_input.text() == "July.1987.imd"
    dialog.file_name_input.setText("My copy.img")
    path, _, _, driver = dialog.get_selection()
    assert Path(path).name == "My copy.img"
    assert driver == "IMG"


def test_custom_rate_immediately_removes_unsupported_imd(dialog):
    dialog.extension_combo.setCurrentIndex(outputs(dialog).index((".imd", "IMD")))
    dialog.advanced_checkbox.setChecked(True)
    rate = dialog.format_widgets["rate_combo"]
    rate.setCurrentIndex(rate.findData(1000))
    assert (".imd", "IMD") not in outputs(dialog)
    assert dialog.extension_combo.currentData() == (".img", "IMG")
    assert dialog.file_name_input.text().endswith(".img")
    dialog.file_name_input.setText("unsupported.imd")
    with pytest.raises(ValueError, match="cannot represent"):
        dialog.get_selection()
