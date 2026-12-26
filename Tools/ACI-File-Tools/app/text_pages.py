from __future__ import annotations

from dataclasses import fields
import os
from pathlib import Path

from nicegui import ui

from app.aci_text_tools.ace_table_builder import export_edited_ace_table, summarize_ace_table_builder_support, validate_ace_table_edits
from app.aci_text_tools.ace_table_parser import (
    ace_table_display_mode_labels, export_ace_table_json, format_ace_table_cell_display, parse_ace_table,
    parse_ace_table_bytes,
)
from app.aci_text_tools.ace_text_builder import (
    build_ace_text_from_json, build_ace_text_from_paratranz_json,
    build_applied_paratranz_translation_charset_code_units, build_default_paratranz_translation_charset_path,
    export_utf16be_charset_code_units,
)
from app.aci_text_tools.ace_text_parser import (
    ENCODED_ACT_TEXT_LABEL,
    build_ace_text_export_entries, export_ace_text_json, export_ace_text_paratranz_json,
    export_ace_text_total_json, export_ace_text_total_paratranz_json, is_encoded_act_text, parse_ace_text,
)
from app.localization import choose_output, read_json, write_file, write_json
from app.pac_parser import list_resource_type_infos
from app.ui_common import INPUT_DIR, OUTPUT_DIR, EntryTable, Tasks, columns, confirm, key_values, local_path, path_field, pick_path, show_error


_OTHER_FHM_EXTENSIONS = ({info.extension for info in list_resource_type_infos()} | {'.file'}) - {'.act'}
_ITEM_METADATA_SUFFIX = '.metadata.json'
_PARATRANZ_LANGUAGES = frozenset({'US', 'JP'})


def is_act_file(path: Path) -> bool:
    try:
        with path.open('rb', buffering=0) as stream:
            return stream.read(4) == b'ACT\x00'
    except OSError:
        return False


def _existing_paratranz_progress(path: Path) -> tuple[dict[str, str], dict[str, object]]:
    try:
        rows = read_json(path)
    except FileNotFoundError:
        return {}, {}
    if not isinstance(rows, list):
        raise ValueError('Existing ParaTranz JSON must be an array of entries.')

    translations = {}
    stages = {}
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not isinstance(key := row.get('key'), str) or not key:
            raise ValueError(f'Existing ParaTranz entry {index} is missing a string key.')
        translation = row.get('translation', '')
        if not isinstance(translation, str):
            raise ValueError(f'Existing ParaTranz entry {key!r} has a non-string translation.')
        if translation and translations.setdefault(key, translation) != translation:
            raise ValueError(f'Existing ParaTranz key {key!r} has conflicting translations.')
        if 'stage' in row and stages.setdefault(key, row['stage']) != row['stage']:
            raise ValueError(f'Existing ParaTranz key {key!r} has conflicting stages.')
    return translations, stages


