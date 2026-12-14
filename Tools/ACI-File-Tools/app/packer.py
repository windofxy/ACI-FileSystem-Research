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
from app.tss_builder import load_tss_batch_source, pack_directory_to_tss_batch, preview_tss_batch_info, suggest_tss_output_path
from app.ui_common import OUTPUT_DIR, EntryTable, Tasks, bytes_label, columns, confirm, key_values, local_path, metrics, path_field, pick_path, show_error


def pack_archive(
    format_name: str, source, target: Path, report, *, overwrite: bool, reference_dirs: tuple[Path, ...] = (),
) -> list[Path]:
    dates = load_pack_dates(reference_dirs, report) if format_name in ('PAC', 'TSS') else None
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
                    with ui.row().classes('w-full items-center no-wrap gap-1'):
                        self.output_field = path_field('Output path', mode='save', suffix='.pac', start=OUTPUT_DIR)
                        self.output_field.props('placeholder="PAC file or output folder"')
                        ui.button(icon='drive_file_move', on_click=self.choose_output_folder).props(
                            'flat round aria-label="Browse output folder"',
                        ).tooltip('Browse output folder')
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
        for name, button in self.pack_buttons.items():
            button.set_enabled(self.source is not None and (name != 'PAC' or self.source.mode == 'single'))

    async def choose_output_folder(self) -> None:
        path = await pick_path(self.output_field.value, mode='folder', start=OUTPUT_DIR)
        if path is not None:
            self.output_field.set_value(str(path))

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
            source = load_tss_batch_source(path)
            dates = load_pack_dates(reference_dirs, report)
            return source, preview_tss_batch_info(source, dates=dates)

        result = await self.tasks.run('Previewing FHM' if self.standalone else 'Previewing PAC and TSS', read)
        if result is None or source_value != self.source_field.value or reference_values != self.reference_values():
            return
        self.source, self.info = result
        if self.standalone:
            self.default_target = path.with_suffix('.fhm')
        elif self.source.mode == 'batch':
            self.default_target = path.parent
        elif self.source.packages[0].archive_source.mode == 'root_directory':
            self.default_target = path / f'{path.name}.pac'
        else:
            self.default_target = path.with_suffix('.pac')
        if not self.output_field.value:
            self.output_field.set_value(str(self.default_target))
        self.update_pack_buttons()
        self.status.set_text(f'Loaded {len(self.info):,} TSS packages' if not self.standalone and self.source.mode == 'batch' else f'Loaded {path}')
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
                        ui.label('Use a folder exported by the Explorer, including its metadata JSON files.').classes('muted')
            elif self.standalone:
                self.render_fhm()
            elif self.source.mode == 'single':
                info = self.info[0]
                self.render_pac(info.pac_info)
                self.render_warnings(info.warnings)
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

    async def pack(self, format_name: str) -> None:
        source = self.source
        if source is None or (format_name == 'PAC' and source.mode != 'single'):
            return
        output_value = self.output_field.value
        reference_values = self.reference_values()
        pack_source = source
        try:
            target = local_path(output_value)
            reference_dirs = tuple(local_path(value) for value in reference_values if value)
            if not self.standalone:
                pac_file = target.suffix.casefold() == '.pac' and not target.is_dir()
                if target.is_file() and not pac_file:
                    raise ValueError('Enter an output folder or a PAC file path.')
                if format_name == 'PAC':
                    pack_source = source.packages[0].archive_source
                    if not pac_file:
                        target = target / f'{source.source_dir.name}.pac'
                elif pac_file:
                    target = target.parent
        except ValueError as error:
            show_error('Pack output', str(error))
            return
        if format_name == 'TSS':
            outputs = [suggest_tss_output_path(package, target) for package in source.packages]
        else:
            outputs = [target]
        if format_name == 'FHM' and target.resolve().is_relative_to(source.path.resolve()):
            show_error('Pack output', 'Choose an output file outside the source folder.')
            return
        existing = [str(path) for path in outputs if path.exists()]
        if existing and not await confirm('Overwrite existing files?', '\n'.join(existing[:10]), 'Overwrite'):
            return
        if source is not self.source or output_value != self.output_field.value or reference_values != self.reference_values():
            return
        paths = await self.tasks.run(
            f'Packing {format_name}',
            lambda report: pack_archive(format_name, pack_source, target, report, overwrite=bool(existing), reference_dirs=reference_dirs),
        )
        if paths is not None:
            self.status.set_text(f'Packed {paths[0]}' if len(paths) == 1 else f'Packed {len(paths):,} files in {target}')
            ui.notify(f'Packed {len(paths):,} {format_name} file(s).', type='positive')
