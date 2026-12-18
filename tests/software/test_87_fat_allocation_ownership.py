"""FAT mutation must prove complete, exclusive ownership before changing bytes."""

import shutil
import struct
from pathlib import Path

import pytest

from fatfloppy.core.controller import DiskController

PROFILE = "ibm_5.25_160k"


class RawFAT:
    """Independent BPB/directory/FAT12 byte editor for generated test images."""

    def __init__(self, data):
        self.data = data
        self.bps = struct.unpack_from("<H", data, 11)[0]
        self.cluster_size = data[13] * self.bps
        self.fat = struct.unpack_from("<H", data, 14)[0] * self.bps
        self.fat_size = struct.unpack_from("<H", data, 22)[0] * self.bps
        self.fat_count = data[16]
        self.root = self.fat + self.fat_count * self.fat_size
        self.root_size = struct.unpack_from("<H", data, 17)[0] * 32
        self.data_start = self.root + self.root_size

    def cluster_offset(self, cluster):
        return self.data_start + (cluster - 2) * self.cluster_size

    def entry(self, name, directory=0):
        start = self.cluster_offset(directory) if directory else self.root
        length = self.cluster_size if directory else self.root_size
        base, _, ext = name.partition(".")
        encoded = base.encode().ljust(8) + ext.encode().ljust(3)
        return next(
            offset
            for offset in range(start, start + length, 32)
            if self.data[offset : offset + 11] == encoded
        )

    def starting_cluster(self, entry):
        return struct.unpack_from("<H", self.data, entry + 26)[0]

    def set_start(self, entry, cluster):
        struct.pack_into("<H", self.data, entry + 26, cluster)

    def set_fat(self, cluster, value):
        for index in range(self.fat_count):
            offset = self.fat + index * self.fat_size + cluster * 3 // 2
            packed = struct.unpack_from("<H", self.data, offset)[0]
            packed = (
                (packed & 0x000F) | (value << 4)
                if cluster & 1
                else (packed & 0xF000) | value
            )
            struct.pack_into("<H", self.data, offset, packed)


@pytest.fixture
def make_image(tmp_path):
    controllers = []

    def make(patch=None, nested=False):
        image = tmp_path / f"disk-{len(controllers)}.img"
        controller = DiskController()
        assert controller.format_disk_media(PROFILE, file_path=str(image))
        for name, value in (
            ("ALPHA.BIN", b"A"),
            ("BETA.BIN", b"B"),
            ("KEEP.BIN", b"K"),
        ):
            assert controller.write_file("/" + name, value * 768)
        if nested:
            assert controller.create_directory("/TREE")
            assert controller.write_file("/TREE/FIRST.BIN", b"F" * 512)
            assert controller.create_directory("/TREE/DEEP")
            assert controller.write_file("/TREE/DEEP/LAST.BIN", b"L" * 512)
        controller.close_disk()
        if patch:
            data = bytearray(image.read_bytes())
            patch(RawFAT(data))
            image.write_bytes(data)
        assert controller.open_disk(str(image), format_info={"format_name": PROFILE})
        assert controller.filesystem is not None
        controllers.append(controller)
        return controller, image

    yield make
    for controller in controllers:
        controller.close_disk()


def apply_operation(controller, operation):
    fs = controller.filesystem
    if operation == "replace":
        fs.write_file("/ALPHA.BIN", b"X" * 768)
    elif operation == "create":
        fs.write_file("/NEW.BIN", b"X" * 512)
    elif operation == "delete":
        fs.delete("/ALPHA.BIN")
    else:
        fs.create_directory("/NEWDIR")


def assert_rejected_unchanged(controller, image, monkeypatch, operation):
    before = image.read_bytes()
    calls = []
    write = controller.disk.write_sector

    def recorded(*args):
        calls.append(args)
        return write(*args)

    monkeypatch.setattr(controller.disk, "write_sector", recorded)
    with pytest.raises(OSError):
        apply_operation(controller, operation)
    assert calls == [], "validation must finish before the first sector write"
    assert image.read_bytes() == before
    assert not controller.driver.dirty