def export_text_batch(source: Path, target: Path, paratranz: bool, report) -> tuple[int, list[str]]:
    paths = []
    for index, (folder, _, names) in enumerate(os.walk(source)):
        if index % 256 == 0:
            report(0, 0, f'Finding ACEText files · {Path(folder).relative_to(source)}')
        folded_names = {name.casefold() for name in names}
        for name in names:
            folded = name.casefold()
            if folded.endswith(_ITEM_METADATA_SUFFIX):
                continue
            stem, extension = os.path.splitext(folded)
            # FHM exports assign extensions from the payload magic. Loose files still need probing.
            if extension in _OTHER_FHM_EXTENSIONS and stem.isdecimal() and stem + _ITEM_METADATA_SUFFIX in folded_names:
                continue
            path = Path(folder, name)
            if is_act_file(path):
                paths.append(path)
    paths.sort(key=lambda path: tuple(part.casefold() for part in path.relative_to(source).parts))
    if not paths:
        raise ValueError(f'No ACEText files found in {source}.')
    export = export_ace_text_paratranz_json if paratranz else export_ace_text_json
    export_total = export_ace_text_total_paratranz_json if paratranz else export_ace_text_total_json
    suffix = '.paratranz.json' if paratranz else '.json'
    total = target / ('Total' + suffix)
    options = {}
    if paratranz:
        try:
            translations, stages = _existing_paratranz_progress(total)
        except (OSError, ValueError) as error:
            raise ValueError(f'Cannot read translation progress from {total}: {error}') from error
        options.update(translations=translations, stages=stages)

    def export_file(output, writer, data):
        write_file(output, lambda staged: writer(data, staged, **options))

    failures = []
    entries = []
    written = set()
    for number, path in enumerate(paths, 1):
        relative = path.relative_to(source)
        report(number - 1, len(paths), str(relative))
        output = target / ('_'.join(relative.parts) + suffix)
        try:
            if output.name.casefold() in written or output.resolve() == path.resolve():
                raise ValueError(f'Conflicting export path: {output}')
            container = parse_ace_text(path, code_unit_languages=_PARATRANZ_LANGUAGES if paratranz else None)
            export_file(output, export, container)
            written.add(output.name.casefold())
            entries.extend(build_ace_text_export_entries(container))
        except (OSError, ValueError) as error:
            failures.append(f'{relative} · {error}')
    if written:
        report(len(paths), len(paths), f'Writing {total.name}')
        if paratranz and failures and total.exists():
            failures.append(f'{total.name} · Kept the existing file because the batch was incomplete.')
        else:
            try:
                export_file(total, export_total, entries)
            except (OSError, ValueError) as error:
                failures.append(f'{total.name} · {error}')
    return len(written), failures


