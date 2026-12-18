"""Navigate between browser rows and the byte ranges of the mounted image."""

from typing import Optional

from PyQt6.QtCore import QItemSelectionModel
from PyQt6.QtWidgets import QMenu

from fatfloppy.core.ownership import Entry, FileSpan, OwnershipIndex

from .managers.file_manager import _node_source_path


def browser_entries(root):
    """Take a snapshot without rescanning the medium or splitting opaque names."""
    if root is None:
        return
    stack = [("/", root)]
    while stack:
        directory, parent = stack.pop()
        for node in parent.children:
            entry = Entry(
                _node_source_path(directory, node),
                node.name,
                directory,
                node.is_dir,
                node.size,
            )
            yield entry
            if node.is_dir:
                stack.append((entry.display_path, node))


def _range_label(span: FileSpan) -> str:
    position = span.role
    if span.file_offset is not None:
        position = (
            f"file 0x{span.file_offset:X}–0x{span.file_offset + span.length - 1:X}"
        )
    return f"{position} · sector 0x{span.sector_offset:X}–0x{span.sector_offset + span.length - 1:X}"


def _owner_caption(owners, entry, offset):
    if offset is not None:
        # A disk search can land on a header, slack or unmapped framing bytes.
        matches = {}
        for owner, spans in owners.items():
            if entry is not None and owner != entry:
                continue
            for span in spans:
                if span.sector_offset <= offset < span.sector_offset + span.length:
                    matches.setdefault(owner, []).append(span)
        if not matches:
            return f"No file mapped at sector offset 0x{offset:X}"
        owners = matches
    if len(owners) > 1:
        return f"{len(owners)} entries share this sector"
    owner, spans = next(iter(owners.items()))
    ranges = [span for span in spans if span.role == "data"] or spans
    # Keep the dock usable even for a sector with many small fragments.
    text = "\n".join(_range_label(span) for span in ranges[:2])
    if len(ranges) > 2:
        text += f" (+{len(ranges) - 2} more)"
    return f"{owner.display_path} · {text}"


class FileLocations:
    def __init__(self, window):
        self.window = window
        self.index: Optional[OwnershipIndex] = None

    def reset(self):
        self.index = None

    def lookup(self, *, explicit=False):
        if self.index is not None:
            return self.index
        controller = self.window.controller
        if not controller or not controller.filesystem:
            return None
        physical = controller.driver.driver_category == "physical"
        if physical and not explicit:
            return None
        entries = list(browser_entries(self.window.root_node))
        fs = controller.filesystem
        if physical:
            self.window._run_threaded_operation(
                lambda: OwnershipIndex(fs, entries),
                "Locating files",
                on_success=self._remember,
            )
        else:
            self.index = OwnershipIndex(fs, entries)
        return self.index

    def _remember(self, index):
        self.index = index

    def show_entry(self, entry: Entry) -> bool:
        """Use normal selection signals, including pending edit decisions."""
        w = self.window
        if w.current_path != entry.directory and not w._navigate_to_path(
            entry.directory
        ):
            return False
        if w._selected_file_paths != {entry.path}:
            for row in range(w.file_list.topLevelItemCount()):
                item = w.file_list.topLevelItem(row)
                if _node_source_path(w.current_path, item.node) == entry.path:
                    w.file_list.setCurrentItem(
                        item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
                    )
                    break
        # Saving while switching rows can rebuild the tree and delete item.
        if w._selected_file_paths != {entry.path}:
            return False
        w.file_list_dock.show()
        w.file_list_dock.raise_()
        w.file_list.scrollToItem(w.file_list.currentItem())
        w.file_list.setFocus()
        return True

    def show_on_disk(self, path):
        index = self.lookup(explicit=True)
        if index is None:
            return
        spans = index.spans_for(path)
        if not spans:
            self.window.statusBar().showMessage(
                index.errors.get(path, "No sectors mapped for this entry."), 5000
            )
            return
        target = next((s for s in spans if s.role == "data"), spans[0])
        self.reveal_range(
            target.lba, target.sector_offset, target.length, index.entries[path]
        )

    def reveal_range(self, lba, offset, length, entry, *, match_length=None):
        """Refresh the caption even for successive hits in a cached sector."""
        sectors = self.window.sectors
        sectors.inspect(lba)
        inspector = sectors.inspector
        sector = inspector.sector
        if sector is None or sector.info.lba != lba:
            return
        self.describe(inspector, lba, offset=offset, entry=entry)
        if sector.data is None:
            return
        inspector.highlight(offset, length)
        count = f"{length:,} byte" + ("" if length == 1 else "s")
        if match_length and match_length > length:
            count = f"{length:,} of {match_length:,} bytes"
        self.window.statusBar().showMessage(
            f"LBA {lba} · {count} highlighted at 0x{offset:X} · {sector.info.status}"
        )

    def owners(self, lba):
        # Keep one navigation action per entry but retain all its byte ranges.
        owners = {}
        index = self.lookup()
        if index:
            for entry, span in index.owners(lba):
                owners.setdefault(entry, []).append(span)
        return owners

    def add_actions(self, menu, lba):
        for entry in self.owners(lba):
            label = entry.display_path.replace("&", "&&")
            menu.addAction(
                f"Show {label} in Files",
                lambda _checked=False, target=entry: self.show_entry(target),
            )

    def show_owners(self):
        inspector = self.window.sectors.inspector
        if inspector.sector is None or self.lookup(explicit=True) is None:
            return
        lba = inspector.sector.info.lba
        owners = self.owners(lba)
        if not owners:
            self.window.statusBar().showMessage("No file mapped to this sector.", 5000)
        elif len(owners) == 1:
            self.show_entry(next(iter(owners)))
        else:
            menu = QMenu(inspector)
            self.add_actions(menu, lba)
            menu.exec(inspector.mapToGlobal(inspector.rect().center()))
            menu.deleteLater()

    def describe(self, inspector, lba, *, offset=None, entry=None):
        description = self.window.disk_map.view.sector_description(lba)
        if description:
            inspector.location.setText(description)
            inspector.location.show()
        index = self.lookup()
        if not index:
            if self.window.controller.filesystem:
                inspector.owner.setText("Find File")
                inspector.owner.setVisible(True)
            return
        owners = self.owners(lba)
        if not owners:
            return
        details = []
        for owner, spans in owners.items():
            details.append(owner.display_path)
            details.extend(f"  {_range_label(span)}" for span in spans)
        inspector.owner.setText("Show File" if len(owners) == 1 else "Show Files…")
        inspector.owner.setVisible(True)
        inspector.location.setText(_owner_caption(owners, entry, offset))
        inspector.location.setToolTip("\n".join(details))
        inspector.location.show()
