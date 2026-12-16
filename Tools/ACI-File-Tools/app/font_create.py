from __future__ import annotations

from dataclasses import asdict, replace
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from nicegui import ui

from app.aci_font_tools.atlas_generator import AtlasResult, build_ascii_charset, generate_atlas, save_result
from app.aci_font_tools.uifont_builder import (
    UIFontBuildConfig, UIFontBuildResult, _is_cjk_or_kana_codepoint, build_uifont_package, save_uifont_package,
)
from app.aci_font_tools.uifont_parser import parse_uifont
from app.font_view import codepoint_label, glyph_char, image_url
from app.localization import CONFIG_DIR, choose_output, read_json, write_json
from app.ui_common import OUTPUT_DIR, EntryTable, Tasks, confirm, key_values, local_path, path_field, pick_path, show_error


FONT_CONFIG = CONFIG_DIR / 'uifont_creation_config.json'
ASCII = [ord(char) for char in build_ascii_charset()]


def default_preset(name: str = 'Default') -> dict:
    return dict(
        preset_name=name, template_uifont_path='', output_dir=str(OUTPUT_DIR / 'fonts'), selected_font_path='',
        max_width=1024, max_height=1024, pixel_size=32, padding=1, selected_block_index=None,
        standalone_charset_codepoints=ASCII.copy(), template_font_configs=[],
    )


def read_presets(payload: object) -> tuple[list[dict], int]:
    if not isinstance(payload, dict):
        raise ValueError('Font presets must be a JSON object.')
    presets = payload.get('presets')
    if not isinstance(presets, list) or not presets:
        return [{**default_preset(str(payload.get('export_folder') or 'Default')), **payload}], 0
    restored = [
        {**default_preset(f'Preset {index + 1}'), **preset}
        for index, preset in enumerate(presets) if isinstance(preset, dict)
    ] or [default_preset()]
    index = payload.get('selected_preset')
    return restored, index if type(index) is int and 0 <= index < len(restored) else 0


def normalize_codepoints(values) -> list[int]:
    return list(dict.fromkeys(value for value in values if type(value) is int and 0 <= value <= 0xFFFF))


def replaceable(codepoint: int) -> bool:
    return _is_cjk_or_kana_codepoint(codepoint) or any(
        start <= codepoint <= end for start, end in ((0x0400, 0x052F), (0x1C80, 0x1C8F), (0x2DE0, 0x2DFF), (0xA640, 0xA69F))
    )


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
    names = output_names(result)
    directory = directory.resolve()
    targets = [directory / name for name in names]
    for path in targets:
        if not path.resolve().is_relative_to(directory):
            raise ValueError(f'Font output is outside the selected folder: {path}')
        if path.is_dir() or (path.exists() and path not in allow_replace):
            raise FileExistsError(f'Output already exists: {path}')
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.aci-font-', dir=directory) as temporary:
        staged = Path(temporary)
        if isinstance(result, AtlasResult):
            save_result(result, staged)
            result.atlas_image.save(staged / 'atlas.png')
            write_json(staged / 'atlas.json', result.to_metadata())
        else:
            save_uifont_package(replace(result, output_root=str(staged)))
        for name, path in zip(names, targets):
            path.parent.mkdir(parents=True, exist_ok=True)
            (staged / name).replace(path)
    return targets


