"""Isolated disk browser with two sides and a disposable settings file."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtWidgets import QApplication

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.main_window import FileBrowserApp


@pytest.fixture(name="sector_window")
def make_sector_window(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    settings = QtCore.QSettings(
        str(tmp_path / "prefs.ini"), QtCore.QSettings.Format.IniFormat
    )
    settings.setFallbacksEnabled(False)
    monkeypatch.setattr(QtCore, "QSettings", lambda *_: settings)
    monkeypatch.setattr(
        "fatfloppy.gui.managers.settings_manager.QSettings", lambda *_: settings
    )
    window = FileBrowserApp()
    c = window.controller = DiskController()
    assert c.format_disk_media("ibm_5.25_360k", file_path=str(tmp_path / "work.img"))
    assert c.write_file("/FIRST.TXT", b"Text on the disk.\n")
    assert c.write_file("/SECOND.BIN", b"A" * 511 + b"sample" + bytes(512))
    c.flush()
    window._on_disk_opened(str(tmp_path / "work.img"))
    window.show()
    app.processEvents()
    window.draw_disk_map()
    yield window
    window.editor_manager.text_editor_modified = False
    window.close()
    window.deleteLater()
    app.processEvents()
