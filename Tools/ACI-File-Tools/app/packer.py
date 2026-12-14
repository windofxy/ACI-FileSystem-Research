from __future__ import annotations

from dataclasses import fields
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from nicegui import ui

from app.archive_workspace import hash_label
from app.fhm_builder import flatten_built_items, pack_directory_to_fhm, preview_directory_fhm_info, scan_directory_as_fhm_source
from app.pack_dates import load_pack_dates
from app.pac_builder import pack_directory_to_pac
from app.pac_parser import format_ace_date_rev, format_memory_type
from app.tss_builder import load_tss_pack_source, pack_directory_to_tss, preview_tss_pack_info
from app.ui_common import OUTPUT_DIR, EntryTable, Tasks, bytes_label, columns, confirm, key_values, local_path, metrics, path_field, show_error


def archive_output_path(value: str, format_name: str) -> Path:
    target = local_path(value)
    if target.is_dir() or value.strip().strip('"').endswith(('/', '\\')):
        raise ValueError('Enter the output file path including its file name.')
    suffix = f'.{format_name.lower()}'
    if target.suffix.casefold() == suffix:
        return target
    if target.suffix.casefold() in ('.pac', '.tss'):
        return target.with_suffix(suffix)
    return target.with_name(f'{target.name}{suffix}')


def pack_archive(
    format_name: str, source, target: Path, report, *, overwrite: bool, reference_dirs: tuple[Path, ...] = (),
) -> Path:
    dates = load_pack_dates(reference_dirs, report) if format_name in ('PAC', 'TSS') else None
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.aci-pack-', dir=target.parent) as staging:
        staged_file = Path(staging) / target.name
        if format_name == 'TSS':
            pack_directory_to_tss(source, staged_file, report, dates=dates)
        elif format_name == 'PAC':
            pack_directory_to_pac(source, staged_file, report, dates=dates)
        else:
            pack_directory_to_fhm(source, staged_file)

        if target.is_dir():
            raise IsADirectoryError(f'Output path is a directory: {target}')
        if target.exists() and not overwrite:
            raise FileExistsError(f'Output file already exists: {target}')
        staged_file.replace(target)
    return target


class PackerPage:
    def __init__(self, tasks: Tasks, *, standalone: bool = False) -> None:
        self.standalone = standalone
        self.tasks = tasks
        self.source = None
        self.info = None
        self.default_target: Path | None = None
        self.reference_fields: list[ui.input] = []
        with ui.column().classes('panel w-full gap-3'):
            with ui.element('div').classes('form-grid'):
                self.source_field = path_field('Source folder', mode='folder')
                if standalone:
                    self.output_field = path_field('Output FHM', mode='save', suffix='.fhm', start=OUTPUT_DIR)
                else:
                    self.output_field = path_field('Output path', mode='save', start=OUTPUT_DIR)
                    self.output_field.props('placeholder="File path for PAC or TSS"')
                    for name in ('PAC', 'TSS'):
                        field = path_field(f'{name} reference folder (optional)', mode='folder')
                        field.on('keydown.enter', self.preview)
                        field.on_value_change(self.invalidate_preview)
                        self.reference_fields.append(field)
            with ui.row().classes('w-full items-center gap-3'):
                ui.button('Preview', icon='manage_search', on_click=self.preview).props('outline')
                self.pack_buttons = {
                    name: ui.button(f'Pack {name}', icon='inventory_2', on_click=partial(self.pack, name)).props('unelevated')
                    for name in (('FHM',) if standalone else ('PAC', 'TSS'))
                }
                self.update_pack_buttons()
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
        self.update_pack_buttons()
        self.status.set_text('Load the source preview before packing.')
        self.render_preview()

    def update_pack_buttons(self) -> None:
        for button in self.pack_buttons.values():
            button.set_enabled(self.source is not None)

    def reference_values(self) -> tuple[str, ...]:
        return tuple((field.value or '').strip() for field in self.reference_fields)

    async def preview(self) -> None:
        source_value = self.source_field.value
        reference_values = self.reference_values()
        try:
            path = local_path(source_value)
            reference_dirs = tuple(local_path(value) for value in reference_values if value)
        except ValueError as error:
            show_error('Load packer source', str(error))
            return
        self.invalidate_preview()

        def read(report):
            if self.standalone:
                source = scan_directory_as_fhm_source(path)
                return source, preview_directory_fhm_info(source)
            source = load_tss_pack_source(path)
            dates = load_pack_dates(reference_dirs, report)
            return source, preview_tss_pack_info(source, dates=dates)

        result = await self.tasks.run('Previewing FHM' if self.standalone else 'Previewing PAC and TSS', read)
        if result is None or source_value != self.source_field.value or reference_values != self.reference_values():
            return
        self.source, self.info = result
        if self.standalone:
            self.default_target = path.with_suffix('.fhm')
        elif self.source.archive_source.mode == 'root_directory':
            self.default_target = path / f'{path.name}.pac'
        else:
            self.default_target = path.with_suffix('.pac')
        if not self.output_field.value:
            self.output_field.set_value(str(self.default_target))
        self.update_pack_buttons()
        self.status.set_text(f'Loaded {path}')
        self.render_preview()

    def render_preview(self) -> None:
        self.summary.clear()
        with self.summary:
            if self.info is None:
                with ui.column().classes('panel w-full'):
                    ui.label('Build preview').classes('panel-title')
                    if self.standalone:
                        ui.label('Files become Normal items. Subfolders become Child FHM containers.').classes('muted')
                    else:
                        ui.label('Use one archive folder exported by the Explorer with its metadata JSON files.').classes('muted')
            elif self.standalone:
                self.render_fhm()
            else:
                self.render_pac(self.info.pac_info)
                self.render_warnings(self.info.warnings)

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

    @staticmethod
    def render_warnings(warnings) -> None:
        if warnings:
            with ui.expansion(f'Pack warnings ({len(warnings):,})', icon='warning', value=True).classes('panel w-full'):
                table = EntryTable((('root', 'Root'), ('path', 'Path'), ('message', 'Warning')), lambda _: None)
                table.replace([
                    dict(id=index, root=warning.root_name, path=warning.relative_path, message=warning.message)
                    for index, warning in enumerate(warnings)
                ])

    async def pack(self, format_name: str) -> None:
        source = self.source
        if source is None:
            return
        output_value = self.output_field.value
        reference_values = self.reference_values()
        try:
            target = local_path(output_value) if self.standalone else archive_output_path(output_value, format_name)
            reference_dirs = tuple(local_path(value) for value in reference_values if value)
        except ValueError as error:
            show_error('Pack output', str(error))
            return
        if target.is_dir():
            show_error('Pack output', 'Enter the output file path including its file name.')
            return
        if format_name == 'FHM' and target.resolve().is_relative_to(source.path.resolve()):
            show_error('Pack output', 'Choose an output file outside the source folder.')
            return
        existing = target.exists()
        if existing and not await confirm('Overwrite existing file?', str(target), 'Overwrite'):
            return
        if source is not self.source or output_value != self.output_field.value or reference_values != self.reference_values():
            return
        pack_source = source.archive_source if format_name == 'PAC' else source
        path = await self.tasks.run(
            f'Packing {format_name}',
            lambda report: pack_archive(format_name, pack_source, target, report, overwrite=existing, reference_dirs=reference_dirs),
        )
        if path is not None:
            self.status.set_text(f'Packed {path}')
            ui.notify(f'Packed {path.name}.', type='positive')
