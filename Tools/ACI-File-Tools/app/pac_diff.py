from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QHeaderView,
)

from app.pac_parser import (
    FHMHeader,
    FHMMemoryRange,
    PACFile,
    DPLCompressionHeader,
    format_dpl_compress_type,
    format_memory_type,
    list_dpl_compression_headers,
    parse_pac_file,
)


_HIGH_RISK_FIELDS = {
    "DeletedFlag",
    "GroupID",
    "MemoryRangeCount",
    "FHMTableSize",
    "MemorySize",
    "CPUMemorySize",
    "GPUMemorySize",
    "SharedMemorySize",
    "MemoryRanges",
}
_MEDIUM_RISK_FIELDS = {
    "CPUAlignment",
    "GPUAlignment",
    "SharedAlignment",
    "Seed",
    "CompressionBlockCount",
    "CompressionTypes",
}


@dataclass(slots=True)
class RootFieldDifference:
    field_name: str
    risk_level: str
    original_value: str
    repacked_value: str
    note: str = ""


@dataclass(slots=True)
class RootComparison:
    hash_id: int
    group_id_original: int | None
    group_id_repacked: int | None
    status: str
    risk_level: str
    original_header: FHMHeader | None
    repacked_header: FHMHeader | None
    differences: list[RootFieldDifference]

    @property
    def summary(self) -> str:
        if self.status == "Missing In Repacked":
            return "Original PAC contains this root, but the repacked PAC does not."
        if self.status == "Missing In Original":
            return "Repacked PAC contains a new root that was not present in the original PAC."
        if not self.differences:
            return "No compared root-header or compression-layout differences were found."
        return ", ".join(diff.field_name for diff in self.differences[:4]) + (
            "" if len(self.differences) <= 4 else f", +{len(self.differences) - 4} more"
        )


@dataclass(slots=True)
class PACComparisonResult:
    original_pac: PACFile
    repacked_pac: PACFile
    roots: list[RootComparison]

    @property
    def original_root_count(self) -> int:
        return len(self.original_pac.fhm_headers)

    @property
    def repacked_root_count(self) -> int:
        return len(self.repacked_pac.fhm_headers)

    @property
    def match_count(self) -> int:
        return sum(1 for root in self.roots if root.status == "Match")

    @property
    def changed_count(self) -> int:
        return sum(1 for root in self.roots if root.status == "Changed")

    @property
    def missing_in_repacked_count(self) -> int:
        return sum(1 for root in self.roots if root.status == "Missing In Repacked")

    @property
    def missing_in_original_count(self) -> int:
        return sum(1 for root in self.roots if root.status == "Missing In Original")

    @property
    def high_risk_count(self) -> int:
        return sum(1 for root in self.roots if root.risk_level == "High")


