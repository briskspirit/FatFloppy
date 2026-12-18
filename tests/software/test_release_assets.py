"""Require consistent release notes and every platform before handing off to gh."""

import hashlib
import runpy
from pathlib import Path

import pytest

PREPARE = runpy.run_path(
    str(Path(__file__).parents[2] / "packaging/prepare_release.py")
)["prepare"]


@pytest.fixture
def release(tmp_path):
    version = tmp_path / "src/fatfloppy/_version.py"
    version.parent.mkdir(parents=True)
    version.write_text('__version__ = "1.2.3"')
    (tmp_path / "CHANGELOG.md").write_text(
        "## [Unreleased]\n\n## [1.2.3] - 2026-01-01\n\n### Added\n\n- Feature\n\n## [1.2.2]\n"
    )
    artifacts = tmp_path / "release"
    artifacts.mkdir()
    for suffix in (
        "Windows-Portable.zip",
        "Windows-Setup.exe",
        "x86_64.AppImage",
        "macOS-arm64.dmg",
        "macOS-x86_64.dmg",
    ):
        (artifacts / f"FatFloppy-1.2.3-{suffix}").write_bytes(suffix.encode())
    return artifacts


def test_draft_notes_and_checksums(release):
    paths = sorted(release.iterdir(), key=lambda path: path.name)
    assert PREPARE("v1.2.3", release, release.parent) == "### Added\n\n- Feature"
    assert (release / "SHA256SUMS").read_text().splitlines() == [
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}"
        for path in paths
    ]


@pytest.mark.parametrize("problem", ["missing", "empty", "extra", "tag", "notes"])
def test_invalid_release_fails_before_drafting(release, problem):
    asset = next(release.iterdir())
    if problem == "missing":
        asset.unlink()
    elif problem == "empty":
        asset.write_bytes(b"")
    elif problem == "extra":
        (release / "unexpected").touch()
    elif problem == "notes":
        (release.parent / "CHANGELOG.md").write_text("## [Unreleased]\n")
    with pytest.raises(ValueError):
        PREPARE("v1.2.4" if problem == "tag" else "v1.2.3", release, release.parent)
    assert not (release / "SHA256SUMS").exists()


def test_installer_fallback_and_changelog_match_package():
    from fatfloppy import __version__

    root = Path(__file__).resolve().parents[2]
    installer = (root / "packaging/windows/installer.iss").read_text(encoding="utf-8")
    assert f'#define MyAppVersion "{__version__}"' in installer
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert changelog.count(f"\n## [{__version__}] - ") == 1
