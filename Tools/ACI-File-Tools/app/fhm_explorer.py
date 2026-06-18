from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QHeaderView,
)

from app.pac_parser import (
    build_fhm_item_metadata,
    count_container_tree,
    export_container_as_standalone_fhm,
    export_container_tree_to_directory,
    FHMItem,
    ParsedFHMContainer,
    format_fhm_item_type,
    format_memory_type,
    get_child_container,
    get_item_payload,
    list_resource_type_infos,
    parse_fhm_container,
    write_export_metadata_json,
)


@dataclass(slots=True)
class FHMNavigationState:
    container: ParsedFHMContainer
    path_segments: list[int]
    title_text: str
    description_text: str


@dataclass(slots=True)
class BrowserEntry:
    label: str
    user_data: tuple[str, int]
    search_text: str
    resource_type_name: str | None = None
    resource_extension: str | None = None
    resource_magic: str | None = None


@dataclass(slots=True)
class RecursiveMatch:
    path_segments: list[int]
    item: FHMItem


class FHMExplorerPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._current_fhm_path: Path | None = None
        self._current_fhm_blob: bytes | None = None
        self._navigation_stack: list[FHMNavigationState] = []
        self._current_entries: list[BrowserEntry] = []
        self._current_recursive_matches: list[RecursiveMatch] = []

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(16)

        toolbar = self._build_toolbar()
        path_bar = self._build_path_bar()
        search_bar = self._build_search_bar()
        splitter = self._build_splitter()

        root_layout.addWidget(toolbar)
        root_layout.addWidget(path_bar)
        root_layout.addWidget(search_bar)
        root_layout.addWidget(splitter, 1)

        self._render_empty_state()

    def _build_toolbar(self) -> QFrame:
        toolbar = QFrame()
        toolbar.setObjectName("toolbarFrame")

        layout = QHBoxLayout(toolbar)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)

        self.open_button = QPushButton("Open FHM File")
        self.open_button.setObjectName("toolbarButton")
        self.open_button.setCursor(Qt.PointingHandCursor)
        self.open_button.clicked.connect(self._open_fhm_file)

        self.export_all_button = QPushButton("Export All")
        self.export_all_button.setObjectName("pathButton")
        self.export_all_button.setCursor(Qt.PointingHandCursor)
        self.export_all_button.clicked.connect(self._export_all_items)
        self.export_all_button.setEnabled(False)

        self.file_label = QLabel("No FHM file loaded.")
        self.file_label.setObjectName("toolbarMetaLabel")
        self.file_label.setWordWrap(True)

        layout.addWidget(self.open_button, 0)
        layout.addWidget(self.export_all_button, 0)
        layout.addWidget(self.file_label, 1)
        return toolbar

    def _build_path_bar(self) -> QFrame:
        path_bar = QFrame()
        path_bar.setObjectName("pathBarFrame")

        layout = QHBoxLayout(path_bar)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(12)

        self.back_button = QPushButton("Back")
        self.back_button.setObjectName("pathButton")
        self.back_button.setCursor(Qt.PointingHandCursor)
        self.back_button.clicked.connect(self._go_back)
        self.back_button.setEnabled(False)

        self.path_label = QLabel("/")
        self.path_label.setObjectName("pathLabel")
        self.path_label.setWordWrap(True)

        layout.addWidget(self.back_button, 0)
        layout.addWidget(self.path_label, 1)
        return path_bar

    def _build_search_bar(self) -> QFrame:
        search_bar = QFrame()
        search_bar.setObjectName("searchBarFrame")

        layout = QHBoxLayout(search_bar)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(12)

        self.search_button = QPushButton("Search")
        self.search_button.setObjectName("searchButton")
        self.search_button.setCursor(Qt.PointingHandCursor)
        self.search_button.clicked.connect(self._apply_filters)

        self.recursive_search_checkbox = QCheckBox("Recursive Search")
        self.recursive_search_checkbox.setObjectName("recursiveSearchCheckbox")
        self.recursive_search_checkbox.toggled.connect(self._on_recursive_search_toggled)

        self.type_filter_combo = QComboBox()
        self.type_filter_combo.setObjectName("typeFilterCombo")
        self.type_filter_combo.currentIndexChanged.connect(self._on_type_filter_changed)
        self._populate_type_filter_combo(include_fhm=True)

        layout.addWidget(self.search_button, 0)
        layout.addWidget(self.recursive_search_checkbox, 0)
        layout.addWidget(self.type_filter_combo, 1)
        return search_bar

    def _build_splitter(self) -> QSplitter:
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(8)

        left_panel = QFrame()
        left_panel.setObjectName("explorerPanel")
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(22, 22, 22, 22)
        left_layout.setSpacing(14)

        self.left_title = QLabel("FHM Items")
        self.left_title.setObjectName("panelTitleLabel")

        self.left_body = QLabel("Open an `.fhm` file to browse its root container and nested child FHM items.")
        self.left_body.setObjectName("panelBodyLabel")
        self.left_body.setWordWrap(True)

        self.browser_list = QListWidget()
        self.browser_list.setObjectName("explorerList")
        self.browser_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.browser_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.browser_list.currentRowChanged.connect(self._on_list_selection_changed)
        self.browser_list.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.browser_list.customContextMenuRequested.connect(self._show_context_menu)

        left_layout.addWidget(self.left_title)
        left_layout.addWidget(self.left_body)
        left_layout.addWidget(self.browser_list, 1)

        right_panel = QFrame()
        right_panel.setObjectName("explorerPanel")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(22, 22, 22, 22)
        right_layout.setSpacing(14)

        self.header_title = QLabel("FHM Container")
        self.header_title.setObjectName("panelTitleLabel")

        self.header_body = QLabel("Open an `.fhm` file and select an item to inspect its parsed fields.")
        self.header_body.setObjectName("panelBodyLabel")
        self.header_body.setWordWrap(True)

        self.header_table = QTableWidget(0, 2)
        self.header_table.setObjectName("headerTable")
        self.header_table.setHorizontalHeaderLabels(["Field", "Value"])
        self.header_table.verticalHeader().setVisible(False)
        self.header_table.horizontalHeader().setStretchLastSection(True)
        self.header_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.header_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.header_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.header_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.header_table.setAlternatingRowColors(True)
        self.header_table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

        right_layout.addWidget(self.header_title)
        right_layout.addWidget(self.header_body)
        right_layout.addWidget(self.header_table, 1)

        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([420, 760])
        return splitter

    def _open_fhm_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open FHM File",
            "",
            "FHM files (*.FHM *.fhm);;All files (*.*)",
        )
        if not path:
            return

        self.load_fhm_file(path)

    def load_fhm_file(self, path: str) -> None:
        fhm_path = Path(path)
        try:
            blob = fhm_path.read_bytes()
            container = parse_fhm_container(blob, 0)
        except Exception as exc:  # noqa: BLE001
            self._release_open_fhm()
            self.file_label.setText("No FHM file loaded.")
            self._render_empty_state()
            QMessageBox.critical(self, "FHM Parse Error", str(exc))
            return

        self._current_fhm_path = fhm_path
        self._current_fhm_blob = blob
        self._navigation_stack = [
            FHMNavigationState(
                container=container,
                path_segments=[],
                title_text=f"Items in {fhm_path.name}",
                description_text="Double-click a child FHM item to descend into it. Normal items are listed for inspection only.",
            )
        ]

        file_size_mib = len(blob) / (1024 * 1024)
        self.file_label.setText(
            f"{fhm_path.name}  |  {file_size_mib:.2f} MiB  |  Root item count: {container.count}"
        )
        self._render_current_container()

    def _render_empty_state(self) -> None:
        self.browser_list.blockSignals(True)
        self.browser_list.clear()
        self.browser_list.blockSignals(False)
        self._current_entries.clear()
        self._current_recursive_matches.clear()
        self.left_title.setText("FHM Items")
        self.left_body.setText("Open an `.fhm` file to browse its root container and nested child FHM items.")
        self.path_label.setText("/")
        self.back_button.setEnabled(False)
        self.search_button.setEnabled(False)
        self._set_recursive_search_enabled(False)
        self.export_all_button.setEnabled(False)
        self.type_filter_combo.setEnabled(False)
        self._clear_header_view("Open an `.fhm` file and select an item to inspect its parsed fields.")

    def _render_current_container(self) -> None:
        state = self._current_navigation_state()
        if state is None:
            self._render_empty_state()
            return

        self.browser_list.blockSignals(True)

        self.left_title.setText(state.title_text)
        self.left_body.setText(state.description_text)
        self.path_label.setText(self._format_path(state.path_segments))
        self.back_button.setEnabled(len(self._navigation_stack) > 1)
        self.search_button.setEnabled(True)
        self._set_recursive_search_enabled(True)
        self.export_all_button.setEnabled(True)
        self.type_filter_combo.setEnabled(True)

        entries: list[BrowserEntry] = []
        for item in state.container.items:
            search_fragments = [
                item.display_name,
                format_fhm_item_type(item.header.item_type),
            ]
            if item.resource_type_name:
                search_fragments.append(item.resource_type_name)
            if item.resource_extension:
                search_fragments.append(item.resource_extension)
            if item.resource_magic:
                search_fragments.append(item.resource_magic)

            entries.append(
                BrowserEntry(
                    label=item.display_name,
                    user_data=("fhm_item", item.index),
                    search_text=" ".join(search_fragments).lower(),
                    resource_type_name=item.resource_type_name,
                    resource_extension=item.resource_extension,
                    resource_magic=item.resource_magic,
                )
            )

        self._set_current_entries(entries)
        self.browser_list.blockSignals(False)
        self._populate_container_table(state, None)

    def _on_list_selection_changed(self, row: int) -> None:
        data = self._current_item_data(row)
        if data is None:
            state = self._current_navigation_state()
            if state is not None:
                self._populate_container_table(state, None)
            return

        item_kind, index = data
        if item_kind == "recursive_item":
            if 0 <= index < len(self._current_recursive_matches):
                self._populate_recursive_match_table(self._current_recursive_matches[index])
            return

        if item_kind != "fhm_item":
            return

        state = self._current_navigation_state()
        if state is None or index < 0 or index >= len(state.container.items):
            self._clear_header_view("Select an item to inspect it.")
            return

        self._populate_container_table(state, state.container.items[index])

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.UserRole)
        if not isinstance(data, tuple) or len(data) != 2:
            return

        item_kind, index = data
        try:
            if item_kind == "fhm_item":
                self._open_child_fhm(index)
            elif item_kind == "recursive_item":
                self._open_recursive_match(index)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "FHM Parse Error", str(exc))

    def _open_child_fhm(self, item_index: int) -> None:
        state = self._current_navigation_state()
        if state is None or self._current_fhm_blob is None:
            return

        if item_index < 0 or item_index >= len(state.container.items):
            return

        item = state.container.items[item_index]
        if not item.header.is_child:
            return

        child_container = get_child_container(self._current_fhm_blob, state.container, item_index)
        self._navigation_stack.append(
            FHMNavigationState(
                container=child_container,
                path_segments=[*state.path_segments, item_index],
                title_text=f"Items in {item_index}.fhm",
                description_text="This is a nested child FHM container. Double-click another child item to descend further.",
            )
        )
        self._render_current_container()

    def _open_recursive_match(self, match_index: int) -> None:
        if match_index < 0 or match_index >= len(self._current_recursive_matches):
            return

        match = self._current_recursive_matches[match_index]
        self.recursive_search_checkbox.setChecked(False)
        self._navigation_stack = self._build_navigation_stack_for_path(match.path_segments)
        self._render_current_container()

        target_row = match.item.index
        if 0 <= target_row < self.browser_list.count():
            self.browser_list.setCurrentRow(target_row)

    def _go_back(self) -> None:
        if len(self._navigation_stack) <= 1:
            return

        self._navigation_stack.pop()
        self._render_current_container()

    def _show_context_menu(self, position) -> None:
        if self._current_fhm_blob is None:
            return

        item = self.browser_list.itemAt(position)
        if item is not None and item is not self.browser_list.currentItem():
            self.browser_list.setCurrentItem(item)

        menu = QMenu(self)
        data = self._current_item_data(self.browser_list.currentRow())
        if data is not None:
            export_item_action = menu.addAction("Export Current Item")
            export_item_action.triggered.connect(self._export_selected)

        if self._current_navigation_state() is not None or data is not None:
            recursive_export_action = menu.addAction("Recursive Export Current Container")
            recursive_export_action.triggered.connect(self._recursive_export_current_container)

        if menu.isEmpty():
            return

        menu.exec_(self.browser_list.mapToGlobal(position))

    def _export_selected(self) -> None:
        if self._current_fhm_blob is None:
            QMessageBox.warning(self, "No FHM Loaded", "Open an `.fhm` file before exporting.")
            return

        data = self._current_item_data(self.browser_list.currentRow())
        if data is None:
            QMessageBox.warning(self, "No Selection", "Select an item to export.")
            return

        item_kind, index = data
        payload: bytes
        suggested_name = "export.bin"
        metadata: dict[str, object] | None = None

        if item_kind == "recursive_item":
            if index < 0 or index >= len(self._current_recursive_matches):
                QMessageBox.warning(self, "No Selection", "Select a valid recursive search result to export.")
                return

            match = self._current_recursive_matches[index]
            if match.item.data_header is None:
                QMessageBox.warning(self, "Unsupported Selection", "The selected recursive match cannot be exported.")
                return

            payload = get_item_payload(self._current_fhm_blob, match.item)
            suggested_name = match.item.display_name
            metadata = build_fhm_item_metadata(match.item)
        else:
            state = self._current_navigation_state()
            if state is None or index < 0 or index >= len(state.container.items):
                QMessageBox.warning(self, "No Selection", "Select a valid item to export.")
                return

            item = state.container.items[index]
            if item.data_header is not None:
                payload = get_item_payload(self._current_fhm_blob, item)
                suggested_name = item.display_name
                metadata = build_fhm_item_metadata(item)
            elif item.header.is_child:
                child_container = get_child_container(self._current_fhm_blob, state.container, index)
                payload = export_container_as_standalone_fhm(self._current_fhm_blob, child_container)
                suggested_name = f"{index}.fhm"
                metadata = build_fhm_item_metadata(item)
            else:
                QMessageBox.warning(self, "Unsupported Selection", "The selected item cannot be exported.")
                return

        self._save_export_bytes(payload, suggested_name, "Export Selected Item", metadata)

    def _recursive_export_current_container(self) -> None:
        if self._current_fhm_blob is None:
            QMessageBox.warning(self, "No FHM Loaded", "Open an `.fhm` file before exporting.")
            return

        try:
            container, folder_name, root_metadata = self._resolve_recursive_export_target()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Recursive Export Failed", str(exc))
            return

        default_dir = self._current_fhm_path.parent if self._current_fhm_path is not None else Path.cwd()
        output_base = QFileDialog.getExistingDirectory(
            self,
            "Select Export Directory",
            str(default_dir),
        )
        if not output_base:
            return

        try:
            target_dir = Path(output_base) / folder_name
            file_count, container_count = export_container_tree_to_directory(
                self._current_fhm_blob,
                container,
                target_dir,
                root_metadata=root_metadata,
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Recursive Export Failed", str(exc))
            return

        self.file_label.setText(
            f"Exported {file_count} file(s) from {container_count} container(s) into {target_dir.name}."
        )

    def _export_all_items(self) -> None:
        if self._current_fhm_blob is None:
            QMessageBox.warning(self, "No FHM Loaded", "Open an `.fhm` file before exporting.")
            return

        default_dir = self._current_fhm_path.parent if self._current_fhm_path is not None else Path.cwd()
        output_base = QFileDialog.getExistingDirectory(
            self,
            "Select Export Directory",
            str(default_dir),
        )
        if not output_base:
            return

        root_container = parse_fhm_container(self._current_fhm_blob, 0)
        folder_name = self._current_fhm_path.stem if self._current_fhm_path is not None else "root"
        total_files, total_containers = count_container_tree(self._current_fhm_blob, root_container)
        total_units = total_files + total_containers

        progress = QProgressDialog("Exporting all items...", "Cancel", 0, total_units, self)
        progress.setWindowTitle("Export All Items")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        def update_progress(current: int, total: int, label: str) -> None:
            progress.setMaximum(total)
            progress.setValue(current)
            progress.setLabelText(f"Exporting {label}")
            QApplication.processEvents()
            if progress.wasCanceled():
                raise RuntimeError("Export canceled by user.")

        try:
            target_dir = Path(output_base) / folder_name
            file_count, container_count = export_container_tree_to_directory(
                self._current_fhm_blob,
                root_container,
                target_dir,
                progress_callback=update_progress,
            )
        except RuntimeError as exc:
            progress.close()
            if str(exc) == "Export canceled by user.":
                self.file_label.setText("Export canceled.")
                return
            QMessageBox.critical(self, "Export Failed", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            progress.close()
            QMessageBox.critical(self, "Export Failed", str(exc))
            return

        progress.setValue(total_units)
        progress.close()
        self.file_label.setText(
            f"Exported {file_count} file(s) from {container_count} container(s) into {folder_name}."
        )

    def _apply_filters(self) -> None:
        if self._current_fhm_blob is None:
            self.browser_list.blockSignals(True)
            self.browser_list.clear()
            self.browser_list.blockSignals(False)
            self._current_recursive_matches.clear()
            self._clear_header_view("Open an `.fhm` file before running search.")
            return

        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.browser_list.blockSignals(True)
            self.browser_list.clear()
            self._current_recursive_matches.clear()

            selected_magic = self.type_filter_combo.currentData()
            if self.recursive_search_checkbox.isChecked():
                filtered_entries = self._build_recursive_entries(selected_magic)
            else:
                filtered_entries = self._filter_direct_entries(selected_magic)

            for entry in filtered_entries:
                list_item = QListWidgetItem(entry.label)
                list_item.setData(Qt.UserRole, entry.user_data)
                self.browser_list.addItem(list_item)

            self.browser_list.blockSignals(False)

            if filtered_entries:
                self.browser_list.setCurrentRow(0)
                return

            if self.recursive_search_checkbox.isChecked():
                self._clear_header_view("No recursive FHM items match the current filter.")
            else:
                self._clear_header_view("No FHM items match the current filter.")
        finally:
            QApplication.restoreOverrideCursor()

    def _populate_type_filter_combo(self, include_fhm: bool) -> None:
        previous_data = self.type_filter_combo.currentData()
        self.type_filter_combo.blockSignals(True)
        self.type_filter_combo.clear()
        self.type_filter_combo.addItem("All Types / * / *", "*")
        for info in list_resource_type_infos():
            if not include_fhm and info.extension == ".fhm":
                continue
            self.type_filter_combo.addItem(info.combo_label, info.magic_display)
        selected_index = 0
        if previous_data is not None:
            for index in range(self.type_filter_combo.count()):
                if self.type_filter_combo.itemData(index) == previous_data:
                    selected_index = index
                    break
        self.type_filter_combo.setCurrentIndex(selected_index)
        self.type_filter_combo.blockSignals(False)

    def _on_recursive_search_toggled(self, checked: bool) -> None:
        self._populate_type_filter_combo(include_fhm=not checked)
        if not checked:
            self._apply_filters()

    def _on_type_filter_changed(self) -> None:
        if not self.recursive_search_checkbox.isChecked():
            self._apply_filters()

    def _save_export_bytes(
        self,
        payload: bytes,
        suggested_name: str,
        dialog_title: str,
        metadata: dict[str, object] | None = None,
    ) -> None:
        default_dir = self._current_fhm_path.parent if self._current_fhm_path is not None else Path.cwd()
        default_path = default_dir / suggested_name
        path, _ = QFileDialog.getSaveFileName(
            self,
            dialog_title,
            str(default_path),
            "All files (*.*)",
        )
        if not path:
            return

        try:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            if metadata is not None:
                write_export_metadata_json(target, metadata)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Export Failed", str(exc))
            return

        self.file_label.setText(f"Exported {target.name} ({len(payload)} bytes).")

    def _populate_container_table(self, state: FHMNavigationState, selected_item: FHMItem | None) -> None:
        current_path = self._format_path(state.path_segments)
        self.header_title.setText("FHM Container")
        self.header_body.setText(f"Browsing container at path {current_path}")

        rows: list[tuple[str, str]] = [
            ("Path", current_path),
            ("Container Offset", f"0x{state.container.offset:08X}"),
            ("Item Count", str(state.container.count)),
        ]

        if selected_item is not None:
            rows.extend(
                [
                    ("Selected Item", selected_item.display_name),
                    ("Selected Item Type", format_fhm_item_type(selected_item.header.item_type)),
                    ("Selected Item Offset", f"0x{selected_item.header.offset:08X}"),
                ]
            )

            if selected_item.data_header is not None:
                rows.extend(
                    [
                        ("Item Resource Type", selected_item.resource_type_name or "Unknown"),
                        ("Item Extension", selected_item.resource_extension),
                        ("Item Magic", selected_item.resource_magic or "-"),
                        ("Item Memory Index", str(selected_item.data_header.memory_index)),
                        (
                            "Item Memory Type",
                            f"{format_memory_type(selected_item.data_header.memory_type)} ({selected_item.data_header.memory_type})",
                        ),
                        ("Item Alignment", str(selected_item.data_header.alignment)),
                        ("Item Data Offset", f"0x{selected_item.data_header.offset:08X}"),
                        ("Item Data Size", f"{selected_item.data_header.size} (0x{selected_item.data_header.size:08X})"),
                    ]
                )
            elif selected_item.header.is_child:
                rows.append(("Child FHM Target Offset", f"0x{(state.container.offset + selected_item.header.offset):08X}"))

        self._populate_table(rows)

    def _populate_recursive_match_table(self, match: RecursiveMatch) -> None:
        self.header_title.setText("Recursive Search Result")
        self.header_body.setText(f"Matched item at path {self._format_item_path(match.path_segments, match.item.display_name)}")

        rows: list[tuple[str, str]] = [
            ("Match Path", self._format_item_path(match.path_segments, match.item.display_name)),
            ("Container Path", self._format_path(match.path_segments)),
            ("Selected Item", match.item.display_name),
            ("Selected Item Type", format_fhm_item_type(match.item.header.item_type)),
            ("Selected Item Offset", f"0x{match.item.header.offset:08X}"),
        ]

        if match.item.data_header is not None:
            rows.extend(
                [
                    ("Item Resource Type", match.item.resource_type_name or "Unknown"),
                    ("Item Extension", match.item.resource_extension),
                    ("Item Magic", match.item.resource_magic or "-"),
                    ("Item Memory Index", str(match.item.data_header.memory_index)),
                    (
                        "Item Memory Type",
                        f"{format_memory_type(match.item.data_header.memory_type)} ({match.item.data_header.memory_type})",
                    ),
                    ("Item Alignment", str(match.item.data_header.alignment)),
                    ("Item Data Offset", f"0x{match.item.data_header.offset:08X}"),
                    ("Item Data Size", f"{match.item.data_header.size} (0x{match.item.data_header.size:08X})"),
                ]
            )

        self._populate_table(rows)

    def _populate_table(self, rows: list[tuple[str, str]]) -> None:
        self.header_table.setRowCount(len(rows))
        for row, (field_name, value) in enumerate(rows):
            field_item = QTableWidgetItem(field_name)
            value_item = QTableWidgetItem(value)
            field_item.setFlags(field_item.flags() & ~Qt.ItemIsSelectable)
            value_item.setFlags(value_item.flags() & ~Qt.ItemIsSelectable)
            self.header_table.setItem(row, 0, field_item)
            self.header_table.setItem(row, 1, value_item)

        self.header_table.resizeRowsToContents()

    def _clear_header_view(self, message: str) -> None:
        self.header_title.setText("FHM Container")
        self.header_body.setText(message)
        self.header_table.clearContents()
        self.header_table.setRowCount(0)

    def _release_open_fhm(self) -> None:
        self._current_fhm_path = None
        self._current_fhm_blob = None
        self._navigation_stack.clear()
        self._current_entries.clear()
        self._current_recursive_matches.clear()

    def _current_item_data(self, row: int) -> tuple[str, int] | None:
        if row < 0:
            return None

        item = self.browser_list.item(row)
        if item is None:
            return None

        data = item.data(Qt.UserRole)
        if not isinstance(data, tuple) or len(data) != 2:
            return None

        return data

    def _current_navigation_state(self) -> FHMNavigationState | None:
        if not self._navigation_stack:
            return None
        return self._navigation_stack[-1]

    def _set_current_entries(self, entries: list[BrowserEntry]) -> None:
        self._current_entries = entries
        self._apply_filters()

    def _filter_direct_entries(self, selected_magic: object) -> list[BrowserEntry]:
        filtered_entries: list[BrowserEntry] = []
        for entry in self._current_entries:
            if self.type_filter_combo.isEnabled() and selected_magic not in (None, "*"):
                if entry.resource_magic != selected_magic:
                    continue
            filtered_entries.append(entry)
        return filtered_entries

    def _build_recursive_entries(self, selected_magic: object) -> list[BrowserEntry]:
        state = self._current_navigation_state()
        if state is None or self._current_fhm_blob is None:
            return []

        matches: list[RecursiveMatch] = []
        self._collect_recursive_matches(state.container, state.path_segments, matches, selected_magic)
        self._current_recursive_matches = matches

        entries: list[BrowserEntry] = []
        for index, match in enumerate(matches):
            label = self._format_item_path(match.path_segments, match.item.display_name)
            entries.append(
                BrowserEntry(
                    label=label,
                    user_data=("recursive_item", index),
                    search_text=label.lower(),
                    resource_type_name=match.item.resource_type_name,
                    resource_extension=match.item.resource_extension,
                    resource_magic=match.item.resource_magic,
                )
            )
        return entries

    def _collect_recursive_matches(
        self,
        container: ParsedFHMContainer,
        path_segments: list[int],
        matches: list[RecursiveMatch],
        selected_magic: object,
    ) -> None:
        if self._current_fhm_blob is None:
            return

        for item in container.items:
            if item.header.is_child:
                child_container = get_child_container(self._current_fhm_blob, container, item.index)
                self._collect_recursive_matches(
                    child_container,
                    [*path_segments, item.index],
                    matches,
                    selected_magic,
                )
                continue

            if selected_magic not in (None, "*") and item.resource_magic != selected_magic:
                continue

            matches.append(RecursiveMatch(path_segments=path_segments.copy(), item=item))

    def _build_navigation_stack_for_path(self, path_segments: list[int]) -> list[FHMNavigationState]:
        if self._current_fhm_blob is None:
            return []

        stack: list[FHMNavigationState] = []
        container = parse_fhm_container(self._current_fhm_blob, 0)
        title_name = self._current_fhm_path.name if self._current_fhm_path is not None else "root.fhm"
        stack.append(
            FHMNavigationState(
                container=container,
                path_segments=[],
                title_text=f"Items in {title_name}",
                description_text="Double-click a child FHM item to descend into it. Normal items are listed for inspection only.",
            )
        )

        current_container = container
        current_path: list[int] = []
        for child_index in path_segments:
            current_container = get_child_container(self._current_fhm_blob, current_container, child_index)
            current_path = [*current_path, child_index]
            stack.append(
                FHMNavigationState(
                    container=current_container,
                    path_segments=current_path,
                    title_text=f"Items in {child_index}.fhm",
                    description_text="This is a nested child FHM container. Double-click another child item to descend further.",
                )
            )

        return stack

    def _set_recursive_search_enabled(self, enabled: bool) -> None:
        self.recursive_search_checkbox.setEnabled(enabled)
        if enabled:
            return

        self.recursive_search_checkbox.blockSignals(True)
        self.recursive_search_checkbox.setChecked(False)
        self.recursive_search_checkbox.blockSignals(False)
        self._populate_type_filter_combo(include_fhm=True)

    def _resolve_recursive_export_target(
        self,
    ) -> tuple[ParsedFHMContainer, str, dict[str, object] | None]:
        if self._current_fhm_blob is None:
            raise ValueError("No FHM file is currently loaded.")

        data = self._current_item_data(self.browser_list.currentRow())
        state = self._current_navigation_state()

        if data is None:
            if state is None:
                raise ValueError("Open an `.fhm` file before exporting.")
            return (
                state.container,
                self._build_container_export_stem(state.path_segments),
                self._build_container_metadata_for_path(state.path_segments),
            )

        item_kind, index = data
        if item_kind == "recursive_item":
            if index < 0 or index >= len(self._current_recursive_matches):
                raise ValueError("Selected recursive search result is out of range.")
            match = self._current_recursive_matches[index]
            container = self._get_container_for_path(match.path_segments)
            return (
                container,
                self._build_container_export_stem(match.path_segments),
                self._build_container_metadata_for_path(match.path_segments),
            )

        if item_kind != "fhm_item":
            if state is None:
                raise ValueError("No FHM container is available for recursive export.")
            return (
                state.container,
                self._build_container_export_stem(state.path_segments),
                self._build_container_metadata_for_path(state.path_segments),
            )

        if state is None or index < 0 or index >= len(state.container.items):
            raise ValueError("Selected FHM item is out of range.")

        item = state.container.items[index]
        if item.header.is_child:
            child_container = get_child_container(self._current_fhm_blob, state.container, index)
            return child_container, str(index), build_fhm_item_metadata(item)

        return (
            state.container,
            self._build_container_export_stem(state.path_segments),
            self._build_container_metadata_for_path(state.path_segments),
        )

    def _get_container_for_path(self, path_segments: list[int]) -> ParsedFHMContainer:
        if self._current_fhm_blob is None:
            raise ValueError("No FHM file is currently loaded.")

        container = parse_fhm_container(self._current_fhm_blob, 0)
        for child_index in path_segments:
            container = get_child_container(self._current_fhm_blob, container, child_index)
        return container

    def _get_item_for_path(self, path_segments: list[int]) -> FHMItem:
        if self._current_fhm_blob is None:
            raise ValueError("No FHM file is currently loaded.")
        if not path_segments:
            raise ValueError("Root FHM paths do not have a backing FHM item header.")

        container = parse_fhm_container(self._current_fhm_blob, 0)
        for child_index in path_segments[:-1]:
            container = get_child_container(self._current_fhm_blob, container, child_index)

        item_index = path_segments[-1]
        if item_index < 0 or item_index >= len(container.items):
            raise ValueError("Requested FHM item path is out of range.")
        return container.items[item_index]

    def _build_container_metadata_for_path(self, path_segments: list[int]) -> dict[str, object] | None:
        if not path_segments:
            return None
        return build_fhm_item_metadata(self._get_item_for_path(path_segments))

    def _build_container_export_name(self, path_segments: list[int]) -> str:
        if self._current_fhm_path is None:
            base_name = "container"
        else:
            base_name = self._current_fhm_path.stem

        if not path_segments:
            return base_name + ".fhm"

        suffix = "_".join(str(segment) for segment in path_segments)
        return f"{base_name}_{suffix}.fhm"

    def _build_container_export_stem(self, path_segments: list[int]) -> str:
        return Path(self._build_container_export_name(path_segments)).stem

    @staticmethod
    def _format_path(segments: list[int]) -> str:
        if not segments:
            return "/"
        return "/".join(str(segment) for segment in segments) + "/"

    @staticmethod
    def _format_item_path(container_segments: list[int], item_name: str) -> str:
        prefix = FHMExplorerPage._format_path(container_segments)
        if prefix == "/":
            return item_name
        return prefix + item_name