@pytest.mark.parametrize("operation", ["replace", "create", "delete", "mkdir"])
@pytest.mark.parametrize("shared", ["first", "tail"])
def test_shared_file_clusters_block_every_allocator(
    make_image, monkeypatch, operation, shared
):
    def damage(raw):
        alpha = raw.starting_cluster(raw.entry("ALPHA.BIN"))
        beta = raw.starting_cluster(raw.entry("BETA.BIN"))
        if shared == "first":
            raw.set_start(raw.entry("BETA.BIN"), alpha)
        else:
            raw.set_fat(beta, alpha + 1)

    controller, image = make_image(damage)
    beta_before = controller.read_file("/BETA.BIN")
    assert beta_before.endswith(b"A" * 256)
    assert_rejected_unchanged(controller, image, monkeypatch, operation)
    assert controller.read_file("/BETA.BIN") == beta_before
    assert controller.read_file("/KEEP.BIN") == b"K" * 768


def test_staged_replacement_preserves_other_recoverable_owner(make_image):
    def damage(raw):
        raw.set_start(
            raw.entry("BETA.BIN"), raw.starting_cluster(raw.entry("ALPHA.BIN"))
        )

    controller, image = make_image(damage)
    before = image.read_bytes()
    with pytest.raises(OSError):
        controller.save_file_to_image("/ALPHA.BIN", b"X" * 768)
    assert image.read_bytes() == before
    assert (
        controller.read_file("/ALPHA.BIN")
        == controller.read_file("/BETA.BIN")
        == b"A" * 768
    )


@pytest.mark.parametrize(
    "kind", ["loop", "free", "bad", "reserved", "outside", "short", "zero-start"]
)
def test_damaged_owned_chain_blocks_mutation_without_disabling_recovery(
    make_image, monkeypatch, kind
):
    def damage(raw):
        entry = raw.entry("BETA.BIN")
        first = raw.starting_cluster(entry)
        if kind == "zero-start":
            raw.set_start(entry, 0)
        else:
            raw.set_fat(
                first,
                {
                    "loop": first,
                    "free": 0,
                    "bad": 0xFF7,
                    "reserved": 0xFF0,
                    "outside": 0xF00,
                    "short": 0xFFF,
                }[kind],
            )

    controller, image = make_image(damage)
    assert controller.read_file("/KEEP.BIN") == b"K" * 768
    assert_rejected_unchanged(controller, image, monkeypatch, "create")
    assert controller.read_file("/KEEP.BIN") == b"K" * 768


@pytest.mark.parametrize(
    "kind",
    ["directory-alias", "ancestor-loop", "file-directory", "nested-file", "bad-dot"],
)
def test_directory_ownership_and_aliases_are_checked_before_recursive_delete(
    make_image, monkeypatch, kind
):
    def damage(raw):
        tree = raw.starting_cluster(raw.entry("TREE"))
        deep_entry = raw.entry("DEEP", tree)
        deep = raw.starting_cluster(deep_entry)
        if kind == "directory-alias":
            # A second root name owns TREE's live directory chain.
            beta = raw.entry("BETA.BIN")
            raw.set_start(beta, tree)
            raw.data[beta + 11] = 0x10
            struct.pack_into("<I", raw.data, beta + 28, 0)
        elif kind == "ancestor-loop":
            raw.set_start(deep_entry, tree)
        elif kind == "file-directory":
            raw.set_start(raw.entry("BETA.BIN"), tree)
            struct.pack_into("<I", raw.data, raw.entry("BETA.BIN") + 28, 512)
        elif kind == "nested-file":
            raw.set_start(
                raw.entry("LAST.BIN", deep),
                raw.starting_cluster(raw.entry("ALPHA.BIN")),
            )
        else:
            # A dot alias may only refer to this directory, not another owner.
            raw.set_start(raw.cluster_offset(deep), tree)

    controller, image = make_image(damage, nested=True)
    before = image.read_bytes()
    calls = []
    monkeypatch.setattr(
        controller.disk, "write_sector", lambda *args: calls.append(args)
    )
    assert controller.filesystem.delete_recursive("/TREE") is False
    assert calls == []
    assert image.read_bytes() == before
    assert not controller.driver.dirty


