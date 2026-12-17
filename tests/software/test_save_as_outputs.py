"""Save As may copy a source archive but must offer usable conversion targets."""

from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication

from fatfloppy.core.filesystem_registry import FilesystemRegistry
from fatfloppy.gui.dialogs import SaveAsDialog


@pytest.fixture(scope="module", autouse=True)
def app():
    return QApplication.instance() or QApplication([])


def choices(dialog):
    combo = dialog.driver_combo
    return {combo.itemData(i) for i in range(combo.count())}


def test_physical_drive_gets_a_usable_default_and_no_archive_encoders():
    pf = FilesystemRegistry.get_all_formats()["ibm_3.5_1.44m"].physical_format
    dialog = SaveAsDialog(None, "physical", geometry=pf)
    assert dialog.get_selection() == (str(Path.home() / "disk.img"), "IMG")
    assert choices(dialog) == {"IMG", "IMD"}
    dialog.close()


@pytest.mark.parametrize(
    "source_type, extension",
    [("TD0", ".td0"), ("APOLLO", ".afd"), ("IMG", ".ima")],
)
def test_exact_copy_retains_source_extension_and_dotted_name(
    tmp_path, source_type, extension
):
    source = tmp_path / ("Disk.number.1" + extension)
    source.touch()
    pf = FilesystemRegistry.get_all_formats()["ibm_3.5_720k"].physical_format
    dialog = SaveAsDialog(str(source), source_type, geometry=pf)
    assert choices(dialog) == {"IMG", "IMD", source_type}
    assert dialog.get_selection() == (
        str(tmp_path / ("Disk.number.1-copy" + extension)),
        source_type,
    )
    dialog.file_name_input.setText("My.own.copy" + extension)
    dialog.driver_combo.setCurrentIndex(dialog.driver_combo.findData("IMD"))
    assert dialog.get_selection() == (str(tmp_path / "My.own.copy.imd"), "IMD")
    dialog.file_name_input.setText(source.name)
    with pytest.raises(ValueError, match="different file"):
        dialog.get_selection()
    dialog.close()


def test_no_imd_output_for_extended_density(tmp_path):
    pf = FilesystemRegistry.get_all_formats()["ibm_3.5_2.88m"].physical_format
    dialog = SaveAsDialog(str(tmp_path / "source.img"), "IMG", geometry=pf)
    assert choices(dialog) == {"IMG"}
    dialog.file_name_input.setText("bad.imd")
    with pytest.raises(ValueError, match="cannot represent"):
        dialog.get_selection()
    dialog.close()


def test_native_cbm_variant_suffix_and_typed_output(tmp_path):
    pf = FilesystemRegistry.get_all_formats()["cbm_1571_d71"].physical_format
    dialog = SaveAsDialog(str(tmp_path / "source.d71"), "CBM", geometry=pf)
    assert dialog.get_selection() == (str(tmp_path / "source-copy.d71"), "CBM")
    dialog.file_name_input.setText("backup.img")
    assert dialog.get_selection() == (str(tmp_path / "backup.img"), "IMG")
    dialog.driver_combo.setCurrentIndex(dialog.driver_combo.findData("CBM"))
    assert dialog.get_selection() == (str(tmp_path / "backup.d71"), "CBM")
    dialog.close()
