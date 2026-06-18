from __future__ import annotations

from pathlib import Path
from time import perf_counter

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QHeaderView,
    QAbstractItemView,
)

from app.tss_builder import (
    BuiltTSSInfo,
    TSSBatchSource,
    TSSPackSource,
    load_tss_batch_source,
    load_tss_pack_source,
    pack_directory_to_tss_batch,
    pack_directory_to_tss,
    preview_tss_batch_info,
    preview_tss_pack_info,
    suggest_tss_output_path,
)


class TSSPackerPage(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._batch_source: TSSBatchSource | None = None
        self._source: TSSPackSource | None = None
        self._preview_info: BuiltTSSInfo | None = None
        self._batch_preview_infos: list[BuiltTSSInfo] = []
        self._output_dir: Path | None = None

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

        self.select_output_button = QPushButton("Select Output Directory")
        self.select_output_button.setObjectName("pathButton")
        self.select_output_button.setCursor(Qt.PointingHandCursor)
        self.select_output_button.clicked.connect(self._select_output_directory)

        self.pack_button = QPushButton("Pack TSS")
        self.pack_button.setObjectName("searchButton")
        self.pack_button.setCursor(Qt.PointingHandCursor)
        self.pack_button.clicked.connect(self._pack_tss)

        self.status_label = QLabel(
            "Choose one exported TSS folder such as `NPWR04428_00-1/`, or a parent folder like `TSS\\Unpack/` that contains multiple TSS subfolders."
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

        left_title = QLabel("Pack Settings")
        left_title.setObjectName("panelTitleLabel")

        left_body = QLabel(
            "In single mode, the selected folder name becomes the output TSS filename stem. In batch mode, each child TSS folder is packed to its own `.tss`. For `...-0`, a `GST444444\\r\\n` wrapper is added before the rebuilt inner DPL."
        )
        left_body.setObjectName("panelBodyLabel")
        left_body.setWordWrap(True)

        self.details_grid = QGridLayout()
        self.details_grid.setHorizontalSpacing(16)
        self.details_grid.setVerticalSpacing(12)

        self.input_value_label = self._add_detail_row(0, "Input Folder")
        self.mode_value_label = self._add_detail_row(1, "Mode")
        self.output_value_label = self._add_detail_row(2, "Output")
        self.wrapper_value_label = self._add_detail_row(3, "Wrapper")
        self.inner_offset_value_label = self._add_detail_row(4, "Inner DPL Offset")
        self.root_count_value_label = self._add_detail_row(5, "Root Count")
        self.count_value_label = self._add_detail_row(6, "Containers / Files")
        self.output_size_value_label = self._add_detail_row(7, "Estimated Size")

        left_layout.addWidget(left_title)
        left_layout.addWidget(left_body)
        left_layout.addLayout(self.details_grid)
        left_layout.addStretch(1)

        right_panel = QFrame()
        right_panel.setObjectName("explorerPanel")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(22, 22, 22, 22)
        right_layout.setSpacing(14)

        right_title = QLabel("Pack Preview")
        right_title.setObjectName("panelTitleLabel")

        right_body = QLabel(
            "The inner payload is rebuilt with the same PAC/DPL packer used by `PAC Packer`, then wrapped as a `.tss` file when needed."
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

        right_layout.addWidget(right_title)
        right_layout.addWidget(right_body)
        right_layout.addWidget(self.summary_table, 1)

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
        path = QFileDialog.getExistingDirectory(self, "Select TSS Packer Input Folder", "")
        if not path:
            return

        try:
            load_start = perf_counter()
            self._batch_source = load_tss_batch_source(path)
            self._batch_preview_infos = preview_tss_batch_info(self._batch_source)
            self._source = self._batch_source.packages[0] if len(self._batch_source.packages) == 1 else None
            self._preview_info = self._batch_preview_infos[0] if len(self._batch_preview_infos) == 1 else None
            self._log_timing(f"TSS load+preview completed in {perf_counter() - load_start:.3f}s")
            self._output_dir = self._batch_source.source_dir.parent
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Load Failed", str(exc))
            self.status_label.setText("Failed to load the selected TSS packer input folder.")
            self._batch_source = None
            self._source = None
            self._preview_info = None
            self._batch_preview_infos = []
            self._refresh_state()
            return

        if self._batch_source.mode == "batch":
            self.status_label.setText(f"Loaded {len(self._batch_source.packages)} TSS package(s) for batch packing.")
        else:
            self.status_label.setText(
                f"Loaded {self._source.tss_name} with {self._preview_info.pac_info.root_count} root FHM entr"
                f"{'y' if self._preview_info.pac_info.root_count == 1 else 'ies'}."
            )
        self._refresh_state()

    def _select_output_directory(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Select TSS Output Directory", str(self._default_output_dir()))
        if not path:
            return
        self._output_dir = Path(path)
        self._refresh_state()

    def _pack_tss(self) -> None:
        if self._batch_source is None or not self._batch_preview_infos:
            QMessageBox.warning(self, "Missing Input", "Choose an input folder before packing.")
            return

        progress = QProgressDialog("Packing TSS packages...", "Cancel", 0, 0, self)
        progress.setWindowTitle("Pack TSS")
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        def on_progress(current: int, total: int, label: str) -> None:
            progress.setMaximum(max(1, total))
            progress.setValue(current)
            progress.setLabelText(f"Packing TSS packages... {current}/{total} ({label})")
            QApplication.processEvents()
            if progress.wasCanceled():
                raise InterruptedError("TSS packing canceled.")

        try:
            if self._batch_source.mode == "batch":
                infos = pack_directory_to_tss_batch(
                    self._batch_source,
                    self._output_dir or self._default_output_dir(),
                    progress_callback=on_progress,
                )
                self._batch_preview_infos = infos
                self._preview_info = infos[0] if len(infos) == 1 else None
                self.status_label.setText(
                    f"Packed {len(infos)} TSS file(s) into {(self._output_dir or self._default_output_dir()).name}."
                )
                self._show_missing_range_warnings(infos)
            else:
                output_path = suggest_tss_output_path(self._source, self._output_dir or self._default_output_dir())
                info = pack_directory_to_tss(self._source, output_path, progress_callback=on_progress)
                self._preview_info = info
                self.status_label.setText(
                    f"Packed {output_path.name} ({info.output_size} bytes, wrapper {info.wrapper_size} bytes)."
                )
                self._show_missing_range_warnings([info])
        except InterruptedError:
            self.status_label.setText("Packing canceled.")
            return
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "Pack Failed", str(exc))
            self.status_label.setText("Packing failed. Review the error dialog and adjust the source tree.")
            return
        finally:
            progress.close()

        self._refresh_state()

    def _show_missing_range_warnings(self, infos: list[BuiltTSSInfo]) -> None:
        warnings: list[str] = []
        for info in infos:
            for warning in info.warnings:
                if not warning.code.startswith("missing_memory_range"):
                    continue
                warnings.append(f"{info.tss_name}: {warning.message}")

        if not warnings:
            return

        preview_limit = 20
        lines = warnings[:preview_limit]
        if len(warnings) > preview_limit:
            lines.append(f"... and {len(warnings) - preview_limit} more warning(s).")
        QMessageBox.warning(
            self,
            "FHMMemoryRange Warnings",
            "Packing completed, but some files use nonexistent root FHMMemoryRange entries.\n\n"
            + "\n".join(lines),
        )

    def _refresh_state(self) -> None:
        has_source = self._batch_source is not None and bool(self._batch_preview_infos)
        self.select_output_button.setEnabled(has_source)
        self.pack_button.setEnabled(has_source)

        input_path = self._batch_source.source_dir if self._batch_source is not None else None
        self.input_value_label.setText(str(input_path) if input_path is not None else "-")
        self.mode_value_label.setText(self._batch_source.mode if self._batch_source is not None else "-")
        self.output_value_label.setText(str(self._suggest_output_target()) if has_source else "-")

        if not self._batch_preview_infos:
            self.wrapper_value_label.setText("-")
            self.inner_offset_value_label.setText("-")
            self.root_count_value_label.setText("-")
            self.count_value_label.setText("-")
            self.output_size_value_label.setText("-")
            self._populate_summary([])
            return

        if self._batch_source is not None and self._batch_source.mode == "batch":
            total_roots = sum(info.pac_info.root_count for info in self._batch_preview_infos)
            total_files = sum(info.pac_info.total_file_count for info in self._batch_preview_infos)
            total_containers = sum(info.pac_info.total_container_count for info in self._batch_preview_infos)
            total_output_size = sum(info.output_size for info in self._batch_preview_infos)
            wrapped_count = sum(1 for info in self._batch_preview_infos if info.wrapper_size > 0)
            self.wrapper_value_label.setText(f"{wrapped_count} wrapped / {len(self._batch_preview_infos)} total")
            self.inner_offset_value_label.setText("Mixed")
            self.root_count_value_label.setText(str(total_roots))
            self.count_value_label.setText(f"{total_containers} container(s) / {total_files} file(s)")
            self.output_size_value_label.setText(f"{total_output_size} bytes")
            self._populate_summary(
                [
                    ("Mode", "batch"),
                    ("Package Count", str(len(self._batch_preview_infos))),
                    ("Wrapped Packages", str(wrapped_count)),
                    ("Total Root Count", str(total_roots)),
                    ("Total Files", str(total_files)),
                    ("Total Containers", str(total_containers)),
                    ("Estimated Output Size", f"{total_output_size} bytes"),
                ]
            )
            return

        if self._preview_info is None:
            self.wrapper_value_label.setText("-")
            self.inner_offset_value_label.setText("-")
            self.root_count_value_label.setText("-")
            self.count_value_label.setText("-")
            self.output_size_value_label.setText("-")
            self._populate_summary([])
            return

        self.wrapper_value_label.setText(f"{self._preview_info.wrapper_size} bytes")
        self.inner_offset_value_label.setText(f"0x{self._preview_info.inner_offset:08X}")
        self.root_count_value_label.setText(str(self._preview_info.pac_info.root_count))
        self.count_value_label.setText(
            f"{self._preview_info.pac_info.total_container_count} container(s) / {self._preview_info.pac_info.total_file_count} file(s)"
        )
        self.output_size_value_label.setText(f"{self._preview_info.output_size} bytes")

        self._populate_summary(
            [
                ("TSS Name", self._preview_info.tss_name),
                ("Wrapper Size", f"{self._preview_info.wrapper_size} bytes"),
                ("Inner DPL Size", f"{self._preview_info.pac_info.output_size} bytes"),
                ("Root Count", str(self._preview_info.pac_info.root_count)),
                ("Total Files", str(self._preview_info.pac_info.total_file_count)),
                ("Total Containers", str(self._preview_info.pac_info.total_container_count)),
                ("Estimated Output Size", f"{self._preview_info.output_size} bytes"),
            ]
        )

    def _populate_summary(self, rows: list[tuple[str, str]]) -> None:
        self.summary_table.setRowCount(len(rows))
        for row_index, (field_name, field_value) in enumerate(rows):
            field_item = QTableWidgetItem(field_name)
            value_item = QTableWidgetItem(field_value)
            field_item.setFlags(Qt.ItemIsEnabled)
            value_item.setFlags(Qt.ItemIsEnabled)
            self.summary_table.setItem(row_index, 0, field_item)
            self.summary_table.setItem(row_index, 1, value_item)

    def _suggest_output_target(self) -> Path:
        if self._batch_source is None:
            return Path(self._default_output_dir()) / "output.tss"
        if self._batch_source.mode == "batch":
            return self._output_dir or self._default_output_dir()
        if self._source is None:
            return Path(self._default_output_dir()) / "output.tss"
        return suggest_tss_output_path(self._source, self._output_dir or self._default_output_dir())

    def _default_output_dir(self) -> Path:
        if self._output_dir is not None:
            return self._output_dir
        if self._batch_source is not None:
            return self._batch_source.source_dir.parent
        if self._source is not None:
            return self._source.source_dir.parent
        return Path.cwd()

    @staticmethod
    def _log_timing(message: str) -> None:
        print(f"[TSSPacker] {message}")
