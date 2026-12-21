from __future__ import annotations

from dataclasses import asdict, replace
import json
from pathlib import Path
import re
from shutil import copy2
from tempfile import TemporaryDirectory
from threading import Lock

from nicegui import ui

from app.aci_font_tools.ace_text_charset import (
    includes_unresolved_ace_text_codepoints, replace_ace_text_codepoints, replaceable, scan_ace_text_charsets,
)
from app.aci_font_tools.atlas_generator import AtlasResult, build_ascii_charset, generate_atlas, save_result
from app.aci_font_tools.uifont_archive import plan_atlas_metadata
from app.aci_font_tools.uifont_builder import (
    UIFontBuildConfig, UIFontBuildResult, append_font_block, build_uifont_package, find_unavailable_codepoints,
    save_uifont_package,
)
from app.aci_font_tools.uifont_parser import (
    UIFONT_PRIORITY_OFFSET, UIFontBlock, UIFontContainer, be32, next_uifont_priority, parse_uifont,
)
from app.font_view import codepoint_label, glyph_char, image_url
from app.localization import CONFIG_DIR, choose_output, read_json, write_json
from app.ui_common import OUTPUT_DIR, EntryTable, Tasks, confirm, key_values, local_path, path_field, pick_path, show_error


FONT_CONFIG = CONFIG_DIR / 'uifont_creation_config.json'
ASCII = [ord(char) for char in build_ascii_charset()]
_FONT_SAVE_LOCK = Lock()


def default_preset(name: str = 'Default') -> dict:
    return dict(
        preset_name=name, template_uifont_path='', output_dir=str(OUTPUT_DIR / 'fonts'), selected_font_path='',
        ace_text_reference_dir='', ace_text_content_dir='', tss_reference_dir='', override_uifont_priority=False,
        max_width=1024, max_height=1024, pixel_size=32, padding=1, selected_block_index=None,
        standalone_charset_codepoints=ASCII.copy(), template_font_configs=[], imported_font_blocks=[],
    )


def read_presets(payload: object) -> tuple[list[dict], int]:
    if not isinstance(payload, dict):
        raise ValueError('Font presets must be a JSON object.')
    def restore(preset: dict, name: str) -> dict:
        restored = {**default_preset(name), **preset}
        if 'ace_text_content_dir' not in preset:
            restored['ace_text_content_dir'] = preset.get('ace_text_reference_dir', '')
        return restored

    presets = payload.get('presets')
    if not isinstance(presets, list) or not presets:
        return [restore(payload, str(payload.get('export_folder') or 'Default'))], 0
    restored = [
        restore(preset, f'Preset {index + 1}')
        for index, preset in enumerate(presets) if isinstance(preset, dict)
    ] or [default_preset()]
    index = payload.get('selected_preset')
    return restored, index if type(index) is int and 0 <= index < len(restored) else 0


def normalize_codepoints(values) -> list[int]:
    return list(dict.fromkeys(value for value in values if type(value) is int and 0 <= value <= 0xFFFF))


def load_font_template(path: Path, imports: list[dict]) -> UIFontContainer:
    template = parse_uifont(path)
    sources = {path.resolve(): template}
    for entry in imports:
        if not isinstance(entry, dict) or not isinstance(entry.get('source_path'), str):
            raise ValueError('Invalid imported UIFONT source in the preset.')
        source_path = local_path(entry['source_path']).resolve()
        index = entry.get('source_block_index')
        name = entry.get('font_name')
        if source_path not in sources:
            sources[source_path] = parse_uifont(source_path)
        blocks = sources[source_path].blocks
        if type(index) is not int or not 0 <= index < len(blocks) or blocks[index].name != name:
            raise ValueError(f'Imported font block {index} ({name}) was not found in {source_path}.')
        template = append_font_block(template, blocks[index])
    return template


def read_charset(path: Path) -> list[int]:
    values = [ord(char) for char in path.read_text(encoding='utf-16-be').removeprefix('\ufeff')]
    unsupported = next((value for value in values if value > 0xFFFF), None)
    if unsupported is not None:
        raise ValueError(f'UIFONT stores single UTF-16 code units. {codepoint_label(unsupported)} is outside that range.')
    return normalize_codepoints(value for value in values if not 0xE000 <= value <= 0xF8FF)


def output_names(result: AtlasResult | UIFontBuildResult) -> list[Path]:
    if isinstance(result, AtlasResult):
        return [Path(name) for name in ('0.nut', '1.nut', 'atlas.png', 'atlas.json')]
    paths = [Path(result.uifont_relative_path), Path(result.uitx_relative_path)]
    for page in result.atlas_pages:
        paths.extend((Path(page.nut0_relative_path), Path(page.nut1_relative_path)))
    return list(dict.fromkeys(paths))