def compare_pac_files(
    original_path: str | Path,
    repacked_path: str | Path,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> PACComparisonResult:
    original_pac = parse_pac_file(original_path)
    repacked_pac = parse_pac_file(repacked_path)

    original_by_hash = {header.hash_id: header for header in original_pac.fhm_headers}
    repacked_by_hash = {header.hash_id: header for header in repacked_pac.fhm_headers}
    all_hashes = sorted(set(original_by_hash) | set(repacked_by_hash))

    roots: list[RootComparison] = []
    total = len(all_hashes)
    for current, hash_id in enumerate(all_hashes, start=1):
        if progress_callback is not None:
            progress_callback(current, total, f"0x{hash_id:08X}")

        original_header = original_by_hash.get(hash_id)
        repacked_header = repacked_by_hash.get(hash_id)
        if original_header is None:
            roots.append(
                RootComparison(
                    hash_id=hash_id,
                    group_id_original=None,
                    group_id_repacked=repacked_header.group_id if repacked_header is not None else None,
                    status="Missing In Original",
                    risk_level="High",
                    original_header=None,
                    repacked_header=repacked_header,
                    differences=[],
                )
            )
            continue

        if repacked_header is None:
            roots.append(
                RootComparison(
                    hash_id=hash_id,
                    group_id_original=original_header.group_id,
                    group_id_repacked=None,
                    status="Missing In Repacked",
                    risk_level="High",
                    original_header=original_header,
                    repacked_header=None,
                    differences=[],
                )
            )
            continue

        differences = _compare_matching_root(original_pac, original_header, repacked_pac, repacked_header)
        roots.append(
            RootComparison(
                hash_id=hash_id,
                group_id_original=original_header.group_id,
                group_id_repacked=repacked_header.group_id,
                status="Match" if not differences else "Changed",
                risk_level=_max_risk_level(differences),
                original_header=original_header,
                repacked_header=repacked_header,
                differences=differences,
            )
        )

    roots.sort(key=_root_sort_key)
    return PACComparisonResult(original_pac=original_pac, repacked_pac=repacked_pac, roots=roots)


def _compare_matching_root(
    original_pac: PACFile,
    original_header: FHMHeader,
    repacked_pac: PACFile,
    repacked_header: FHMHeader,
) -> list[RootFieldDifference]:
    differences: list[RootFieldDifference] = []

    _compare_scalar(differences, "GroupID", original_header.group_id, repacked_header.group_id)
    _compare_scalar(differences, "DeletedFlag", original_header.is_deleted, repacked_header.is_deleted)
    _compare_scalar(differences, "MemoryRangeCount", original_header.memory_range_count, repacked_header.memory_range_count)
    _compare_scalar(differences, "FHMTableSize", original_header.fhm_table_size, repacked_header.fhm_table_size)
    _compare_scalar(differences, "MemorySize", original_header.memory_size, repacked_header.memory_size)
    _compare_scalar(differences, "CPUMemorySize", original_header.cpu_memory_size, repacked_header.cpu_memory_size)
    _compare_scalar(differences, "GPUMemorySize", original_header.gpu_memory_size, repacked_header.gpu_memory_size)
    _compare_scalar(differences, "SharedMemorySize", original_header.shared_memory_size, repacked_header.shared_memory_size)
    _compare_scalar(differences, "CPUAlignment", original_header.cpu_alignment, repacked_header.cpu_alignment)
    _compare_scalar(differences, "GPUAlignment", original_header.gpu_alignment, repacked_header.gpu_alignment)
    _compare_scalar(differences, "SharedAlignment", original_header.shared_alignment, repacked_header.shared_alignment)
    _compare_scalar(differences, "Seed", original_header.seed, repacked_header.seed)
    _compare_scalar(differences, "TrailingByte", original_header.trailing_byte, repacked_header.trailing_byte)
    _compare_scalar(differences, "DiskSize", original_header.disk_size, repacked_header.disk_size, risk_level="Info")

    original_ranges = _format_memory_ranges(original_header.memory_ranges)
    repacked_ranges = _format_memory_ranges(repacked_header.memory_ranges)
    if original_ranges != repacked_ranges:
        differences.append(
            RootFieldDifference(
                field_name="MemoryRanges",
                risk_level="High",
                original_value=original_ranges,
                repacked_value=repacked_ranges,
            )
        )

    if not original_header.is_deleted and not repacked_header.is_deleted:
        try:
            original_blocks = list_dpl_compression_headers(original_pac, original_header)
            repacked_blocks = list_dpl_compression_headers(repacked_pac, repacked_header)
            differences.extend(_compare_compression_blocks(original_blocks, repacked_blocks))
        except Exception as exc:  # noqa: BLE001
            differences.append(
                RootFieldDifference(
                    field_name="CompressionHeaders",
                    risk_level="High",
                    original_value="Readable",
                    repacked_value=f"Compare failed: {exc}",
                )
            )

    return differences


def _compare_scalar(
    differences: list[RootFieldDifference],
    field_name: str,
    original_value: object,
    repacked_value: object,
    *,
    risk_level: str | None = None,
) -> None:
    if original_value == repacked_value:
        return
    differences.append(
        RootFieldDifference(
            field_name=field_name,
            risk_level=risk_level or _risk_for_field(field_name),
            original_value=str(original_value),
            repacked_value=str(repacked_value),
        )
    )


def _compare_compression_blocks(
    original_blocks: list[DPLCompressionHeader],
    repacked_blocks: list[DPLCompressionHeader],
) -> list[RootFieldDifference]:
    differences: list[RootFieldDifference] = []

    if len(original_blocks) != len(repacked_blocks):
        differences.append(
            RootFieldDifference(
                field_name="CompressionBlockCount",
                risk_level="Medium",
                original_value=str(len(original_blocks)),
                repacked_value=str(len(repacked_blocks)),
            )
        )

    original_types = _format_compression_types(original_blocks)
    repacked_types = _format_compression_types(repacked_blocks)
    if original_types != repacked_types:
        differences.append(
            RootFieldDifference(
                field_name="CompressionTypes",
                risk_level="Medium",
                original_value=original_types,
                repacked_value=repacked_types,
            )
        )

    original_output = sum(block.memory_size for block in original_blocks)
    repacked_output = sum(block.memory_size for block in repacked_blocks)
    if original_output != repacked_output:
        differences.append(
            RootFieldDifference(
                field_name="CompressionOutputTotal",
                risk_level="Medium",
                original_value=str(original_output),
                repacked_value=str(repacked_output),
            )
        )

    return differences


def _format_memory_ranges(memory_ranges: list[FHMMemoryRange]) -> str:
    return " | ".join(
        f"{format_memory_type(memory_range.memory_type)} size={memory_range.size} align={memory_range.alignment}"
        for memory_range in memory_ranges
    ) or "(none)"


def _format_compression_types(blocks: list[DPLCompressionHeader]) -> str:
    if not blocks:
        return "(none)"
    return ", ".join(format_dpl_compress_type(block.compress_type) for block in blocks)


def _risk_for_field(field_name: str) -> str:
    if field_name in _HIGH_RISK_FIELDS:
        return "High"
    if field_name in _MEDIUM_RISK_FIELDS:
        return "Medium"
    return "Info"


def _max_risk_level(differences: list[RootFieldDifference]) -> str:
    if any(difference.risk_level == "High" for difference in differences):
        return "High"
    if any(difference.risk_level == "Medium" for difference in differences):
        return "Medium"
    return "None"


def _root_sort_key(root: RootComparison) -> tuple[int, int, int]:
    return (
        {"High": 0, "Medium": 1, "None": 2}.get(root.risk_level, 3),
        {"Changed": 0, "Missing In Repacked": 0, "Missing In Original": 0, "Match": 1}.get(root.status, 2),
        root.hash_id,
    )


class PACDiffPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._original_path: Path | None = None
        self._repacked_path: Path | None = None
        self._result: PACComparisonResult | None = None
        self._root_rows: list[RootComparison] = []

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(16)

        root_layout.addWidget(self._build_toolbar())
        root_layout.addWidget(self._build_content(), 1)

        self._refresh_state()

    def _build_toolbar(self) -> QFrame:
        toolbar = QFrame()
        toolbar.setObjectName("toolbarFrame")

        layout = QHBoxLayout(toolbar)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)

        self.select_original_button = QPushButton("Select Original PAC")
        self.select_original_button.setObjectName("toolbarButton")
        self.select_original_button.setCursor(Qt.PointingHandCursor)
        self.select_original_button.clicked.connect(self._select_original_pac)

        self.select_repacked_button = QPushButton("Select Repacked PAC")
        self.select_repacked_button.setObjectName("pathButton")
        self.select_repacked_button.setCursor(Qt.PointingHandCursor)
        self.select_repacked_button.clicked.connect(self._select_repacked_pac)

        self.compare_button = QPushButton("Compare PACs")
        self.compare_button.setObjectName("searchButton")
        self.compare_button.setCursor(Qt.PointingHandCursor)
        self.compare_button.clicked.connect(self._compare_pacs)

        self.status_label = QLabel(
            "Choose an original `.PAC` and a rebuilt `.PAC`, then compare root FHM headers, memory ranges, and compression layout."
        )
        self.status_label.setObjectName("toolbarMetaLabel")
        self.status_label.setWordWrap(True)

        layout.addWidget(self.select_original_button, 0)
        layout.addWidget(self.select_repacked_button, 0)
        layout.addWidget(self.compare_button, 0)
        layout.addWidget(self.status_label, 1)
        return toolbar

    def _build_content(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("contentPanel")

        layout = QHBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        left_panel = QFrame()
        left_panel.setObjectName("explorerPanel")
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(22, 22, 22, 22)
        left_layout.setSpacing(14)

        left_title = QLabel("Root Diff List")
        left_title.setObjectName("panelTitleLabel")

        left_body = QLabel(
            "Roots are matched by `HashID`. High-risk items such as changed memory ranges or changed CPU/GPU/shared memory sizes are sorted to the top."
        )
        left_body.setObjectName("panelBodyLabel")
        left_body.setWordWrap(True)

        self.root_table = QTableWidget(0, 5)
        self.root_table.setObjectName("headerTable")
        self.root_table.setHorizontalHeaderLabels(["Risk", "Status", "HashID", "GroupID", "Summary"])
        self.root_table.verticalHeader().setVisible(False)
        self.root_table.horizontalHeader().setStretchLastSection(False)
        self.root_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.root_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.root_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.root_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.root_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.root_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.root_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.root_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.root_table.setAlternatingRowColors(True)
        self.root_table.itemSelectionChanged.connect(self._update_selected_root_details)

        self.info_grid = QGridLayout()
        self.info_grid.setHorizontalSpacing(16)
        self.info_grid.setVerticalSpacing(12)

        self.original_value_label = self._add_info_row(0, "Original PAC")
        self.repacked_value_label = self._add_info_row(1, "Repacked PAC")
        self.file_size_value_label = self._add_info_row(2, "File Sizes")
        self.root_count_value_label = self._add_info_row(3, "Root Counts")
        self.result_value_label = self._add_info_row(4, "Result Summary")
        self.selected_root_value_label = self._add_info_row(5, "Selected Root")

        left_layout.addWidget(left_title)
        left_layout.addWidget(left_body)
        left_layout.addWidget(self.root_table, 1)
        left_layout.addLayout(self.info_grid)

        right_panel = QFrame()
        right_panel.setObjectName("explorerPanel")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(22, 22, 22, 22)
        right_layout.setSpacing(14)

        right_title = QLabel("Difference Details")
        right_title.setObjectName("panelTitleLabel")

        self.detail_label = QLabel("Run a comparison to inspect suspicious root FHM differences.")
        self.detail_label.setObjectName("panelBodyLabel")
        self.detail_label.setWordWrap(True)

        self.summary_table = QTableWidget(0, 2)
        self.summary_table.setObjectName("headerTable")
        self.summary_table.setHorizontalHeaderLabels(["Field", "Value"])
        self.summary_table.verticalHeader().setVisible(False)
        self.summary_table.horizontalHeader().setStretchLastSection(True)
        self.summary_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.summary_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.summary_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.summary_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.summary_table.setAlternatingRowColors(True)
        self.summary_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.summary_table.setFixedHeight(280)

        self.diff_table = QTableWidget(0, 5)
        self.diff_table.setObjectName("headerTable")
        self.diff_table.setHorizontalHeaderLabels(["Risk", "Field", "Original", "Repacked", "Note"])
        self.diff_table.verticalHeader().setVisible(False)
        self.diff_table.horizontalHeader().setStretchLastSection(False)
        self.diff_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.diff_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.diff_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.diff_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.diff_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.diff_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.diff_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.diff_table.setAlternatingRowColors(True)
        self.diff_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        right_layout.addWidget(right_title)
        right_layout.addWidget(self.detail_label)
        right_layout.addWidget(self.summary_table, 0)
        right_layout.addWidget(self.diff_table, 1)

        layout.addWidget(left_panel, 2)
        layout.addWidget(right_panel, 3)
        return panel

    def _add_info_row(self, row: int, title: str) -> QLabel:
        title_label = QLabel(title)
        title_label.setObjectName("infoHeadingLabel")
        title_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)

        value_label = QLabel("-")
        value_label.setObjectName("infoValueLabel")
        value_label.setWordWrap(True)
        value_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.info_grid.addWidget(title_label, row, 0)
        self.info_grid.addWidget(value_label, row, 1)
        return value_label

    def _select_original_pac(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, "Select Original PAC", "", "PAC Files (*.pac);;All Files (*)")
        if not path:
            return
        self._original_path = Path(path)
        self.status_label.setText(f"Original PAC selected: {self._original_path.name}")
        self._result = None
        self._refresh_state()

    def _select_repacked_pac(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, "Select Repacked PAC", "", "PAC Files (*.pac);;All Files (*)")
        if not path:
            return
        self._repacked_path = Path(path)
        self.status_label.setText(f"Repacked PAC selected: {self._repacked_path.name}")
        self._result = None
        self._refresh_state()

    def _compare_pacs(self) -> None:
        if self._original_path is None or self._repacked_path is None:
            QMessageBox.information(self, "Select PAC Files", "Please choose both the original PAC and the repacked PAC.")
            return

        progress = QProgressDialog("Comparing root FHM entries...", "Cancel", 0, 0, self)
        progress.setWindowTitle("Compare PAC Files")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        def on_progress(current: int, total: int, label: str) -> None:
            progress.setMaximum(max(1, total))
            progress.setValue(current)
            progress.setLabelText(f"Comparing root FHM entries... {current}/{total} ({label})")
            QApplication.processEvents()
            if progress.wasCanceled():
                raise InterruptedError("PAC comparison canceled.")

        try:
            self._result = compare_pac_files(self._original_path, self._repacked_path, progress_callback=on_progress)
        except InterruptedError:
            self.status_label.setText("PAC comparison canceled.")
            progress.close()
            return
        except Exception as exc:  # noqa: BLE001
            progress.close()
            QMessageBox.critical(self, "Compare Failed", str(exc))
            self.status_label.setText("PAC comparison failed.")
            self._result = None
            self._refresh_state()
            return
        finally:
            progress.close()

        self.status_label.setText(
            f"Compared {self._result.original_root_count} original root(s) against "
            f"{self._result.repacked_root_count} repacked root(s). "
            f"Changed: {self._result.changed_count}, high-risk: {self._result.high_risk_count}."
        )
        self._refresh_state()

    def _refresh_state(self) -> None:
        self.compare_button.setEnabled(self._original_path is not None and self._repacked_path is not None)

        self.original_value_label.setText(str(self._original_path) if self._original_path is not None else "-")
        self.repacked_value_label.setText(str(self._repacked_path) if self._repacked_path is not None else "-")

        self.root_table.setRowCount(0)
        self.summary_table.setRowCount(0)
        self.diff_table.setRowCount(0)
        self._root_rows = []

        if self._result is None:
            self.file_size_value_label.setText("-")
            self.root_count_value_label.setText("-")
            self.result_value_label.setText("-")
            self.selected_root_value_label.setText("-")
            self.detail_label.setText("Run a comparison to inspect suspicious root FHM differences.")
            self._populate_overview_summary(None)
            return

        self.file_size_value_label.setText(
            f"{self._result.original_pac.file_size} bytes -> {self._result.repacked_pac.file_size} bytes"
        )
        self.root_count_value_label.setText(
            f"{self._result.original_root_count} original / {self._result.repacked_root_count} repacked"
        )
        self.result_value_label.setText(
            f"Match {self._result.match_count}, changed {self._result.changed_count}, "
            f"missing in repacked {self._result.missing_in_repacked_count}, "
            f"missing in original {self._result.missing_in_original_count}"
        )
        self.selected_root_value_label.setText("-")

        self._populate_root_table(self._result.roots)
        self._populate_overview_summary(self._result)
        if self.root_table.rowCount() > 0:
            self.root_table.selectRow(0)

    def _populate_root_table(self, roots: list[RootComparison]) -> None:
        self.root_table.setRowCount(len(roots))
        self._root_rows = roots
        for row, root in enumerate(roots):
            risk_item = QTableWidgetItem(root.risk_level)
            status_item = QTableWidgetItem(root.status)
            hash_item = QTableWidgetItem(f"0x{root.hash_id:08X}")

            if root.group_id_original is not None and root.group_id_repacked is not None and root.group_id_original != root.group_id_repacked:
                group_text = f"{root.group_id_original} -> {root.group_id_repacked}"
            else:
                group_value = root.group_id_original if root.group_id_original is not None else root.group_id_repacked
                group_text = "-" if group_value is None else str(group_value)
            group_item = QTableWidgetItem(group_text)
            summary_item = QTableWidgetItem(root.summary)

            for item in (risk_item, status_item, hash_item, group_item, summary_item):
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                item.setBackground(_risk_color(root.risk_level))

            self.root_table.setItem(row, 0, risk_item)
            self.root_table.setItem(row, 1, status_item)
            self.root_table.setItem(row, 2, hash_item)
            self.root_table.setItem(row, 3, group_item)
            self.root_table.setItem(row, 4, summary_item)

    def _populate_overview_summary(self, result: PACComparisonResult | None) -> None:
        rows: list[tuple[str, str]]
        if result is None:
            rows = [
                ("Overview", "Choose two PAC files and run a comparison."),
            ]
        else:
            rows = [
                ("Original File", str(result.original_pac.path)),
                ("Repacked File", str(result.repacked_pac.path)),
                ("Original Size", f"{result.original_pac.file_size} bytes"),
                ("Repacked Size", f"{result.repacked_pac.file_size} bytes"),
                ("Original Roots", str(result.original_root_count)),
                ("Repacked Roots", str(result.repacked_root_count)),
                ("Matched Roots", str(result.match_count)),
                ("Changed Roots", str(result.changed_count)),
                ("Missing In Repacked", str(result.missing_in_repacked_count)),
                ("Missing In Original", str(result.missing_in_original_count)),
                ("High-Risk Roots", str(result.high_risk_count)),
            ]

        self.summary_table.setRowCount(len(rows))
        for row, (field, value) in enumerate(rows):
            self.summary_table.setItem(row, 0, QTableWidgetItem(field))
            self.summary_table.setItem(row, 1, QTableWidgetItem(value))

    def _update_selected_root_details(self) -> None:
        selected_items = self.root_table.selectedItems()
        if not selected_items:
            self.selected_root_value_label.setText("-")
            if self._result is not None:
                self._populate_overview_summary(self._result)
            self.diff_table.setRowCount(0)
            self.detail_label.setText("Select a root FHM difference to inspect its changed fields.")
            return

        row = selected_items[0].row()
        if row < 0 or row >= len(self._root_rows):
            return

        root = self._root_rows[row]
        self.selected_root_value_label.setText(f"0x{root.hash_id:08X} ({root.status}, {root.risk_level})")
        self.detail_label.setText(
            f"Root `0x{root.hash_id:08X}`: {root.summary}"
        )
        self._populate_selected_summary(root)
        self._populate_diff_table(root)

    def _populate_selected_summary(self, root: RootComparison) -> None:
        original_header = root.original_header
        repacked_header = root.repacked_header
        rows = [
            ("HashID", f"0x{root.hash_id:08X}"),
            ("Status", root.status),
            ("Risk", root.risk_level),
            ("Original GroupID", "-" if original_header is None else str(original_header.group_id)),
            ("Repacked GroupID", "-" if repacked_header is None else str(repacked_header.group_id)),
            ("Original Deleted", "-" if original_header is None else str(original_header.is_deleted)),
            ("Repacked Deleted", "-" if repacked_header is None else str(repacked_header.is_deleted)),
            ("Original MemorySize", "-" if original_header is None else str(original_header.memory_size)),
            ("Repacked MemorySize", "-" if repacked_header is None else str(repacked_header.memory_size)),
            ("Changed Fields", str(len(root.differences))),
        ]

        self.summary_table.setRowCount(len(rows))
        for row_index, (field, value) in enumerate(rows):
            self.summary_table.setItem(row_index, 0, QTableWidgetItem(field))
            self.summary_table.setItem(row_index, 1, QTableWidgetItem(value))

    def _populate_diff_table(self, root: RootComparison) -> None:
        if not root.differences:
            self.diff_table.setRowCount(1)
            self.diff_table.setItem(0, 0, QTableWidgetItem("None"))
            self.diff_table.setItem(0, 1, QTableWidgetItem("Compared Fields"))
            self.diff_table.setItem(0, 2, QTableWidgetItem("Match"))
            self.diff_table.setItem(0, 3, QTableWidgetItem("Match"))
            self.diff_table.setItem(0, 4, QTableWidgetItem(""))
            return

        self.diff_table.setRowCount(len(root.differences))
        for row, difference in enumerate(root.differences):
            risk_item = QTableWidgetItem(difference.risk_level)
            field_item = QTableWidgetItem(difference.field_name)
            original_item = QTableWidgetItem(difference.original_value)
            repacked_item = QTableWidgetItem(difference.repacked_value)
            note_item = QTableWidgetItem(difference.note)

            for item in (risk_item, field_item, original_item, repacked_item, note_item):
                item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                item.setBackground(_risk_color(difference.risk_level))

            self.diff_table.setItem(row, 0, risk_item)
            self.diff_table.setItem(row, 1, field_item)
            self.diff_table.setItem(row, 2, original_item)
            self.diff_table.setItem(row, 3, repacked_item)
            self.diff_table.setItem(row, 4, note_item)


def _risk_color(risk_level: str) -> QColor:
    return {
        "High": QColor("#f5d2cd"),
        "Medium": QColor("#f3e2bf"),
        "Info": QColor("#e6ecdf"),
        "None": QColor("#edf0ea"),
    }.get(risk_level, QColor("#ffffff"))
