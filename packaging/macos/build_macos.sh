#!/bin/bash
set -e

# Navigate to project root (script is in packaging/macos/)
cd "$(dirname "$0")/../.."

ARCH=$(uname -m)
VERSION=$(python3 -c "exec(open('src/fatfloppy/_version.py').read()); print(__version__)")
APP_NAME="FatFloppy"
DMG_NAME="${APP_NAME}-${VERSION}-macOS-${ARCH}"

echo "Building ${APP_NAME} ${VERSION} for ${ARCH}..."

echo "Cleaning previous builds..."
rm -rf build dist

echo "Running PyInstaller..."
python3 -m PyInstaller packaging/macos/FatFloppy.spec

if [ ! -d "dist/${APP_NAME}.app" ]; then
    echo "Error: ${APP_NAME}.app not found in dist/"
    exit 1
fi

echo "Creating DMG..."
mkdir -p dist/dmg

# Framework symlinks form part of the bundle signature. Verify the staged
# copy before putting it on the disk image.
ditto "dist/${APP_NAME}.app" "dist/dmg/${APP_NAME}.app"
codesign --verify --deep --strict "dist/dmg/${APP_NAME}.app"

ln -s /Applications dist/dmg/Applications

# Create DMG with symlinks preserved
hdiutil create -volname "${APP_NAME}" \
    -srcfolder dist/dmg \
    -ov -format UDZO \
    "dist/${DMG_NAME}.dmg"

rm -rf dist/dmg

DMG_SIZE=$(du -sh "dist/${DMG_NAME}.dmg" | cut -f1)
APP_SIZE=$(du -sh "dist/${APP_NAME}.app" | cut -f1)

echo ""
echo "=========================================="
echo "Build complete!"
echo "=========================================="
echo "DMG:          dist/${DMG_NAME}.dmg (${DMG_SIZE})"
echo "App bundle:   dist/${APP_NAME}.app (${APP_SIZE})"
echo "Architecture: ${ARCH}"
echo ""
if [ "$ARCH" = "arm64" ]; then
    echo "This build is for Apple Silicon Macs."
else
    echo "This build is for Intel Macs (x86_64)."
    echo "It will also run on Apple Silicon via Rosetta 2."
fi
echo ""
echo "For complete release, build both architectures:"
echo "  - Build arm64 on Apple Silicon Mac or GitHub Actions (macos-14)"
echo "  - Build x86_64 on Intel Mac or GitHub Actions (Rosetta on macos-14)"
echo "=========================================="