def save_font(
    result: AtlasResult | UIFontBuildResult, directory: Path, allow_replace: set[Path],
) -> list[Path]:
    directory = directory.resolve()
    names = output_names(result)
    targets = [directory / name for name in names]
    with _FONT_SAVE_LOCK:
        for path in targets:
            if not path.resolve().is_relative_to(directory):
                raise ValueError(f'Font output is outside the selected folder: {path}')
            if path.is_dir() or (path.exists() and path not in allow_replace):
                raise FileExistsError(f'Output already exists: {path}')
        directory.mkdir(parents=True, exist_ok=True)
        root = _exported_root_metadata(directory) if isinstance(result, UIFontBuildResult) else None
        with TemporaryDirectory(prefix='.aci-font-', dir=root.parent if root else directory) as temporary:
            staged = Path(temporary)
            files = dict(zip(targets, (staged / name for name in names)))
            if isinstance(result, AtlasResult):
                save_result(result, staged)
                result.atlas_image.save(staged / 'atlas.png')
                write_json(staged / 'atlas.json', result.to_metadata())
            else:
                save_uifont_package(replace(result, output_root=str(staged)))
                if root is not None:
                    root_metadata = read_json(root)
                    ranges = root_metadata.setdefault('FHMMemoryRange[]', [])
                    original_range_count = len(ranges)
                    updates = plan_atlas_metadata(staged / result.uifont_relative_path, directory, ranges)
                    for path in updates:
                        if not path.resolve().is_relative_to(directory):
                            raise ValueError(f'Atlas metadata is outside the selected folder: {path}')
                    if len(ranges) != original_range_count:
                        header = root_metadata['FHMHeader']
                        header.setdefault('OriginalMemoryRangeCount', header.get('MemoryRangeCount', original_range_count))
                        header['MemoryRangeCount'] = len(ranges)
                        updates[root] = root_metadata
                    for index, (path, metadata) in enumerate(updates.items()):
                        sidecar = staged / f'item-{index}.json'
                        sidecar.write_text(json.dumps(metadata, indent=2) + '\n', encoding='utf-8')
                        files[path] = sidecar
            _publish_font_files(files, staged)
    return targets


def _exported_root_metadata(directory: Path) -> Path | None:
    for folder in (directory, *directory.parents):
        if folder.name:
            sidecar = folder.with_name(f'{folder.name}.metadata.json')
            if sidecar.is_file() and 'FHMHeader' in read_json(sidecar):
                if sidecar.is_symlink():
                    raise ValueError(f'Cannot update linked FHM metadata: {sidecar}')
                return sidecar
    return None


def _publish_font_files(files: dict[Path, Path], staged: Path) -> None:
    published: list[tuple[Path, Path | None]] = []
    created_dirs: list[Path] = []
    try:
        for index, (target, source) in enumerate(files.items()):
            missing = []
            parent = target.parent
            while not parent.exists():
                missing.append(parent)
                parent = parent.parent
            for folder in reversed(missing):
                folder.mkdir()
                created_dirs.append(folder)
            backup = staged / f'backup-{index}' if target.exists() else None
            if backup is not None:
                copy2(target, backup)
            source.replace(target)
            published.append((target, backup))
    except OSError:
        for target, backup in reversed(published):
            if backup is None:
                target.unlink()
            else:
                backup.replace(target)
        for folder in reversed(created_dirs):
            folder.rmdir()
        raise


