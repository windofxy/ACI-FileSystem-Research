from __future__ import annotations

from dataclasses import fields
from pathlib import Path
from tempfile import TemporaryDirectory

from nicegui import ui

from app.archive_workspace import hash_label
from app.fhm_builder import flatten_built_items, pack_directory_to_fhm, preview_directory_fhm_info, scan_directory_as_fhm_source
from app.pack_dates import load_pack_dates
from app.pac_builder import load_pac_pack_source, pack_directory_to_pac, preview_pac_pack_info
from app.pac_parser import format_ace_date_rev, format_memory_type
from app.tss_builder import load_tss_batch_source, pack_directory_to_tss_batch, preview_tss_batch_info, suggest_tss_output_path
from app.ui_common import OUTPUT_DIR, EntryTable, Tasks, bytes_label, columns, confirm, key_values, local_path, metrics, path_field, show_error


def pack_archive(
    format_name: str, source, target: Path, report, *, overwrite: bool, reference_dir: Path | None = None,
) -> list[Path]:
    dates = load_pack_dates(reference_dir, report) if format_name in ('PAC', 'TSS') else None
    output_dir = target if format_name == 'TSS' else target.parent
    output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.aci-pack-', dir=output_dir) as staging:
        work = Path(staging)
        if format_name == 'TSS':
            infos = pack_directory_to_tss_batch(source, work, report, dates=dates)
            names = [info.output_path.name for info in infos]
        else:
            name = target.name
            if format_name == 'PAC':
                pack_directory_to_pac(source, work / name, report, dates=dates)
            else:
                pack_directory_to_fhm(source, work / name)
            names = [name]

        paths = [output_dir / name for name in names]
        for path in paths:
            if path.is_dir():
                raise IsADirectoryError(f'Output path is a directory: {path}')
            if path.exists() and not overwrite:
                raise FileExistsError(f'Output file already exists: {path}')
        for path in paths:
            (work / path.name).replace(path)
    return paths


