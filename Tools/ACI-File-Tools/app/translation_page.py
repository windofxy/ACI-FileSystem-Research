from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

from nicegui import ui

from app.aci_text_tools.ace_text_builder import (
    build_ace_text_from_paratranz_json,
    build_applied_paratranz_translation_charset_code_units_partitioned,
    build_default_paratranz_translation_charset_path,
    export_utf16be_charset_code_units,
)
from app.aci_text_tools.ace_text_parser import parse_ace_text
from app.localization import CONFIG_DIR, choose_output, read_json, write_file, write_json
from app.text_pages import is_act_file
from app.ui_common import OUTPUT_DIR, Tasks, confirm, local_path, path_field, pick_path, show_error


TRANSLATION_CONFIG = CONFIG_DIR / 'ace_text_translation_config.json'
LANGUAGES = ['JP', 'US', 'FR', 'IT', 'GE', 'SP', 'RU']


@dataclass
class CharsetOutput:
    output_path: str = ''
    filters: list[str] = field(default_factory=list)


@dataclass
class TranslationSource:
    description: str = ''
    act_path: str = ''
    output_path: str = ''
    unique_charset_items: list[CharsetOutput] = field(default_factory=list)


def read_sources(payload: dict) -> list[TranslationSource]:
    sources = []
    entries = payload.get('sources', [])
    if not isinstance(entries, list):
        raise ValueError('Translation sources must be a list.')
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError('Every translation source must be a JSON object.')
        output_items = entry.get('unique_charset_items')
        if output_items is None:
            output_items = [dict(
                output_path=entry.get('unique_charset_output_path') or '',
                filters=entry.get('unique_charset_filters') or [],
            )] if entry.get('unique_charset_enabled') else []
        if not isinstance(output_items, list) or any(not isinstance(item, dict) for item in output_items):
            raise ValueError('Unique charset outputs must be a list of objects.')
        charsets = []
        for item in output_items:
            filters = item.get('filters') or []
            if not isinstance(filters, list):
                raise ValueError('Unique charset filters must be a list.')
            charsets.append(CharsetOutput(
                str(item.get('output_path') or ''),
                [value.strip() for value in filters if isinstance(value, str) and value.strip()],
            ))
        sources.append(TranslationSource(
            str(entry.get('description') or ''), str(entry.get('act_path') or ''),
            str(entry.get('output_path') or ''), charsets,
        ))
    return sources


def validate_outputs(sources: list[TranslationSource], translation_json: Path) -> set[Path]:
    inputs = {translation_json.resolve(), *(local_path(source.act_path).resolve() for source in sources)}
    acts = [local_path(source.output_path).resolve() for source in sources]
    if len(acts) != len(set(acts)):
        raise ValueError('Each translated ACT needs a different output file.')
    charsets = {local_path(item.output_path).resolve() for source in sources for item in source.unique_charset_items}
    charsets.add(build_default_paratranz_translation_charset_path(translation_json).resolve())
    conflicts = ((set(acts) | charsets) & inputs) | (set(acts) & charsets)
    if conflicts:
        raise ValueError('Output paths overlap inputs or other output types:\n' + '\n'.join(map(str, sorted(conflicts))))
    return set(acts) | charsets


def translate_sources(
    sources: list[TranslationSource], translation_json: Path, target: str, fallback: str | None, report,
) -> tuple[int, list[Path], list[str]]:
    charsets: dict[Path, dict[int, None]] = {}
    failures = []
    translated = 0
    total_path = build_default_paratranz_translation_charset_path(translation_json).resolve()
    for number, source in enumerate(sources, 1):
        path = local_path(source.act_path)
        report(number - 1, len(sources), path.name)
        try:
            container = parse_ace_text(path)
            output = local_path(source.output_path)
            groups = source.unique_charset_items
            catch_all = next((group for group in groups if not group.filters), None)
            options = dict(target_language=target, fallback_language=fallback)
            source_charsets = []
            if not groups or catch_all is not None:
                code_units, _ = build_applied_paratranz_translation_charset_code_units_partitioned(
                    container, translation_json, [], **options,
                )
                source_charsets.append((local_path(catch_all.output_path).resolve() if catch_all else total_path, code_units))
            else:
                for group in groups:
                    code_units, _ = build_applied_paratranz_translation_charset_code_units_partitioned(
                        container, translation_json, group.filters, **options,
                    )
                    source_charsets.append((local_path(group.output_path).resolve(), code_units))
                combined_filters = [pattern for group in groups for pattern in group.filters]
                _, unmatched = build_applied_paratranz_translation_charset_code_units_partitioned(
                    container, translation_json, combined_filters, **options,
                )
                if unmatched:
                    source_charsets.append((total_path, unmatched))
            write_file(output, lambda staged: build_ace_text_from_paratranz_json(container, translation_json, staged, **options))
            translated += 1
            for charset_path, code_units in source_charsets:
                charsets.setdefault(charset_path, {}).update(dict.fromkeys(code_units))
        except (OSError, ValueError) as error:
            failures.append(f'{path} · {error}')
    written = []
    for path, charset in charsets.items():
        try:
            write_file(path, lambda staged: export_utf16be_charset_code_units(charset, staged))
            written.append(path)
        except (OSError, ValueError) as error:
            failures.append(f'{path} · {error}')
    return translated, written, failures


