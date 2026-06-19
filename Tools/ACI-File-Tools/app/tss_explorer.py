from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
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
    FHMHeader,
    PACDirectoryEntry,
    ParsedFHMContainer,
    TSSFile,
    build_fhm_item_metadata,
    build_root_fhm_metadata,
    export_container_tree_to_directory,
    export_container_as_standalone_fhm,
    format_ace_date,
    format_ace_date_rev,
    format_fhm_item_type,
    format_memory_type,
    get_child_container,
    get_item_payload,
    list_dpl_compression_headers_from_buffer,
    list_resource_type_infos,
    parse_fhm_container,
    parse_tss_directory,
    parse_tss_file,
    read_fhm_blob_from_buffer,
    read_fhm_blob_with_compression_headers_from_buffer,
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
    item_index: int


class TSSExplorerPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tss_files: list[TSSFile] = []
        self._current_tss_index: int | None = None
        self._root_entries: list[PACDirectoryEntry] = []
        self._current_root_index: int | None = None
        self._current_root_header: FHMHeader | None = None
        self._current_root_blob: bytes | None = None
        self._navigation_stack: list[FHMNavigationState] = []
        self._current_entries: list[BrowserEntry] = []
        self._current_recursive_matches: list[RecursiveMatch] = []

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(16)

        root_layout.addWidget(self._build_toolbar())
        root_layout.addWidget(self._build_path_bar())
        root_layout.addWidget(self._build_search_bar())
        root_layout.addWidget(self._build_splitter(), 1)

        self._render_tss_list()

    def _build_toolbar(self) -> QFrame:
        toolbar = QFrame()
        toolbar.setObjectName("toolbarFrame")

        layout = QHBoxLayout(toolbar)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)

        self.open_file_button = QPushButton("Open TSS File")
        self.open_file_button.setObjectName("toolbarButton")
        self.open_file_button.setCursor(Qt.PointingHandCursor)
        self.open_file_button.clicked.connect(self._open_tss_file)

        self.open_directory_button = QPushButton("Open TSS Directory")
        self.open_directory_button.setObjectName("pathButton")
        self.open_directory_button.setCursor(Qt.PointingHandCursor)
        self.open_directory_button.clicked.connect(self._open_tss_directory)

        self.export_all_button = QPushButton("Export All")
        self.export_all_button.setObjectName("pathButton")
        self.export_all_button.setCursor(Qt.PointingHandCursor)
        self.export_all_button.clicked.connect(self._export_all_tss_roots)
        self.export_all_button.setEnabled(False)

        self.export_filtered_button = QPushButton("Export Filtered")
        self.export_filtered_button.setObjectName("pathButton")
        self.export_filtered_button.setCursor(Qt.PointingHandCursor)
        self.export_filtered_button.clicked.connect(self._export_filtered_entries)
        self.export_filtered_button.setEnabled(False)

        self.file_label = QLabel("No TSS source loaded.")
        self.file_label.setObjectName("toolbarMetaLabel")
        self.file_label.setWordWrap(True)

        layout.addWidget(self.open_file_button, 0)
        layout.addWidget(self.open_directory_button, 0)
        layout.addWidget(self.export_all_button, 0)
        layout.addWidget(self.export_filtered_button, 0)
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
        self.search_button.setEnabled(False)

        self.search_text_input = QLineEdit()
        self.search_text_input.setObjectName("searchTextInput")
        self.search_text_input.setPlaceholderText("Name contains...")
        self.search_text_input.setClearButtonEnabled(True)
        self.search_text_input.returnPressed.connect(self._apply_filters)
        self.search_text_input.setEnabled(False)

        self.recursive_search_checkbox = QCheckBox("Recursive Search")
        self.recursive_search_checkbox.setObjectName("recursiveSearchCheckbox")
        self.recursive_search_checkbox.setEnabled(False)
        self.recursive_search_checkbox.toggled.connect(self._on_recursive_search_toggled)

        self.exact_search_checkbox = QCheckBox("Exact Match")
        self.exact_search_checkbox.setObjectName("exactSearchCheckbox")
        self.exact_search_checkbox.setEnabled(False)

        self.type_filter_combo = QComboBox()
        self.type_filter_combo.setObjectName("typeFilterCombo")
        self.type_filter_combo.setEnabled(False)
        self.type_filter_combo.currentIndexChanged.connect(self._on_type_filter_changed)
        self._populate_type_filter_combo(include_fhm=True)

        layout.addWidget(self.search_button, 0)
        layout.addWidget(self.search_text_input, 1)
        layout.addWidget(self.recursive_search_checkbox, 0)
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

        self.left_title = QLabel("TSS Files")
        self.left_title.setObjectName("panelTitleLabel")

        self.left_body = QLabel("Open a `.tss` file or folder to inspect top-level TSS packages, then enter each package to browse its root FHM containers.")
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

        self.header_title = QLabel("TSS Header")
        self.header_title.setObjectName("panelTitleLabel")

        self.header_body = QLabel("Select a TSS file or root FHM container to view parsed header fields.")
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

    def _open_tss_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open TSS File",
            str(self._default_output_dir()),
            "TSS files (*.tss *.TSS);;All files (*.*)",
        )
        if not path:
            return
        self.load_tss_file(path)

    def _open_tss_directory(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self,
            "Open TSS Directory",
            str(self._default_output_dir()),
        )
        if not path:
            return
        self.load_tss_directory(path)

    def load_tss_file(self, path: str) -> None:
        try:
            tss_file = parse_tss_file(path)
        except Exception as exc:  # noqa: BLE001
            self._clear_loaded_source()
            self._render_tss_list()
            QMessageBox.critical(self, "TSS Parse Error", str(exc))
            return

        self._tss_files = [tss_file]
        self._release_open_root()
        self._render_tss_list()

    def load_tss_directory(self, path: str) -> None:
        try:
            tss_files = parse_tss_directory(path)
        except Exception as exc:  # noqa: BLE001
            self._clear_loaded_source()
            self._render_tss_list()
            QMessageBox.critical(self, "TSS Parse Error", str(exc))
            return

        self._tss_files = tss_files
        self._release_open_root()
        self._render_tss_list()

    def _clear_loaded_source(self) -> None:
        self._tss_files.clear()
        self._current_tss_index = None
        self._root_entries.clear()
        self._release_open_root()
        self.file_label.setText("No TSS source loaded.")

    def _default_output_dir(self) -> Path:
        if self._tss_files:
            return self._tss_files[0].path.parent
        return Path.cwd()

    def _render_tss_list(self) -> None:
        self.left_title.setText("TSS Files")
        self.left_body.setText("Top level lists one entry per `.tss` package. Double-click a TSS file to inspect its root FHM directory.")
        self.path_label.setText("/")
        self.back_button.setEnabled(False)
        self.export_all_button.setEnabled(bool(self._tss_files))
        self.export_filtered_button.setEnabled(bool(self._tss_files))
        self.search_button.setEnabled(bool(self._tss_files))
        self.search_text_input.setEnabled(bool(self._tss_files))
        self.exact_search_checkbox.setEnabled(bool(self._tss_files))
        self.type_filter_combo.setEnabled(False)
        self._set_recursive_search_enabled(False)

        entries = [
            BrowserEntry(
                label=f"{tss_file.path.name}  |  {len(tss_file.pac_file.fhm_headers)} root FHM(s)",
                user_data=("tss_file", index),
                search_text=f"{tss_file.path.name} {tss_file.path.stem} {len(tss_file.pac_file.fhm_headers)}".lower(),
                match_text=tss_file.path.name.lower(),
            )
            for index, tss_file in enumerate(self._tss_files)
        ]
        self._set_browser_entries(entries)
        self._update_status_label()

        if not self._tss_files:
            self._clear_header_view("Open a `.tss` file or directory and select a TSS package to inspect it.")

    def _render_root_list(self) -> None:
        if self._current_tss_index is None or self._current_tss_index >= len(self._tss_files):
            self._render_tss_list()
            return

        tss_file = self._tss_files[self._current_tss_index]
        self.left_title.setText("Root FHM Containers")
        self.left_body.setText("These are the top-level FHM resources stored inside the selected TSS package. Double-click a root FHM to inspect its contents.")
        self.path_label.setText(f"{tss_file.path.name}/")
        self.back_button.setEnabled(True)
        self.export_all_button.setEnabled(True)
        self.export_filtered_button.setEnabled(True)
        self.search_button.setEnabled(True)
        self.search_text_input.setEnabled(True)
        self.exact_search_checkbox.setEnabled(True)
        self.type_filter_combo.setEnabled(False)
        self._set_recursive_search_enabled(True)

        entries: list[BrowserEntry] = []
        for root_index, root_entry in enumerate(self._root_entries):
            header = root_entry.header
            text = f"{header.group_id}.fhm  |  {self._format_root_hash_id(header.hash_id)}"
            if header.is_deleted:
                text += "  |  Deleted"
            entries.append(
                BrowserEntry(
                    label=text,
                    user_data=("root_fhm", root_index),
                    search_text=f"{text} {header.group_id} {header.hash_id:08x}".lower(),
                    match_text=f"{header.group_id}.fhm".lower(),
                    root_hash_text=self._format_root_hash_id(header.hash_id).lower(),
                )
            )

        self._set_browser_entries(entries)
        self._update_status_label()

    def _render_current_container(self) -> None:
        state = self._current_navigation_state()
        if state is None:
            self._render_root_list()
            return

        self.left_title.setText(state.title_text)
        self.left_body.setText(state.description_text)
        prefix = self._tss_files[self._current_tss_index].path.name if self._current_tss_index is not None else ""
        self.path_label.setText(prefix + "/" + self._format_path(state.path_segments))
        self.back_button.setEnabled(True)
        self.type_filter_combo.setEnabled(True)
        self.export_filtered_button.setEnabled(True)
        self._set_recursive_search_enabled(True)

        entries = [
            BrowserEntry(
                label=item.display_name,
                user_data=("fhm_item", item.index),
                search_text=" ".join(
                    fragment
                    for fragment in (
                        item.display_name,
                        format_fhm_item_type(item.header.item_type),
                        item.resource_type_name,
                        item.resource_extension,
                        item.resource_magic,
                    )
                    if fragment
                ).lower(),
                match_text=item.display_name.lower(),
                resource_type_name=item.resource_type_name,
                resource_extension=item.resource_extension,
                resource_magic=item.resource_magic,
            )
            for item in state.container.items
        ]
        self._set_browser_entries(entries)
        self._update_status_label()

    def _on_list_selection_changed(self, row: int) -> None:
        data = self._current_item_data(row)
        if data is None:
            return

        item_kind, index = data
        if item_kind == "tss_file":
            if 0 <= index < len(self._tss_files):
                self._populate_tss_table(self._tss_files[index])
            return
        if item_kind == "root_fhm":
            if 0 <= index < len(self._root_entries):
                self._populate_root_header_table(self._root_entries[index])
            return
        if item_kind == "recursive_item":
            if 0 <= index < len(self._current_recursive_matches):
                self._populate_recursive_match_table(self._current_recursive_matches[index])
            return
        if item_kind == "fhm_item":
            state = self._current_navigation_state()
            if state is None or self._current_root_blob is None or index < 0 or index >= len(state.container.items):
                return
            self._populate_fhm_item_table(state.container.items[index])

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.UserRole)
        if not isinstance(data, tuple) or len(data) != 2:
            return

        item_kind, index = data
        try:
            if item_kind == "tss_file":
                self._open_tss_entry(index)
            elif item_kind == "root_fhm":
                self._open_root_fhm(index)
            elif item_kind == "recursive_item":
                self._open_recursive_match(index)
            elif item_kind == "fhm_item":
                self._open_child_fhm(index)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "TSS Explorer Error", str(exc))

    def _open_tss_entry(self, tss_index: int) -> None:
        if tss_index < 0 or tss_index >= len(self._tss_files):
            return
        self._current_tss_index = tss_index
        tss_file = self._tss_files[tss_index]
        self._root_entries = [
            PACDirectoryEntry(
                pac_file=tss_file.pac_file,
                header=header,
                priority=0,
                relative_path=tss_file.path.name,
            )
            for header in tss_file.pac_file.fhm_headers
        ]
        self._release_open_root()
        self._render_root_list()

    def _open_root_fhm(self, root_index: int) -> None:
        if root_index < 0 or root_index >= len(self._root_entries) or self._current_tss_index is None:
            return
        root_entry = self._root_entries[root_index]
        tss_file = self._tss_files[self._current_tss_index]
        blob = read_fhm_blob_from_buffer(tss_file.pac_file.path.read_bytes()[tss_file.inner_offset:], root_entry.header)
        container = parse_fhm_container(blob, 0)

        self._current_root_index = root_index
        self._current_root_header = root_entry.header
        self._current_root_blob = blob
        self._navigation_stack = [
            FHMNavigationState(
                container=container,
                path_segments=[root_index],
                title_text=f"Items in {root_entry.header.group_id}.fhm",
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
        self._navigation_stack.append(
            FHMNavigationState(
                container=child_container,
                path_segments=[*state.path_segments, item_index],
                title_text=f"Items in {item_index}.fhm",
                description_text="This is a nested child FHM container. Double-click another child item to descend further.",
            )
        )
        self._render_current_container()

    def _show_context_menu(self, position) -> None:
        if not self._tss_files:
            return

        item = self.browser_list.itemAt(position)
        if item is not None and item is not self.browser_list.currentItem():
            self.browser_list.setCurrentItem(item)

        data = self._current_item_data(self.browser_list.currentRow())
        if data is None:
            return

        menu = QMenu(self)
        export_item_action = menu.addAction("Export Current Item")
        export_item_action.triggered.connect(self._export_selected)

        if self._can_recursive_export_selection(data):
            recursive_export_action = menu.addAction("Recursive Export Current Container")
            recursive_export_action.triggered.connect(self._recursive_export_current_container)

        if menu.isEmpty():
            return
        menu.exec_(self.browser_list.mapToGlobal(position))

    def _go_back(self) -> None:
        if self._navigation_stack:
            self._navigation_stack.pop()
            if self._navigation_stack:
                self._render_current_container()
                return
            self._release_open_root()
            self._render_root_list()
            return

        if self._current_tss_index is not None:
            self._current_tss_index = None
            self._root_entries.clear()
            self._render_tss_list()

    def _export_selected(self) -> None:
        if not self._tss_files:
            QMessageBox.warning(self, "No TSS Loaded", "Open a `.tss` file or directory before exporting.")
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
        if not self._tss_files:
            QMessageBox.warning(self, "No TSS Loaded", "Open a `.tss` file or directory before exporting.")
            return

        try:
            blob, container, folder_name, metadata = self._resolve_recursive_export_target()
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
                root_metadata=metadata,
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Recursive Export Failed", str(exc))
            return

        self.file_label.setText(
            f"Exported {file_count} file(s) from {container_count} container(s) into {target_dir.name}."
        )

    def _export_all_tss_roots(self) -> None:
        if not self._tss_files:
            QMessageBox.warning(self, "No TSS Loaded", "Open a `.tss` file or directory before exporting.")
            return

        output_base = QFileDialog.getExistingDirectory(
            self,
            "Select Export Directory",
            str(self._default_output_dir()),
        )
        if not output_base:
            return

        total_roots = sum(len(tss_file.pac_file.fhm_headers) for tss_file in self._tss_files)
        progress = QProgressDialog("Exporting TSS roots...", "Cancel", 0, total_roots, self)
        progress.setWindowTitle("Export TSS Roots")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)

        completed = 0
        exported_files = 0
        exported_containers = 0

        try:
            for tss_file in self._tss_files:
                tss_target_dir = Path(output_base) / tss_file.path.stem
                write_pac_archive_metadata_json(tss_target_dir, tss_file.pac_file)
                pac_bytes = tss_file.path.read_bytes()[tss_file.inner_offset:]
                for header in tss_file.pac_file.fhm_headers:
                    if progress.wasCanceled():
                        raise RuntimeError("Export canceled.")
                    completed += 1
                    progress.setValue(completed - 1)
                    progress.setLabelText(f"Exporting {tss_file.path.name} / 0x{header.hash_id:08x}")

                    if header.is_deleted:
                        continue

                    blob, compression_headers = read_fhm_blob_with_compression_headers_from_buffer(pac_bytes, header)
                    container = parse_fhm_container(blob, 0)
                    target_dir = tss_target_dir / self._format_root_hash_id(header.hash_id)
                    file_count, container_count = export_container_tree_to_directory(
                        blob,
                        container,
                        target_dir,
                        root_metadata=build_root_fhm_metadata(header, compression_headers),
                    )
                    exported_files += file_count
                    exported_containers += container_count
            progress.setValue(total_roots)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Export Failed", str(exc))
            return
        finally:
            progress.close()

        self.file_label.setText(
            f"Exported {exported_files} file(s) from {exported_containers} container(s) across {len(self._tss_files)} TSS file(s)."
        )

    def _export_filtered_entries(self) -> None:
        if not self._tss_files:
            QMessageBox.warning(self, "No TSS Loaded", "Open a `.tss` file or directory before exporting.")
            return
        if self._current_tss_index is None:
            QMessageBox.warning(self, "No TSS Selected", "Open a specific TSS entry before exporting filtered results.")
            return

        filtered_items = self._visible_list_items()
        if not filtered_items:
            QMessageBox.warning(self, "No Filtered Results", "The current filter has no visible results to export.")
            return

        output_base = QFileDialog.getExistingDirectory(
            self,
            "Select Export Directory",
            str(self._default_output_dir()),
        )
        if not output_base:
            return

        tss_file = self._tss_files[self._current_tss_index]
        target_base = Path(output_base) / tss_file.path.stem
        progress = QProgressDialog("Exporting filtered entries...", "Cancel", 0, len(filtered_items), self)
        progress.setWindowTitle("Export Filtered Entries")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)

        exported_count = 0
        try:
            self._write_current_tss_archive_metadata(target_base)
            for item_index, list_item in enumerate(filtered_items, start=1):
                if progress.wasCanceled():
                    raise RuntimeError("Export canceled.")

                data = list_item.data(Qt.UserRole)
                if not isinstance(data, tuple) or len(data) != 2:
                    continue

                progress.setValue(item_index - 1)
                progress.setLabelText(self._describe_filtered_export(data))
                if self._export_filtered_entry_to_directory(data, target_base):
                    exported_count += 1

            progress.setValue(len(filtered_items))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Filtered Export Failed", str(exc))
            return
        finally:
            progress.close()

        self.file_label.setText(
            f"Exported {exported_count} filtered entr{'y' if exported_count == 1 else 'ies'} into {target_base.name}."
        )

    def _write_current_tss_archive_metadata(self, target_base: Path) -> None:
        if self._current_tss_index is None:
            return
        if self._current_tss_index < 0 or self._current_tss_index >= len(self._tss_files):
            return
        write_pac_archive_metadata_json(target_base, self._tss_files[self._current_tss_index].pac_file)

    def _describe_filtered_export(self, data: tuple[str, int]) -> str:
        item_kind, index = data

        if item_kind == "root_fhm":
            if index < 0 or index >= len(self._root_entries):
                return "Exporting root FHM..."
            root_entry = self._root_entries[index]
            status = "deleted root metadata" if root_entry.header.is_deleted else "root FHM"
            return f"Exporting {status} {self._format_root_hash_id(root_entry.header.hash_id)}"

        if item_kind == "recursive_item":
            if index < 0 or index >= len(self._current_recursive_matches):
                return "Exporting recursive item..."
            match = self._current_recursive_matches[index]
            root_entry = self._root_entries[match.path_segments[0]]
            blob = self._get_root_blob_for_index(match.path_segments[0])
            container = self._get_container_for_path(blob, match.path_segments)
            item = container.items[match.item_index]
            if item.header.is_child:
                return (
                    f"Exporting child FHM {self._format_item_path(match.path_segments, str(match.item_index) + '.fhm')} "
                    f"from {self._format_root_hash_id(root_entry.header.hash_id)}"
                )
            return (
                f"Exporting file {self._format_item_path(match.path_segments, item.display_name)} "
                f"from {self._format_root_hash_id(root_entry.header.hash_id)}"
            )

        if item_kind == "fhm_item":
            state = self._current_navigation_state()
            if state is None or self._current_root_header is None:
                return "Exporting current FHM item..."
            if index < 0 or index >= len(state.container.items):
                return "Exporting current FHM item..."
            item = state.container.items[index]
            if item.header.is_child:
                return (
                    f"Exporting child FHM {self._build_relative_container_path(state.path_segments, item.display_name)} "
                    f"from {self._format_root_hash_id(self._current_root_header.hash_id)}"
                )
            return (
                f"Exporting file {self._build_relative_container_path(state.path_segments, item.display_name)} "
                f"from {self._format_root_hash_id(self._current_root_header.hash_id)}"
            )

        return "Exporting filtered entry..."

    def _export_filtered_entry_to_directory(self, data: tuple[str, int], target_base: Path) -> bool:
        item_kind, index = data

        if item_kind == "root_fhm":
            if index < 0 or index >= len(self._root_entries):
                return False
            root_entry = self._root_entries[index]
            if root_entry.header.is_deleted:
                write_export_metadata_json(
                    target_base / self._format_root_hash_id(root_entry.header.hash_id),
                    build_root_fhm_metadata(root_entry.header, []),
                )
                return True

            pac_bytes = self._current_tss_pac_bytes()
            blob, compression_headers = read_fhm_blob_with_compression_headers_from_buffer(pac_bytes, root_entry.header)
            container = parse_fhm_container(blob, 0)
            export_container_tree_to_directory(
                blob,
                container,
                target_base / self._format_root_hash_id(root_entry.header.hash_id),
                root_metadata=build_root_fhm_metadata(root_entry.header, compression_headers),
            )
            return True

        if item_kind == "recursive_item":
            if index < 0 or index >= len(self._current_recursive_matches):
                return False
            match = self._current_recursive_matches[index]
            root_index = match.path_segments[0]
            root_entry = self._root_entries[root_index]
            blob = self._get_root_blob_for_index(root_index)
            container = self._get_container_for_path(blob, match.path_segments)
            item = container.items[match.item_index]
            if item.header.is_child:
                child_container = get_child_container(blob, container, match.item_index)
                export_container_tree_to_directory(
                    blob,
                    child_container,
                    target_base / self._build_container_export_stem_for_hash_id(root_entry.header.hash_id, match.path_segments + [match.item_index]),
                    root_metadata=build_fhm_item_metadata(item),
                )
                return True

            payload = get_item_payload(blob, item)
            target_path = target_base / self._build_item_export_path_for_match(root_entry.header.hash_id, match.path_segments, item.display_name)
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_bytes(payload)
            write_export_metadata_json(target_path, build_fhm_item_metadata(item))
            return True

        if item_kind == "fhm_item":
            state = self._current_navigation_state()
            if state is None or self._current_root_blob is None or self._current_root_header is None:
                return False
            if index < 0 or index >= len(state.container.items):
                return False

            item = state.container.items[index]
            root_base = target_base / self._format_root_hash_id(self._current_root_header.hash_id)
            if item.header.is_child:
                child_container = get_child_container(self._current_root_blob, state.container, index)
                export_container_tree_to_directory(
                    self._current_root_blob,
                    child_container,
                    root_base / self._build_relative_container_path(state.path_segments, str(index)),
                    root_metadata=build_fhm_item_metadata(item),
                )
                return True

            payload = get_item_payload(self._current_root_blob, item)
            target_path = root_base / self._build_relative_container_path(state.path_segments, item.display_name)
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_bytes(payload)
            write_export_metadata_json(target_path, build_fhm_item_metadata(item))
            return True

        return False

    def _build_selected_export_payload(self, item_kind: str, index: int) -> tuple[bytes, str, dict[str, object]]:
        if item_kind == "root_fhm":
            if index < 0 or index >= len(self._root_entries) or self._current_tss_index is None:
                raise ValueError("Selected root FHM entry is out of range.")
            root_entry = self._root_entries[index]
            if root_entry.header.is_deleted:
                raise ValueError("Deleted root FHM entries only export metadata.")
            pac_bytes = self._current_tss_pac_bytes()
            payload, compression_headers = read_fhm_blob_with_compression_headers_from_buffer(pac_bytes, root_entry.header)
            return payload, f"{root_entry.header.group_id}.fhm", build_root_fhm_metadata(root_entry.header, compression_headers)

        if item_kind == "recursive_item":
            if index < 0 or index >= len(self._current_recursive_matches):
                raise ValueError("Selected recursive search result is out of range.")
            match = self._current_recursive_matches[index]
            blob = self._get_root_blob_for_index(match.path_segments[0])
            container = self._get_container_for_path(blob, match.path_segments)
            item = container.items[match.item_index]
            if item.data_header is not None:
                return get_item_payload(blob, item), item.display_name, build_fhm_item_metadata(item)
            if item.header.is_child:
                child_container = get_child_container(blob, container, match.item_index)
                return (
                    export_container_as_standalone_fhm(blob, child_container),
                    f"{match.item_index}.fhm",
                    build_fhm_item_metadata(item),
                )
            raise ValueError("The selected recursive search result cannot be exported.")

        if item_kind != "fhm_item":
            raise ValueError("Only root FHM items, recursive results, and inner FHM items can be exported.")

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
            return export_container_as_standalone_fhm(self._current_root_blob, child_container), f"{index}.fhm", build_fhm_item_metadata(item)
        raise ValueError("The selected item cannot be exported.")

    def _save_export_bytes(
        self,
        payload: bytes,
        suggested_name: str,
        dialog_title: str,
        metadata: dict[str, object] | None = None,
    ) -> None:
        default_path = self._default_output_dir() / suggested_name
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

    def _resolve_recursive_export_target(self) -> tuple[bytes, ParsedFHMContainer, str, dict[str, object] | None]:
        data = self._current_item_data(self.browser_list.currentRow())
        state = self._current_navigation_state()

        if data is None:
            raise ValueError("Select a valid FHM container or item before exporting.")

        item_kind, index = data
        if item_kind == "root_fhm":
            if index < 0 or index >= len(self._root_entries):
                raise ValueError("Selected root FHM entry is out of range.")
            root_entry = self._root_entries[index]
            if root_entry.header.is_deleted:
                raise ValueError("Deleted root FHM entries only export metadata and cannot be recursively exported.")
            pac_bytes = self._current_tss_pac_bytes()
            blob, compression_headers = read_fhm_blob_with_compression_headers_from_buffer(pac_bytes, root_entry.header)
            container = parse_fhm_container(blob, 0)
            return blob, container, self._format_root_hash_id(root_entry.header.hash_id), build_root_fhm_metadata(root_entry.header, compression_headers)

        if item_kind == "recursive_item":
            if index < 0 or index >= len(self._current_recursive_matches):
                raise ValueError("Selected recursive search result is out of range.")
            match = self._current_recursive_matches[index]
            root_index = match.path_segments[0]
            blob = self._get_root_blob_for_index(root_index)
            container = self._get_container_for_path(blob, match.path_segments)
            root_entry = self._root_entries[root_index]
            return (
                blob,
                container,
                self._build_container_export_stem_for_hash_id(root_entry.header.hash_id, match.path_segments),
                self._build_container_metadata_for_path(match.path_segments),
            )

        if item_kind != "fhm_item" or state is None or self._current_root_blob is None:
            raise ValueError("Open an FHM container before recursively exporting an inner container.")
        if index < 0 or index >= len(state.container.items):
            raise ValueError("Selected FHM item is out of range.")

        item = state.container.items[index]
        if not item.header.is_child:
            return self._current_root_blob, state.container, self._build_container_export_stem(state.path_segments), self._build_container_metadata_for_path(state.path_segments)

        child_container = get_child_container(self._current_root_blob, state.container, index)
        return self._current_root_blob, child_container, str(index), build_fhm_item_metadata(item)

    def _can_recursive_export_selection(self, data: tuple[str, int] | None) -> bool:
        if data is None:
            return False
        item_kind, index = data
        if item_kind == "root_fhm":
            return 0 <= index < len(self._root_entries) and not self._root_entries[index].header.is_deleted
        if item_kind == "recursive_item":
            return 0 <= index < len(self._current_recursive_matches)
        if item_kind == "fhm_item":
            state = self._current_navigation_state()
            return state is not None and 0 <= index < len(state.container.items)
        return False

    def _export_deleted_root_metadata(self, root_entry: PACDirectoryEntry) -> None:
        output_base = QFileDialog.getExistingDirectory(
            self,
            "Select Export Directory",
            str(self._default_output_dir()),
        )
        if not output_base:
            return

        target_base = Path(output_base) / self._format_root_hash_id(root_entry.header.hash_id)
        try:
            write_export_metadata_json(target_base, build_root_fhm_metadata(root_entry.header, []))
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Export Failed", str(exc))
            return

        self.file_label.setText(f"Exported deleted root metadata {target_base.name}.metadata.json.")

    def _populate_tss_table(self, tss_file: TSSFile) -> None:
        rows = [
            ("TSS File", tss_file.path.name),
            ("File Size", f"{tss_file.file_size} (0x{tss_file.file_size:08X})"),
            ("Wrapped", self._format_bool(tss_file.inner_offset > 0)),
            ("Inner DPL Offset", f"0x{tss_file.inner_offset:08X}"),
            ("Wrapper Text", tss_file.wrapper_text or "-"),
            ("DPL Count", str(tss_file.pac_file.header.count)),
            ("Version", format_ace_date(tss_file.pac_file.header.version_raw)),
            ("Date", format_ace_date_rev(tss_file.pac_file.header.date_raw)),
        ]
        self.header_title.setText("TSS Header")
        self.header_body.setText("Selected TSS package overview.")
        self._populate_table(rows)

    def _populate_root_header_table(self, root_entry: PACDirectoryEntry) -> None:
        header = root_entry.header
        rows = [
            ("Group ID", f"{header.group_id} (0x{header.group_id:08X})"),
            ("Hash ID", self._format_root_hash_id(header.hash_id)),
            ("Deleted", self._format_bool(header.is_deleted)),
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
            ("Disk Size", f"{header.disk_size} (0x{header.disk_size:08X})"),
            ("Data Offset", f"0x{header.data_offset:08X}"),
            ("Seed", f"{header.seed} (0x{header.seed:04X})"),
            ("Trailing Byte", f"{header.trailing_byte} (0x{header.trailing_byte:02X})"),
            ("Memory Ranges", self._format_memory_ranges(header)),
        ]
        self.header_title.setText("Root FHM Header")
        self.header_body.setText("Selected root FHM metadata inside the current TSS package.")
        self._populate_table(rows)

    def _populate_fhm_item_table(self, item) -> None:
        rows = [
            ("Item Index", str(item.index)),
            ("Item Type", format_fhm_item_type(item.header.item_type)),
            ("Item Offset", f"0x{item.header.offset:08X}"),
            ("Display Name", item.display_name),
        ]
        if item.data_header is not None:
            rows.extend(
                [
                    ("Resource Type", item.resource_type_name or "Unknown"),
                    ("Extension", item.resource_extension),
                    ("Magic", item.resource_magic or "-"),
                    ("Memory Index", str(item.data_header.memory_index)),
                    ("Memory Type", f"{format_memory_type(item.data_header.memory_type)} ({item.data_header.memory_type})"),
                    ("Alignment", str(item.data_header.alignment)),
                    ("Data Offset", f"0x{item.data_header.offset:08X}"),
                    ("Data Size", f"{item.data_header.size} (0x{item.data_header.size:08X})"),
                ]
            )
        elif item.header.is_child and self._current_navigation_state() is not None:
            state = self._current_navigation_state()
            rows.append(("Child FHM Target Offset", f"0x{(state.container.offset + item.header.offset):08X}"))
        self.header_title.setText("FHM Item")
        self.header_body.setText("Selected item metadata inside the current FHM container.")
        self._populate_table(rows)

    def _populate_table(self, rows: list[tuple[str, str]]) -> None:
        self.header_table.clearContents()
        self.header_table.setRowCount(len(rows))
        for row_index, (field, value) in enumerate(rows):
            field_item = QTableWidgetItem(field)
            value_item = QTableWidgetItem(value)
            field_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            value_item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            self.header_table.setItem(row_index, 0, field_item)
            self.header_table.setItem(row_index, 1, value_item)
        self.header_table.resizeRowsToContents()

    def _clear_header_view(self, message: str) -> None:
        self.header_title.setText("TSS Header")
        self.header_body.setText(message)
        self.header_table.clearContents()
        self.header_table.setRowCount(0)

    def _set_browser_entries(self, entries: list[BrowserEntry]) -> None:
        self._current_entries = entries
        self._apply_filters()

    def _apply_filters(self) -> None:
        self.browser_list.blockSignals(True)
        self.browser_list.clear()

        selected_magic = self.type_filter_combo.currentData()
        query_text = self._normalized_search_query()
        exact_match = self.exact_search_checkbox.isChecked()
        if self.recursive_search_checkbox.isChecked():
            filtered_entries = self._build_recursive_entries(selected_magic, query_text, exact_match)
        else:
            self._current_recursive_matches = []
            filtered_entries = self._filter_direct_entries(selected_magic, query_text, exact_match)

        for entry in filtered_entries:
            item = QListWidgetItem(entry.label)
            item.setData(Qt.UserRole, entry.user_data)
            self.browser_list.addItem(item)

        self.browser_list.blockSignals(False)
        if filtered_entries:
            self.browser_list.setCurrentRow(0)
            return

        if not self._current_entries:
            return
        if self._current_navigation_state() is None and self._current_tss_index is None:
            self._clear_header_view("No TSS files match the current filter.")
        elif self.recursive_search_checkbox.isChecked():
            self._clear_header_view("No recursive search results match the current filter.")
        elif self._current_navigation_state() is None:
            self._clear_header_view("No root FHM entries match the current filter.")
        else:
            self._clear_header_view("No FHM items match the current filter.")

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
            elif not self._matches_entry(entry, query_text, exact_match):
                continue
            filtered_entries.append(entry)
        return filtered_entries

    @staticmethod
    def _matches_entry(entry: BrowserEntry, query_text: str, exact_match: bool) -> bool:
        if not query_text:
            return True
        if exact_match:
            return entry.match_text == query_text
        return query_text in entry.search_text

    def _current_tss_pac_bytes(self) -> bytes:
        if self._current_tss_index is None or self._current_tss_index >= len(self._tss_files):
            raise ValueError("No TSS file is currently selected.")
        tss_file = self._tss_files[self._current_tss_index]
        return tss_file.path.read_bytes()[tss_file.inner_offset:]

    def _release_open_root(self) -> None:
        self._current_root_index = None
        self._current_root_header = None
        self._current_root_blob = None
        self._navigation_stack.clear()
        self._current_recursive_matches.clear()

    def _current_navigation_state(self) -> FHMNavigationState | None:
        if not self._navigation_stack:
            return None
        return self._navigation_stack[-1]

    def _build_container_metadata_for_path(self, path_segments: list[int]) -> dict[str, object] | None:
        if self._current_tss_index is None or not path_segments:
            return None
        root_index = path_segments[0]
        if root_index < 0 or root_index >= len(self._root_entries):
            return None

        root_entry = self._root_entries[root_index]
        if len(path_segments) == 1:
            compression_headers = list_dpl_compression_headers_from_buffer(self._current_tss_pac_bytes(), root_entry.header)
            return build_root_fhm_metadata(root_entry.header, compression_headers)

        blob = self._get_root_blob_for_index(root_index)
        container = parse_fhm_container(blob, 0)
        for child_index in path_segments[1:-1]:
            container = get_child_container(blob, container, child_index)
        item_index = path_segments[-1]
        if item_index < 0 or item_index >= len(container.items):
            return None
        return build_fhm_item_metadata(container.items[item_index])

    @staticmethod
    def _build_container_export_stem(path_segments: list[int]) -> str:
        if not path_segments:
            return "container"
        if len(path_segments) == 1:
            return f"root_{path_segments[0]}"
        return "root_" + "_".join(str(segment) for segment in path_segments)

    @staticmethod
    def _format_root_hash_id(hash_id: int) -> str:
        return f"0x{hash_id:08x}"

    @staticmethod
    def _build_container_export_stem_for_hash_id(hash_id: int, path_segments: list[int]) -> str:
        base_name = TSSExplorerPage._format_root_hash_id(hash_id)
        if len(path_segments) <= 1:
            return base_name
        suffix = "_".join(str(segment) for segment in path_segments[1:])
        return f"{base_name}_{suffix}"

    @staticmethod
    def _build_relative_container_path(path_segments: list[int], leaf_name: str) -> Path:
        if len(path_segments) <= 1:
            return Path(leaf_name)
        return Path(*[str(segment) for segment in path_segments[1:]], leaf_name)

    @staticmethod
    def _build_item_export_path_for_match(hash_id: int, path_segments: list[int], item_name: str) -> Path:
        base = Path(TSSExplorerPage._format_root_hash_id(hash_id))
        if len(path_segments) <= 1:
            return base / item_name
        return base / Path(*[str(segment) for segment in path_segments[1:]], item_name)

    @staticmethod
    def _format_path(segments: list[int]) -> str:
        if not segments:
            return "/"
        root_prefix = str(segments[0])
        suffix = "/".join(str(segment) for segment in segments[1:])
        if suffix:
            return root_prefix + "/" + suffix + "/"
        return root_prefix + "/"

    @staticmethod
    def _format_item_path(container_segments: list[int], item_name: str) -> str:
        prefix = TSSExplorerPage._format_path(container_segments)
        if prefix == "/":
            return item_name
        return prefix + item_name

    @staticmethod
    def _format_bool(value: bool) -> str:
        return "Yes" if value else "No"

    def _visible_list_items(self) -> list[QListWidgetItem]:
        return [self.browser_list.item(index) for index in range(self.browser_list.count()) if self.browser_list.item(index) is not None]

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

    def _set_recursive_search_enabled(self, enabled: bool) -> None:
        self.recursive_search_checkbox.setEnabled(enabled)
        if enabled:
            return
        self.recursive_search_checkbox.blockSignals(True)
        self.recursive_search_checkbox.setChecked(False)
        self.recursive_search_checkbox.blockSignals(False)
        self._populate_type_filter_combo(include_fhm=True)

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

    def _on_type_filter_changed(self) -> None:
        self._apply_filters()

    def _on_recursive_search_toggled(self, checked: bool) -> None:
        self._populate_type_filter_combo(include_fhm=not checked)
        self._apply_filters()

    def _build_recursive_entries(self, selected_magic: object, query_text: str, exact_match: bool) -> list[BrowserEntry]:
        matches: list[RecursiveMatch] = []
        hash_query = self._normalized_hash_query(query_text)
        effective_query_text = "" if hash_query is not None else query_text
        state = self._current_navigation_state()
        if state is not None and self._current_root_blob is not None:
            if hash_query is not None:
                current_root_hash = self._format_root_hash_id(self._root_entries[state.path_segments[0]].header.hash_id).lower()
                if current_root_hash != hash_query:
                    self._current_recursive_matches = []
                    return []
            self._collect_recursive_matches(
                state.container,
                state.path_segments,
                matches,
                selected_magic,
                effective_query_text,
                exact_match,
            )
        elif self._current_tss_index is not None:
            pac_bytes = self._current_tss_pac_bytes()
            for root_index, root_entry in enumerate(self._root_entries):
                if root_entry.header.is_deleted:
                    continue
                if hash_query is not None and self._format_root_hash_id(root_entry.header.hash_id).lower() != hash_query:
                    continue
                blob = read_fhm_blob_from_buffer(pac_bytes, root_entry.header)
                container = parse_fhm_container(blob, 0)
                self._collect_recursive_matches(
                    container,
                    [root_index],
                    matches,
                    selected_magic,
                    effective_query_text,
                    exact_match,
                    blob,
                )
        else:
            return [entry for entry in self._current_entries if self._matches_entry(entry, query_text, exact_match)]

        self._current_recursive_matches = matches

        entries: list[BrowserEntry] = []
        for match_index, match in enumerate(matches):
            root_index = match.path_segments[0]
            root_entry = self._root_entries[root_index]
            blob = self._get_root_blob_for_index(root_index)
            container = self._get_container_for_path(blob, match.path_segments)
            item = container.items[match.item_index]
            label = (
                f"{self._format_item_path(match.path_segments, item.display_name)}"
                f"  |  {self._format_root_hash_id(root_entry.header.hash_id)}"
            )
            entries.append(
                BrowserEntry(
                    label=label,
                    user_data=("recursive_item", match_index),
                    search_text=label.lower(),
                    match_text=item.display_name.lower(),
                    root_hash_text=self._format_root_hash_id(root_entry.header.hash_id).lower(),
                    resource_type_name=item.resource_type_name,
                    resource_extension=item.resource_extension,
                    resource_magic=item.resource_magic,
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
            if selected_magic not in (None, "*") and item.resource_magic != selected_magic:
                pass
            elif self._matches_search_text(item.display_name.lower(), query_text, exact_match):
                matches.append(RecursiveMatch(path_segments=path_segments.copy(), item_index=item.index))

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

    def _open_recursive_match(self, match_index: int) -> None:
        if match_index < 0 or match_index >= len(self._current_recursive_matches):
            return

        match = self._current_recursive_matches[match_index]
        self.recursive_search_checkbox.blockSignals(True)
        self.recursive_search_checkbox.setChecked(False)
        self.recursive_search_checkbox.blockSignals(False)
        self._open_root_fhm(match.path_segments[0])
        if self._current_root_blob is None:
            return

        self._navigation_stack = self._build_navigation_stack_for_path(match.path_segments)
        if not self._navigation_stack:
            return

        self._render_current_container()
        self.browser_list.setCurrentRow(match.item_index)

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

    def _get_root_blob_for_index(self, root_index: int) -> bytes:
        if root_index < 0 or root_index >= len(self._root_entries):
            raise ValueError("Requested root FHM entry is out of range.")
        if self._current_root_index == root_index and self._current_root_blob is not None:
            return self._current_root_blob
        if self._current_tss_index is None:
            raise ValueError("No TSS file is currently selected.")
        return read_fhm_blob_from_buffer(self._current_tss_pac_bytes(), self._root_entries[root_index].header)

    def _get_container_for_path(self, blob: bytes, path_segments: list[int]) -> ParsedFHMContainer:
        if not path_segments:
            raise ValueError("Recursive container path is empty.")
        container = parse_fhm_container(blob, 0)
        for child_index in path_segments[1:]:
            container = get_child_container(blob, container, child_index)
        return container

    @staticmethod
    def _matches_search_text(candidate_text: str, query_text: str, exact_match: bool) -> bool:
        if not query_text:
            return True
        if exact_match:
            return candidate_text == query_text
        return query_text in candidate_text

    def _populate_recursive_match_table(self, match: RecursiveMatch) -> None:
        root_index = match.path_segments[0]
        root_entry = self._root_entries[root_index]
        blob = self._get_root_blob_for_index(root_index)
        container = self._get_container_for_path(blob, match.path_segments)
        item = container.items[match.item_index]

        self.header_title.setText("Recursive Search Result")
        self.header_body.setText(
            f"Matched item at path {self._format_item_path(match.path_segments, item.display_name)} "
            f"inside root {self._format_root_hash_id(root_entry.header.hash_id)}."
        )

        rows: list[tuple[str, str]] = [
            ("Root Hash ID", self._format_root_hash_id(root_entry.header.hash_id)),
            ("Root Group ID", f"{root_entry.header.group_id} (0x{root_entry.header.group_id:08X})"),
            ("Match Path", self._format_item_path(match.path_segments, item.display_name)),
            ("Container Path", self._format_path(match.path_segments)),
            ("Selected Item", item.display_name),
            ("Selected Item Type", format_fhm_item_type(item.header.item_type)),
            ("Selected Item Offset", f"0x{item.header.offset:08X}"),
        ]
        if item.data_header is not None:
            rows.extend(
                [
                    ("Item Resource Type", item.resource_type_name or "Unknown"),
                    ("Item Extension", item.resource_extension),
                    ("Item Magic", item.resource_magic or "-"),
                    ("Memory Index", str(item.data_header.memory_index)),
                    ("Memory Type", f"{format_memory_type(item.data_header.memory_type)} ({item.data_header.memory_type})"),
                    ("Alignment", str(item.data_header.alignment)),
                    ("Data Offset", f"0x{item.data_header.offset:08X}"),
                    ("Data Size", f"{item.data_header.size} (0x{item.data_header.size:08X})"),
                ]
            )
        elif item.header.is_child:
            rows.append(("Child FHM Target Offset", f"0x{(container.offset + item.header.offset):08X}"))
        self._populate_table(rows)

    def _update_status_label(self) -> None:
        if not self._tss_files:
            self.file_label.setText("No TSS source loaded.")
            return

        if self._current_tss_index is None or self._current_tss_index >= len(self._tss_files):
            if len(self._tss_files) == 1:
                tss_file = self._tss_files[0]
                self.file_label.setText(
                    f"{tss_file.path.name}  |  {tss_file.file_size / (1024 * 1024):.2f} MiB  |  "
                    f"{len(tss_file.pac_file.fhm_headers)} root FHM container(s)"
                )
            else:
                self.file_label.setText(
                    f"{self._tss_files[0].path.parent.name}  |  {len(self._tss_files)} TSS file(s)  |  "
                    f"{sum(len(tss_file.pac_file.fhm_headers) for tss_file in self._tss_files)} total root FHM container(s)"
                )
            return

        tss_file = self._tss_files[self._current_tss_index]
        if self._current_root_index is None or self._current_root_header is None:
            self.file_label.setText(
                f"{tss_file.path.name}  |  root FHM list  |  {len(self._root_entries)} root container(s)"
            )
            return

        self.file_label.setText(
            f"{tss_file.path.name}  |  root {self._format_root_hash_id(self._current_root_header.hash_id)}  |  "
            f"group {self._current_root_header.group_id}.fhm"
        )
