# macOS Packaging

This directory contains everything needed to build FatFloppy for macOS.

## Files

- `FatFloppy.spec` - PyInstaller specification
- `build_macos.sh` - Build script that creates DMG
- `entitlements.plist` - macOS entitlements for USB access
- `qt.conf` - Qt plugin configuration
- `hooks/rthook_pyqt6.py` - Runtime settings for Qt plugin discovery

## Building

From the project root:

```bash
# Quick build
make dmg

# Or manually
packaging/macos/build_macos.sh
```

## Output

- `dist/FatFloppy.app` - Application bundle
- `dist/FatFloppy-{version}-macOS-{arch}.dmg` - Installer

The build preserves framework symlinks and verifies the staged app's
signature before creating the disk image. A local ad-hoc signature allows
integrity checks. Distribution signing and notarization are separate steps.

## Architecture

The build is architecture-specific (arm64 or x86_64). For both:
- Build on Apple Silicon Mac → arm64
- Build on Intel Mac → x86_64
- Use GitHub Actions → both automatically

## Qt dependencies

PyInstaller's standard Qt hooks collect the plugins and frameworks required
by QtCore, QtGui and QtWidgets. Some plugins use additional frameworks such
as QtSvg. Filtering the collected files by name can leave plugins without
their dependencies or break links inside signed frameworks.
