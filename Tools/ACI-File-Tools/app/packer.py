from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from nicegui import ui

from app.archive_workspace import hash_label
from app.fhm_builder import flatten_built_items, pack_directory_to_fhm, preview_directory_fhm_info, scan_directory_as_fhm_source
from app.localization import CONFIG_DIR, read_json, write_json
from app.pack_dates import load_pack_dates
from app.pac_builder import pack_directory_to_pac
from app.pac_parser import format_ace_date_rev, format_memory_type
from app.rpcs3_slot15 import SLOT_15_PATCH, slot_15_patch_path
from app.tss_builder import TSSPackSource, load_tss_pack_source, pack_directory_to_tss, preview_tss_pack_info
from app.tss_diff import prepare_compact_tss
from app.ui_common import OUTPUT_DIR, EntryTable, Tasks, bytes_label, columns, confirm, key_values, local_path, metrics, path_field, show_error


PACKER_CONFIG = CONFIG_DIR / 'pac_tss_packer_config.json'


@dataclass(frozen=True)
class PackerConfig:
    source_folder: str = ''
    output_path: str = ''
    unpacked_reference_folder: str = ''
    pac_reference_folder: str = ''
    tss_reference_folder: str = ''
    compact_diff: bool = False
    rpcs3_patch: bool = False

    @classmethod
    def load(cls, path: Path) -> PackerConfig:
        payload = read_json(path)
        if not isinstance(payload, dict):
            raise ValueError('Packer configuration must be a JSON object.')
        values = {}
        for field in fields(cls):
            default = field.default
            value = payload.get(field.name, default)
            if not isinstance(value, type(default)):
                raise ValueError(f'{field.name} must be a {type(default).__name__}.')
            values[field.name] = value
        return cls(**values)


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
    rpcs3_patch: bool = False, overwrite_patch: bool = False, compact_diff: bool = False,
    unpacked_reference: Path | None = None,
) -> Path:
    if rpcs3_patch and format_name != 'TSS':
        raise ValueError('The RPCS3 startup patch requires a TSS output.')
    if compact_diff and format_name != 'TSS':
        raise ValueError('The compact diff requires a TSS output.')
    patch_path = slot_15_patch_path(target) if rpcs3_patch else None
    if format_name in ('PAC', 'TSS') and (unpacked_reference is not None or compact_diff):
        if not isinstance(source, TSSPackSource) or unpacked_reference is not None:
            folder = source if isinstance(source, (str, Path)) else source.source_dir
            reference = unpacked_reference or getattr(source, 'reference_dir', None)
            source = load_tss_pack_source(folder, reference_dir=reference, progress_callback=report)
    if compact_diff:
        source, dates = prepare_compact_tss(source, reference_dirs, report)
    else:
        dates = load_pack_dates(reference_dirs, report) if format_name in ('PAC', 'TSS') else None
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.aci-pack-', dir=target.parent) as staging:
        work = Path(staging)
        staged_file = work / target.name
        if format_name == 'TSS':
            tss_source = source
            if patch_path is not None:
                if isinstance(tss_source, (str, Path)):
                    tss_source = load_tss_pack_source(tss_source)
                tss_source = replace(tss_source, wrapper_bytes=b'')
            pack_directory_to_tss(tss_source, staged_file, report, dates=dates)
        elif format_name == 'PAC':
            archive = source.archive_source if isinstance(source, TSSPackSource) else source
            pack_directory_to_pac(archive, staged_file, report, dates=dates)
        else:
            pack_directory_to_fhm(source, staged_file)

        outputs = [(target, overwrite)]
        if patch_path is not None:
            outputs.append((patch_path, overwrite_patch))
        for path, may_overwrite in outputs:
            if path.is_dir():
                raise IsADirectoryError(f'Output path is a directory: {path}')
            if path.exists() and not may_overwrite:
                raise FileExistsError(f'Output file already exists: {path}')

        if patch_path is None:
            staged_file.replace(target)
        else:
            staged_patch = work / patch_path.name
            staged_patch.write_text(SLOT_15_PATCH, encoding='utf-8')
            previous_patch = work / 'previous-rpcs3.yml'
            if patch_path.exists():
                patch_path.replace(previous_patch)
            patch_published = False
            try:
                staged_patch.replace(patch_path)
                patch_published = True
                staged_file.replace(target)
            except OSError:
                if previous_patch.exists():
                    previous_patch.replace(patch_path)
                elif patch_published:
                    patch_path.unlink()
                raise
    return target


