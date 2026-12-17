"""All release targets use the same dynamic plugin collection hook."""

import runpy
from pathlib import Path

import pytest

PROJECT = Path(__file__).resolve().parents[2]
HOOK = PROJECT / "packaging/hooks/hook-fatfloppy.core.py"


@pytest.mark.parametrize("platform", ["windows", "macos", "linux"])
def test_platform_discovers_shared_hook(platform):
    spec = PROJECT / "packaging" / platform / "FatFloppy.spec"

    class ReachedAnalysisError(Exception):
        pass

    def check_analysis(_entry, *, hookspath, hiddenimports, **_kwargs):
        assert str(HOOK.parent) in hookspath
        assert str(spec.parent / "hooks") in hookspath
        assert "fatfloppy.core" in hiddenimports
        raise ReachedAnalysisError

    with pytest.raises(ReachedAnalysisError):
        runpy.run_path(
            str(spec),
            init_globals={"SPECPATH": str(spec.parent), "Analysis": check_analysis},
        )


def test_shared_hook_collects_every_plugin_module():
    pytest.importorskip("PyInstaller.utils.hooks")
    imports = set(runpy.run_path(str(HOOK))["hiddenimports"])
    source = PROJECT / "src"
    for package in ("drivers", "filesystems"):
        for module in (source / "fatfloppy/core" / package).rglob("*.py"):
            if module.name == "__init__.py":
                module = module.parent
            assert ".".join(module.relative_to(source).with_suffix("").parts) in imports


def test_greaseweazle_hook_includes_disk_definition_resources():
    pytest.importorskip("PyInstaller.utils.hooks")
    hook = runpy.run_path(str(HOOK.with_name("hook-greaseweazle.py")))
    assert "greaseweazle.data" in hook["hiddenimports"]
    filenames = {Path(source).name for source, _ in hook["datas"]}
    assert {"diskdefs.cfg", "diskdefs_ibm.cfg"} <= filenames


def test_reference_images_cover_every_file_driver_and_filesystem(tmp_path):
    import json

    from fatfloppy.bundle_check import run_check

    checker = runpy.run_path(str(PROJECT / "packaging/check_bundle.py"))
    expected = checker["prepare"](tmp_path)
    drivers = {case[0] for case in expected["samples"].values()}
    filesystems = {case[1] for case in expected["samples"].values()}
    assert drivers == set(expected["inventory"]["drivers"]) - {"PHYSICAL"}
    assert filesystems == set(expected["inventory"]["filesystems"])
    assert run_check(tmp_path) == 0
    expected["frozen"] = False
    report = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert report == expected


def test_report_keeps_actionable_errors_for_windowed_apps(tmp_path):
    import json

    from fatfloppy.bundle_check import run_check

    (tmp_path / "samples.json").write_text('{"missing.img": "/NOTE.TXT"}')
    assert run_check(tmp_path) == 1
    report = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))
    assert "missing.img" in report["error"]