class SourceEditor:
    def __init__(self, source: TranslationSource, remove) -> None:
        self.charsets = []
        with ui.expansion(source.description or Path(source.act_path).name or 'ACT source', value=not source.act_path).classes('panel w-full') as self.card:
            with ui.column().classes('w-full gap-2'):
                self.description = ui.input('Description', value=source.description).props('outlined dense').classes('w-full')
                with ui.element('div').classes('form-grid'):
                    self.source = path_field('ACT source', mode='file', suffix='.act')
                    self.output = path_field('Translated ACT output', mode='save', suffix='.act', start=OUTPUT_DIR)
                self.source.set_value(source.act_path)
                self.output.set_value(source.output_path)
                self.source.on_value_change(self.source_changed)
                self.description.on_value_change(self.update_title)
                with ui.row().classes('w-full justify-between'):
                    ui.button('Add unique charset', icon='add', on_click=lambda: self.add_charset(CharsetOutput())).props('flat')
                    ui.button('Remove source', icon='delete_outline', on_click=lambda: remove(self)).props('flat')
                self.charset_area = ui.column().classes('w-full')
                for item in source.unique_charset_items:
                    self.add_charset(item)

    def source_changed(self) -> None:
        if self.source.value and not self.output.value:
            source = Path(self.source.value)
            self.output.set_value(str(source.with_name(f'{source.stem}.rebuilt.act')))
        self.update_title()

    def update_title(self) -> None:
        self.card.props['label'] = self.description.value.strip() or Path(self.source.value).name or 'ACT source'

    def add_charset(self, model: CharsetOutput) -> None:
        with self.charset_area, ui.column().classes('panel w-full gap-2') as editor:
            output = path_field('Unique charset output', mode='save', suffix='.txt', start=OUTPUT_DIR)
            output.set_value(model.output_path)
            filters = ui.textarea('Key glob filters, one per line', value='\n'.join(model.filters)).props('outlined dense').classes('w-full')
            ui.button('Remove charset', on_click=lambda: self.remove_charset(editor)).props('flat dense self-end')
        self.charsets.append((editor, output, filters))

    def remove_charset(self, editor) -> None:
        self.charsets = [entry for entry in self.charsets if entry[0] is not editor]
        editor.delete()

    def value(self) -> TranslationSource:
        return TranslationSource(
            self.description.value.strip(), self.source.value.strip(), self.output.value.strip(),
            [
                CharsetOutput(path.value.strip(), [pattern.strip() for pattern in filters.value.splitlines() if pattern.strip()])
                for _, path, filters in self.charsets
            ],
        )