class UIFontCreatePage:
    def __init__(self, tasks: Tasks) -> None:
        self.tasks = tasks
        self.presets = [default_preset()]
        self.active_preset = 0
        self.template = None
        self.active_block = None
        self.configs: dict[int, UIFontBuildConfig] = {}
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
                self.blocks = ui.select({}, label='Template font block', on_change=self.change_block).props('outlined dense').classes('grow')
            self.status = ui.label('Choose a source font or load a UIFONT template.').classes('muted break-all')

        with ui.element('div').classes('inspection-layout'):
            with ui.column().classes('panel min-w-0 gap-3'):
                ui.label('Source font and charset').classes('panel-title')
                self.font = path_field('Source font (TTF / OTF)', mode='file')
                with ui.row().classes('w-full items-center gap-2'):
                    self.pixel_size = self.number('Pixel size', 32, 1, 512)
                    self.width = self.number('Max width', 1024, 32, 16384)
                    self.height = self.number('Max height', 1024, 32, 16384)
                    self.padding = self.number('Padding', 1, 0, 64)
                    ui.button('Apply font to all blocks', on_click=self.apply_font_to_all).props('flat')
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

    def capture_preset(self) -> dict:
        self.capture_block()
        previous = self.presets[self.active_preset]
        return dict(
            preset_name=self.preset_name.value.strip() or 'Default', template_uifont_path=self.template_path.value.strip(),
            output_dir=self.output.value.strip(), selected_font_path=self.font.value.strip(),
            max_width=int(self.width.value or 0), max_height=int(self.height.value or 0),
            pixel_size=int(self.pixel_size.value or 0), padding=int(self.padding.value or 0),
            selected_block_index=self.active_block if self.active_block is not None else previous.get('selected_block_index'),
            standalone_charset_codepoints=(
                self.charset.copy() if self.template is None and not self.template_path.value.strip()
                else previous.get('standalone_charset_codepoints', ASCII.copy())
            ),
            template_font_configs=[asdict(config) for config in self.configs.values()],
        )

    def payload(self) -> dict:
        self.presets[self.active_preset] = self.capture_preset()
        return dict(version=2, selected_preset=self.active_preset, presets=self.presets)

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
        template = await self.tasks.run('Opening UIFONT template', lambda _: parse_uifont(path))
        if template is None:
            return
        if self.template is None:
            self.presets[self.active_preset]['standalone_charset_codepoints'] = self.charset.copy()
        self.reset_template_state()
        self.template = template
        restored = {
            entry['block_index']: entry for entry in (restore or {}).get('template_font_configs', [])
            if isinstance(entry, dict) and type(entry.get('block_index')) is int
        }
        for block in template.blocks:
            if not block.has_embedded_glyphs:
                continue
            entry = restored.get(block.block_index, {})
            suffix = re.search(r'\d+$', block.name)
            inferred_size = int(suffix[0]) if suffix else (round(block.metrics_raw[3] / 64) if len(block.metrics_raw) > 3 else 0)
            charset = normalize_codepoints(entry.get('charset_codepoints', [glyph.codepoint for glyph in block.glyphs]))
            self.configs[block.block_index] = UIFontBuildConfig(
                block.block_index, block.name, str(entry.get('font_path', self.font.value) or ''),
                max(1, int(entry.get('pixel_size') or inferred_size or self.pixel_size.value or 32)), charset,
            )
        preferred = (restore or {}).get('selected_block_index')
        self.active_block = preferred if preferred in self.configs else next(iter(self.configs), None)
        self.blocks.set_options(
            {key: f'{key} · {config.font_name}' for key, config in self.configs.items()}, value=self.active_block,
        )
        self.load_block()
        self.status.set_text(f'Loaded {path} · {len(self.configs):,} editable blocks')

    def reset_template_state(self) -> None:
        self.template = None
        self.configs = {}
        self.active_block = None
        self.blocks.set_options({}, value=None)
        self.result = None
        self.preview.clear()
        self.save_button.disable()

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
        if self.active_block in self.configs:
            config = self.configs[self.active_block]
            self.font.set_value(config.font_path)
            self.pixel_size.set_value(config.pixel_size)
            self.set_charset(config.charset_codepoints)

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

    def build_signature(self) -> tuple:
        self.capture_block()
        options = (int(self.width.value or 0), int(self.height.value or 0), int(self.padding.value or 0))
        if self.template is None:
            return (*options, self.font.value.strip(), int(self.pixel_size.value or 0), tuple(self.charset))
        sources = tuple(
            (key, config.font_path, config.pixel_size, tuple(config.charset_codepoints)) for key, config in self.configs.items()
        )
        return (*options, self.template_path.value.strip(), sources)

    async def generate(self) -> None:
        try:
            template = self.template
            if self.template_path.value.strip() and (
                template is None or local_path(self.template_path.value).resolve() != Path(template.source_file).resolve()
            ):
                raise ValueError('Load the selected UIFONT template first.')
            output = local_path(self.output.value)
            signature = self.build_signature()
            width, height, padding = signature[:3]
            font = local_path(self.font.value) if template is None else None
            configs = {
                key: replace(config, font_path=str(local_path(config.font_path)), charset_codepoints=config.charset_codepoints.copy())
                for key, config in self.configs.items()
            }
            charset = ''.join(chr(value) for value in self.charset)
            pixel_size = int(self.pixel_size.value or 0)
        except ValueError as error:
            show_error('Generate font preview', str(error))
            return

        def build(report):
            if template is None:
                result = generate_atlas(font, charset, pixel_size, width, height, padding, report)
            else:
                result = build_uifont_package(template, configs, output, width, height, padding, report)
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
                    ))
            self.save_button.enable()
            self.status.set_text('Atlas preview ready')
            payload = self.payload()
            try:
                write_json(FONT_CONFIG, payload)
            except OSError as error:
                self.status.set_text(f'Atlas preview ready · presets could not be saved: {error}')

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
        existing = {output / name for name in output_names(result) if (output / name).exists()}
        if existing and not await confirm('Overwrite font output?', '\n'.join(map(str, sorted(existing)[:12])), 'Save output'):
            return
        paths = await self.tasks.run('Saving font output', lambda _: save_font(result, output, existing))
        if paths is not None:
            self.status.set_text(f'Saved {len(paths):,} files to {output}')
