from __future__ import annotations

from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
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

from app.fhm_builder import (
    BuiltFHMContainerInfo,
    BuiltFHMInfo,
    BuiltFHMItemInfo,
    SourceContainerInfo,
    SourceEntry,
    flatten_built_items,
    pack_directory_to_fhm,
    preview_directory_fhm_info,
    scan_directory_as_fhm_source,
)


class FHMPackerPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._source_root: SourceContainerInfo | None = None
        self._preview_info: BuiltFHMInfo | None = None
        self._output_path: Path | None = None

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(16)

        toolbar = self._build_toolbar()
        content = self._build_content()

        root_layout.addWidget(toolbar)
        root_layout.addWidget(content, 1)

        self._refresh_state()

    def _build_toolbar(self) -> QFrame:
        toolbar = QFrame()
        toolbar.setObjectName("toolbarFrame")

        layout = QHBoxLayout(toolbar)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)

        self.select_folder_button = QPushButton("Select Source Folder")
        self.select_folder_button.setObjectName("toolbarButton")
        self.select_folder_button.setCursor(Qt.PointingHandCursor)
        self.select_folder_button.clicked.connect(self._select_source_folder)

        self.select_output_button = QPushButton("Select Output FHM")
        self.select_output_button.setObjectName("pathButton")
        self.select_output_button.setCursor(Qt.PointingHandCursor)
        self.select_output_button.clicked.connect(self._select_output_file)

        self.pack_button = QPushButton("Pack FHM")
        self.pack_button.setObjectName("searchButton")
        self.pack_button.setCursor(Qt.PointingHandCursor)
        self.pack_button.clicked.connect(self._pack_fhm)

        self.status_label = QLabel("Choose a folder. Files become Normal items, and subfolders become Child FHM items.")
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

        left_title = QLabel("Source Tree")
        left_title.setObjectName("panelTitleLabel")

        left_body = QLabel(
            "The selected folder is treated as the root FHM container. "
            "Direct files become Normal items and subfolders become nested Child FHM containers."
        )
        left_body.setObjectName("panelBodyLabel")
        left_body.setWordWrap(True)

        self.source_tree = QTreeWidget()
        self.source_tree.setObjectName("sourceTree")
        self.source_tree.setHeaderLabels(["Name", "Kind", "Type", "Size"])
        self.source_tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.source_tree.header().setStretchLastSection(False)
        self.source_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.source_tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.source_tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.source_tree.header().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.source_tree.itemSelectionChanged.connect(self._on_tree_selection_changed)

        self.details_grid = QGridLayout()
        self.details_grid.setHorizontalSpacing(16)
        self.details_grid.setVerticalSpacing(12)

        self.root_value_label = self._add_detail_row(0, "Source Root")
        self.output_value_label = self._add_detail_row(1, "Output FHM")
        self.count_value_label = self._add_detail_row(2, "Container Count")
        self.file_count_value_label = self._add_detail_row(3, "File Count")
        self.selection_value_label = self._add_detail_row(4, "Selected Entry")
        self.mode_value_label = self._add_detail_row(5, "Pack Mode")

        left_layout.addWidget(left_title)
        left_layout.addWidget(left_body)
        left_layout.addWidget(self.source_tree, 1)
        left_layout.addLayout(self.details_grid)

        right_panel = QFrame()
        right_panel.setObjectName("explorerPanel")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(22, 22, 22, 22)
        right_layout.setSpacing(14)

        right_title = QLabel("Recursive Layout Preview")
        right_title.setObjectName("panelTitleLabel")

        right_body = QLabel(
            "Offsets are shown relative to each container. Child items point directly to nested FHM blobs."
        )
        right_body.setObjectName("panelBodyLabel")
        right_body.setWordWrap(True)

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
        self.summary_table.setFixedHeight(260)

        self.layout_table = QTableWidget(0, 8)
        self.layout_table.setObjectName("headerTable")
        self.layout_table.setHorizontalHeaderLabels(
            ["Container", "Item", "Kind", "Type/Ext", "Size", "Item Offset", "Payload/Child", "Padding"]
        )
        self.layout_table.verticalHeader().setVisible(False)
        self.layout_table.horizontalHeader().setStretchLastSection(False)
        self.layout_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.layout_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.layout_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.layout_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.layout_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.layout_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.layout_table.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeToContents)
        self.layout_table.horizontalHeader().setSectionResizeMode(7, QHeaderView.Stretch)
        self.layout_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.layout_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.layout_table.setAlternatingRowColors(True)
        self.layout_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        right_layout.addWidget(right_title)
        right_layout.addWidget(right_body)
        right_layout.addWidget(self.summary_table, 0)
        right_layout.addWidget(self.layout_table, 1)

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
        path = QFileDialog.getExistingDirectory(self, "Select Source Folder", "")
        if not path:
            return

        try:
            self._source_root = scan_directory_as_fhm_source(path)
            self._preview_info = preview_directory_fhm_info(self._source_root)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Scan Failed", str(exc))
            self.status_label.setText("Failed to scan the selected folder.")
            self._source_root = None
            self._preview_info = None
            self._output_path = None
            self._refresh_state()
            return

        self._output_path = self._suggest_output_path()
        self.status_label.setText(
            f"Loaded source tree with {self._preview_info.total_file_count} file(s) across "
            f"{self._preview_info.total_container_count} container(s)."
        )
        self._refresh_state()

    def _select_output_file(self) -> None:
        default_path = str(self._suggest_output_path())
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Select Output FHM",
            default_path,
            "FHM files (*.fhm);;All files (*.*)",
        )
        if not path:
            return

        self._output_path = Path(path)
        self._refresh_state()

    def _pack_fhm(self) -> None:
        if self._source_root is None or self._preview_info is None:
            QMessageBox.warning(self, "Missing Input", "Choose a source folder before packing.")
            return

        if self._output_path is None:
            self._output_path = self._suggest_output_path()

        try:
            info = pack_directory_to_fhm(self._source_root, self._output_path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Pack Failed", str(exc))
            self.status_label.setText("Packing failed. Review the error dialog and adjust the selected folder.")
            return

        self._preview_info = info
        self._populate_preview(info)
        self.status_label.setText(
            f"Packed recursive FHM tree into {self._output_path.name} "
            f"({info.output_size} bytes, {info.total_container_count} container(s))."
        )

    def _refresh_state(self) -> None:
        has_source = self._source_root is not None and self._preview_info is not None
        self.select_output_button.setEnabled(has_source)
        self.pack_button.setEnabled(has_source)

        self.root_value_label.setText(str(self._source_root.path) if self._source_root is not None else "-")
        self.output_value_label.setText(str(self._suggest_output_path()) if has_source else "-")
        self.count_value_label.setText(str(self._preview_info.total_container_count) if has_source else "-")
        self.file_count_value_label.setText(str(self._preview_info.total_file_count) if has_source else "-")
        self.mode_value_label.setText("Folder -> recursive FHM tree / directories as Child / files as Normal")

        self._populate_source_tree()
        self._update_selected_entry_label()

        if not has_source:
            self._clear_preview("Choose a source folder to preview the recursive FHM layout.")
            return

        self._populate_preview(self._preview_info)

    def _populate_source_tree(self) -> None:
        self.source_tree.clear()
        if self._source_root is None:
            return

        root_item = QTreeWidgetItem(
            [
                self._source_root.display_name or self._source_root.path.name or "/",
                "Root",
                "FHM",
                "-",
            ]
        )
        root_item.setData(0, Qt.UserRole, ("container", self._source_root.relative_path or "/"))
        self.source_tree.addTopLevelItem(root_item)
        self._populate_container_tree(root_item, self._source_root)
        root_item.setExpanded(True)

    def _populate_container_tree(self, parent_item: QTreeWidgetItem, container: SourceContainerInfo) -> None:
        for entry in container.entries:
            if entry.is_child:
                child_container = entry.child_container
                if child_container is None:
                    continue
                tree_item = QTreeWidgetItem([entry.display_name, "Child", "FHM", "-"])
                tree_item.setData(0, Qt.UserRole, ("container", child_container.relative_path or "/"))
                parent_item.addChild(tree_item)
                self._populate_container_tree(tree_item, child_container)
                continue

            file_info = entry.file_info
            if file_info is None:
                continue
            type_name = file_info.resource_type_name or "Unknown"
            tree_item = QTreeWidgetItem(
                [
                    entry.display_name,
                    "Normal",
                    f"{type_name} / {file_info.resource_extension}",
                    str(file_info.input_size),
                ]
            )
            tree_item.setData(0, Qt.UserRole, ("file", entry.relative_path))
            parent_item.addChild(tree_item)

    def _populate_preview(self, info: BuiltFHMInfo) -> None:
        summary_rows = [
            ("Root Container", info.root_container.display_name or "/"),
            ("Container Count", str(info.total_container_count)),
            ("File Count", str(info.total_file_count)),
            ("Total Input Size", f"{info.total_input_size} bytes"),
            ("Output Size", f"{info.output_size} bytes"),
            ("Total Padding", f"{info.total_padding_size} bytes"),
            ("Root Item Count", str(info.root_container.item_count)),
            ("Alignment", str(info.alignment)),
            ("Memory Type", "CPU" if info.memory_type == 0 else str(info.memory_type)),
        ]

        self.summary_table.setRowCount(len(summary_rows))
        for row_index, (field_name, field_value) in enumerate(summary_rows):
            field_item = QTableWidgetItem(field_name)
            value_item = QTableWidgetItem(field_value)
            field_item.setFlags(Qt.ItemIsEnabled)
            value_item.setFlags(Qt.ItemIsEnabled)
            self.summary_table.setItem(row_index, 0, field_item)
            self.summary_table.setItem(row_index, 1, value_item)

        flat_items = flatten_built_items(info)
        self.layout_table.setRowCount(len(flat_items))
        for row_index, item_info in enumerate(flat_items):
            if item_info.item_kind == "Child":
                type_ext = "FHM / .fhm"
                payload_or_child = (
                    f"0x{item_info.child_container_offset:08X} ({item_info.child_container_size} bytes)"
                    if item_info.child_container_offset is not None and item_info.child_container_size is not None
                    else "-"
                )
                size_value = f"{item_info.child_container_size or item_info.input_size} bytes"
            else:
                type_name = item_info.resource_type_name or "Unknown"
                type_ext = f"{type_name} / {item_info.resource_extension}"
                payload_or_child = (
                    f"0x{item_info.payload_offset:08X}" if item_info.payload_offset is not None else "-"
                )
                size_value = f"{item_info.input_size} bytes"

            row_values = [
                item_info.container_path,
                f"{item_info.index}: {item_info.display_name}",
                item_info.item_kind,
                type_ext,
                size_value,
                f"0x{item_info.item_offset:08X}",
                payload_or_child,
                str(item_info.padding_size),
            ]
            for column_index, value in enumerate(row_values):
                table_item = QTableWidgetItem(value)
                table_item.setFlags(Qt.ItemIsEnabled)
                self.layout_table.setItem(row_index, column_index, table_item)

    def _clear_preview(self, message: str) -> None:
        self.summary_table.setRowCount(1)
        field_item = QTableWidgetItem("Status")
        value_item = QTableWidgetItem(message)
        field_item.setFlags(Qt.ItemIsEnabled)
        value_item.setFlags(Qt.ItemIsEnabled)
        self.summary_table.setItem(0, 0, field_item)
        self.summary_table.setItem(0, 1, value_item)
        self.layout_table.setRowCount(0)

    def _on_tree_selection_changed(self) -> None:
        self._update_selected_entry_label()

    def _update_selected_entry_label(self) -> None:
        selected_items = self.source_tree.selectedItems()
        if not selected_items:
            self.selection_value_label.setText("-")
            return

        payload = selected_items[0].data(0, Qt.UserRole)
        if not isinstance(payload, tuple) or len(payload) != 2:
            self.selection_value_label.setText("-")
            return

        kind, relative_path = payload
        label = relative_path or "/"
        if kind == "container":
            self.selection_value_label.setText(f"{label} / Child FHM Container")
            return
        self.selection_value_label.setText(f"{label} / Normal File")

    def _suggest_output_path(self) -> Path:
        if self._output_path is not None:
            return self._output_path
        if self._source_root is None:
            return Path("output.fhm")
        return self._source_root.path.with_suffix(".fhm")
