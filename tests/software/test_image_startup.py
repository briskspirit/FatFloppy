"""Check the image argument passed by desktop file associations."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("font", ["bundled", "unavailable"])
def test_startup_opens_image_with_spaces(tmp_path, font):
    source = Path(__file__).resolve().parents[2]
    name = "Disk copy.ima"
    shutil.copyfile(
        source / "tests/resources/populated_read_test_360k.img", tmp_path / name
    )
    # Start a fresh QApplication and inspect the window immediately before
    # entering the event loop. Never touch the desktop user's saved settings.
    program = """
import os
from PyQt6 import QtCore
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtCore import QSettings
from PyQt6.QtWidgets import QApplication
QtCore.QSettings = lambda *_: QSettings("settings.ini", QSettings.Format.IniFormat)
from fatfloppy.gui.main_window import FileBrowserApp, run_gui
from fatfloppy import __version__

if os.environ["TEST_FONT"] == "unavailable":
    QFontDatabase.addApplicationFont = lambda *_: -1

def check(app):
    assert app.applicationVersion() == __version__
    assert not app.windowIcon().isNull()
    window = next(w for w in app.topLevelWidgets() if isinstance(w, FileBrowserApp))
    if os.environ["TEST_FONT"] == "unavailable":
        assert window.app_font.family() == QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
    else:
        assert window.app_font.family() == "JetBrains Mono"
    assert window.controller.read_file("/TEST.TXT")
    window.controller.close_disk()
    return 0

QApplication.exec = check
run_gui()
"""
    subprocess.run(
        [sys.executable, "-c", program, name],
        check=True,
        timeout=45,
        cwd=tmp_path,
        env={
            **os.environ,
            "TEST_FONT": font,
            "PYTHONPATH": str(source / "src"),
            "QT_QPA_PLATFORM": "offscreen",
        },
    )
