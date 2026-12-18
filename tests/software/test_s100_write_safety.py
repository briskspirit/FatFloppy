"""Safety properties shared by all three hard-sectored filesystem writers."""

from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController

from .test_northstar_cpm import _image

RESOURCES = Path(__file__).parents[1] / "resources"
NATIVE = {
    "ALTAIR": RESOURCES / "mits" / "synthetic_altair_mini.dsk",
    "NSDOS": RESOURCES / "northstar" / "synthetic_horizon.nsi",
}


@pytest.fixture(params=[*NATIVE, "CPM"])
def mounted(tmp_path, request):
    kind = request.param
    if kind == "CPM":
        path = tmp_path / "CPM.nsi"
        path.write_bytes(_image(0xB0)[0])
    else:
        sample = NATIVE[kind]
        path = tmp_path / sample.name
        path.write_bytes(sample.read_bytes())
    ctrl = DiskController()
    assert ctrl.open_disk(str(path))
    assert ctrl.filesystem.filesystem_type == kind
    assert not ctrl.write_block_reason
    try:
        yield ctrl, path
    finally:
        ctrl.close_disk()


@pytest.mark.parametrize("mounted", NATIVE, indirect=True)
def test_native_name_suggestions_and_case_distinct_saves(mounted):
    ctrl, _ = mounted
    fs = ctrl.filesystem
    expected = "A B,C" if fs.filesystem_type == "ALTAIR" else "A_B_C"
    assert fs.suggest_import_name("A B,C", set()) == expected
    assert fs.suggest_import_name("HELLO", set()) == "HELLO~1"
    assert fs.suggest_import_name("hello", set()) == "hello"
    assert fs.suggest_import_name("Long_file", {"Long_fil"}) == "Long_f~1"
    with pytest.raises(NotADirectoryError):
        fs.suggest_import_name("DIR", set(), is_dir=True)
    before = ctrl.read_file("/HELLO")
    assert ctrl.import_file("/", "hello", b"lower")
    assert ctrl.save_file_to_image("/hello", b"lower again")
    assert ctrl.read_file("/hello").startswith(b"lower again")
    assert ctrl.read_file("/HELLO") == before
    assert ctrl.delete_item_recursive("/hello")
    assert ctrl.read_file("/HELLO") == before


@pytest.mark.parametrize("failure", ["reopen", "bytes"])
def test_edited_image_must_reopen_unchanged_before_publication(
    mounted, monkeypatch, failure
):
    ctrl, path = mounted
    source = path.read_bytes()
    original_mount = ctrl.filesystem
    listing = ctrl.list_directory("/")
    open_disk = DiskController.open_disk
    attempts = []

    def failed_check(check, staged, *args, **kwargs):
        assert Path(staged).parent.name.startswith(".fatfloppy-save-")
        assert Path(staged).read_bytes() != source
        attempts.append(staged)
        if failure == "reopen":
            return False
        assert open_disk(check, staged, *args, **kwargs)
        check.driver.image_data = bytes(len(source))
        return True

    with monkeypatch.context() as patch:
        patch.setattr(DiskController, "open_disk", failed_check)
        with pytest.raises(OSError, match="reopen"):
            ctrl.write_file("/ADDED", b"new payload")
    assert len(attempts) == 1 and not Path(attempts[0]).parent.exists()
    assert path.read_bytes() == ctrl.driver.image_data == source
    assert ctrl.filesystem is original_mount
    assert ctrl.list_directory("/") == listing
    assert ctrl.import_file("/", "ADDED", b"retry")


def test_save_as_is_independent_and_concurrent_edits_are_rejected(mounted):
    ctrl, source = mounted
    original = source.read_bytes()
    copy = source.with_name("copy" + source.suffix)
    assert ctrl.export_disk(str(copy), ctrl.driver.driver_type)
    assert copy.read_bytes() == original
    other = DiskController()
    try:
        assert other.open_disk(str(copy))
        assert ctrl.write_file("/ADDED", b"first")
        saved = copy.read_bytes()
        assert saved != original
        with pytest.raises(OSError, match="changed"):
            other.import_file("/", "OTHER", b"second")
        assert copy.read_bytes() == saved
        assert source.read_bytes() == original
        assert other.open_disk(str(copy))
        assert other.read_file("/ADDED").startswith(b"first")
        assert other.delete_item_recursive("/ADDED")
    finally:
        other.close_disk()


def test_truncated_altair_transport_padding_cancels_save(tmp_path, monkeypatch):
    source = NATIVE["ALTAIR"].read_bytes() + bytes(range(80))
    path = tmp_path / "padded.dsk"
    path.write_bytes(source)
    ctrl = DiskController()
    assert ctrl.open_disk(str(path))
    open_disk = DiskController.open_disk

    def drop_padding(check, staged):
        temp = Path(staged)
        assert temp.parent.name.startswith(".fatfloppy-save-")
        data = temp.read_bytes()
        assert data.endswith(bytes(range(80)))
        temp.write_bytes(data[:-80])
        assert open_disk(check, staged)
        assert not check.write_block_reason
        return True

    try:
        monkeypatch.setattr(DiskController, "open_disk", drop_padding)
        with pytest.raises(OSError, match="reopen"):
            ctrl.import_file("/", "TRAILER", b"new file")
        assert path.read_bytes() == source
        assert ctrl.driver.image_bytes() == source
    finally:
        ctrl.close_disk()
