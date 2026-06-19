from __future__ import annotations

from pathlib import Path
from time import perf_counter

from PyQt5.QtCore import Qt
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
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
    QHeaderView,
)

from app.pac_builder import (
    BuiltPACInfo,
    PACArchiveSource,
    PACContainerSource,
    PACEntrySource,
    PACPackWarning,
    PACPackSource,
    load_pac_pack_source,
    pack_directory_to_pac,
    preview_pac_pack_info,
)
from app.pac_parser import format_memory_type


class PACPackerPage(QWidget):
    _ROLE_ENTRY_PAYLOAD = Qt.UserRole
    _ROLE_LAZY_CONTAINER = Qt.UserRole + 1
    _ROLE_CHILDREN_LOADED = Qt.UserRole + 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source: PACArchiveSource | None = None
        self._preview_info: BuiltPACInfo | None = None
        self._output_path: Path | None = None
        self._root_tree_preview_limit = 100
        self._range_table_preview_limit = 100
        self._root_sources_cache: list[PACPackSource] = []
        self._range_rows_cache: list[list[str]] = []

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

        self.select_folder_button = QPushButton("Select Input Folder")
        self.select_folder_button.setObjectName("toolbarButton")
        self.select_folder_button.setCursor(Qt.PointingHandCursor)
        self.select_folder_button.clicked.connect(self._select_source_folder)

        self.select_output_button = QPushButton("Select Output PAC")
        self.select_output_button.setObjectName("pathButton")
        self.select_output_button.setCursor(Qt.PointingHandCursor)
        self.select_output_button.clicked.connect(self._select_output_file)

        self.pack_button = QPushButton("Pack PAC")
        self.pack_button.setObjectName("searchButton")
        self.pack_button.setCursor(Qt.PointingHandCursor)
        self.pack_button.clicked.connect(self._pack_pac)

        self.status_label = QLabel(
            "Choose either one exported root FHM folder such as `0xdec73b58/`, or a parent folder that contains multiple `0x...` root folders."
        )
        self.status_label.setObjectName("toolbarMetaLabel")
        self.status_label.setWordWrap(True)

        layout.addWidget(self.select_folder_button, 0)
        layout.addWidget(self.select_output_button, 0)
        layout.addWidget(self.pack_button, 0)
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

        left_title = QLabel("Source Roots")
        left_title.setObjectName("panelTitleLabel")

        left_body = QLabel(
            "If the selected directory contains `0x...` folders, each one is treated as a root FHM entry in the rebuilt PAC. Deleted roots can be represented by metadata only, without a matching folder."
        )
        left_body.setObjectName("panelBodyLabel")
        left_body.setWordWrap(True)

        tree_toolbar = QHBoxLayout()
        tree_toolbar.setContentsMargins(0, 0, 0, 0)
        tree_toolbar.setSpacing(10)

        self.tree_status_label = QLabel("Source root preview is empty.")
        self.tree_status_label.setObjectName("panelBodyLabel")
        self.tree_status_label.setWordWrap(True)

        self.load_all_roots_button = QPushButton("Load Full Root List")
        self.load_all_roots_button.setObjectName("pathButton")
        self.load_all_roots_button.setCursor(Qt.PointingHandCursor)
        self.load_all_roots_button.setEnabled(False)
        self.load_all_roots_button.clicked.connect(self._load_all_root_items)

        tree_toolbar.addWidget(self.tree_status_label, 1)
        tree_toolbar.addWidget(self.load_all_roots_button, 0)

        self.source_tree = QTreeWidget()
        self.source_tree.setObjectName("sourceTree")
        self.source_tree.setHeaderLabels(["Name", "Kind", "Memory", "Size"])
        self.source_tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.source_tree.setUniformRowHeights(True)
        self.source_tree.header().setStretchLastSection(False)
        self.source_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.source_tree.header().setSectionResizeMode(1, QHeaderView.Interactive)
        self.source_tree.header().setSectionResizeMode(2, QHeaderView.Interactive)
        self.source_tree.header().setSectionResizeMode(3, QHeaderView.Interactive)
        self.source_tree.setColumnWidth(1, 90)
        self.source_tree.setColumnWidth(2, 120)
        self.source_tree.setColumnWidth(3, 90)
        self.source_tree.itemSelectionChanged.connect(self._update_selected_entry_label)
        self.source_tree.itemExpanded.connect(self._on_tree_item_expanded)

        self.details_grid = QGridLayout()
        self.details_grid.setHorizontalSpacing(16)
        self.details_grid.setVerticalSpacing(12)

        self.input_value_label = self._add_detail_row(0, "Input Folder")
        self.mode_value_label = self._add_detail_row(1, "Pack Mode")
        self.root_count_value_label = self._add_detail_row(2, "Root Count")
        self.output_value_label = self._add_detail_row(3, "Output PAC")
        self.metadata_value_label = self._add_detail_row(4, "Metadata Roots")
        self.count_value_label = self._add_detail_row(5, "Containers / Files")
        self.selection_value_label = self._add_detail_row(6, "Selected Entry")
        self.warning_value_label = self._add_detail_row(7, "Warnings")

        left_layout.addWidget(left_title)
        left_layout.addWidget(left_body)
        left_layout.addLayout(tree_toolbar)
        left_layout.addWidget(self.source_tree, 1)
        left_layout.addLayout(self.details_grid)

        right_panel = QFrame()
        right_panel.setObjectName("explorerPanel")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(22, 22, 22, 22)
        right_layout.setSpacing(14)

        right_title = QLabel("Pack Preview")
        right_title.setObjectName("panelTitleLabel")

        right_body = QLabel(
            "Each root FHM is rebuilt from its exported directory tree, then all rebuilt roots are written into one multi-entry `DPL/PAC` with uncompressed blocks."
        )
        right_body.setObjectName("panelBodyLabel")
        right_body.setWordWrap(True)

        range_toolbar = QHBoxLayout()
        range_toolbar.setContentsMargins(0, 0, 0, 0)
        range_toolbar.setSpacing(10)

        self.range_status_label = QLabel("Range preview is empty.")
        self.range_status_label.setObjectName("panelBodyLabel")
        self.range_status_label.setWordWrap(True)

        self.load_all_ranges_button = QPushButton("Load Full Range Preview")
        self.load_all_ranges_button.setObjectName("pathButton")
        self.load_all_ranges_button.setCursor(Qt.PointingHandCursor)
        self.load_all_ranges_button.setEnabled(False)
        self.load_all_ranges_button.clicked.connect(self._load_all_range_rows)

        range_toolbar.addWidget(self.range_status_label, 1)
        range_toolbar.addWidget(self.load_all_ranges_button, 0)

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
        self.summary_table.setFixedHeight(300)

        self.range_table = QTableWidget(0, 7)
        self.range_table.setObjectName("headerTable")
        self.range_table.setHorizontalHeaderLabels(
            ["Root", "Range", "Memory Index", "Memory Type", "Alignment", "Original Size", "Packed Size"]
        )
        self.range_table.verticalHeader().setVisible(False)
        self.range_table.horizontalHeader().setStretchLastSection(False)
        self.range_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.range_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Interactive)
        self.range_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Interactive)
        self.range_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Interactive)
        self.range_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Interactive)
        self.range_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Interactive)
        self.range_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Interactive)
        self.range_table.setColumnWidth(1, 64)
        self.range_table.setColumnWidth(2, 96)
        self.range_table.setColumnWidth(3, 140)
        self.range_table.setColumnWidth(4, 90)
        self.range_table.setColumnWidth(5, 120)
        self.range_table.setColumnWidth(6, 120)
        self.range_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.range_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.range_table.setAlternatingRowColors(True)
        self.range_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        right_layout.addWidget(right_title)
        right_layout.addWidget(right_body)
        right_layout.addWidget(self.summary_table, 0)
        right_layout.addLayout(range_toolbar)
        right_layout.addWidget(self.range_table, 1)

        layout.addWidget(left_panel, 2)
        layout.addWidget(right_panel, 3)
        return panel

    def _add_detail_row(self, row: int, title: str) -> QLabel:
        title_label = QLabel(title)
        title_label.setObjectName("infoHeadingLabel")
        title_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)

        value_label = QLabel("-")
        value_label.setObjectName("infoValueLabel")
        value_label.setWordWrap(True)
        value_label.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.details_grid.addWidget(title_label, row, 0)
        self.details_grid.addWidget(value_label, row, 1)
        return value_label

    def _select_source_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Select PAC Packer Input Folder", "")
        if not path:
            return

        progress = QProgressDialog("Importing root FHM containers...", "Cancel", 0, 0, self)
        progress.setWindowTitle("Import PAC Packer Input")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        def on_progress(current: int, total: int, label: str) -> None:
            progress.setMaximum(max(1, total))
            progress.setValue(current)
            progress.setLabelText(f"Importing root FHM containers... {current}/{total} ({label})")
            QApplication.processEvents()
            if progress.wasCanceled():
                raise InterruptedError("PAC import canceled.")

        try:
            load_start = perf_counter()
            loaded_source = load_pac_pack_source(path, progress_callback=on_progress)
            self._log_timing(f"load_pac_pack_source completed in {perf_counter() - load_start:.3f}s")
            preview_start = perf_counter()
            preview_info = preview_pac_pack_info(loaded_source)
            self._log_timing(f"preview_pac_pack_info completed in {perf_counter() - preview_start:.3f}s")
        except InterruptedError:
            self.status_label.setText("Import canceled.")
            progress.close()
            return
        except Exception as exc:  # noqa: BLE001
            progress.close()
            QMessageBox.critical(self, "Load Failed", str(exc))
            self.status_label.setText("Failed to load the selected PAC packer input folder.")
            self._source = None
            self._preview_info = None
            self._output_path = None
            self._refresh_state()
            return
        finally:
            progress.close()

        self._source = loaded_source
        self._preview_info = preview_info
        self._output_path = self._suggest_output_path()
        if self._preview_info.root_count == 1:
            root_info = self._preview_info.roots[0]
            self.status_label.setText(
                f"Loaded 1 root FHM: 0x{root_info.root_hash_id:08x}, "
                f"{root_info.total_file_count} file(s), {root_info.total_container_count} container(s)."
            )
        else:
            self.status_label.setText(
                f"Loaded {self._preview_info.root_count} root FHM entries with "
                f"{self._preview_info.total_file_count} file(s) across {self._preview_info.total_container_count} container(s)."
            )
        if loaded_source.warnings:
            self.status_label.setText(
                self.status_label.text()
                + f" Warning(s): {len(loaded_source.warnings)}. First: {loaded_source.warnings[0].message}"
            )
        refresh_start = perf_counter()
        self._refresh_state()
        self._log_timing(f"post-import _refresh_state completed in {perf_counter() - refresh_start:.3f}s")
        process_events_start = perf_counter()
        QApplication.processEvents()
        self._log_timing(f"post-import QApplication.processEvents completed in {perf_counter() - process_events_start:.3f}s")

    def _select_output_file(self) -> None:
        default_path = str(self._suggest_output_path())
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Select Output PAC",
            default_path,
            "PAC files (*.PAC *.pac);;All files (*.*)",
        )
        if not path:
            return

        self._output_path = Path(path)
        self._refresh_path_state()

    def _pack_pac(self) -> None:
        if self._source is None or self._preview_info is None:
            QMessageBox.warning(self, "Missing Input", "Choose an input folder before packing.")
            return

        if self._output_path is None:
            self._output_path = self._suggest_output_path()

        progress = QProgressDialog("Packing root FHM containers...", "Cancel", 0, 0, self)
        progress.setWindowTitle("Pack PAC")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        def on_progress(current: int, total: int, label: str) -> None:
            progress.setMaximum(max(1, total))
            progress.setValue(current)
            progress.setLabelText(f"Packing root FHM containers... {current}/{total} ({label})")
            QApplication.processEvents()
            if progress.wasCanceled():
                raise InterruptedError("PAC packing canceled.")

        try:
            info = pack_directory_to_pac(self._source, self._output_path, progress_callback=on_progress)
        except InterruptedError:
            self.status_label.setText("Packing canceled.")
            progress.close()
            return
        except Exception as exc:  # noqa: BLE001
            progress.close()
            QMessageBox.critical(self, "Pack Failed", str(exc))
            self.status_label.setText("Packing failed. Review the error dialog and adjust the source tree.")
            return
        finally:
            progress.close()

        self._preview_info = info
        self._refresh_path_state()
        self.status_label.setText(
            f"Packed {self._output_path.name} with {info.root_count} root FHM entr"
            f"{'y' if info.root_count == 1 else 'ies'} ({info.output_size} bytes)."
        )
        self._show_missing_range_warnings(self._source.warnings)

    def _show_missing_range_warnings(self, warnings: list[PACPackWarning]) -> None:
        missing_range_warnings = [
            warning for warning in warnings if warning.code.startswith("missing_memory_range")
        ]
        if not missing_range_warnings:
            return

        preview_limit = 20
        lines = [warning.message for warning in missing_range_warnings[:preview_limit]]
        if len(missing_range_warnings) > preview_limit:
            lines.append(f"... and {len(missing_range_warnings) - preview_limit} more warning(s).")
        QMessageBox.warning(
            self,
            "FHMMemoryRange Warnings",
            "Packing completed, but some files use nonexistent root FHMMemoryRange entries.\n\n"
            + "\n".join(lines),
        )

    def _refresh_state(self) -> None:
        refresh_start = perf_counter()
        has_source = self._source is not None and self._preview_info is not None
        self.select_output_button.setEnabled(has_source)
        self.pack_button.setEnabled(has_source)

        path_state_start = perf_counter()
        self._refresh_path_state()
        path_state_elapsed = perf_counter() - path_state_start
        populate_source_tree_elapsed = 0.0
        update_selection_elapsed = 0.0
        preview_elapsed = 0.0
        self._set_bulk_refresh_enabled(False)
        try:
            details_start = perf_counter()
            if self._source is None:
                self.mode_value_label.setText("-")
                self.root_count_value_label.setText("-")
                self.metadata_value_label.setText("-")
                self.count_value_label.setText("-")
                self.warning_value_label.setText("-")
            else:
                self.mode_value_label.setText("Root directory -> multi-root PAC" if self._source.mode == "root_directory" else "Single root -> single/multi-entry PAC")
                self.root_count_value_label.setText(str(len(self._source.roots)))
                self.metadata_value_label.setText(", ".join(root.root_metadata_path.name for root in self._source.roots[:4]) + (" ..." if len(self._source.roots) > 4 else ""))
                self.count_value_label.setText(
                    f"{self._source.total_container_count} container(s) / {self._source.total_file_count} file(s)"
                )
                if not self._source.warnings:
                    self.warning_value_label.setText("None")
                else:
                    first_warning = self._source.warnings[0].message
                    extra_count = len(self._source.warnings) - 1
                    if extra_count > 0:
                        first_warning += f" (+{extra_count} more)"
                    self.warning_value_label.setText(first_warning)
            details_elapsed = perf_counter() - details_start

            populate_source_tree_start = perf_counter()
            self._populate_source_tree()
            populate_source_tree_elapsed = perf_counter() - populate_source_tree_start

            update_selection_start = perf_counter()
            self._update_selected_entry_label()
            update_selection_elapsed = perf_counter() - update_selection_start

            if not has_source:
                preview_start = perf_counter()
                self._clear_preview("Choose an exported root folder or a directory of exported root folders to preview the rebuilt PAC layout.")
                preview_elapsed = perf_counter() - preview_start
                return

            preview_start = perf_counter()
            self._populate_preview(self._preview_info)
            preview_elapsed = perf_counter() - preview_start
        finally:
            restore_updates_start = perf_counter()
            self._set_bulk_refresh_enabled(True)
            restore_updates_elapsed = perf_counter() - restore_updates_start
            self._log_timing(
                "_refresh_state timings: "
                f"path={path_state_elapsed:.3f}s, "
                f"details={details_elapsed:.3f}s, "
                f"tree={populate_source_tree_elapsed:.3f}s, "
                f"selection={update_selection_elapsed:.3f}s, "
                f"preview={preview_elapsed:.3f}s, "
                f"restore_updates={restore_updates_elapsed:.3f}s, "
                f"total={perf_counter() - refresh_start:.3f}s"
            )

    def _refresh_path_state(self) -> None:
        has_source = self._source is not None and self._preview_info is not None
        self.select_output_button.setEnabled(has_source)
        self.pack_button.setEnabled(has_source)
        self.input_value_label.setText(str(self._source.source_dir) if self._source is not None else "-")
        self.output_value_label.setText(str(self._suggest_output_path()) if has_source else "-")

    def _populate_source_tree(self) -> None:
        populate_start = perf_counter()
        self.source_tree.clear()
        self._root_sources_cache = []
        self.tree_status_label.setText("Source root preview is empty.")
        self.load_all_roots_button.setEnabled(False)
        if self._source is None:
            return

        self._root_sources_cache = list(self._source.roots)
        preview_count = min(len(self._root_sources_cache), self._root_tree_preview_limit)
        self._populate_root_items(self._root_sources_cache[:preview_count])
        if len(self._root_sources_cache) > self._root_tree_preview_limit:
            self.tree_status_label.setText(
                f"Showing {preview_count} / {len(self._root_sources_cache)} root FHM entries to keep import responsive."
            )
            self.load_all_roots_button.setEnabled(True)
        else:
            self.tree_status_label.setText(f"Showing all {len(self._root_sources_cache)} root FHM entries.")
        self._log_timing(
            f"_populate_source_tree built preview roots={preview_count}/{len(self._root_sources_cache)} "
            f"in {perf_counter() - populate_start:.3f}s"
        )

    def _populate_root_items(self, roots: list[PACPackSource]) -> None:
        root_items: list[QTreeWidgetItem] = []
        for root_source in roots:
            root_items.append(self._build_root_item(root_source))
        if root_items:
            self.source_tree.addTopLevelItems(root_items)

    def _build_root_item(self, root_source: PACPackSource) -> QTreeWidgetItem:
        root_hash_id = int(root_source.root_header_metadata["HashID"])
        group_id = int(root_source.root_header_metadata["GroupID"])
        root_item = QTreeWidgetItem(
            [
                f"{root_source.root_dir.name} | group {group_id}",
                "Deleted Root" if root_source.is_deleted else "Root",
                f"Hash 0x{root_hash_id:08x}",
                "-",
            ]
        )
        root_item.setData(0, self._ROLE_ENTRY_PAYLOAD, ("root", root_source.root_dir.name))
        if root_source.root_container is not None:
            self._set_lazy_container(root_item, root_source.root_container)
        return root_item

    def _build_container_items(self, container: PACContainerSource) -> list[QTreeWidgetItem]:
        tree_items: list[QTreeWidgetItem] = []
        for entry in container.entries:
            if entry.is_child:
                child_container = entry.child_container
                if child_container is None:
                    continue
                tree_item = QTreeWidgetItem([entry.display_name, "Child", "FHM", "-"])
                tree_item.setData(0, self._ROLE_ENTRY_PAYLOAD, ("container", child_container.relative_path or "/"))
                self._set_lazy_container(tree_item, child_container)
                tree_items.append(tree_item)
                continue

            memory_text = "-"
            if entry.memory_type is not None:
                memory_text = format_memory_type(entry.memory_type)
                if entry.memory_index is not None:
                    memory_text += f" #{entry.memory_index}"
            tree_item = QTreeWidgetItem(
                [
                    entry.display_name,
                    "Normal",
                    memory_text,
                    str(entry.current_size or 0),
                ]
            )
            tree_item.setData(0, self._ROLE_ENTRY_PAYLOAD, ("file", entry.relative_path))
            tree_items.append(tree_item)
        return tree_items

    def _set_lazy_container(self, item: QTreeWidgetItem, container: PACContainerSource) -> None:
        item.setData(0, self._ROLE_LAZY_CONTAINER, container)
        item.setData(0, self._ROLE_CHILDREN_LOADED, False)
        if container.entries:
            item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)

    def _on_tree_item_expanded(self, item: QTreeWidgetItem) -> None:
        container = item.data(0, self._ROLE_LAZY_CONTAINER)
        children_loaded = item.data(0, self._ROLE_CHILDREN_LOADED)
        if not isinstance(container, PACContainerSource) or children_loaded:
            return

        self.source_tree.blockSignals(True)
        self.source_tree.setUpdatesEnabled(False)
        try:
            item.addChildren(self._build_container_items(container))
            item.setData(0, self._ROLE_CHILDREN_LOADED, True)
        finally:
            self.source_tree.setUpdatesEnabled(True)
            self.source_tree.blockSignals(False)

    def _populate_preview(self, info: BuiltPACInfo) -> None:
        preview_start = perf_counter()
        summary_rows = [
            ("Pack Mode", "Root directory -> multi-root PAC" if info.mode == "root_directory" else "Single root PAC"),
            ("Root Count", str(info.root_count)),
            ("Total Containers", str(info.total_container_count)),
            ("Total Files", str(info.total_file_count)),
            ("Deleted Roots", str(sum(1 for root in info.roots if root.is_deleted))),
            ("Warnings", str(len(self._source.warnings)) if self._source is not None else "0"),
            ("Directory Size", f"{info.directory_size} bytes"),
            ("Payload Size", f"{info.total_payload_size} bytes"),
            ("Data End", f"{info.data_end} bytes"),
            ("Tail Padding", f"{info.tail_padding_size} bytes"),
            ("Output Size", f"{info.output_size} bytes"),
        ]

        if info.roots:
            first_root = info.roots[0]
            summary_rows.extend(
                [
                    ("First Root Hash", f"0x{first_root.root_hash_id:08x}"),
                    ("First Root Group", f"{first_root.group_id} (0x{first_root.group_id:08X})"),
                    ("First Root Deleted", "Yes" if first_root.is_deleted else "No"),
                ]
            )

        self.summary_table.setRowCount(len(summary_rows))
        for row_index, (field_name, field_value) in enumerate(summary_rows):
            field_item = QTableWidgetItem(field_name)
            value_item = QTableWidgetItem(field_value)
            field_item.setFlags(Qt.ItemIsEnabled)
            value_item.setFlags(Qt.ItemIsEnabled)
            self.summary_table.setItem(row_index, 0, field_item)
            self.summary_table.setItem(row_index, 1, value_item)
        summary_elapsed = perf_counter() - preview_start

        range_build_start = perf_counter()
        range_rows = [range_info for root_info in info.roots for range_info in root_info.ranges]
        self._range_rows_cache = []
        for range_info in range_rows:
            memory_index_text = "-" if range_info.memory_index is None else str(range_info.memory_index)
            self._range_rows_cache.append(
                [
                    f"{range_info.root_name} / 0x{range_info.root_hash_id:08x}",
                    str(range_info.index),
                    memory_index_text,
                    f"{format_memory_type(range_info.memory_type)} ({range_info.memory_type})",
                    str(range_info.alignment),
                    f"{range_info.original_size} bytes",
                    f"{range_info.current_size} bytes",
                ]
            )
        range_build_elapsed = perf_counter() - range_build_start

        preview_count = min(len(self._range_rows_cache), self._range_table_preview_limit)
        range_table_start = perf_counter()
        self._populate_range_table_rows(self._range_rows_cache[:preview_count])
        range_table_elapsed = perf_counter() - range_table_start
        if len(self._range_rows_cache) > self._range_table_preview_limit:
            self.range_status_label.setText(
                f"Showing {preview_count} / {len(self._range_rows_cache)} range rows to keep import responsive."
            )
            self.load_all_ranges_button.setEnabled(True)
        else:
            self.range_status_label.setText(f"Showing all {len(self._range_rows_cache)} range rows.")
            self.load_all_ranges_button.setEnabled(False)
        self._log_timing(
            "_populate_preview timings: "
            f"summary={summary_elapsed:.3f}s, "
            f"range_build={range_build_elapsed:.3f}s, "
            f"range_table={range_table_elapsed:.3f}s, "
            f"preview_ranges={preview_count}/{len(self._range_rows_cache)}, "
            f"total={perf_counter() - preview_start:.3f}s"
        )

    def _populate_range_table_rows(self, row_values_list: list[list[str]]) -> None:
        self.range_table.setRowCount(len(row_values_list))
        for row_index, row_values in enumerate(row_values_list):
            for column_index, value in enumerate(row_values):
                table_item = QTableWidgetItem(value)
                table_item.setFlags(Qt.ItemIsEnabled)
                self.range_table.setItem(row_index, column_index, table_item)

    def _load_all_range_rows(self) -> None:
        if not self._range_rows_cache:
            return

        self.load_all_ranges_button.setEnabled(False)
        self.range_status_label.setText(f"Loading all {len(self._range_rows_cache)} range rows...")
        self.range_table.blockSignals(True)
        self.range_table.setUpdatesEnabled(False)
        try:
            self._populate_range_table_rows(self._range_rows_cache)
        finally:
            self.range_table.setUpdatesEnabled(True)
            self.range_table.blockSignals(False)
        self.range_status_label.setText(f"Showing all {len(self._range_rows_cache)} range rows.")

    def _load_all_root_items(self) -> None:
        if not self._root_sources_cache:
            return

        self.load_all_roots_button.setEnabled(False)
        self.tree_status_label.setText(f"Loading all {len(self._root_sources_cache)} root FHM entries...")
        self.source_tree.blockSignals(True)
        self.source_tree.setUpdatesEnabled(False)
        try:
            self.source_tree.clear()
            self._populate_root_items(self._root_sources_cache)
        finally:
            self.source_tree.setUpdatesEnabled(True)
            self.source_tree.blockSignals(False)
        self.tree_status_label.setText(f"Showing all {len(self._root_sources_cache)} root FHM entries.")

    def _clear_preview(self, message: str) -> None:
        self._root_sources_cache = []
        self.tree_status_label.setText("Source root preview is empty.")
        self.load_all_roots_button.setEnabled(False)
        self._range_rows_cache = []
        self.range_status_label.setText("Range preview is empty.")
        self.load_all_ranges_button.setEnabled(False)
        self.summary_table.setRowCount(1)
        field_item = QTableWidgetItem("Status")
        value_item = QTableWidgetItem(message)
        field_item.setFlags(Qt.ItemIsEnabled)
        value_item.setFlags(Qt.ItemIsEnabled)
        self.summary_table.setItem(0, 0, field_item)
        self.summary_table.setItem(0, 1, value_item)
        self.range_table.setRowCount(0)

    def _update_selected_entry_label(self) -> None:
        selected_items = self.source_tree.selectedItems()
        if not selected_items:
            self.selection_value_label.setText("-")
            return

        payload = selected_items[0].data(0, self._ROLE_ENTRY_PAYLOAD)
        if not isinstance(payload, tuple) or len(payload) != 2:
            self.selection_value_label.setText("-")
            return

        kind, relative_path = payload
        label = relative_path or "/"
        if kind == "root":
            self.selection_value_label.setText(f"{label} / Root FHM")
            return
        if kind == "container":
            self.selection_value_label.setText(f"{label} / Child FHM Container")
            return
        self.selection_value_label.setText(f"{label} / Normal File")

    def _set_bulk_refresh_enabled(self, enabled: bool) -> None:
        self.source_tree.blockSignals(not enabled)
        self.summary_table.blockSignals(not enabled)
        self.range_table.blockSignals(not enabled)
        self.source_tree.setUpdatesEnabled(enabled)
        self.summary_table.setUpdatesEnabled(enabled)
        self.range_table.setUpdatesEnabled(enabled)

    def _log_timing(self, message: str) -> None:
        print(f"[PAC Packer] {message}")

    def _suggest_output_path(self) -> Path:
        if self._output_path is not None:
            return self._output_path
        if self._source is None:
            return Path("output.pac")
        if self._source.mode == "root_directory":
            return self._source.source_dir / f"{self._source.source_dir.name}.pac"
        return self._source.source_dir.with_suffix(".pac")