class ACETextPage:
    def __init__(self, tasks: Tasks) -> None:
        self.tasks = tasks
        self.container = None
        with ui.column().classes('panel w-full gap-3'):
            self.path = path_field('ACEText file', mode='file', suffix='.act')
            self.path.on('keydown.enter', self.load)
            with ui.row().classes('items-center gap-2'):
                ui.button('Load ACT', icon='folder_open', on_click=self.load).props('unelevated')
                ui.button('Export JSON', on_click=lambda: self.export(False)).props('outline')
                ui.button('Export ParaTranz', on_click=lambda: self.export(True)).props('outline')
                ui.button('Import JSON → ACT', on_click=lambda: self.rebuild(False)).props('outline')
                ui.button('Import ParaTranz → ACT', on_click=lambda: self.rebuild(True)).props('outline')
                with ui.button('Batch export', icon='expand_more').props('flat'):
                    with ui.menu():
                        ui.menu_item('JSON', lambda: self.batch(False))
                        ui.menu_item('ParaTranz JSON', lambda: self.batch(True))
            self.status = ui.label('Choose an ACEText file.').classes('muted break-all')

        with ui.element('div').classes('inspection-layout'):
            with ui.column().classes('panel min-w-0'):
                self.query = ui.input('Search labels, hashes or text', on_change=self.render).props('outlined dense debounce=180').classes('w-full')
                self.table = EntryTable((('hash', 'HashID'), ('label', 'Label'), ('index', 'Text index')), self.select)
            with ui.column().classes('panel inspector min-w-0'):
                ui.label('Localized text').classes('panel-title')
                self.details = ui.column().classes('w-full gap-3')
        self.select(None)

    async def load(self) -> None:
        try:
            path = local_path(self.path.value)
        except ValueError as error:
            show_error('Open ACEText', str(error))
            return
        container = await self.tasks.run('Opening ACEText', lambda _: parse_ace_text(path))
        if container is not None:
            self.container = container
            self.query.set_value('')
            self.status.set_text(f'{path} · {len(container.entries):,} entries · {len(container.languages)} languages')
            self.render()

    def render(self) -> None:
        if self.container is None:
            return
        query = self.query.value.strip().casefold()
        rows = [
            dict(id=index, hash=f'0x{entry.hash_value:08X}', label=entry.best_label, index=entry.text_index)
            for index, entry in enumerate(self.container.entries)
            if not query or any(query in value.casefold() for value in (
                entry.hash_label, entry.text_label, f'0x{entry.hash_value:08X}',
                *(ENCODED_ACT_TEXT_LABEL if is_encoded_act_text(entry.value_code_units[language]) else value
                  for language, value in entry.values.items()),
            ))
        ]
        selected = rows[0]['id'] if rows else None
        self.table.replace(rows, selected)
        self.select(selected)

    def select(self, index: int | None) -> None:
        self.details.clear()
        with self.details:
            if self.container is None:
                ui.label('Load an ACT file to inspect its languages.').classes('muted')
                return
            header = self.container.header
            with ui.expansion('ACT header').classes('w-full'):
                key_values(
                    (field.name.replace('_', ' ').capitalize(), hex(value) if 'offset' in field.name else value)
                    for field in fields(header)
                    if (value := getattr(header, field.name)) is not None
                )
            if index is None:
                return
            entry = self.container.entries[index]
            key_values((
                ('HashID', f'0x{entry.hash_value:08X}'), ('Hash label', entry.hash_label),
                ('Text label', entry.text_label), ('Text index', entry.text_index),
                ('Text offsets', ', '.join(hex(offset) for offset in entry.text_offsets)),
            ))
            for language, value in entry.values.items():
                with ui.element('div').classes('text-value'):
                    ui.label(language).classes('text-primary')
                    if is_encoded_act_text(entry.value_code_units[language]):
                        value = ENCODED_ACT_TEXT_LABEL
                    ui.label(value).classes('whitespace-pre-wrap break-words')

    async def export(self, paratranz: bool) -> None:
        container = self.container
        if container is None:
            show_error('Export ACEText', 'Load an ACT file first.')
            return
        source = Path(container.source_file)
        suffix = '.paratranz.json' if paratranz else '.json'
        path = await choose_output(source.stem + suffix, source=source, suffix='.json')
        if path is not None:
            export = export_ace_text_paratranz_json if paratranz else export_ace_text_json
            result = await self.tasks.run('Exporting ACEText', lambda _: write_file(path, lambda staged: export(container, staged)))
            if result is not None:
                self.status.set_text(f'Exported {path}')

    async def rebuild(self, paratranz: bool) -> None:
        container = self.container
        if container is None:
            show_error('Rebuild ACT', 'Load an ACT template first.')
            return
        json_path = await pick_path(None, mode='file', suffix='.json')
        if json_path is None:
            return
        source = Path(container.source_file)
        language = None
        fallback = None
        charset_path = None
        if paratranz:
            languages = [item.name for item in container.languages]
            if not languages:
                show_error('Rebuild ACT', 'The template has no languages.')
                return
            with ui.dialog() as dialog, ui.card().classes('operation-card'):
                ui.label('ParaTranz import').classes('panel-title')
                target_field = ui.select(
                    languages, value='JP' if 'JP' in languages else languages[0], label='Target language',
                ).props('outlined dense').classes('w-full')
                fallback_field = ui.select(
                    {'': 'None', **{name: name for name in languages}}, value='', label='Fallback language',
                ).props('outlined dense').classes('w-full')
                with ui.row().classes('self-end'):
                    ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
                    ui.button('Continue', on_click=lambda: dialog.submit((target_field.value, fallback_field.value or None)))
            try:
                selected = await dialog
            finally:
                dialog.delete()
            if selected is None:
                return
            language, fallback = selected
            charset_path = build_default_paratranz_translation_charset_path(json_path)
            if charset_path.resolve() == source.resolve():
                show_error('Rebuild ACT', 'The charset output path overlaps the ACT template.')
                return
            if charset_path.exists() and not await confirm('Overwrite charset?', str(charset_path), 'Overwrite'):
                return
        marker = '.paratranz' if paratranz else ''
        path = await choose_output(f'{source.stem}{marker}.rebuilt.act', source=source, suffix='.act')
        if path is None:
            return
        if path.resolve() == json_path.resolve() or charset_path is not None and path.resolve() == charset_path.resolve():
            show_error('Rebuild ACT', 'Choose a different path from the JSON and charset files.')
            return

        def rebuild_file(_):
            if language is None or charset_path is None:
                return write_file(path, lambda staged: build_ace_text_from_json(container, json_path, staged))
            options = dict(target_language=language, fallback_language=fallback)
            code_units = build_applied_paratranz_translation_charset_code_units(container, json_path, **options)
            write_file(path, lambda staged: build_ace_text_from_paratranz_json(container, json_path, staged, **options))
            write_file(charset_path, lambda staged: export_utf16be_charset_code_units(code_units, staged))
            return path

        result = await self.tasks.run('Rebuilding ACT', rebuild_file)
        if result is not None:
            suffix = f' · exported charset to {charset_path}' if charset_path is not None else ''
            self.status.set_text(f'Rebuilt {path}{suffix}')

    async def batch(self, paratranz: bool) -> None:
        source = await pick_path(INPUT_DIR, mode='folder')
        if source is None:
            return
        target = await pick_path(OUTPUT_DIR, mode='folder', start=OUTPUT_DIR)
        if target is None:
            return
        if target.exists() and any(target.iterdir()):
            message = f'Matching JSON files may be overwritten in {target}.'
            if paratranz:
                message = (
                    f'Regenerate ParaTranz JSON in {target} using translations and stages from Total.paratranz.json. '
                    'Entries without a translation in Total will be exported with an empty translation.'
                )
            if not await confirm('Export into this folder?', message, 'Export'):
                return
        result = await self.tasks.run('Batch exporting ACEText', lambda report: export_text_batch(source, target, paratranz, report), cancellable=True)
        if result is not None:
            count, failures = result
            self.status.set_text(f'Exported {count:,} ACT files to {target}')
            if failures:
                show_error(f'{len(failures):,} files failed to export', '\n'.join(failures[:20]))


