"""Exercise file actions on the physical branch using disposable images only."""

import os
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import QtCore
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication, QMessageBox

from fatfloppy.core.controller import DiskController
from fatfloppy.gui.main_window import FileBrowserApp


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch, request):
    def settings(*_args):
        return QSettings(str(tmp_path / "local.ini"), QSettings.Format.IniFormat)

    monkeypatch.setattr(QtCore, "QSettings", settings)
    monkeypatch.setattr("fatfloppy.gui.managers.settings_manager.QSettings", settings)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_args: warnings.append(_args))
    monkeypatch.setattr(QMessageBox, "critical", lambda *_args: warnings.append(_args))
    w = FileBrowserApp()
    w.controller = DiskController()
    assert w.controller.format_disk_media(
        getattr(request, "param", "ibm_5.25_160k"), file_path=str(tmp_path / "test.img")
    )
    monkeypatch.setattr(w.controller.driver, "driver_category", "physical")
    yield w, warnings
    w.editor_manager.text_editor_modified = False
    w.controller.close_disk()
    w.controller = None
    w.close()
    w.deleteLater()
    app.processEvents()


@pytest.mark.parametrize(
    "window,expected",
    [("ibm_5.25_160k", b"text\x1a"), ("cpm_8_sssd_250k", b"text")],
    indirect=["window"],
)
def test_preview_never_probes_the_drive_for_encoding(window, monkeypatch, expected):
    w, warnings = window
    fs = w.controller.filesystem
    probe = Mock(wraps=fs.get_display_info)
    monkeypatch.setattr(fs, "get_display_info", probe)

    assert w.editor_manager._text_payload(b"text\x1a") == expected
    w.editor_manager._display_in_viewers("/NOTE.TXT", "NOTE.TXT", b"text")
    assert w.text_viewer.toPlainText() == "text"
    probe.assert_not_called()
    assert not warnings
