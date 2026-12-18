"""Profile selection must follow declared media, independent of label wording."""

from dataclasses import replace

import pytest
from PyQt6.QtWidgets import QApplication

from fatfloppy.core.filesystem_registry import FilesystemRegistry
from fatfloppy.gui.dialogs import CreateImageDialog


@pytest.fixture(scope="module", autouse=True)
def app():
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize(
    "size, default",
    [
        ("3.5", "ibm_3.5_1.44m"),
        ("5.25", "ibm_5.25_360k"),
        ("8", "ibm_8_250k"),
        ("logical", "rt11_logical_494"),
    ],
)
def test_create_choices_cover_writable_profiles_for_each_size(size, default):
    dialog = CreateImageDialog()
    dialog.size_combo.setCurrentIndex(dialog.size_combo.findData(size))
    combo = dialog.format_combo
    names = {combo.itemData(i) for i in range(combo.count())}
    assert combo.currentData() == default
    profiles = FilesystemRegistry.get_all_formats()
    assert all(p.media_sizes for p in profiles.values())
    assert names == {
        name
        for name, p in profiles.items()
        if size in p.media_sizes
        and not p.physical_format.read_only_image
        # A per-mount property (CP/M) can restrict individual images.
        # Only a class-wide True (Apollo) excludes a filesystem entirely.
        and getattr(
            FilesystemRegistry.get_by_name(p.get_filesystem_type()), "read_only", False
        )
        is not True
    }
    if size == "5.25":
        assert "dec_rainbow_400k" in names
        assert "cpm_5.25_100k" in names
        assert not any("northstar" in n or "nsdos" in n for n in names)
    if size == "8":
        assert "cpm_8_sssd_250k" in names
    if size == "logical":
        assert len(names) == 4
        assert dialog.format_widgets["cylinders_spin"].value() == 494
    assert dialog.format_params_group.isHidden()
    dialog.advanced_checkbox.setChecked(True)
    assert not dialog.format_params_group.isHidden()
    dialog.close()


def test_description_changes_cannot_move_profiles_between_sizes(monkeypatch):
    profiles = FilesystemRegistry.get_all_formats()
    name = "dec_rainbow_400k"
    profiles[name] = replace(profiles[name], description='8" misleading text')
    monkeypatch.setattr(FilesystemRegistry, "get_all_formats", lambda: profiles)
    dialog = CreateImageDialog()
    dialog.size_combo.setCurrentIndex(dialog.size_combo.findData("5.25"))
    assert dialog.format_combo.findData(name) >= 0
    dialog.size_combo.setCurrentIndex(dialog.size_combo.findData("8"))
    assert dialog.format_combo.findData(name) < 0
    dialog.close()
