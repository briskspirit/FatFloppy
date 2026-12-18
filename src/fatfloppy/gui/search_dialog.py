"""Modeless Find window. Workers receive snapshots, never Qt widgets."""

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from fatfloppy.core.filesystems.cbm_fs import petscii_to_unicode
from fatfloppy.core.ownership import OwnershipIndex
from fatfloppy.core.search import search_contents, search_disk, search_names
from fatfloppy.core.search_pattern import compile_pattern

from .file_locations import browser_entries

NAMES, CONTENTS, DISK = "File names", "File contents", "Disk bytes"
IMAGE_SEARCH_DELAY_MS = 150


def _count(value: int, unit: str) -> str:
    return f"{value:,} {unit}" + ("" if value == 1 else "s")


class SearchDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.browser = window
        self.setWindowTitle("Find on Disk")
        self.resize(720, 400)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(6)
        self.controls = QHBoxLayout()
        self.controls.setSpacing(4)
        self.scope = QComboBox()
        self.scope.setAccessibleName("Search in")
        self.scope.addItems([NAMES, CONTENTS, DISK])
        self.query = QLineEdit()
        self.query.setAccessibleName("Find")
        self.query.setClearButtonEnabled(True)
        self.encoding = QComboBox()
        self.encoding.setAccessibleName("Pattern encoding")
        self.encoding.addItems(["ASCII", "Hex", "CP437", "PETSCII"])
        self.case = QCheckBox("Match case")
        self.find = QPushButton("Find")
        self.find.setDefault(True)
        self.options = QHBoxLayout()
        for widget in (self.scope, self.encoding, self.case):
            self.options.addWidget(widget)
        self.pattern = QHBoxLayout()
        self.pattern.addWidget(self.query, 1)
        self.pattern.addWidget(self.find)
        self.controls.addLayout(self.options)
        self.controls.addLayout(self.pattern, 1)
        layout.addLayout(self.controls)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.results = QTreeWidget()
        self.results.setAccessibleName("Search results")
        self.results.setHeaderLabels(["Location", "File offset", "Sector", "Bytes"])
        self.results.setUniformRowHeights(True)
        self.results.setExpandsOnDoubleClick(False)
        self._location_width = 230
        self.results.setColumnWidth(0, self._location_width)
        for column in (1, 2):
            self.results.header().setSectionResizeMode(
                column, QHeaderView.ResizeMode.ResizeToContents
            )
        layout.addWidget(self.results)
        footer = QHBoxLayout()
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.reveal = QPushButton("Go to Result")
        self.reveal.setAutoDefault(False)
        footer.addWidget(self.reveal)
        layout.addLayout(footer)
        self.action = window.view_menu.addAction("Find…")
        self.action.setShortcut(QKeySequence.StandardKey.Find)
        self.action.triggered.connect(self.open_find)
        window.toolbar.insertAction(window.view_action, self.action)
        self.forward = window.view_menu.addAction("Find Next")
        self.backward = window.view_menu.addAction("Find Previous")
        self.forward.setShortcut("Ctrl+G")
        self.backward.setShortcut("Ctrl+Shift+G")
        self.forward.triggered.connect(lambda: self.advance(1))
        self.backward.triggered.connect(lambda: self.advance(-1))
        self.results.installEventFilter(self)
        self.results.itemActivated.connect(self.navigate)
        self.reveal.clicked.connect(self.navigate)
        self.find.clicked.connect(self.run_search)
        self.scope.currentTextChanged.connect(self._options)
        self.encoding.currentTextChanged.connect(self._options)
        self.query.textChanged.connect(self.clear_results)
        self.case.toggled.connect(self.clear_results)
        self._options()

    def _fit_controls(self):
        # Keep a full query field even with the encoding selector visible.
        width = self.layout().contentsRect().width()
        preferred = (
            self.options.sizeHint().width()
            + self.pattern.sizeHint().width()
            + self.controls.spacing()
        )
        compact = width < preferred
        self.controls.setDirection(
            QBoxLayout.Direction.TopToBottom
            if compact
            else QBoxLayout.Direction.LeftToRight
        )
        # Leave room for byte previews, respecting manual column adjustments.
        if self.results.columnWidth(0) == self._location_width:
            self._location_width = 150 if compact else 230
            self.results.setColumnWidth(0, self._location_width)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._fit_controls()

    def eventFilter(self, obj, event):  # noqa: N802
        # Consume Return here before the dialog can invoke its default Find
        # button. A key in the query field still starts a new search.
        if (
            obj is self.results
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            self.navigate()
            return True
        return super().eventFilter(obj, event)

    def clear_results(self):
        self.results.clear()
        self.reveal.setEnabled(False)
        self.forward.setEnabled(False)
        self.backward.setEnabled(False)
        self.status.clear()

    def invalidate(self):
        """The file list or media changed. Discard old sector addresses."""
        self.clear_results()
        controller = self.browser.controller
        have_files = bool(controller and controller.filesystem)
        for i in (0, 1):
            self.scope.model().item(i).setEnabled(have_files)
        if not controller:
            self.hide()
        elif not have_files:
            self.scope.setCurrentText(DISK)
        self.action.setEnabled(self.browser.sectors.go_action.isEnabled())
        self._options()

    def _options(self):
        self.clear_results()
        mode = self.scope.currentText()
        names = mode == NAMES
        is_hex = not names and self.encoding.currentText() == "Hex"
        self.encoding.setVisible(not names)
        self._fit_controls()
        self.case.setEnabled(not is_hex)
        self.query.setPlaceholderText(
            "Name or *.COM" if names else ("41 ?? 43" if is_hex else "Text to find")
        )
        hint = {
            NAMES: "Search names in all folders. Use * for any characters and ? for one.",
            CONTENTS: "Search stored file bytes in file order, including padding within records.",
            DISK: "Search all decoded sectors in logical order, including unused space and metadata.",
        }[mode]
        if is_hex:
            hint += " Use ?? for one byte."
        c = self.browser.controller
        if not names and c and c.driver.driver_category == "physical":
            hint += " This reads the physical drive."
        self.hint.setText(hint)

    def open_find(self):
        self.show()
        self.raise_()
        self.activateWindow()
        self.query.setFocus()
        self.query.selectAll()

    def run_search(self):
        self.clear_results()
        text, mode = self.query.text(), self.scope.currentText()
        case = self.case.isChecked()
        window = self.browser
        locations = window.sectors.locations
        entries = list(browser_entries(window.root_node)) if mode != DISK else []
        try:
            if mode == NAMES:
                self._populate(search_names(entries, text, match_case=case))
                return
            pattern = compile_pattern(
                text, self.encoding.currentText(), match_case=case
            )
        except ValueError as exc:
            self.status.setText(str(exc))
            self.query.setFocus()
            return

        disk, fs, index = (
            window.controller.disk,
            window.controller.filesystem,
            locations.index,
        )

        def scan(progress_callback, is_cancelled):
            return disk.driver.run_track_batch(
                lambda: read_matches(progress_callback, is_cancelled)
            )

        def read_matches(progress_callback, is_cancelled):
            if mode == DISK:
                return search_disk(
                    disk,
                    pattern,
                    progress_callback=progress_callback,
                    is_cancelled=is_cancelled,
                ), None
            mapping = index or OwnershipIndex(fs, entries, is_cancelled=is_cancelled)
            return search_contents(
                disk,
                mapping,
                pattern,
                progress_callback=progress_callback,
                is_cancelled=is_cancelled,
            ), mapping

        def finish(result):
            report, mapping = result
            if mapping is not None:
                locations.index = mapping
            self._populate(report)

        physical = window.controller.driver.driver_category == "physical"
        self.status.setText("Search canceled.")
        self.setEnabled(False)
        try:
            window._run_threaded_operation(
                scan,
                "Searching disk",
                on_success=finish,
                on_error=lambda exc: self.status.setText(str(exc)),
                cancelable=True,
                progress_delay_ms=0 if physical else IMAGE_SEARCH_DELAY_MS,
            )
        finally:
            self.setEnabled(True)
            self.activateWindow()

    def _preview(self, data):
        if not data:
            return ""
        encoding = self.encoding.currentText()
        if encoding == "Hex":
            return data.hex(" ").upper()
        text = (
            petscii_to_unicode(data) + "~a0" * (len(data) - len(data.rstrip(b"\xa0")))
            if encoding == "PETSCII"
            else data.decode(encoding, errors="replace")
        )
        return "".join(c if c.isprintable() else "·" for c in text)

    def _populate(self, report):
        matches = report.matches
        self.results.setRootIsDecorated(any(len(m.parts) > 1 for m in matches))
        self.results.setColumnHidden(1, self.scope.currentText() != CONTENTS)
        for i in (2, 3):
            self.results.setColumnHidden(i, self.scope.currentText() == NAMES)
        for match in matches:
            parent = self.results
            name = match.entry.display_path if match.entry else "Disk"
            offset = match.file_offset
            match_length = sum(part.length for part in match.parts)
            # The first row also represents the entire match while collapsed.
            damaged = [n for n, p in enumerate(match.parts, 1) if p.damaged]
            for i, part in enumerate(match.parts or (None,)):
                sector = f"LBA {part.lba} + 0x{part.offset:X}" if part else ""
                if i == 0 and damaged and len(match.parts) > 1:
                    sector += f" · damaged part {damaged[0]}"
                    if len(damaged) > 1:
                        sector += f" (+{len(damaged) - 1})"
                elif part and part.damaged:
                    sector += " · damaged"
                label = name if i == 0 else f"Part {i + 1} of {len(match.parts)}"
                preview = (
                    self._preview(match.preview)
                    if i == 0
                    else _count(part.length, "byte")
                )
                item = QTreeWidgetItem(
                    parent,
                    [
                        label,
                        f"0x{offset:X}" if offset is not None else "",
                        sector,
                        preview,
                    ],
                )
                if i == 0 and damaged:
                    item.setToolTip(
                        2,
                        "Damaged data in "
                        + ", ".join(
                            f"part {n} (LBA {match.parts[n - 1].lba})" for n in damaged
                        ),
                    )
                item.target = (match.entry, part)
                item.match_length = match_length
                if i == 0:
                    parent = item
                    item.setToolTip(0, name)
                if offset is not None:
                    offset += part.length
        if matches:
            self.results.setCurrentItem(self.results.topLevelItem(0))
        for action in (self.reveal, self.forward, self.backward):
            action.setEnabled(bool(matches))
        count = f"{len(matches):,}"
        summary = [
            f"First {count} matches"
            if report.limited
            else f"{count} match" + ("" if len(matches) == 1 else "es")
        ]
        if report.unavailable:
            summary.append(_count(report.unavailable, "unavailable read"))
        if report.skipped_files:
            summary.append(_count(report.skipped_files, "unmapped file"))
        if report.gaps:
            summary.append(_count(report.gaps, "gap"))
        if matches:
            summary.append("Double-click to open")
        self.status.setText(" · ".join(summary))

    def advance(self, step):
        count = self.results.topLevelItemCount()
        if not count:
            return
        item = self.results.currentItem()
        row = self.results.indexOfTopLevelItem(item.parent() or item)
        self.results.setCurrentItem(self.results.topLevelItem((row + step) % count))
        self.navigate()

    def navigate(self):
        item = self.results.currentItem()
        if item is None:
            return
        entry, part = item.target
        match_length = item.match_length
        sectors = self.browser.sectors
        if entry and not sectors.locations.show_entry(entry):
            return
        if not self.results.topLevelItemCount():
            # A save accepted during row navigation invalidated the match.
            self.status.setText("Disk contents changed. Run Find again.")
            return
        self.hide()
        self.browser.activateWindow()
        if part:
            sectors.locations.reveal_range(
                part.lba, part.offset, part.length, entry, match_length=match_length
            )