class UIFontCreatePage:
    def __init__(self, tasks: Tasks) -> None:
        self.tasks = tasks
        self.presets = [default_preset()]
        self.active_preset = 0
        self.template: UIFontContainer | None = None
        self.active_block = None
        self.configs: dict[int, UIFontBuildConfig] = {}
        self.imported_font_blocks: list[dict] = []
        self.charset = ASCII.copy()
        self.selected_codepoint = None
        self.result: AtlasResult | UIFontBuildResult | None = None
        self.result_signature = None
        self.loading_preset = False

        with ui.column().classes('panel w-full gap-3'):
            with ui.row().classes('w-full items-center gap-2'):
                self.preset_choice = ui.select({}, label='Preset', on_change=self.change_preset).props('outlined dense').classes('min-w-48')
                self.preset_name = ui.input('Preset name').props('outlined dense').classes('grow')
                self.preset_name.on('keydown.enter', self.rename_preset)
                ui.button('New preset', on_click=self.new_preset).props('flat')
                ui.button('Delete preset', on_click=self.delete_preset).props('flat')
                ui.button('Save presets', on_click=self.save_presets).props('outline')
                ui.button('Import presets', on_click=self.import_presets).props('flat')
                ui.button('Export presets', on_click=self.export_presets).props('flat')
            with ui.element('div').classes('form-grid'):
                self.template_path = path_field('UIFONT template (optional)', mode='file', suffix='.uifont')
                self.output = path_field('Output folder', mode='folder', start=OUTPUT_DIR)
            self.template_path.on('keydown.enter', self.load_template)
            with ui.row().classes('w-full items-center gap-2'):
                ui.button('Load template', on_click=self.load_template).props('outline')
                ui.button('Standalone atlas', on_click=self.clear_template).props('flat')
                ui.button('Import Font Block from UIFont', on_click=self.import_font_block).props('outline no-caps')
                self.blocks = ui.select({}, label='Template font block', on_change=self.change_block).props('outlined dense').classes('grow min-w-48')
            with ui.row().classes('w-full items-center gap-2'):
                with ui.column().classes('flex-1 min-w-0'):
                    self.ace_text_reference = path_field('ACEText reference folder', mode='folder', start=OUTPUT_DIR)
                    self.ace_text_content = path_field('ACEText content folder', mode='folder', start=OUTPUT_DIR)
                with ui.column().classes('items-end gap-0'):
                    ui.button('Import Codepoint by ACEText', on_click=self.import_ace_text_charset).props('outline no-caps')
                    self.override_uifont_priority = ui.checkbox('Set priority above reference UIFonts')
            self.tss_reference = path_field('TSS reference folder (optional)', mode='folder', start=OUTPUT_DIR)
            self.status = ui.label('Choose a source font or load a UIFONT template.').classes('muted break-all')

        with ui.element('div').classes('inspection-layout'):
            with ui.element('fieldset').classes('panel min-w-0 flex flex-col gap-3') as self.charset_editor:
                ui.label('Source font and charset').classes('panel-title')
                self.font = path_field('Source font (TTF / OTF)', mode='file')
                with ui.row().classes('w-full items-center gap-2'):
                    self.pixel_size = self.number('Pixel size', 32, 1, 512)
                    self.width = self.number('Max width', 1024, 32, 16384)
                    self.height = self.number('Max height', 1024, 32, 16384)
                    self.padding = self.number('Padding', 1, 0, 64)
                    ui.button('Apply font to all blocks', on_click=self.apply_font_to_all).props('flat')
                self.preserve_template_metrics = ui.checkbox('Keep template layout metrics')
                self.preserve_template_metrics.tooltip('Keep the selected block’s ascent, descent, maximum advance and line height.')
                self.preserve_template_metrics.set_visibility(False)
                with ui.row().classes('w-full items-center gap-2'):
                    self.codepoints = ui.input('Codepoints (U+4E00, 0x4E00, 4E00)').props('outlined dense').classes('grow')
                    self.codepoints.on('keydown.enter', lambda: self.change_charset('add'))
                    ui.button('Add', on_click=lambda: self.change_charset('add')).props('flat')
                    ui.button('Replace selected', on_click=lambda: self.change_charset('replace')).props('flat')
                    ui.button('Remove', on_click=lambda: self.change_charset('remove')).props('flat')
                with ui.row().classes('w-full items-center gap-2'):
                    with ui.button('Import UTF-16BE charset', icon='expand_more').props('outline'):
                        with ui.menu():
                            ui.menu_item('Import charset', lambda: self.import_charset(False))
                            ui.menu_item('Replace CJK + Cyrillic slots', lambda: self.import_charset(True))
                    ui.button('Remove CJK + Cyrillic', on_click=self.remove_cjk).props('flat')
                    ui.button('Load ASCII', on_click=lambda: self.set_charset(ASCII)).props('flat')
                    ui.button('Reset charset', on_click=self.reset_charset).props('flat')
                self.charset_table = EntryTable((('codepoint', 'Codepoint'), ('glyph', 'Glyph')), self.select_codepoint)
            with ui.column().classes('panel min-w-0 gap-3'):
                with ui.row().classes('w-full justify-end'):
                    ui.button(
                        'Remove Unavailable Codepoint',
                        on_click=self.remove_unavailable_codepoints,
                    ).props('outline no-caps')
                with ui.row().classes('w-full items-center gap-2'):
                    ui.label('Atlas preview').classes('panel-title grow')
                    ui.button('Generate preview', on_click=self.generate).props('unelevated')
                    self.save_button = ui.button('Save output', on_click=self.save).props('outline')
                    self.save_button.disable()
                self.preview = ui.column().classes('w-full gap-3')

        if FONT_CONFIG.is_file():
            try:
                self.presets, self.active_preset = read_presets(read_json(FONT_CONFIG))
            except (OSError, ValueError) as error:
                self.status.set_text(f'Could not load {FONT_CONFIG.name} · {error}')
        self.update_preset_list()
        ui.timer(0, self.apply_preset, once=True)

    @staticmethod
    def number(label: str, value: int, low: int, high: int):
        return ui.number(label, value=value, min=low, max=high, precision=0).props('outlined dense').classes('w-24')

    def capture_block(self) -> None:
        if self.active_block in self.configs:
            config = self.configs[self.active_block]
            config.font_path = self.font.value.strip()
            config.pixel_size = int(self.pixel_size.value or 0)
            config.charset_codepoints = self.charset.copy()
            config.preserve_template_metrics = self.preserve_template_metrics.value

    def capture_preset(self) -> dict:
        self.capture_block()
        previous = self.presets[self.active_preset]
        template_path = self.template_path.value.strip()
        if self.template is None and template_path and template_path == previous.get('template_uifont_path'):
            configs = previous.get('template_font_configs', [])
            imports = previous.get('imported_font_blocks', [])
        else:
            configs = [asdict(config) for config in self.configs.values()]
            imports = self.imported_font_blocks.copy()
        return dict(
            preset_name=self.preset_name.value.strip() or 'Default', template_uifont_path=template_path,
            output_dir=self.output.value.strip(), selected_font_path=self.font.value.strip(),
            ace_text_reference_dir=self.ace_text_reference.value.strip(),
            ace_text_content_dir=self.ace_text_content.value.strip(),
            tss_reference_dir=self.tss_reference.value.strip(),
            override_uifont_priority=self.override_uifont_priority.value,
            max_width=int(self.width.value or 0), max_height=int(self.height.value or 0),
            pixel_size=int(self.pixel_size.value or 0), padding=int(self.padding.value or 0),
            selected_block_index=self.active_block if self.active_block is not None else previous.get('selected_block_index'),
            standalone_charset_codepoints=(
                self.charset.copy() if self.template is None and not template_path
                else previous.get('standalone_charset_codepoints', ASCII.copy())
            ),
            template_font_configs=configs, imported_font_blocks=imports,
        )

    def payload(self) -> dict:
        self.presets[self.active_preset] = self.capture_preset()
        return dict(version=3, selected_preset=self.active_preset, presets=self.presets)

    def update_preset_list(self) -> None:
        options = {index: str(preset.get('preset_name') or f'Preset {index + 1}') for index, preset in enumerate(self.presets)}
        self.preset_choice.set_options(options, value=self.active_preset)

    async def apply_preset(self) -> None:
        self.loading_preset = True
        try:
            preset = self.presets[self.active_preset]
            self.reset_template_state()
            self.preset_name.set_value(str(preset.get('preset_name') or 'Default'))
            self.output.set_value(str(preset.get('output_dir') or OUTPUT_DIR / 'fonts'))
            self.template_path.set_value(str(preset.get('template_uifont_path') or ''))
            self.ace_text_reference.set_value(str(preset.get('ace_text_reference_dir') or ''))
            self.ace_text_content.set_value(str(preset.get('ace_text_content_dir') or ''))
            self.tss_reference.set_value(str(preset.get('tss_reference_dir') or ''))
            self.override_uifont_priority.set_value(preset.get('override_uifont_priority') is True)
            self.font.set_value(str(preset.get('selected_font_path') or ''))
            self.width.set_value(int(preset.get('max_width') or 1024))
            self.height.set_value(int(preset.get('max_height') or 1024))
            self.pixel_size.set_value(int(preset.get('pixel_size') or 32))
            self.padding.set_value(int(preset.get('padding') or 0))
            self.set_charset(normalize_codepoints(preset.get('standalone_charset_codepoints') or []))
            if self.template_path.value:
                await self.load_template(restore=preset)
        except (TypeError, ValueError) as error:
            show_error('Load font preset', str(error))
        finally:
            self.loading_preset = False

    async def change_preset(self) -> None:
        index = self.preset_choice.value
        if self.loading_preset or index is None or index == self.active_preset:
            return
        self.payload()
        self.active_preset = index
        await self.apply_preset()

    def rename_preset(self) -> None:
        self.payload()
        self.update_preset_list()

    async def new_preset(self) -> None:
        self.payload()
        self.presets.append(default_preset(f'Preset {len(self.presets) + 1}'))
        self.active_preset = len(self.presets) - 1
        self.update_preset_list()
        await self.apply_preset()

    async def delete_preset(self) -> None:
        if not await confirm('Delete this preset?', self.preset_name.value, 'Delete preset'):
            return
        del self.presets[self.active_preset]
        if not self.presets:
            self.presets = [default_preset()]
        self.active_preset = min(self.active_preset, len(self.presets) - 1)
        self.update_preset_list()
        await self.apply_preset()

    async def import_presets(self) -> None:
        path = await pick_path(FONT_CONFIG, mode='file', suffix='.json')
        if path is None:
            return
        try:
            presets, index = read_presets(read_json(path))
        except (OSError, ValueError) as error:
            show_error('Import font presets', str(error))
            return
        self.presets, self.active_preset = presets, index
        self.update_preset_list()
        await self.apply_preset()

    async def export_presets(self) -> None:
        path = await choose_output(FONT_CONFIG.name, suffix='.json')
        if path is not None:
            await self.save_presets(path)

    async def save_presets(self, path: Path = FONT_CONFIG) -> None:
        payload = self.payload()
        self.update_preset_list()

        def save(_):
            write_json(path, payload)
            return path

        if await self.tasks.run('Saving font presets', save) is not None:
            self.status.set_text(f'Saved {path}')

    async def load_template(self, *, restore: dict | None = None) -> None:
        try:
            path = local_path(self.template_path.value)
        except ValueError as error:
            show_error('Open UIFONT template', str(error))
            return
        if restore is None and self.imported_font_blocks and self.template is not None:
            if path.resolve() == Path(self.template.source_file).resolve():
                restore = self.capture_preset()
        if restore is None and self.template is None:
            previous = self.presets[self.active_preset]
            if previous.get('imported_font_blocks') and self.template_path.value.strip() == previous.get('template_uifont_path'):
                restore = previous
        imports = (restore or {}).get('imported_font_blocks', [])
        template = await self.tasks.run('Opening UIFONT template', lambda _: load_font_template(path, imports))
        if template is None:
            return
        if self.template is None:
            self.presets[self.active_preset]['standalone_charset_codepoints'] = self.charset.copy()
        self.reset_template_state()
        self.template = template
        self.imported_font_blocks = imports.copy()
        restored = {
            entry['block_index']: entry for entry in (restore or {}).get('template_font_configs', [])
            if isinstance(entry, dict) and type(entry.get('block_index')) is int
        }
        imported_start = len(template.blocks) - len(imports)
        for block in template.blocks:
            if block.has_embedded_glyphs:
                self.configs[block.block_index] = self.make_block_config(
                    block, restored.get(block.block_index, {}), imported=block.block_index >= imported_start,
                )
        preferred = (restore or {}).get('selected_block_index')
        self.update_block_list(preferred)
        self.status.set_text(f'Loaded {path} · {len(self.configs):,} editable blocks')

    def make_block_config(self, block: UIFontBlock, entry: dict, *, imported: bool) -> UIFontBuildConfig:
        suffix = re.search(r'\d+$', block.name)
        inferred_size = int(suffix[0]) if suffix else (round(block.metrics_raw[3] / 64) if len(block.metrics_raw) > 3 else 0)
        return UIFontBuildConfig(
            block.block_index, block.name, str(entry.get('font_path', '' if imported else self.font.value) or ''),
            max(1, int(entry.get('pixel_size') or inferred_size or self.pixel_size.value or 32)),
            normalize_codepoints(entry.get('charset_codepoints', [glyph.codepoint for glyph in block.glyphs])),
            allow_bitmap_source=imported,
            preserve_template_metrics=entry.get('preserve_template_metrics') is True,
        )

    def update_block_list(self, preferred: int | None) -> None:
        assert self.template is not None
        imported_start = len(self.template.blocks) - len(self.imported_font_blocks)
        options = {}
        for block in self.template.blocks:
            index = block.block_index
            if index in self.configs:
                options[index] = f'{index} · {block.name}'
            elif index >= imported_start:
                options[index] = f'{index} · {block.name} (reference only)'
        self.active_block = preferred if preferred in options else next(iter(options), None)
        self.blocks.set_options(options, value=self.active_block)
        self.load_block()

    async def import_font_block(self) -> None:
        title = 'Import Font Block from UIFont'
        template = self.template
        if template is None:
            show_error(title, 'Load a UIFONT template first.')
            return
        path = await pick_path(template.source_file, mode='file', suffix='.uifont')
        if path is None:
            return
        source = await self.tasks.run('Opening source UIFONT', lambda _: parse_uifont(path))
        if source is None:
            return
        if not source.blocks:
            show_error(title, 'The selected UIFONT has no font blocks.')
            return
        with ui.dialog() as dialog, ui.card().classes('operation-card'):
            ui.label(title).classes('panel-title')
            ui.label(str(path)).classes('muted break-all')
            options = {
                block.block_index: f'{block.block_index} · {block.name} ({len(block.glyphs):,} glyphs)'
                if block.has_embedded_glyphs else f'{block.block_index} · {block.name} (reference only)'
                for block in source.blocks
            }
            selection = ui.select(options, value=next(iter(options)), label='Source font block').props('outlined dense').classes('w-full')
            with ui.row().classes('w-full justify-end'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
                ui.button('Import block', on_click=lambda: dialog.submit(selection.value)).props('unelevated')
        try:
            index = await dialog
        finally:
            dialog.delete()
        if index is None:
            return
        if self.template is not template:
            show_error(title, 'The UIFONT template changed. Choose the source block again.')
            return
        block = source.blocks[index]
        try:
            local_template = local_path(self.template_path.value).resolve()
            if local_template != Path(template.source_file).resolve():
                raise ValueError('Load the selected UIFONT template first.')
            updated = append_font_block(template, block)
        except ValueError as error:
            show_error(title, str(error))
            return
        self.capture_block()
        self.template = updated
        self.imported_font_blocks.append(dict(
            source_path=str(path.resolve()), source_block_index=index, font_name=block.name,
        ))
        appended = updated.blocks[-1]
        if appended.has_embedded_glyphs:
            self.configs[appended.block_index] = self.make_block_config(appended, {}, imported=True)
        self.update_block_list(appended.block_index)
        self.invalidate_preview()
        self.status.set_text(f'Appended {appended.name} as block {appended.block_index}.')

    def invalidate_preview(self) -> None:
        self.result = self.result_signature = None
        self.preview.clear()
        self.save_button.disable()

    def reset_template_state(self) -> None:
        self.template = None
        self.configs = {}
        self.imported_font_blocks = []
        self.active_block = None
        self.blocks.set_options({}, value=None)
        self.preserve_template_metrics.set_visibility(False)
        self.charset_editor.props(remove='disabled')
        self.invalidate_preview()

    def clear_template(self) -> None:
        self.capture_block()
        preset = self.presets[self.active_preset]
        self.reset_template_state()
        self.template_path.set_value('')
        self.set_charset(preset.get('standalone_charset_codepoints', ASCII))
        self.status.set_text('Standalone font atlas')

    def change_block(self) -> None:
        if self.blocks.value == self.active_block:
            return
        self.capture_block()
        self.active_block = self.blocks.value
        self.load_block()

    def load_block(self) -> None:
        self.charset_editor.props(remove='disabled')
        self.preserve_template_metrics.set_visibility(self.active_block in self.configs)
        if self.active_block in self.configs:
            config = self.configs[self.active_block]
            self.font.set_value(config.font_path)
            self.pixel_size.set_value(config.pixel_size)
            self.preserve_template_metrics.set_value(config.preserve_template_metrics)
            self.set_charset(config.charset_codepoints)
        elif self.active_block is not None:
            self.font.set_value('')
            self.set_charset([])
            self.charset_editor.props('disabled')

    def apply_font_to_all(self) -> None:
        if not self.configs or not self.font.value.strip():
            show_error('Apply source font', 'Load a template and select a source font first.')
            return
        self.capture_block()
        for config in self.configs.values():
            config.font_path = self.font.value.strip()
        self.status.set_text(f'Applied source font to {len(self.configs):,} template blocks')

    def select_codepoint(self, codepoint: int | None) -> None:
        self.selected_codepoint = codepoint

    def set_charset(self, values) -> None:
        self.charset = normalize_codepoints(values)
        self.selected_codepoint = None
        self.charset_table.replace([
            dict(id=value, codepoint=codepoint_label(value), glyph=glyph_char(value)) for value in self.charset
        ])

    def change_charset(self, operation: str) -> None:
        try:
            tokens = [token for token in re.split(r'[\s,;]+', self.codepoints.value.strip().upper()) if token]
            values = [int(token.removeprefix('U+').removeprefix('0X'), 16) for token in tokens]
            if any(not 0 <= value <= 0xFFFF for value in values):
                raise ValueError('Codepoints must be in the range U+0000–U+FFFF.')
            if operation == 'remove':
                remove = set(values) or {self.selected_codepoint}
                self.set_charset(value for value in self.charset if value not in remove)
            elif operation == 'replace':
                if self.selected_codepoint is None or not values:
                    raise ValueError('Select a glyph and enter its replacement codepoints.')
                index = self.charset.index(self.selected_codepoint)
                self.set_charset([*self.charset[:index], *values, *self.charset[index + 1:]])
            else:
                self.set_charset([*self.charset, *values])
        except ValueError as error:
            show_error('Edit charset', str(error))

    def remove_cjk(self) -> None:
        self.set_charset(value for value in self.charset if not replaceable(value))

    def reset_charset(self) -> None:
        if self.template is not None:
            block = next((block for block in self.template.blocks if block.block_index == self.active_block), None)
            if block is not None:
                self.set_charset(glyph.codepoint for glyph in block.glyphs)
                return
        self.set_charset(ASCII)

    async def import_charset(self, replace_cjk: bool) -> None:
        path = await pick_path(None, mode='file', suffix='.txt')
        if path is None:
            return
        imported = await self.tasks.run('Importing UTF-16BE charset', lambda _: read_charset(path))
        if imported is None:
            return
        if replace_cjk:
            current_set, imported_set = set(self.charset), set(imported)
            missing = [value for value in imported if value not in current_set]
            slots = [index for index, value in enumerate(self.charset) if replaceable(value) and value not in imported_set]
            if len(missing) > len(slots):
                show_error('Replace charset slots', f'{len(missing):,} replacements requested. {len(slots):,} CJK + Cyrillic slots are available.')
                return
            updated = self.charset.copy()
            for index, codepoint in zip(slots, missing):
                updated[index] = codepoint
            self.set_charset(updated)
        else:
            self.set_charset([*self.charset, *imported] if self.template is not None else imported)
        self.status.set_text(f'Imported {path} · {len(self.charset):,} codepoints')

    async def import_ace_text_charset(self) -> None:
        title = 'Import Codepoint by ACEText'
        template = self.template
        reference_value, content_value = self.ace_text_reference.value, self.ace_text_content.value
        try:
            if template is None or local_path(self.template_path.value).resolve() != Path(template.source_file).resolve():
                raise ValueError('Load the selected UIFONT template first.')
            reference = local_path(reference_value)
            content = local_path(content_value)
        except ValueError as error:
            show_error(title, str(error))
            return
        result = await self.tasks.run(
            'Resolving ACEText font bindings', lambda report: scan_ace_text_charsets(reference, content, template, report),
            cancellable=True,
        )
        if result is None:
            return
        if (
            self.template is not template or self.ace_text_reference.value != reference_value
            or self.ace_text_content.value != content_value
        ):
            show_error(title, 'The template or folders changed during the scan. Run the import again.')
            return

        self.capture_block()
        matched = set()
        updated_font_names = set()
        changed = 0
        unresolved_added = 0
        for config in self.configs.values():
            codepoints = result.by_font.get(config.font_name, set())
            include_unresolved = includes_unresolved_ace_text_codepoints(config.font_name)
            if not codepoints and not (include_unresolved and result.unresolved_codepoints):
                continue
            if config.font_name in result.by_font:
                matched.add(config.font_name)
            current = config.charset_codepoints
            imported = set(codepoints)
            if include_unresolved:
                unresolved_added += len(result.unresolved_codepoints - set(current))
                imported.update(result.unresolved_codepoints)
            updated = replace_ace_text_codepoints(current, imported, result.unresolved_codepoints)
            if updated != current:
                changed += 1
                updated_font_names.add(config.font_name)
            config.charset_codepoints = updated
        if self.active_block in self.configs and self.configs[self.active_block].font_name in updated_font_names:
            self.load_block()
        if changed:
            self.invalidate_preview()

        summary = (
            f'{result.file_count:,} ACEText files · {result.matched_count:,} entries matched'
            f' · {changed:,} font blocks changed · {unresolved_added:,} unresolved codepoints added to R40-and-smaller blocks'
        )
        self.status.set_text(summary)
        skipped = sorted(result.by_font.keys() - matched)
        if skipped or result.unresolved:
            with ui.dialog() as dialog, ui.card().classes('operation-card'):
                ui.label(title).classes('panel-title')
                ui.label(summary)
                with ui.scroll_area().classes('w-full h-64'):
                    if skipped:
                        ui.label('Fonts without an editable block in this template')
                        ui.label('\n'.join(skipped)).classes('muted whitespace-pre-wrap break-all')
                    if result.unresolved:
                        ui.label(f'{result.unresolved_count:,} entries with missing or ambiguous font bindings')
                        ui.label('Unresolved codepoints were added to every editable R40-or-smaller font block.')
                        ui.label('\n'.join(result.unresolved)).classes('muted whitespace-pre-wrap break-all')
                ui.button('Close', on_click=dialog.close).props('flat').classes('self-end')
            dialog.on('hide', dialog.delete)
            dialog.open()
        else:
            ui.notify(summary, type='positive')

    def build_signature(self) -> tuple:
        self.capture_block()
        options = (int(self.width.value or 0), int(self.height.value or 0), int(self.padding.value or 0))
        references = self.priority_reference_paths()
        if self.template is None:
            return (*options, self.font.value.strip(), int(self.pixel_size.value or 0), tuple(self.charset), references)
        sources = tuple(
            (key, config.font_path, config.pixel_size, tuple(config.charset_codepoints), config.preserve_template_metrics)
            for key, config in self.configs.items()
        )
        imported = tuple((entry['source_path'], entry['source_block_index']) for entry in self.imported_font_blocks)
        return (
            *options, self.template_path.value.strip(), sources, imported,
            references, self.output.value.strip() if references[0] else '',
        )

    def priority_reference_paths(self) -> tuple[str, str]:
        if self.override_uifont_priority.value:
            return self.ace_text_reference.value.strip(), self.tss_reference.value.strip()
        return '', ''

    def preview_template(self) -> UIFontContainer | None:
        template = self.template
        if self.template_path.value.strip() and (
            template is None or local_path(self.template_path.value).resolve() != Path(template.source_file).resolve()
        ):
            raise ValueError('Load the selected UIFONT template first.')
        return template

    def preview_font_configs(self) -> dict[int, UIFontBuildConfig]:
        return {
            key: replace(
                config, font_path=str(local_path(config.font_path)) if config.font_path else '',
                charset_codepoints=config.charset_codepoints.copy(),
            )
            for key, config in self.configs.items()
        }

    async def generate(self) -> None:
        try:
            template = self.preview_template()
            output = local_path(self.output.value)
            reference, tss_reference = self.priority_reference_paths()
            if (reference or tss_reference) and template is None:
                raise ValueError('Load a UIFONT template to set its priority.')
            reference_dir = local_path(reference) if reference else None
            tss_reference_dir = local_path(tss_reference) if tss_reference else None
            signature = self.build_signature()
            width, height, padding = signature[:3]
            font = local_path(self.font.value) if template is None else None
            configs = self.preview_font_configs()
            charset = ''.join(chr(value) for value in self.charset)
            pixel_size = int(self.pixel_size.value or 0)
        except ValueError as error:
            show_error('Generate font preview', str(error))
            return

        if reference_dir is not None or tss_reference_dir is not None:
            self.invalidate_preview()

        def build(report):
            if template is None:
                result = generate_atlas(font, charset, pixel_size, width, height, padding, report)
            else:
                priority = None
                if reference_dir is not None or tss_reference_dir is not None:
                    output_file = output / Path(template.source_file).name
                    priority = next_uifont_priority(
                        reference_dir, report, output_file=output_file, tss_directory=tss_reference_dir,
                    )
                result = build_uifont_package(template, configs, output, width, height, padding, report, priority=priority)
            return result, image_url(result.atlas_image)

        generated = await self.tasks.run('Generating font atlas', build, cancellable=True)
        if generated is not None:
            self.result, source = generated
            self.result_signature = signature
            self.preview.clear()
            with self.preview:
                ui.image(source).props('fit=contain').classes('font-atlas w-full')
                result = self.result
                if isinstance(result, AtlasResult):
                    key_values((('Atlas', f'{result.atlas_width} × {result.atlas_height}'), ('Glyphs', len(result.glyphs))))
                    table = EntryTable(
                        (('glyph', 'Glyph'), ('codepoint', 'Codepoint'), ('position', 'Position'),
                         ('size', 'Ink size'), ('bearing', 'Bearing'), ('advance', 'Advance')),
                        lambda _: None,
                    )
                    table.replace([
                        dict(id=index, glyph=glyph_char(glyph.codepoint), codepoint=codepoint_label(glyph.codepoint),
                             position=f'{glyph.atlas_x}, {glyph.atlas_y}', size=f'{glyph.width} × {glyph.height}',
                             bearing=f'{glyph.bearing_x}, {glyph.bearing_y}', advance=glyph.advance_x)
                        for index, glyph in enumerate(result.glyphs)
                    ])
                else:
                    key_values((
                        ('Pages', len(result.atlas_pages)), ('Fallback glyphs', result.debug_metadata['fallback_glyph_count']),
                        ('Packing', result.debug_metadata['packing_mode']),
                        ('UIFONT priority', f'0x{be32(result.uifont_bytes, UIFONT_PRIORITY_OFFSET):08X}'),
                    ))
            self.save_button.enable()
            self.status.set_text('Atlas preview ready')
            payload = self.payload()
            try:
                write_json(FONT_CONFIG, payload)
            except OSError as error:
                self.status.set_text(f'Atlas preview ready · presets could not be saved: {error}')

    async def remove_unavailable_codepoints(self) -> None:
        title = 'Remove Unavailable Codepoint'
        preset = self.active_preset
        try:
            template = self.preview_template()
            if template is None:
                raise ValueError('Load a UIFONT template first.')
            signature = self.build_signature()
            configs = self.preview_font_configs()
        except ValueError as error:
            show_error(title, str(error))
            return
        removed = await self.tasks.run(
            title, lambda report: find_unavailable_codepoints(template, configs, report), cancellable=True,
        )
        if removed is None:
            return
        if self.active_preset != preset or self.template is not template or self.build_signature() != signature:
            show_error(title, 'The font settings changed during the check. Run it again.')
            return
        for index, codepoints in removed.items():
            config = self.configs[index]
            config.charset_codepoints = [value for value in config.charset_codepoints if value not in codepoints]
        if self.active_block in removed:
            self.set_charset(self.configs[self.active_block].charset_codepoints)
        if removed:
            self.invalidate_preview()
        count = sum(map(len, removed.values()))
        summary = (
            f'Removed {count:,} codepoints from {len(removed):,} font blocks.'
            if removed else 'No unavailable codepoints found.'
        )
        self.status.set_text(summary)
        with ui.dialog() as dialog, ui.card().classes('operation-card'):
            ui.label(title).classes('panel-title')
            ui.label(summary)
            if removed:
                with ui.scroll_area().classes('w-full h-64'):
                    for index, codepoints in removed.items():
                        name = self.configs[index].font_name
                        ui.label(f'{index} · {name} ({len(codepoints):,})').classes('font-semibold')
                        ui.label(', '.join(map(codepoint_label, sorted(codepoints)))).classes('muted break-words pb-3')
            ui.button('Close', on_click=dialog.close).props('flat').classes('self-end')
        dialog.on('hide', dialog.delete)
        dialog.open()

    async def save(self) -> None:
        result = self.result
        if result is None or self.result_signature != self.build_signature():
            show_error('Save font', 'Generate a new preview for the current settings.')
            return
        try:
            output = local_path(self.output.value).resolve()
        except ValueError as error:
            show_error('Save font', str(error))
            return
        if isinstance(result, UIFontBuildResult) and output == Path(result.template_path).parent.resolve():
            show_error('Save font', 'Choose an output folder separate from the UIFONT template.')
            return
        source_folders = {local_path(entry['source_path']).resolve().parent for entry in self.imported_font_blocks}
        if output in source_folders:
            show_error('Save font', 'Choose an output folder separate from the imported UIFONT sources.')
            return
        existing = {output / name for name in output_names(result) if (output / name).exists()}
        if existing and not await confirm('Overwrite font output?', '\n'.join(map(str, sorted(existing)[:12])), 'Save output'):
            return
        paths = await self.tasks.run('Saving font output', lambda _: save_font(result, output, existing))
        if paths is not None:
            self.status.set_text(f'Saved {len(paths):,} files to {output}')
