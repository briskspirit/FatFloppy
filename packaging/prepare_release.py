"""Validate the complete release set before creating a single GitHub draft."""

import hashlib
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def prepare(tag: str, artifacts: Path, root: Path = ROOT) -> str:
    version = runpy.run_path(str(root / "src/fatfloppy/_version.py"))["__version__"]
    if tag != f"v{version}":
        raise ValueError(f"Tag {tag} does not match FatFloppy {version}")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    sections = changelog.split("\n## ")
    notes = [
        section.partition("\n")[2].strip()
        for section in sections
        if section.startswith(f"[{version}] - ")
    ]
    if len(notes) != 1 or not notes[0]:
        raise ValueError(f"Expected one changelog entry for {version}")
    filenames = {
        f"FatFloppy-{version}-{suffix}"
        for suffix in (
            "Windows-Setup.exe",
            "Windows-Portable.zip",
            "macOS-arm64.dmg",
            "macOS-x86_64.dmg",
            "x86_64.AppImage",
        )
    }
    actual = {path.name for path in artifacts.iterdir()}
    if actual != filenames:
        raise ValueError(
            f"Unexpected or missing artifacts: {sorted(actual ^ filenames)}"
        )
    sums = []
    for name in sorted(filenames):
        path = artifacts / name
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Invalid artifact: {name}")
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        sums.append(f"{digest.hexdigest()}  {name}\n")
    (artifacts / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    return notes[0]


if __name__ == "__main__":
    print(prepare(sys.argv[1], Path(sys.argv[2])))
