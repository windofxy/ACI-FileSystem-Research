from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
import os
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
    QLineEdit,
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
    build_root_fhm_metadata,
    export_container_as_standalone_fhm,
    export_container_tree_to_directory,
    PACDirectoryEntry,
    FHMHeader,
    FHMItem,
    PACFile,
    ParsedFHMContainer,
    format_ace_date,
    format_ace_date_rev,
    format_fhm_item_type,
    format_memory_type,
    get_child_container,
    get_item_payload,
    list_dpl_compression_headers,
    list_resource_type_infos,
    parse_fhm_container,
    parse_pac_directory_merged,
    parse_pac_file,
    read_fhm_blob,
    read_fhm_blob_with_compression_headers,
    write_pac_archive_metadata_json,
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
    match_text: str
    root_hash_text: str | None = None
    resource_type_name: str | None = None
    resource_extension: str | None = None
    resource_magic: str | None = None


@dataclass(slots=True)
class RecursiveMatch:
    path_segments: list[int]
    item: FHMItem


class PACExplorerPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._current_pac: PACFile | None = None
        self._root_entries: list[PACDirectoryEntry] = []
        self._current_root_index: int | None = None
        self._current_source_directory: Path | None = None
        self._is_merged_mode = False
        self._current_root_header: FHMHeader | None = None
        self._current_root_blob: bytes | None = None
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

        self._render_root_list()

    def _build_toolbar(self) -> QFrame:
        toolbar = QFrame()
        toolbar.setObjectName("toolbarFrame")

        layout = QHBoxLayout(toolbar)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)

        self.open_button = QPushButton("Open PAC File")
        self.open_button.setObjectName("toolbarButton")
        self.open_button.setCursor(Qt.PointingHandCursor)
        self.open_button.clicked.connect(self._open_pac_file)

        self.open_directory_button = QPushButton("Open PAC Directory")
        self.open_directory_button.setObjectName("pathButton")
        self.open_directory_button.setCursor(Qt.PointingHandCursor)
        self.open_directory_button.clicked.connect(self._open_pac_directory)

        self.export_all_button = QPushButton("Export All")
        self.export_all_button.setObjectName("pathButton")
        self.export_all_button.setCursor(Qt.PointingHandCursor)
        self.export_all_button.clicked.connect(self._export_all_roots)
        self.export_all_button.setEnabled(False)

        self.file_label = QLabel("No PAC source loaded.")
        self.file_label.setObjectName("toolbarMetaLabel")
        self.file_label.setWordWrap(True)

        layout.addWidget(self.open_button, 0)
        layout.addWidget(self.open_directory_button, 0)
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

        self.search_text_input = QLineEdit()
        self.search_text_input.setObjectName("searchTextInput")
        self.search_text_input.setPlaceholderText("Name contains...")
        self.search_text_input.setClearButtonEnabled(True)
        self.search_text_input.returnPressed.connect(self._apply_filters)

        self.exact_search_checkbox = QCheckBox("Exact Match")
        self.exact_search_checkbox.setObjectName("exactSearchCheckbox")

        self.type_filter_combo = QComboBox()
        self.type_filter_combo.setObjectName("typeFilterCombo")
        self.type_filter_combo.currentIndexChanged.connect(self._on_type_filter_changed)
        self._populate_type_filter_combo(include_fhm=True)

        layout.addWidget(self.search_button, 0)
        layout.addWidget(self.recursive_search_checkbox, 0)
        layout.addWidget(self.search_text_input, 1)
        layout.addWidget(self.exact_search_checkbox, 0)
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

        self.left_title = QLabel("FHM Containers")
        self.left_title.setObjectName("panelTitleLabel")

        self.left_body = QLabel("Entries parsed from the outer `DPL/PAC` directory. Double-click an FHM to inspect its items.")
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

        self.header_title = QLabel("FHM Header")
        self.header_title.setObjectName("panelTitleLabel")

        self.header_body = QLabel("Open a PAC file or PAC directory and select an FHM container to view its parsed header fields.")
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

    def _open_pac_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open PAC File",
            str(self._default_output_dir()),
            "PAC files (*.PAC *.pac);;All files (*.*)",
        )
        if not path:
            return

        self.load_pac_file(path)

    def _open_pac_directory(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            "Open PAC Directory",
            str(self._default_output_dir()),
        )
        if not path:
            return

        self.load_pac_directory(path)

    def load_pac_file(self, path: str) -> None:
        try:
            pac_file = parse_pac_file(path)
        except Exception as exc:  # noqa: BLE001
            self._clear_loaded_source()
            self._clear_header_view("Open a PAC file or PAC directory and select an FHM container to view its parsed header fields.")
            self.file_label.setText("No PAC source loaded.")
            self._render_root_list()
            QMessageBox.critical(self, "PAC Parse Error", str(exc))
            return

        self._current_pac = pac_file
        self._is_merged_mode = False
        self._current_source_directory = pac_file.path.parent
        self._root_entries = [
            PACDirectoryEntry(
                pac_file=pac_file,
                header=header,
                priority=0,
                relative_path=pac_file.path.name,
            )
            for header in pac_file.fhm_headers
        ]
        self._release_open_fhm()

        file_name = pac_file.path.name
        file_size_mib = pac_file.file_size / (1024 * 1024)
        self.file_label.setText(
            f"{file_name}  |  {file_size_mib:.2f} MiB  |  {len(pac_file.fhm_headers)} FHM container(s)  |  "
            f"DPL count field: {pac_file.header.count}"
        )
        self._render_root_list()

    def load_pac_directory(self, path: str) -> None:
        directory_path = Path(path)
        try:
            root_entries = parse_pac_directory_merged(directory_path)
        except Exception as exc:  # noqa: BLE001
            self._clear_loaded_source()
            self._clear_header_view("Open a PAC directory and select an FHM container to view its parsed header fields.")
            self.file_label.setText("No PAC source loaded.")
            self._render_root_list()
            QMessageBox.critical(self, "PAC Merge Error", str(exc))
            return

        self._current_pac = root_entries[0].pac_file
        self._is_merged_mode = True
        self._current_source_directory = directory_path
        self._root_entries = root_entries
        self._release_open_fhm()

        pac_file_count = len({entry.pac_file.path for entry in root_entries})
        self.file_label.setText(
            f"{directory_path.name}  |  merged mode  |  {len(root_entries)} effective FHM container(s)  |  "
            f"{pac_file_count} PAC file(s)"
        )
        self._render_root_list()

    def _clear_loaded_source(self) -> None:
        self._current_pac = None
        self._root_entries.clear()
        self._current_source_directory = None
        self._is_merged_mode = False
        self._release_open_fhm()

    def _has_loaded_source(self) -> bool:
        return bool(self._root_entries)

    def _default_output_dir(self) -> Path:
        if self._current_source_directory is not None:
            return self._current_source_directory
        if self._current_pac is not None:
            return self._current_pac.path.parent
        return Path.cwd()

    def _render_root_list(self) -> None:
        self.browser_list.blockSignals(True)

        self.left_title.setText("FHM Containers")
        if self._is_merged_mode:
            self.left_body.setText(
                "Entries merged from the selected PAC directory. Higher-priority DATA PAC files override lower-priority ones by FHM hash."
            )
        else:
            self.left_body.setText(
                "Entries parsed from the outer `DPL/PAC` directory. Double-click an FHM to inspect its items."
            )
        self.path_label.setText("/")
        self.back_button.setEnabled(False)
        has_source = self._has_loaded_source()
        self.search_button.setEnabled(has_source)
        self._set_recursive_search_enabled(has_source)
        self.search_text_input.setEnabled(has_source)
        self.exact_search_checkbox.setEnabled(has_source)
        self.export_all_button.setEnabled(has_source)
        self.type_filter_combo.setEnabled(has_source)

        if has_source:
            entries: list[BrowserEntry] = []
            for root_index, root_entry in enumerate(self._root_entries):
                header = root_entry.header
                text = f"{header.group_id}.fhm"
                if self._is_merged_mode:
                    text += f"  |  {Path(root_entry.relative_path).name}"
                if header.is_deleted:
                    text += "  |  Deleted"

                entries.append(
                    BrowserEntry(
                        label=text,
                        user_data=("root_fhm", root_index),
                        search_text=f"{text} {header.group_id} {header.hash_id:08x} {root_entry.relative_path}".lower(),
                        match_text=f"{header.group_id}.fhm".lower(),
                        root_hash_text=self._format_root_hash_id(header.hash_id).lower(),
                    )
                )
            self._set_current_entries(entries)
        else:
            self._set_current_entries([])
            self._clear_header_view("Open a PAC file or PAC directory and select an FHM container to view its parsed header fields.")

        self.browser_list.blockSignals(False)

    def _render_current_container(self) -> None:
        state = self._current_navigation_state()
        if state is None:
            self._render_root_list()
            return

        self.browser_list.blockSignals(True)

        self.left_title.setText(state.title_text)
        self.left_body.setText(state.description_text)
        self.path_label.setText(self._format_path(state.path_segments))
        self.back_button.setEnabled(True)
        self.search_button.setEnabled(True)
        self._set_recursive_search_enabled(True)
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
                    match_text=item.display_name.lower(),
                    resource_type_name=item.resource_type_name,
                    resource_extension=item.resource_extension,
                    resource_magic=item.resource_magic,
                )
            )

        self._set_current_entries(entries)
        self.browser_list.blockSignals(False)

    def _on_list_selection_changed(self, row: int) -> None:
        data = self._current_item_data(row)
        if data is None:
            state = self._current_navigation_state()
            if state is not None:
                self._populate_container_table(state, None)
            return

        item_kind, index = data
        if item_kind == "recursive_item":
            if index < 0 or index >= len(self._current_recursive_matches):
                self._clear_header_view("Select a recursive search result to inspect it.")
                return

            match = self._current_recursive_matches[index]
            self._populate_recursive_match_table(match)
            return

        if item_kind == "root_fhm":
            if index < 0 or index >= len(self._root_entries):
                self._clear_header_view("Select an FHM container to view its header.")
                return

            self._populate_root_header_table(self._root_entries[index])
            return

        if item_kind == "fhm_item":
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
            if item_kind == "root_fhm":
                self._open_root_fhm(index)
            elif item_kind == "fhm_item":
                self._open_child_fhm(index)
            elif item_kind == "recursive_item":
                self._open_recursive_match(index)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "FHM Parse Error", str(exc))

    def _open_root_fhm(self, root_index: int) -> None:
        if root_index < 0 or root_index >= len(self._root_entries):
            return

        root_entry = self._root_entries[root_index]
        header = root_entry.header
        blob = read_fhm_blob(root_entry.pac_file, header)
        container = parse_fhm_container(blob, 0)

        self._current_root_index = root_index
        self._current_root_header = header
        self._current_root_blob = blob
        self._navigation_stack = [
            FHMNavigationState(
                container=container,
                path_segments=[root_index],
                title_text=f"Items in {header.group_id}.fhm",
                description_text="Double-click a child FHM item to descend into it. Normal items are listed for inspection only.",
            )
        ]
        self._render_current_container()

    def _open_child_fhm(self, item_index: int) -> None:
        state = self._current_navigation_state()
        if state is None or self._current_root_blob is None:
            return

        if item_index < 0 or item_index >= len(state.container.items):
            return

        item = state.container.items[item_index]
        if not item.header.is_child:
            return

        child_container = get_child_container(self._current_root_blob, state.container, item_index)
        next_state = FHMNavigationState(
            container=child_container,
            path_segments=[*state.path_segments, item_index],
            title_text=f"Items in {item_index}.fhm",
            description_text="This is a nested child FHM container. Double-click another child item to descend further.",
        )
        self._navigation_stack.append(next_state)
        self._render_current_container()

    def _open_recursive_match(self, match_index: int) -> None:
        if match_index < 0 or match_index >= len(self._current_recursive_matches):
            return

        match = self._current_recursive_matches[match_index]
        root_index = match.path_segments[0] if match.path_segments else -1
        if self._current_root_index != root_index:
            self._open_root_fhm(root_index)

        self.recursive_search_checkbox.setChecked(False)
        self._navigation_stack = self._build_navigation_stack_for_path(match.path_segments)
        self._render_current_container()

        target_row = match.item.index
        if 0 <= target_row < self.browser_list.count():
            self.browser_list.setCurrentRow(target_row)

    def _go_back(self) -> None:
        if not self._navigation_stack:
            return

        self._navigation_stack.pop()
        if not self._navigation_stack:
            self._release_open_fhm()
            self._render_root_list()
            return

        self._render_current_container()

    def _show_context_menu(self, position) -> None:
        if not self._has_loaded_source():
            return

        item = self.browser_list.itemAt(position)
        if item is not None and item is not self.browser_list.currentItem():
            self.browser_list.setCurrentItem(item)

        menu = QMenu(self)
        data = self._current_item_data(self.browser_list.currentRow())
        if data is not None:
            export_item_action = menu.addAction("Export Current Item")
            export_item_action.triggered.connect(self._export_selected)

        if self._current_navigation_state() is not None or self._can_recursive_export_selection(data):
            recursive_export_action = menu.addAction("Recursive Export Current Container")
            recursive_export_action.triggered.connect(self._recursive_export_current_container)

        if menu.isEmpty():
            return

        menu.exec_(self.browser_list.mapToGlobal(position))

    def _export_selected(self) -> None:
        if not self._has_loaded_source():
            QMessageBox.warning(self, "No PAC Loaded", "Open a `.pac` file or PAC directory before exporting.")
            return

        data = self._current_item_data(self.browser_list.currentRow())
        if data is None:
            QMessageBox.warning(self, "No Selection", "Select an entry to export.")
            return

        item_kind, index = data
        if item_kind == "root_fhm" and 0 <= index < len(self._root_entries):
            root_entry = self._root_entries[index]
            if root_entry.header.is_deleted:
                self._export_deleted_root_metadata(root_entry)
                return

        try:
            payload, suggested_name, metadata = self._build_selected_export_payload(item_kind, index)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Export Failed", str(exc))
            return

        self._save_export_bytes(payload, suggested_name, "Export Selected Entry", metadata)

    def _recursive_export_current_container(self) -> None:
        if not self._has_loaded_source():
            QMessageBox.warning(self, "No PAC Loaded", "Open a `.pac` file or PAC directory before exporting.")
            return

        try:
            blob, container, folder_name, root_metadata = self._resolve_recursive_export_target()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Recursive Export Failed", str(exc))
            return

        output_base = QFileDialog.getExistingDirectory(
            self,
            "Select Export Directory",
            str(self._default_output_dir()),
        )
        if not output_base:
            return

        try:
            target_dir = Path(output_base) / folder_name
            file_count, container_count = export_container_tree_to_directory(
                blob,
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

    def _export_all_roots(self) -> None:
        if not self._has_loaded_source():
            QMessageBox.warning(self, "No PAC Loaded", "Open a `.pac` file or PAC directory before exporting.")
            return

        exportable_roots = list(enumerate(self._root_entries))
        if not exportable_roots:
            QMessageBox.warning(self, "Nothing To Export", "The current PAC source does not contain any exportable root FHM entries.")
            return

        output_base = QFileDialog.getExistingDirectory(
            self,
            "Select Export Directory",
            str(self._default_output_dir()),
        )
        if not output_base:
            return

        progress = QProgressDialog("Exporting root FHM containers...", "Cancel", 0, len(exportable_roots), self)
        progress.setWindowTitle("Export All Roots")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        max_workers = self._recommended_export_workers(len(exportable_roots))
        exported_count = 0
        failed_count = 0
        canceled = False
        failures: list[str] = []
        pending_roots = list(exportable_roots)
        in_flight: dict[Future[tuple[int, str]], tuple[int, PACDirectoryEntry]] = {}

        try:
            self._write_archive_metadata_for_export(output_base)
            with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="pac-export") as executor:
                while pending_roots or in_flight:
                    while pending_roots and len(in_flight) < max_workers and not canceled:
                        root_index, root_entry = pending_roots.pop(0)
                        future = executor.submit(self._export_root_entry_task, root_entry, output_base)
                        in_flight[future] = (root_index, root_entry)

                    progress.setLabelText(
                        f"Exporting root FHM containers... {exported_count + failed_count}/{len(exportable_roots)}"
                    )
                    QApplication.processEvents()
                    if progress.wasCanceled() and not canceled:
                        canceled = True
                        for future in list(in_flight):
                            future.cancel()
                        pending_roots.clear()

                    if not in_flight:
                        continue

                    done, _not_done = wait(tuple(in_flight.keys()), timeout=0.1, return_when=FIRST_COMPLETED)
                    if not done:
                        continue

                    for future in done:
                        root_index, root_entry = in_flight.pop(future)
                        if future.cancelled():
                            continue
                        try:
                            _file_count, folder_name = future.result()
                            exported_count += 1
                            progress.setValue(exported_count + failed_count)
                            progress.setLabelText(
                                f"Exported {folder_name} from {Path(root_entry.relative_path).name}"
                            )
                        except Exception as exc:  # noqa: BLE001
                            failed_count += 1
                            progress.setValue(exported_count + failed_count)
                            failures.append(
                                f"{self._format_root_hash_id(root_entry.header.hash_id)} ({Path(root_entry.relative_path).name}): {exc}"
                            )
        except Exception as exc:  # noqa: BLE001
            progress.close()
            QMessageBox.critical(self, "Export Failed", str(exc))
            return

        progress.close()
        if canceled:
            self.file_label.setText(
                f"Export canceled after {exported_count} completed and {failed_count} failed root FHM container(s)."
            )
            return

        if failures:
            QMessageBox.warning(
                self,
                "Export Completed With Errors",
                "\n".join([
                    f"Exported {exported_count} root FHM container(s), {failed_count} failed.",
                    "",
                    *failures[:10],
                ]),
            )

        self.file_label.setText(f"Exported {exported_count} root FHM container(s) into {Path(output_base).name}.")

    def _write_archive_metadata_for_export(self, output_base: str) -> None:
        if self._is_merged_mode:
            return
        if self._current_pac is None:
            return
        write_pac_archive_metadata_json(output_base, self._current_pac)

    @staticmethod
    def _recommended_export_workers(total_roots: int) -> int:
        cpu_count = os.cpu_count() or 1
        return max(1, min(4, cpu_count, total_roots))

    def _export_root_entry_task(self, root_entry: PACDirectoryEntry, output_base: str) -> tuple[int, str]:
        header = root_entry.header
        if header.is_deleted:
            folder_name = self._format_root_hash_id(header.hash_id)
            write_export_metadata_json(Path(output_base) / folder_name, build_root_fhm_metadata(header, []))
            return 0, folder_name

        blob, compression_headers = read_fhm_blob_with_compression_headers(root_entry.pac_file, header)
        container = parse_fhm_container(blob, 0)
        target_dir = Path(output_base) / self._format_root_hash_id(header.hash_id)
        file_count, _container_count = export_container_tree_to_directory(
            blob,
            container,
            target_dir,
            root_metadata=build_root_fhm_metadata(header, compression_headers),
        )
        return file_count, target_dir.name

    def _can_recursive_export_selection(self, data: tuple[str, int] | None) -> bool:
        if data is None:
            return False

        item_kind, index = data
        if item_kind != "root_fhm":
            return True
        if index < 0 or index >= len(self._root_entries):
            return False
        return not self._root_entries[index].header.is_deleted

    def _export_deleted_root_metadata(self, root_entry: PACDirectoryEntry) -> None:
        output_base = QFileDialog.getExistingDirectory(
            self,
            "Select Export Directory",
            str(self._default_output_dir()),
        )
        if not output_base:
            return

        folder_name = self._format_root_hash_id(root_entry.header.hash_id)
        target_base = Path(output_base) / folder_name
        try:
            write_export_metadata_json(target_base, build_root_fhm_metadata(root_entry.header, []))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Export Failed", str(exc))
            return

        self.file_label.setText(f"Exported deleted root metadata {target_base.name}.metadata.json.")

    def _apply_filters(self) -> None:
        if not self._has_loaded_source():
            self.browser_list.blockSignals(True)
            self.browser_list.clear()
            self.browser_list.blockSignals(False)
            self._current_recursive_matches.clear()
            self._clear_header_view("Open a PAC file or PAC directory before running search.")
            return

        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            self.browser_list.blockSignals(True)
            self.browser_list.clear()
            self._current_recursive_matches.clear()

            selected_magic = self.type_filter_combo.currentData()
            query_text = self._normalized_search_query()
            exact_match = self.exact_search_checkbox.isChecked()

            if self.recursive_search_checkbox.isChecked():
                filtered_entries = self._build_recursive_entries(selected_magic, query_text, exact_match)
            else:
                filtered_entries = self._filter_direct_entries(selected_magic, query_text, exact_match)

            for entry in filtered_entries:
                list_item = QListWidgetItem(entry.label)
                list_item.setData(Qt.UserRole, entry.user_data)
                self.browser_list.addItem(list_item)

            self.browser_list.blockSignals(False)

            if filtered_entries:
                self.browser_list.setCurrentRow(0)
                return

            if self._current_navigation_state() is None and not self.recursive_search_checkbox.isChecked():
                self._clear_header_view("No root FHM entries match the current filter.")
            elif self.recursive_search_checkbox.isChecked():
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

    def _build_selected_export_payload(self, item_kind: str, index: int) -> tuple[bytes, str, dict[str, object]]:
        if not self._has_loaded_source():
            raise ValueError("No PAC file is currently loaded.")

        if item_kind == "root_fhm":
            if index < 0 or index >= len(self._root_entries):
                raise ValueError("Selected root FHM entry is out of range.")
            root_entry = self._root_entries[index]
            header = root_entry.header
            if header.is_deleted:
                raise ValueError("Deleted root FHM entries only export metadata.")
            payload, compression_headers = read_fhm_blob_with_compression_headers(root_entry.pac_file, header)
            return payload, f"{header.group_id}.fhm", build_root_fhm_metadata(header, compression_headers)

        if item_kind == "recursive_item":
            if index < 0 or index >= len(self._current_recursive_matches):
                raise ValueError("Selected recursive search result is out of range.")

            match = self._current_recursive_matches[index]
            root_index = match.path_segments[0] if match.path_segments else -1
            root_blob = self._get_root_blob_for_header_index(root_index)
            return get_item_payload(root_blob, match.item), match.item.display_name, build_fhm_item_metadata(match.item)

        if item_kind != "fhm_item":
            raise ValueError("Unsupported selected entry type.")

        state = self._current_navigation_state()
        if state is None or self._current_root_blob is None:
            raise ValueError("Open an FHM container before exporting an inner item.")
        if index < 0 or index >= len(state.container.items):
            raise ValueError("Selected FHM item is out of range.")

        item = state.container.items[index]
        if item.data_header is not None:
            return get_item_payload(self._current_root_blob, item), item.display_name, build_fhm_item_metadata(item)
        if item.header.is_child:
            child_container = get_child_container(self._current_root_blob, state.container, index)
            return (
                export_container_as_standalone_fhm(self._current_root_blob, child_container),
                f"{index}.fhm",
                build_fhm_item_metadata(item),
            )
        raise ValueError("The selected item cannot be exported.")

    def _save_export_bytes(
        self,
        payload: bytes,
        suggested_name: str,
        dialog_title: str,
        metadata: dict[str, object] | None = None,
    ) -> None:
        default_dir = self._default_output_dir()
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

    def _populate_root_header_table(self, root_entry: PACDirectoryEntry) -> None:
        header = root_entry.header
        self.header_title.setText(f"FHM Header [{header.index:03d}]")
        self.header_body.setText(
            f"Directory entry at 0x{header.directory_offset:08X} pointing to data stream offset 0x{header.data_offset:08X}."
        )

        rows = [
            ("Source PAC", root_entry.relative_path),
            ("Source Priority", str(root_entry.priority)),
            ("ACE Magic", header.magic),
            ("Big Endian Flag", self._format_bool(header.is_big_endian)),
            ("Version", f"{format_ace_date(header.version_raw)} (0x{header.version_raw:08X})"),
            ("Build Date", f"{format_ace_date_rev(header.date_raw)} (0x{header.date_raw:08X})"),
            ("Directory Offset", f"0x{header.directory_offset:08X}"),
            ("Memory Range Count", str(header.memory_range_count)),
            ("FHM Table Size", f"{header.fhm_table_size} (0x{header.fhm_table_size:08X})"),
            ("Memory Size", f"{header.memory_size} (0x{header.memory_size:08X})"),
            ("CPU Memory Size", f"{header.cpu_memory_size} (0x{header.cpu_memory_size:08X})"),
            ("GPU Memory Size", f"{header.gpu_memory_size} (0x{header.gpu_memory_size:08X})"),
            ("Shared Memory Size", f"{header.shared_memory_size} (0x{header.shared_memory_size:08X})"),
            ("CPU Alignment", str(header.cpu_alignment)),
            ("GPU Alignment", str(header.gpu_alignment)),
            ("Shared Alignment", str(header.shared_alignment)),
            ("Data Offset", f"0x{header.data_offset:08X}"),
            ("Disk Size", f"{header.disk_size} (0x{header.disk_size:08X})"),
            ("Group ID", f"{header.group_id} (0x{header.group_id:08X})"),
            ("Hash ID", f"0x{header.hash_id:08X}"),
            ("Seed", f"{header.seed} (0x{header.seed:04X})"),
            ("Is Deleted", self._format_bool(header.is_deleted)),
            ("Trailing Byte", f"{header.trailing_byte} (0x{header.trailing_byte:02X})"),
            ("Memory Ranges", self._format_memory_ranges(header)),
        ]
        self._populate_table(rows)

    def _populate_container_table(self, state: FHMNavigationState, selected_item: FHMItem | None) -> None:
        current_path = self._format_path(state.path_segments)
        self.header_title.setText("FHM Container")
        self.header_body.setText(f"Browsing container at path {current_path}")

        rows: list[tuple[str, str]] = [
            ("Path", current_path),
            ("Container Offset", f"0x{state.container.offset:08X}"),
            ("Item Count", str(state.container.count)),
        ]

        if self._current_root_header is not None and state.path_segments and state.path_segments[0] == self._current_root_index:
            rows.extend(
                [
                    ("Root Group ID", f"{self._current_root_header.group_id} (0x{self._current_root_header.group_id:08X})"),
                    ("Root Hash ID", f"0x{self._current_root_header.hash_id:08X}"),
                ]
            )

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

    def _clear_header_view(self, message: str) -> None:
        self.header_title.setText("FHM Header")
        self.header_body.setText(message)
        self.header_table.clearContents()
        self.header_table.setRowCount(0)

    def _format_memory_ranges(self, header: FHMHeader) -> str:
        if not header.memory_ranges:
            return "-"

        chunks = []
        for index, memory_range in enumerate(header.memory_ranges):
            chunks.append(
                f"#{index} {format_memory_type(memory_range.memory_type)} "
                f"size={memory_range.size} align={memory_range.alignment}"
            )

        return " ; ".join(chunks)

    def _release_open_fhm(self) -> None:
        self._current_root_index = None
        self._current_root_header = None
        self._current_root_blob = None
        self._navigation_stack.clear()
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

    def _normalized_search_query(self) -> str:
        return self.search_text_input.text().strip().lower()

    @staticmethod
    def _normalized_hash_query(query_text: str) -> str | None:
        if not query_text.startswith("0x"):
            return None
        if len(query_text) <= 2:
            return None

        hex_part = query_text[2:]
        if any(char not in "0123456789abcdef" for char in hex_part):
            return None
        return query_text

    @staticmethod
    def _matches_search_text(candidate_text: str, query_text: str, exact_match: bool) -> bool:
        if not query_text:
            return True
        if exact_match:
            return candidate_text == query_text
        return query_text in candidate_text

    def _set_current_entries(self, entries: list[BrowserEntry]) -> None:
        self._current_entries = entries
        self._apply_filters()

    def _filter_direct_entries(self, selected_magic: object, query_text: str, exact_match: bool) -> list[BrowserEntry]:
        filtered_entries: list[BrowserEntry] = []
        hash_query = self._normalized_hash_query(query_text)
        for entry in self._current_entries:
            if self._current_navigation_state() is not None and self.type_filter_combo.isEnabled() and selected_magic not in (None, "*"):
                if entry.resource_magic != selected_magic:
                    continue
            if hash_query is not None and entry.root_hash_text is not None:
                if entry.root_hash_text != hash_query:
                    continue
            elif query_text and not self._matches_search_text(entry.match_text, query_text, exact_match):
                continue
            filtered_entries.append(entry)
        return filtered_entries

    def _build_recursive_entries(self, selected_magic: object, query_text: str, exact_match: bool) -> list[BrowserEntry]:
        matches: list[RecursiveMatch] = []
        state = self._current_navigation_state()
        if state is not None and self._current_root_blob is not None:
            self._collect_recursive_matches(state.container, state.path_segments, matches, selected_magic, query_text, exact_match)
        elif self._has_loaded_source():
            for root_index, root_entry in enumerate(self._root_entries):
                if root_entry.header.is_deleted:
                    continue

                blob = read_fhm_blob(root_entry.pac_file, root_entry.header)
                container = parse_fhm_container(blob, 0)
                self._collect_recursive_matches(container, [root_index], matches, selected_magic, query_text, exact_match, blob)
        else:
            return []

        self._current_recursive_matches = matches

        entries: list[BrowserEntry] = []
        for index, match in enumerate(matches):
            label = self._format_item_path(match.path_segments, match.item.display_name)
            entries.append(
                BrowserEntry(
                    label=label,
                    user_data=("recursive_item", index),
                    search_text=label.lower(),
                    match_text=match.item.display_name.lower(),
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
        query_text: str,
        exact_match: bool,
        blob: bytes | None = None,
    ) -> None:
        active_blob = self._current_root_blob if blob is None else blob
        for item in container.items:
            if item.header.is_child:
                child_container = get_child_container(active_blob, container, item.index)
                self._collect_recursive_matches(
                    child_container,
                    [*path_segments, item.index],
                    matches,
                    selected_magic,
                    query_text,
                    exact_match,
                    active_blob,
                )
                continue

            if selected_magic not in (None, "*") and item.resource_magic != selected_magic:
                continue
            if query_text and not self._matches_search_text(item.display_name.lower(), query_text, exact_match):
                continue

            matches.append(RecursiveMatch(path_segments=path_segments.copy(), item=item))

    def _build_navigation_stack_for_path(self, path_segments: list[int]) -> list[FHMNavigationState]:
        if self._current_root_blob is None or self._current_root_header is None or self._current_root_index is None or not path_segments:
            return []

        root_index = path_segments[0]
        if self._current_root_index != root_index:
            return []

        stack: list[FHMNavigationState] = []
        container = parse_fhm_container(self._current_root_blob, 0)
        stack.append(
            FHMNavigationState(
                container=container,
                path_segments=[root_index],
                title_text=f"Items in {self._current_root_header.group_id}.fhm",
                description_text="Double-click a child FHM item to descend into it. Normal items are listed for inspection only.",
            )
        )

        current_container = container
        for child_index in path_segments[1:]:
            current_container = get_child_container(self._current_root_blob, current_container, child_index)
            stack.append(
                FHMNavigationState(
                    container=current_container,
                    path_segments=stack[-1].path_segments + [child_index],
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
    ) -> tuple[bytes, ParsedFHMContainer, str, dict[str, object] | None]:
        if not self._has_loaded_source():
            raise ValueError("No PAC file is currently loaded.")

        data = self._current_item_data(self.browser_list.currentRow())
        state = self._current_navigation_state()

        if data is None:
            if state is None or self._current_root_blob is None:
                raise ValueError("Open an FHM container before exporting.")
            return (
                self._current_root_blob,
                state.container,
                self._build_container_export_stem(state.path_segments),
                self._build_container_metadata_for_path(state.path_segments),
            )

        item_kind, index = data
        if item_kind == "root_fhm":
            if index < 0 or index >= len(self._root_entries):
                raise ValueError("Selected root FHM entry is out of range.")
            root_entry = self._root_entries[index]
            header = root_entry.header
            if header.is_deleted:
                raise ValueError("Deleted root FHM entries only export metadata and cannot be recursively exported.")
            blob, compression_headers = read_fhm_blob_with_compression_headers(root_entry.pac_file, header)
            container = parse_fhm_container(blob, 0)
            return (
                blob,
                container,
                self._format_root_hash_id(header.hash_id),
                build_root_fhm_metadata(header, compression_headers),
            )

        if item_kind == "recursive_item":
            if index < 0 or index >= len(self._current_recursive_matches):
                raise ValueError("Selected recursive search result is out of range.")
            match = self._current_recursive_matches[index]
            root_index = match.path_segments[0] if match.path_segments else -1
            blob = self._get_root_blob_for_header_index(root_index)
            container = self._get_container_for_path(blob, match.path_segments)
            header = self._root_entries[root_index].header
            return (
                blob,
                container,
                self._build_container_export_stem_for_hash_id(header.hash_id, match.path_segments),
                self._build_container_metadata_for_path(match.path_segments),
            )

        if item_kind != "fhm_item":
            if state is None or self._current_root_blob is None:
                raise ValueError("No FHM container is available for recursive export.")
            return (
                self._current_root_blob,
                state.container,
                self._build_container_export_stem(state.path_segments),
                self._build_container_metadata_for_path(state.path_segments),
            )

        if state is None or self._current_root_blob is None:
            raise ValueError("Open an FHM container before exporting an inner container.")
        if index < 0 or index >= len(state.container.items):
            raise ValueError("Selected FHM item is out of range.")

        item = state.container.items[index]
        if item.header.is_child:
            child_container = get_child_container(self._current_root_blob, state.container, index)
            return self._current_root_blob, child_container, str(index), build_fhm_item_metadata(item)

        return (
            self._current_root_blob,
            state.container,
            self._build_container_export_stem(state.path_segments),
            self._build_container_metadata_for_path(state.path_segments),
        )

    def _get_root_blob_for_header_index(self, header_index: int) -> bytes:
        if not self._has_loaded_source():
            raise ValueError("No PAC file is currently loaded.")
        if header_index < 0 or header_index >= len(self._root_entries):
            raise ValueError("Requested root FHM entry is out of range.")

        if self._current_root_index == header_index and self._current_root_blob is not None:
            return self._current_root_blob

        root_entry = self._root_entries[header_index]
        return read_fhm_blob(root_entry.pac_file, root_entry.header)

    def _get_container_for_path(self, blob: bytes, path_segments: list[int]) -> ParsedFHMContainer:
        if not path_segments:
            raise ValueError("Recursive container path is empty.")

        container = parse_fhm_container(blob, 0)
        for child_index in path_segments[1:]:
            container = get_child_container(blob, container, child_index)
        return container

    def _get_item_for_path(self, blob: bytes, path_segments: list[int]) -> FHMItem:
        if len(path_segments) <= 1:
            raise ValueError("Root FHM paths do not have a backing FHM item header.")

        container = parse_fhm_container(blob, 0)
        for child_index in path_segments[1:-1]:
            container = get_child_container(blob, container, child_index)

        item_index = path_segments[-1]
        if item_index < 0 or item_index >= len(container.items):
            raise ValueError("Requested FHM item path is out of range.")
        return container.items[item_index]

    def _build_container_metadata_for_path(self, path_segments: list[int]) -> dict[str, object] | None:
        if not self._has_loaded_source() or not path_segments:
            return None

        root_index = path_segments[0]
        root_entry = self._root_entries[root_index]
        header = root_entry.header
        if len(path_segments) == 1:
            compression_headers = list_dpl_compression_headers(root_entry.pac_file, header)
            return build_root_fhm_metadata(header, compression_headers)

        blob = self._get_root_blob_for_header_index(root_index)
        return build_fhm_item_metadata(self._get_item_for_path(blob, path_segments))

    def _build_container_export_name(self, path_segments: list[int]) -> str:
        base_name = "container"
        if self._current_root_header is not None:
            base_name = self._format_root_hash_id(self._current_root_header.hash_id)

        if len(path_segments) <= 1:
            return base_name + ".fhm"

        suffix = "_".join(str(segment) for segment in path_segments[1:])
        return f"{base_name}_{suffix}.fhm"

    def _build_container_export_stem(self, path_segments: list[int]) -> str:
        return Path(self._build_container_export_name(path_segments)).stem

    @staticmethod
    def _build_container_export_stem_for_hash_id(hash_id: int, path_segments: list[int]) -> str:
        base_name = PACExplorerPage._format_root_hash_id(hash_id)
        if len(path_segments) <= 1:
            return base_name

        suffix = "_".join(str(segment) for segment in path_segments[1:])
        return f"{base_name}_{suffix}"

    @staticmethod
    def _format_root_hash_id(hash_id: int) -> str:
        return f"0x{hash_id:08x}"

    @staticmethod
    def _format_path(segments: list[int]) -> str:
        if not segments:
            return "/"
        return "/".join(str(segment) for segment in segments) + "/"

    @staticmethod
    def _format_item_path(container_segments: list[int], item_name: str) -> str:
        prefix = PACExplorerPage._format_path(container_segments)
        if prefix == "/":
            return item_name
        return prefix + item_name

    @staticmethod
    def _format_bool(value: bool) -> str:
        return "Yes" if value else "No"