class TranslationPage:
    def __init__(self, tasks: Tasks) -> None:
        self.tasks = tasks
        self.sources: list[SourceEditor] = []
        self.merge_settings: dict | None = None
        with ui.column().classes('panel w-full gap-3'):
            self.paratranz = path_field('ParaTranz JSON', mode='file', suffix='.json')
            with ui.row().classes('w-full items-center gap-2'):
                self.target = ui.select(LANGUAGES, value='JP', label='Target language').props('outlined dense').classes('min-w-40')
                self.fallback = ui.select({'': 'None', **{lang: lang for lang in LANGUAGES}}, value='', label='Fallback language').props('outlined dense').classes('min-w-40')
                ui.button('Translate', icon='translate', on_click=self.translate).props('unelevated')
                ui.button('Load config', on_click=self.load_config).props('flat')
                ui.button('Save config', on_click=self.save_config).props('flat')
                ui.button('Export config', on_click=self.export_config).props('flat')
            self.status = ui.label('Choose a ParaTranz JSON file and add ACT sources.').classes('muted break-all')
        with ui.row().classes('items-center w-full gap-2'):
            ui.label('ACT sources').classes('panel-title grow')
            ui.button('Add source', icon='add', on_click=lambda: self.append_source(TranslationSource())).props('outline')
            ui.button('Add ACT folder', icon='drive_folder_upload', on_click=self.add_folder).props('outline')
            ui.button('Clear list', on_click=self.clear_list).props('flat')
        self.source_area = ui.column().classes('w-full gap-2')
        if TRANSLATION_CONFIG.is_file():
            try:
                self.apply_config(read_json(TRANSLATION_CONFIG))
            except (OSError, TypeError, ValueError) as error:
                self.status.set_text(f'Could not load {TRANSLATION_CONFIG.name} · {error}')

    def append_source(self, source: TranslationSource) -> None:
        with self.source_area:
            self.sources.append(SourceEditor(source, self.remove_source))

    def remove_source(self, editor: SourceEditor) -> None:
        self.sources.remove(editor)
        editor.card.delete()

    async def add_folder(self) -> None:
        folder = await pick_path(None, mode='folder')
        if folder is None:
            return
        paths = await self.tasks.run('Finding ACEText files', lambda _: sorted(
            path for path in folder.rglob('*') if path.is_file() and is_act_file(path)
        ))
        if paths is not None:
            existing = {local_path(item.source.value).resolve() for item in self.sources if item.source.value.strip()}
            for path in paths:
                if path.resolve() not in existing:
                    self.append_source(TranslationSource(
                        str(path.relative_to(folder)), str(path), str(path.with_name(f'{path.stem}.rebuilt.act')),
                    ))
            self.status.set_text(f'Found {len(paths):,} ACT files in {folder}')

    async def clear_list(self) -> None:
        if self.sources and await confirm('Clear ACT sources?', 'This clears the current list in this page.', 'Clear list'):
            self.source_area.clear()
            self.sources.clear()

    def apply_config(self, payload: object) -> None:
        if not isinstance(payload, dict):
            raise ValueError('Translation config must be a JSON object.')
        sources = read_sources(payload)
        settings = payload.get('merge')
        self.merge_settings = settings if isinstance(settings, dict) else None
        self.paratranz.set_value(str(payload.get('paratranz_path') or ''))
        target = payload.get('target_language')
        fallback = payload.get('fallback_language')
        self.target.set_value(target if target in LANGUAGES else 'JP')
        self.fallback.set_value(fallback if fallback in LANGUAGES else '')
        self.source_area.clear()
        self.sources.clear()
        for source in sources:
            self.append_source(source)

    def config(self) -> dict:
        payload = dict(
            paratranz_path=self.paratranz.value.strip(), target_language=self.target.value,
            fallback_language=self.fallback.value, sources=[asdict(source.value()) for source in self.sources],
        )
        if self.merge_settings is not None:
            payload['merge'] = self.merge_settings
        return payload

    async def load_config(self) -> None:
        path = await pick_path(TRANSLATION_CONFIG, mode='file', suffix='.json')
        if path is not None:
            try:
                self.apply_config(read_json(path))
                self.status.set_text(f'Loaded {path}')
            except (OSError, TypeError, ValueError) as error:
                show_error('Load translation config', str(error))

    async def export_config(self) -> None:
        path = await choose_output(TRANSLATION_CONFIG.name, suffix='.json')
        if path is not None:
            await self.save_config(path)

    async def save_config(self, path: Path = TRANSLATION_CONFIG) -> None:
        payload = self.config()

        def save(_):
            write_json(path, payload)
            return path

        if await self.tasks.run('Saving translation config', save) is not None:
            self.status.set_text(f'Saved {path}')

    async def translate(self) -> None:
        try:
            translation_json = local_path(self.paratranz.value)
            sources = [source.value() for source in self.sources]
            if not sources:
                raise ValueError('Add at least one ACT source.')
            outputs = validate_outputs(sources, translation_json)
        except ValueError as error:
            show_error('Translate ACEText', str(error))
            return
        existing = [str(path) for path in sorted(outputs) if path.exists()]
        if existing and not await confirm('Overwrite translation outputs?', '\n'.join(existing[:12]), 'Translate'):
            return
        target, fallback = self.target.value, self.fallback.value or None
        payload = self.config()

        def translate(report):
            result = translate_sources(sources, translation_json, target, fallback, report)
            if result[0] and not result[2]:
                write_json(TRANSLATION_CONFIG, payload)
            return result

        result = await self.tasks.run('Translating ACT files', translate)
        if result is not None:
            translated, charsets, failures = result
            self.status.set_text(f'Translated {translated:,} ACT files · exported {len(charsets):,} UTF-16BE charsets')
            if failures:
                show_error(f'{len(failures):,} translation errors', '\n'.join(failures[:20]))