class PackerPage:
    def __init__(self, format_name: str, tasks: Tasks) -> None:
        self.format = format_name
        self.tasks = tasks
        self.source = None
        self.info = None
        self.default_target: Path | None = None
        self.reference_field: ui.input | None = None
        with ui.column().classes('panel w-full gap-3'):
            with ui.element('div').classes('form-grid'):
                self.source_field = path_field('Source folder', mode='folder')
                self.output_field = path_field(
                    'Output folder' if format_name == 'TSS' else f'Output {format_name}',
                    mode='folder' if format_name == 'TSS' else 'save',
                    suffix='' if format_name == 'TSS' else f'.{format_name.lower()}',
                    start=OUTPUT_DIR,
                )
            if format_name in ('PAC', 'TSS'):
                self.reference_field = path_field('PAC/TSS reference folder (optional)', mode='folder')
                self.reference_field.on('keydown.enter', self.preview)
                self.reference_field.on_value_change(self.invalidate_preview)
            with ui.row().classes('w-full items-center gap-3'):
                ui.button('Preview', icon='manage_search', on_click=self.preview).props('outline')
                self.pack_button = ui.button(f'Pack {format_name}', icon='inventory_2', on_click=self.pack).props('unelevated')
                self.pack_button.disable()
                self.status = ui.label('Choose a source folder and load its preview.').classes('muted break-all')
            self.source_field.on('keydown.enter', self.preview)
            self.source_field.on_value_change(self.change_source)
        self.summary = ui.column().classes('w-full gap-3')
        self.render_preview()

    def change_source(self) -> None:
        self.invalidate_preview()
        if self.default_target is not None and self.output_field.value == str(self.default_target):
            self.output_field.set_value('')

    def invalidate_preview(self) -> None:
        self.source = self.info = None
        self.pack_button.disable()
        self.status.set_text('Load the source preview before packing.')
        self.render_preview()

    def reference_value(self) -> str:
        return (self.reference_field.value or '').strip() if self.reference_field is not None else ''

    async def preview(self) -> None:
        source_value = self.source_field.value
        reference_value = self.reference_value()
        try:
            path = local_path(source_value)
            reference_dir = local_path(reference_value) if reference_value else None
        except ValueError as error:
            show_error('Load packer source', str(error))
            return
        self.change_source()

        def read(report):
            if self.format == 'FHM':
                source = scan_directory_as_fhm_source(path)
                return source, preview_directory_fhm_info(source)
            dates = load_pack_dates(reference_dir, report)
            if self.format == 'TSS':
                source = load_tss_batch_source(path)
                return source, preview_tss_batch_info(source, dates=dates)
            source = load_pac_pack_source(path, report)
            return source, preview_pac_pack_info(source, dates=dates)

        result = await self.tasks.run(f'Previewing {self.format}', read)
        if result is None or source_value != self.source_field.value or reference_value != self.reference_value():
            return
        self.source, self.info = result
        if self.format == 'TSS':
            self.default_target = path.parent
        elif self.format == 'PAC' and self.source.mode == 'root_directory':
            self.default_target = path / f'{path.name}.pac'
        else:
            self.default_target = path.with_suffix(f'.{self.format.lower()}')
        if not self.output_field.value:
            self.output_field.set_value(str(self.default_target))
        self.pack_button.enable()
        self.status.set_text(f'Loaded {path}')
        self.render_preview()

    def render_preview(self) -> None:
        self.summary.clear()
        with self.summary:
            if self.info is None:
                with ui.column().classes('panel w-full'):
                    ui.label('Build preview').classes('panel-title')
                    if self.format == 'FHM':
                        ui.label('Files become Normal items. Subfolders become Child FHM containers.').classes('muted')
                    else:
                        ui.label('Use a folder exported by the Explorer, including its metadata JSON files.').classes('muted')
            elif self.format == 'FHM':
                self.render_fhm()
            elif self.format == 'PAC':
                self.render_pac(self.info)
                self.render_warnings(self.source.warnings)
            else:
                self.render_tss()

    def render_fhm(self) -> None:
        info = self.info
        metrics((
            ('Files', f'{info.total_file_count:,}'), ('Containers', f'{info.total_container_count:,}'),
            ('Output size', bytes_label(info.output_size)), ('Padding', bytes_label(info.total_padding_size)),
        ))
        items = flatten_built_items(info)

        def select_item(index: int | None) -> None:
            details.clear()
            with details:
                if index is None:
                    key_values((
                        ('Input size', bytes_label(info.total_input_size)), ('Alignment', info.alignment),
                        ('Memory index', info.memory_index), ('Memory type', format_memory_type(info.memory_type)),
                    ))
                    return
                item = items[index]
                key_values(
                    (field.name.replace('_', ' ').capitalize(), hex(value) if field.name.endswith('offset') else value)
                    for field in fields(item)
                    if (value := getattr(item, field.name)) is not None
                )

        with ui.element('div').classes('inspection-layout'):
            with ui.column().classes('panel min-w-0 gap-3'):
                ui.label('Source entries').classes('panel-title')
                table = EntryTable((('name', 'Name'), ('folder', 'Container'), ('kind', 'Kind'), ('size', 'Size')), select_item)
                table.replace([
                    dict(id=index, name=item.display_name, folder=item.container_path, kind=item.item_kind, size=bytes_label(item.input_size))
                    for index, item in enumerate(items)
                ])
            with ui.column().classes('panel min-w-0'):
                ui.label('Item layout').classes('panel-title')
                details = ui.column().classes('w-full')
        select_item(None)

    def render_pac(self, info) -> None:
        metrics((
            ('Roots', f'{info.root_count:,}'), ('Files', f'{info.total_file_count:,}'),
            ('Directory', bytes_label(info.directory_size)), ('Output estimate', bytes_label(info.output_size)),
        ))
        with ui.element('div').classes('inspection-layout'):
            def select_root(index: int | None) -> None:
                details.clear()
                with details:
                    if index is None:
                        key_values((('Payload', bytes_label(info.total_payload_size)), ('Tail padding', bytes_label(info.tail_padding_size))))
                        return
                    root = info.roots[index]
                    key_values((
                        ('HashID', hash_label(root.root_hash_id)), ('Group ID', root.group_id),
                        ('Build date', format_ace_date_rev(root.date_raw)),
                        ('Seed', root.seed), ('Containers', root.total_container_count),
                        ('CPU', bytes_label(root.cpu_memory_size)), ('GPU', bytes_label(root.gpu_memory_size)),
                        ('Shared', bytes_label(root.shared_memory_size)), ('Data offset', hex(root.data_offset)),
                    ))
                    if root.ranges:
                        rows = [
                            dict(index=record.index, memory=format_memory_type(record.memory_type),
                                 alignment=record.alignment, original=record.original_size, current=record.current_size)
                            for record in root.ranges
                        ]
                        ui.table(
                            columns=columns(('index', '#'), ('memory', 'Memory'), ('alignment', 'Align'), ('original', 'Original'), ('current', 'Built')),
                            rows=rows, row_key='index', pagination=10,
                        ).classes('w-full')

            with ui.column().classes('panel min-w-0 gap-3'):
                ui.label('Root preview').classes('panel-title')
                table = EntryTable(
                    (('hash', 'HashID'), ('group', 'Group'), ('date', 'Build date'), ('files', 'Files'),
                     ('memory', 'Memory'), ('state', 'State')), select_root,
                )
                table.replace([
                    dict(id=index, hash=hash_label(root.root_hash_id), group=root.group_id, files=root.total_file_count,
                         date=format_ace_date_rev(root.date_raw), memory=bytes_label(root.memory_size),
                         state='Deleted' if root.is_deleted else 'Active')
                    for index, root in enumerate(info.roots)
                ])
            with ui.column().classes('panel min-w-0'):
                ui.label('Memory ranges').classes('panel-title')
                details = ui.column().classes('w-full')
            select_root(None)

    def render_tss(self) -> None:
        metrics((
            ('Packages', f'{len(self.info):,}'), ('Roots', f'{sum(info.pac_info.root_count for info in self.info):,}'),
            ('Output estimate', bytes_label(sum(info.output_size for info in self.info))),
        ))

        def select_package(index: int | None) -> None:
            details.clear()
            if index is not None:
                with details:
                    self.render_pac(self.info[index].pac_info)
                    self.render_warnings(self.info[index].warnings)

        with ui.column().classes('panel w-full'):
            ui.label('Package preview').classes('panel-title')
            table = EntryTable((('name', 'Package'), ('roots', 'Roots'), ('wrapper', 'Wrapper'), ('size', 'Output estimate')), select_package)
            table.replace([
                dict(id=index, name=info.tss_name, roots=info.pac_info.root_count,
                     wrapper=bytes_label(info.wrapper_size), size=bytes_label(info.output_size))
                for index, info in enumerate(self.info)
            ], 0 if self.info else None)
        details = ui.column().classes('w-full')
        select_package(0 if self.info else None)

    @staticmethod
    def render_warnings(warnings) -> None:
        if warnings:
            with ui.expansion(f'Pack warnings ({len(warnings):,})', icon='warning', value=True).classes('panel w-full'):
                table = EntryTable((('root', 'Root'), ('path', 'Path'), ('message', 'Warning')), lambda _: None)
                table.replace([
                    dict(id=index, root=warning.root_name, path=warning.relative_path, message=warning.message)
                    for index, warning in enumerate(warnings)
                ])

    async def pack(self) -> None:
        source = self.source
        if source is None:
            return
        try:
            target = local_path(self.output_field.value)
            reference_value = self.reference_value()
            reference_dir = local_path(reference_value) if reference_value else None
        except ValueError as error:
            show_error('Pack output', str(error))
            return
        if self.format == 'TSS':
            outputs = [suggest_tss_output_path(package, target) for package in source.packages]
        else:
            outputs = [target]
        if self.format == 'FHM' and target.resolve().is_relative_to(source.path.resolve()):
            show_error('Pack output', 'Choose an output file outside the source folder.')
            return
        existing = [str(path) for path in outputs if path.exists()]
        if existing and not await confirm('Overwrite existing files?', '\n'.join(existing[:10]), 'Overwrite'):
            return
        if source is not self.source or reference_value != self.reference_value():
            return
        paths = await self.tasks.run(
            f'Packing {self.format}',
            lambda report: pack_archive(self.format, source, target, report, overwrite=bool(existing), reference_dir=reference_dir),
        )
        if paths is not None:
            self.status.set_text(f'Packed {paths[0]}' if len(paths) == 1 else f'Packed {len(paths):,} files in {target}')
            ui.notify(f'Packed {len(paths):,} {self.format} file(s).', type='positive')
