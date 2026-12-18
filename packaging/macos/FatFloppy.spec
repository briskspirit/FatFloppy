# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for FatFloppy macOS application.
Uses onedir mode with proper code signing for macOS compatibility.
"""

import sys
from pathlib import Path

# Get project root (spec is in packaging/macos/, project root is ../..)
project_root = Path(SPECPATH).parent.parent
version_file = project_root / "src" / "fatfloppy" / "_version.py"

# Read version
version_dict = {}
with open(version_file) as f:
    exec(f.read(), version_dict)
VERSION = version_dict["__version__"]

# Path to icon
icon_path = str(project_root / "assets" / "icons" / "fatfloppy_icon.icns")

a = Analysis(
    [str(project_root / 'src' / 'fatfloppy' / 'main.py')],
    pathex=[str(project_root / "src")],
    binaries=[],
    datas=[
        (str(project_root / "assets" / "icons" / "fatfloppy_icon.icns"), "assets/icons"),
        (str(project_root / "src" / "fatfloppy" / "assets" / "icons" / "fatfloppy_icon.png"), "fatfloppy/assets/icons"),
        (str(project_root / "src" / "fatfloppy" / "assets" / "fonts" / "JetBrainsMono-Regular.ttf"), "fatfloppy/assets/fonts"),
        (str(Path(SPECPATH) / "qt.conf"), "."),
    ],
    hiddenimports=[
        # PyQt6 modules
        'PyQt6.QtCore',
        'PyQt6.QtGui',
        'PyQt6.QtWidgets',
        # External dependencies
        'greaseweazle',
        # FatFloppy core modules
        'fatfloppy.core',
        'fatfloppy.gui',
        # Plugin discovery system
        'fatfloppy.core.plugin_scanner',
        'fatfloppy.core.driver_factory',
        'fatfloppy.core.filesystem_registry',
        'fatfloppy.core.detector_registry',
        'fatfloppy.core.format_detection',
    ],
    hookspath=[
        str(project_root / "packaging" / "hooks"),
        str(Path(SPECPATH) / "hooks"),
    ],
    hooksconfig={},
    runtime_hooks=[str(Path(SPECPATH) / "hooks" / "rthook_pyqt6.py")],
    excludes=[
        # Standard exclusions
        'tkinter',
        'matplotlib',
        'numpy',
        'scipy',
        'pandas',
        # PyQt6 modules we don't use
        'PyQt6.QtBluetooth',
        'PyQt6.QtDBus',
        'PyQt6.QtDesigner',
        'PyQt6.QtHelp',
        'PyQt6.QtLocation',
        'PyQt6.QtMultimedia',
        'PyQt6.QtMultimediaWidgets',
        'PyQt6.QtNetwork',
        'PyQt6.QtNetworkAuth',
        'PyQt6.QtNfc',
        'PyQt6.QtOpenGL',
        'PyQt6.QtOpenGLWidgets',
        'PyQt6.QtPdf',
        'PyQt6.QtPdfWidgets',
        'PyQt6.QtPositioning',
        'PyQt6.QtPrintSupport',
        'PyQt6.QtQml',
        'PyQt6.QtQuick',
        'PyQt6.QtQuick3D',
        'PyQt6.QtQuickWidgets',
        'PyQt6.QtRemoteObjects',
        'PyQt6.QtSensors',
        'PyQt6.QtSerialPort',
        'PyQt6.QtSql',
        'PyQt6.QtSvg',
        'PyQt6.QtSvgWidgets',
        'PyQt6.QtTest',
        'PyQt6.QtTextToSpeech',
        'PyQt6.QtWebChannel',
        'PyQt6.QtWebEngineCore',
        'PyQt6.QtWebEngineQuick',
        'PyQt6.QtWebEngineWidgets',
        'PyQt6.QtWebSockets',
        'PyQt6.QtXml',
    ],
    noarchive=False,
    optimize=1,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,  # onedir mode - binaries separate
    name='FatFloppy',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=str(Path(SPECPATH) / 'entitlements.plist'),
    icon=icon_path,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='FatFloppy',
)

# Inspect the collected, architecture-specific binaries. Universal wheels
# can have different deployment targets in their arm64 and x86_64 slices.
from PyInstaller.utils.osx import macosx_version_min

bundle_root = Path(coll.name)
frameworks = bundle_root / (coll.contents_directory or "")
minimum_os = max(
    macosx_version_min(str((bundle_root if kind == "EXECUTABLE" else frameworks) / name))
    for name, _, kind in coll.toc
    if kind in {"EXECUTABLE", "BINARY", "EXTENSION"}
)

app = BUNDLE(
    coll,
    name='FatFloppy.app',
    icon=icon_path,
    bundle_identifier='com.fatfloppy.app',
    version=VERSION,
    info_plist={
        'CFBundleName': 'FatFloppy',
        'CFBundleDisplayName': 'FatFloppy',
        'CFBundleIdentifier': 'com.fatfloppy.app',
        'CFBundleVersion': VERSION,
        'CFBundleShortVersionString': VERSION,
        'CFBundlePackageType': 'APPL',
        'CFBundleSignature': '????',
        'NSHighResolutionCapable': True,
        'LSMinimumSystemVersion': '.'.join(map(str, minimum_os)),
        'NSPrincipalClass': 'NSApplication',
        'NSHumanReadableCopyright': 'Released into the public domain (Unlicense).',
        'LSApplicationCategoryType': 'public.app-category.utilities',
        'NSRequiresAquaSystemAppearance': False,
        'LSUIElement': False,
    },
)