class ACETablePage:
    def __init__(self, tasks: Tasks, *, edit: bool, open_editor=None) -> None:
        self.tasks = tasks
        self.edit = edit
        self.container = None
        self.source_data: bytes | None = None
        self.edits: dict[tuple[int, int], str] = {}
        self.selected = None
        self.display_mode = 'auto'
        with ui.column().classes('panel w-full gap-3'):
            self.path = path_field('ACETable file', mode='file', suffix='.lvst')
            self.path.on('keydown.enter', self.load)
            with ui.row().classes('items-center gap-2'):
                ui.button('Load LVST', icon='folder_open', on_click=self.load).props('unelevated')
                if edit:
                    ui.button('Import edited JSON', on_click=self.import_snapshot).props('outline')
                    ui.button('Export edited JSON', on_click=self.export_snapshot).props('outline')
                    ui.button('Validate edits', on_click=self.validate).props('outline')
                    ui.button('Export LVST', on_click=self.export_binary).props('outline')
                    ui.button('Clear all edits', on_click=self.clear_all).props('flat')
                else:
                    ui.button('Export JSON', on_click=self.export_snapshot).props('outline')

                    async def edit_file() -> None:
                        if self.container is not None:
                            await open_editor(
                                Path(self.container.source_file),
                                packed_time=self.container.packed_time,
                                source_data=self.source_data,
                            )

                    ui.button('Open in editor', on_click=edit_file).props('outline')
                self.mode = ui.select(
                    {mode: name for name, mode in ace_table_display_mode_labels()},
                    value=self.display_mode, label='Display encoding', on_change=self.change_mode,
                ).props('outlined dense').classes('min-w-40')
            self.status = ui.label('Choose an ACETable file.').classes('muted break-all')
        with ui.element('div').classes('inspection-layout'):
            with ui.column().classes('panel min-w-0'):
                self.query = ui.input('Search row values', on_change=self.render).props('outlined dense debounce=180').classes('w-full')
                self.table = EntryTable((('index', 'Row'), ('values', 'Values'), ('edits', 'Edits')), self.select)
            with ui.column().classes('panel inspector min-w-0'):
                self.details = ui.column().classes('w-full gap-2')
        self.select(None)

    async def load(self) -> None:
        try:
            path = local_path(self.path.value)
            current = self.container if self.container and Path(self.container.source_file) == path else None
            await self.open_file(
                path, packed_time=bool(current and current.packed_time),
                source_data=self.source_data if current is not None else None,
            )
        except ValueError as error:
            show_error('Open ACETable', str(error))

    async def open_file(self, path: Path, *, packed_time: bool = False, source_data: bytes | None = None) -> None:
        if self.edits and not await confirm('Load another table?', 'The current table has unsaved edits.', 'Load table'):
            return
        def read_table(_):
            if source_data is not None:
                return parse_ace_table_bytes(source_data, path, packed_time=packed_time)
            return parse_ace_table(path, packed_time=packed_time)

        container = await self.tasks.run('Opening ACETable', read_table)
        if container is not None:
            self.path.set_value(str(path))
            self.container = container
            self.source_data = source_data
            self.edits.clear()
            self.selected = None
            self.query.set_value('')
            self.update_status()
            self.render()

    async def change_mode(self, event) -> None:
        if event.value == self.display_mode:
            return
        if self.edits and not await confirm(
            'Change display encoding?', 'Existing edits will be interpreted using the new encoding.', 'Change encoding',
        ):
            self.mode.set_value(self.display_mode)
            return
        self.display_mode = event.value
        self.render()

    def cell_value(self, row, column) -> str:
        key = (row.index, column.hash_id)
        if key in self.edits:
            return self.edits[key]
        return format_ace_table_cell_display(column, row, self.display_mode)

    def render(self) -> None:
        container = self.container
        if container is None:
            return
        query = self.query.value.strip().casefold()
        rows = []
        for row in container.rows:
            if query:
                values = [self.cell_value(row, column) for column in container.columns]
                if query not in str(row.index) and not any(query in value.casefold() for value in values):
                    continue
            else:
                values = [self.cell_value(row, column) for column in container.columns[:5]]
            preview = ' · '.join(value.replace('\n', ' ')[:80] for value in values[:5] if value)
            count = sum((row.index, column.hash_id) in self.edits for column in container.columns) if self.edit else '—'
            rows.append(dict(id=row.index, index=row.index, values=preview, edits=count))
        selected = self.selected if any(row['id'] == self.selected for row in rows) else (rows[0]['id'] if rows else None)
        self.table.replace(rows, selected)
        self.select(selected)

    def select(self, index: int | None) -> None:
        self.selected = index
        self.details.clear()
        container = self.container
        with self.details:
            ui.label('Row details').classes('panel-title')
            if container is None:
                ui.label('Load an LVST file to inspect its columns.').classes('muted')
                return
            with ui.expansion(f'Columns ({len(container.columns):,})').classes('w-full'):
                ui.table(
                    columns=columns(('hash', 'HashID'), ('type', 'Type'), ('size', 'Element size'), ('count', 'Rows'), ('offset', 'Offset')),
                    rows=[dict(hash=c.hash_name, type=c.type_name, size=c.element_size, count=c.row_count, offset=hex(c.data_offset)) for c in container.columns],
                    row_key='hash', pagination=12,
                ).classes('w-full')
            if self.edit:
                with ui.expansion('Builder support').classes('w-full'):
                    support = summarize_ace_table_builder_support(container)
                    for item in support.items:
                        ui.label(f'{item.signature} · {item.column_count} columns · {item.message}').classes('whitespace-pre-wrap')
            if index is None:
                return
            row = container.rows[index]
            with ui.row().classes('w-full items-center justify-between'):
                ui.label(f'Row {row.index}').classes('item-title')
                if self.edit:
                    ui.button('Clear row edits', on_click=self.clear_row).props('flat dense')
            for column in container.columns:
                value = self.cell_value(row, column)
                label = f'{column.hash_name} · {column.type_name}'
                with ui.element('div').classes('text-value'):
                    if self.edit and row.index < column.row_count:
                        original = format_ace_table_cell_display(column, row, self.display_mode)

                        def update(event, current=column) -> None:
                            key = (row.index, current.hash_id)
                            if event.value == format_ace_table_cell_display(current, row, self.display_mode):
                                self.edits.pop(key, None)
                            else:
                                self.edits[key] = event.value
                            self.update_status()

                        editor = ui.textarea(label, value=value, on_change=update).props('outlined dense autogrow').classes('w-full')
                        with editor.add_slot('append'):
                            ui.button(icon='undo', on_click=lambda field=editor, text=original: field.set_value(text)).props(
                                'flat dense round aria-label="Reset cell"',
                            ).tooltip('Reset cell')
                    else:
                        ui.label(label).classes('muted')
                        ui.label(value).classes('whitespace-pre-wrap break-words')

    def update_status(self) -> None:
        container = self.container
        if container is not None:
            suffix = f' · {len(self.edits):,} edited cells' if self.edit else ''
            if container.packed_time:
                suffix += ' · Event time (HHMMSS)'
            self.status.set_text(f'{container.source_file} · {container.row_count:,} rows · {len(container.columns)} columns{suffix}')

    def clear_row(self) -> None:
        self.edits = {key: value for key, value in self.edits.items() if key[0] != self.selected}
        self.update_status()
        self.render()

    async def clear_all(self) -> None:
        if self.edits and await confirm('Clear all edits?', f'{len(self.edits):,} edited cells will be restored.', 'Clear edits'):
            self.edits.clear()
            self.update_status()
            self.render()

    def require_container(self):
        if self.container is None:
            show_error('ACETable', 'Load an LVST file first.')
        return self.container

    async def export_snapshot(self) -> None:
        container = self.require_container()
        if container is None:
            return
        source = Path(container.source_file)
        path = await choose_output(source.name + ('.edited.json' if self.edit else '.json'), source=source, suffix='.json')
        if path is None:
            return

        def export(_):
            if self.edit:
                payload = [
                    {'__row_index__': row.index, **{column.hash_name: self.cell_value(row, column) for column in container.columns}}
                    for row in container.rows
                ]
                write_json(path, payload)
            else:
                write_file(path, lambda staged: export_ace_table_json(container, staged))
            return path

        if await self.tasks.run('Exporting ACETable JSON', export) is not None:
            self.status.set_text(f'Exported {path}')

    async def import_snapshot(self) -> None:
        container = self.require_container()
        if container is None:
            return
        path = await pick_path(None, mode='file', suffix='.json')
        if path is None:
            return
        if self.edits and not await confirm('Replace edits?', 'Importing the snapshot replaces the current edits.', 'Import snapshot'):
            return

        def build_edits(_):
            payload = read_json(path)
            if not isinstance(payload, list):
                raise ValueError('Edited ACETable JSON must be a list of row objects.')
            by_column = {column.hash_name: column for column in container.columns}
            edits = {}
            for index, entry in enumerate(payload):
                row_index = entry.get('__row_index__') if isinstance(entry, dict) else None
                if type(row_index) is not int:
                    raise ValueError(f'JSON row {index} is missing an integer __row_index__.')
                if not 0 <= row_index < container.row_count:
                    continue
                row = container.rows[row_index]
                for label, value in entry.items():
                    column = by_column.get(label)
                    if column is None:
                        continue
                    value = '' if value is None else str(value)
                    if value != format_ace_table_cell_display(column, row, self.display_mode):
                        edits[(row_index, column.hash_id)] = value
            return edits

        edits = await self.tasks.run('Importing ACETable JSON', build_edits)
        if edits is not None:
            self.edits = edits
            self.update_status()
            self.render()

    async def validate(self) -> None:
        container = self.require_container()
        if container is None:
            return
        edits, mode = self.edits.copy(), self.display_mode
        report = await self.tasks.run('Validating ACETable edits', lambda _: validate_ace_table_edits(container, edits, mode))
        if report is not None:
            details = [f'Row {item.row_index} · {item.hash_name} · {item.message}' for item in report.items if not item.ok]
            if details:
                show_error(f'{report.invalid_count:,} invalid edits', '\n'.join(details[:24]))
            else:
                ui.notify(f'{report.valid_count:,} valid edits', type='positive')

    async def export_binary(self) -> None:
        container = self.require_container()
        if container is None:
            return
        if not self.edits:
            show_error('Export LVST', 'Make or import an edit first.')
            return
        source = Path(container.source_file)
        path = await choose_output(f'{source.stem}.edited.lvst', source=source, suffix='.lvst')
        if path is None:
            return
        edits, mode = self.edits.copy(), self.display_mode
        source_data = self.source_data
        result = await self.tasks.run('Exporting edited LVST', lambda _: write_file(
            path, lambda staged: export_edited_ace_table(container, edits, mode, staged, source_data=source_data),
        ))
        if result is not None:
            self.status.set_text(f'Exported {path}')