class PackerPage:
    def __init__(self, tasks: Tasks, *, standalone: bool = False) -> None:
        self.standalone = standalone
        self.tasks = tasks
        self.source = None
        self.info = None
        self.default_target: Path | None = None
        self.reference_fields: list[ui.input] = []
        self.unpacked_reference: ui.input | None = None
        self.rpcs3_patch: ui.checkbox | None = None
        self.compact_diff: ui.checkbox | None = None
        settings = PackerConfig()
        status = 'Choose a source folder and load its preview.'
        if not standalone:
            try:
                settings = PackerConfig.load(PACKER_CONFIG)
                status = 'Loaded packer configuration. Preview the source before packing.'
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as error:
                status = f'Could not load {PACKER_CONFIG.name} · {error}'
        with ui.column().classes('panel w-full gap-3'):
            with ui.element('div').classes('form-grid'):
                self.source_field = path_field('Source folder', mode='folder')
                if standalone:
                    self.output_field = path_field('Output FHM', mode='save', suffix='.fhm', start=OUTPUT_DIR)
                else:
                    self.source_field.set_value(settings.source_folder)
                    self.output_field = path_field('Output path', mode='save', start=OUTPUT_DIR)
                    self.output_field.set_value(settings.output_path)
                    self.output_field.props('placeholder="File path for PAC or TSS"')
                    self.unpacked_reference = path_field('Unpacked reference folder (required)', mode='folder', start=OUTPUT_DIR)
                    self.unpacked_reference.set_value(settings.unpacked_reference_folder)
                    self.unpacked_reference.on('keydown.enter', self.preview)
                    self.unpacked_reference.on_value_change(self.invalidate_preview)
                    for name, value in (('PAC', settings.pac_reference_folder), ('TSS', settings.tss_reference_folder)):
                        field = path_field(f'{name} reference folder (optional)', mode='folder')
                        field.set_value(value)
                        field.on('keydown.enter', self.preview)
                        field.on_value_change(self.invalidate_preview)
                        self.reference_fields.append(field)
            if not standalone:
                self.compact_diff = ui.checkbox(
                    'Compact TSS diff', value=settings.compact_diff,
                    on_change=self.invalidate_preview,
                )
                self.rpcs3_patch = ui.checkbox(
                    'Preload slot 15 before startup resources (RPCS3 patch, NPUB31347 02.11)', value=settings.rpcs3_patch,
                )
                self.update_patch_option()
                self.output_field.on_value_change(self.update_patch_option)
            with ui.row().classes('w-full items-center gap-3'):
                ui.button('Preview', icon='manage_search', on_click=self.preview).props('outline')
                self.pack_buttons = {
                    name: ui.button(f'Pack {name}', icon='inventory_2', on_click=partial(self.pack, name)).props('unelevated')
                    for name in (('FHM',) if standalone else ('PAC', 'TSS'))
                }
                if not standalone:
                    ui.button('Save config', icon='save', on_click=self.save_config).props('flat')
                self.update_pack_buttons()
                self.status = ui.label(status).classes('muted break-all')
            self.source_field.on('keydown.enter', self.preview)
            self.source_field.on_value_change(self.change_source)
        self.summary = ui.column().classes('w-full gap-3')
        self.render_preview()

    async def save_config(self) -> None:
        assert self.compact_diff is not None and self.rpcs3_patch is not None
        pac_reference, tss_reference = self.reference_values()
        settings = PackerConfig(
            source_folder=(self.source_field.value or '').strip(),
            output_path=(self.output_field.value or '').strip(),
            unpacked_reference_folder=self.unpacked_reference_value(),
            pac_reference_folder=pac_reference,
            tss_reference_folder=tss_reference,
            compact_diff=self.compact_diff.value,
            rpcs3_patch=self.rpcs3_patch.value,
        )

        def save(_):
            write_json(PACKER_CONFIG, asdict(settings))
            return PACKER_CONFIG

        if await self.tasks.run('Saving packer configuration', save) is not None:
            ui.notify(f'Saved {PACKER_CONFIG.name}.', type='positive')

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
        compact_diff = self.compact_diff is not None and self.compact_diff.value
        for name, button in self.pack_buttons.items():
            button.set_enabled(self.source is not None and (name != 'PAC' or not compact_diff))

    def update_patch_option(self) -> None:
        assert self.rpcs3_patch is not None
        try:
            slot_15_patch_path(archive_output_path(self.output_field.value, 'TSS'))
        except ValueError:
            visible = False
        else:
            visible = True
        self.rpcs3_patch.set_visibility(visible)
        if not visible:
            self.rpcs3_patch.set_value(False)

    def reference_values(self) -> tuple[str, ...]:
        return tuple((field.value or '').strip() for field in self.reference_fields)

    def unpacked_reference_value(self) -> str:
        return (self.unpacked_reference.value or '').strip() if self.unpacked_reference is not None else ''

    async def preview(self) -> None:
        source_value = self.source_field.value
        reference_values = self.reference_values()
        unpacked_value = self.unpacked_reference_value()
        compact_diff = self.compact_diff is not None and self.compact_diff.value
        try:
            path = local_path(source_value)
            if not self.standalone and not unpacked_value:
                raise ValueError('Choose an unpacked reference folder.')
            unpacked_reference = local_path(unpacked_value) if unpacked_value else None
            reference_dirs = tuple(local_path(value) for value in reference_values if value)
        except ValueError as error:
            show_error('Load packer source', str(error))
            return
        self.invalidate_preview()

        def read(report):
            if self.standalone:
                source = scan_directory_as_fhm_source(path)
                return source, preview_directory_fhm_info(source)
            source = load_tss_pack_source(path, reference_dir=unpacked_reference, progress_callback=report)
            if compact_diff:
                compact, dates = prepare_compact_tss(source, reference_dirs, report)
                return source, preview_tss_pack_info(compact, dates=dates)
            dates = load_pack_dates(reference_dirs, report)
            return source, preview_tss_pack_info(source, dates=dates)

        result = await self.tasks.run('Previewing FHM' if self.standalone else 'Previewing PAC and TSS', read)
        if (result is None or source_value != self.source_field.value or reference_values != self.reference_values()
                or unpacked_value != self.unpacked_reference_value()):
            return
        if self.compact_diff is not None and compact_diff != self.compact_diff.value:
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
        status = f'Loaded {path}'
        if compact_diff:
            status += f' · {self.info.pac_info.root_count:,} of {len(self.source.archive_source.roots):,} FHM roots selected'
        self.status.set_text(status)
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
                        ui.label('The source can contain only changed files. Missing items and metadata come from the unpacked reference.').classes('muted')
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
        unpacked_value = self.unpacked_reference_value()
        write_patch = format_name == 'TSS' and self.rpcs3_patch is not None and self.rpcs3_patch.value
        compact_diff = self.compact_diff is not None and self.compact_diff.value
        try:
            target = local_path(output_value) if self.standalone else archive_output_path(output_value, format_name)
            unpacked_reference = None if self.standalone else local_path(unpacked_value)
            reference_dirs = tuple(local_path(value) for value in reference_values if value)
            patch_path = slot_15_patch_path(target) if write_patch else None
        except ValueError as error:
            show_error('Pack output', str(error))
            return
        outputs = (target, patch_path) if patch_path is not None else (target,)
        for path in outputs:
            if path.is_dir():
                show_error('Pack output', f'The output file path is a directory ({path}).')
                return
        if format_name == 'FHM' and target.resolve().is_relative_to(source.path.resolve()):
            show_error('Pack output', 'Choose an output file outside the source folder.')
            return
        existing = {path for path in outputs if path.exists()}
        if existing and not await confirm('Overwrite existing output?', '\n'.join(map(str, sorted(existing))), 'Overwrite'):
            return
        if (source is not self.source or output_value != self.output_field.value or reference_values != self.reference_values()
                or unpacked_value != self.unpacked_reference_value()):
            return
        if format_name == 'TSS' and self.rpcs3_patch is not None and write_patch != self.rpcs3_patch.value:
            return
        if self.compact_diff is not None and compact_diff != self.compact_diff.value:
            return
        pack_source = source if self.standalone else source.source_dir
        path = await self.tasks.run(
            f'Packing {format_name}',
            lambda report: pack_archive(
                format_name, pack_source, target, report, overwrite=target in existing, reference_dirs=reference_dirs,
                rpcs3_patch=write_patch, overwrite_patch=patch_path in existing, compact_diff=compact_diff,
                unpacked_reference=unpacked_reference,
            ),
        )
        if path is not None:
            self.status.set_text(f'Packed {path}' + (f' · Patch {patch_path}' if patch_path is not None else ''))
            ui.notify(f'Packed {path.name}.', type='positive')