@pytest.mark.parametrize("location", ["fat", "mirror", "root", "nested"])
@pytest.mark.parametrize("failure", ["exception", "short"])
def test_incomplete_ownership_read_prevents_all_writes(
    make_image, monkeypatch, location, failure
):
    controller, image = make_image(nested=True)
    raw = RawFAT(image.read_bytes())
    tree = raw.starting_cluster(raw.entry("TREE"))
    deep = raw.starting_cluster(raw.entry("DEEP", tree))
    offset = {
        "fat": raw.fat,
        "mirror": raw.fat + raw.fat_size,
        "root": raw.root + raw.bps,
        "nested": raw.cluster_offset(deep),
    }[location]
    target = controller.disk.physical_format.lba_to_chs(offset // raw.bps)
    read = controller.disk.read_sector

    def failed(c, h, s):
        if (c, h, s) == target:
            if failure == "exception":
                raise OSError("simulated unreadable ownership metadata")
            return b""
        return read(c, h, s)

    # Prime cached FAT before injecting a failure: mutation must refresh it.
    controller.read_file("/KEEP.BIN")
    monkeypatch.setattr(controller.disk, "read_sector", failed)
    assert_rejected_unchanged(controller, image, monkeypatch, "create")


def test_healthy_nested_dot_aliases_empty_files_and_orphan_allocation_are_allowed(
    make_image,
):
    def allocated_orphan(raw):
        raw.set_fat(100, 0xFFF)

    controller, image = make_image(allocated_orphan, nested=True)
    assert controller.write_file("/TREE/EMPTY.BIN", b"")
    assert controller.write_file("/TREE/DEEP/LAST.BIN", b"replacement")
    assert controller.delete_item_recursive("/TREE")
    assert controller.write_file("/NEW.BIN", b"after delete")
    assert controller.read_file("/KEEP.BIN") == b"K" * 768
    controller.close_disk()
    assert controller.open_disk(str(image))
    assert {entry["name"] for entry in controller.list_directory("/")} == {
        "ALPHA.BIN",
        "BETA.BIN",
        "KEEP.BIN",
        "NEW.BIN",
    }
    assert controller.read_file("/NEW.BIN") == b"after delete"


@pytest.mark.parametrize(
    "relative",
    ["nobpb_fat12/pcdos100_160k.img", "dec_rainbow/msdos205_rainbow_400k.imd"],
)
def test_legacy_layout_replacement_preserves_every_other_file(tmp_path, relative):
    source = Path(__file__).parents[1] / "resources" / relative
    image = tmp_path / source.name
    shutil.copyfile(source, image)
    controller = DiskController()
    try:
        assert controller.open_disk(str(image))
        before = {
            item["name"]: controller.read_file("/" + item["name"])
            for item in controller.list_directory("/")
            if not item["is_dir"]
        }
        target = "COMMAND.COM"
        assert controller.save_file_to_image("/" + target, b"replacement")
        controller.close_disk()
        assert controller.open_disk(str(image))
        after = {
            item["name"]: controller.read_file("/" + item["name"])
            for item in controller.list_directory("/")
            if not item["is_dir"]
        }
        assert after == {**before, target: b"replacement"}
    finally:
        controller.close_disk()


def test_hidden_invalid_name_still_owns_its_clusters(make_image, monkeypatch):
    def damage(raw):
        beta = raw.entry("BETA.BIN")
        raw.set_start(beta, raw.starting_cluster(raw.entry("ALPHA.BIN")))
        raw.data[beta] = ord(":")

    controller, image = make_image(damage)
    assert {item["name"] for item in controller.list_directory("/")} == {
        "ALPHA.BIN",
        "KEEP.BIN",
    }
    assert_rejected_unchanged(controller, image, monkeypatch, "replace")


def test_healthy_volume_lfn_and_deleted_records_are_not_extra_owners(make_image):
    def metadata(raw):
        empty = raw.root + 3 * 32
        volume = bytearray(32)
        volume[:11] = b"TEST VOLUME"
        volume[11] = 8
        raw.data[empty : empty + 32] = volume
        lfn = bytearray(32)
        lfn[0] = 0x41
        lfn[11] = 0x0F
        raw.data[empty + 32 : empty + 64] = lfn
        deleted = bytearray(raw.data[raw.root : raw.root + 32])
        deleted[0] = 0xE5
        raw.data[empty + 64 : empty + 96] = deleted

    controller, _image = make_image(metadata)
    assert controller.write_file("/ALPHA.BIN", b"replacement")
    assert controller.read_file("/BETA.BIN") == b"B" * 768
    assert controller.read_file("/KEEP.BIN") == b"K" * 768


@pytest.mark.parametrize("operation", ["replace", "create", "delete", "mkdir"])
@pytest.mark.parametrize("copy", [0, 1])
def test_conflicting_fat_copies_block_allocation(
    make_image, monkeypatch, operation, copy
):
    def conflict(raw):
        # Stale but internally valid FAT points ALPHA.BIN at a different tail,
        # so one copy marks the other copy's live cluster as available.
        assert raw.fat_count == 2
        start = raw.starting_cluster(raw.entry("ALPHA.BIN"))
        backup = raw.fat + (1 - copy) * raw.fat_size
        saved = raw.data[backup : backup + raw.fat_size]
        raw.set_fat(start, 100)
        raw.set_fat(start + 1, 0)
        raw.set_fat(100, 0xFFF)
        raw.data[backup : backup + raw.fat_size] = saved

    controller, image = make_image(conflict)
    assert controller.read_file("/KEEP.BIN") == b"K" * 768
    assert_rejected_unchanged(controller, image, monkeypatch, operation)


@pytest.mark.parametrize("meaningful", [True, False])
def test_compare_fat_copies_through_last_used_nibble(
    make_image, monkeypatch, meaningful
):
    def change_last_byte(raw):
        clusters = (len(raw.data) - raw.data_start) // raw.cluster_size
        entries = clusters + 2
        assert entries % 2
        raw.data[raw.fat + raw.fat_size + entries * 3 // 2] ^= 1 if meaningful else 0x10

    controller, image = make_image(change_last_byte)
    if meaningful:
        assert_rejected_unchanged(controller, image, monkeypatch, "create")
    else:
        assert controller.write_file("/NEW.BIN", b"new data")


def test_hidden_live_child_prevents_directory_deletion_before_any_change(
    make_image, monkeypatch
):
    def hidden_name(raw):
        tree = raw.starting_cluster(raw.entry("TREE"))
        deep = raw.starting_cluster(raw.entry("DEEP", tree))
        raw.data[raw.entry("LAST.BIN", deep)] = ord("+")

    controller, image = make_image(hidden_name, nested=True)
    assert controller.list_directory("/TREE/DEEP") == []
    before = image.read_bytes()
    writes = []
    with monkeypatch.context() as context:
        context.setattr(
            controller.disk, "write_sector", lambda *args: writes.append(args)
        )
        with pytest.raises(OSError, match="unlisted entry"):
            controller.filesystem.delete("/TREE/DEEP")
        assert controller.filesystem.delete_recursive("/TREE") is False
    assert writes == []
    assert image.read_bytes() == before
    assert controller.read_file("/TREE/FIRST.BIN") == b"F" * 512
    # A damaged name in a different directory must not disable healthy paths.
    assert controller.create_directory("/OTHER")
    assert controller.delete_item("/OTHER")


@pytest.mark.parametrize("target", ["/", "/TREE/.", r"\TREE\DEEP\..", "/TREE/DEEP/./"])
def test_root_and_dot_aliases_cannot_be_deletion_targets(
    make_image, monkeypatch, target
):
    controller, image = make_image(nested=True)
    before = image.read_bytes()
    writes = []
    monkeypatch.setattr(
        controller.disk, "write_sector", lambda *args: writes.append(args)
    )
    with pytest.raises(ValueError, match="Cannot delete"):
        controller.filesystem.delete(target)
    assert controller.filesystem.delete_recursive(target) is False
    assert writes == []
    assert image.read_bytes() == before
    assert controller.read_file("/TREE/DEEP/LAST.BIN") == b"L" * 512
