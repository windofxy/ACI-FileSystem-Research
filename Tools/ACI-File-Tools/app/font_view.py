from __future__ import annotations

import base64
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw
from nicegui import background_tasks, run, ui

from app.aci_font_tools.nut_tools import load_nut_image
from app.aci_font_tools.uifont_parser import UIFontGlyph, parse_uifont
from app.ui_common import EntryTable, Tasks, key_values, local_path, path_field, show_error


def codepoint_label(codepoint: int) -> str:
    return f'U+{codepoint:04X}'


def glyph_char(codepoint: int) -> str:
    char = chr(codepoint)
    return char if char.isprintable() and not char.isspace() else '—'


def image_url(image: Image.Image) -> str:
    preview = image.copy()
    preview.thumbnail((1280, 900), Image.Resampling.LANCZOS)
    with BytesIO() as buffer:
        preview.save(buffer, format='PNG')
        return 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')


@lru_cache(maxsize=4)
def read_atlas(path: Path, modified_ns: int) -> Image.Image:
    if path.suffix.lower() == '.nut':
        return load_nut_image(path).convert('RGBA')
    with Image.open(path) as image:
        return image.convert('RGBA')


def build_atlas_preview(
    path: Path, glyph: UIFontGlyph | None, crop: bool,
) -> tuple[str, tuple[int, int]]:
    original = read_atlas(path, path.stat().st_mtime_ns)
    image = original
    if glyph is not None:
        x, y = glyph.atlas_x, glyph.atlas_y
        width, height = max(1, glyph.ink_width_px), max(1, glyph.ink_height_px)
        if crop:
            image = original.crop((x, y, x + width, y + height))
        else:
            image = original.copy()
            ImageDraw.Draw(image).rectangle((x, y, x + width - 1, y + height - 1), outline='#ffb35a', width=2)
    return image_url(image), original.size


class UIFontViewPage:
    def __init__(self, tasks: Tasks) -> None:
        self.tasks = tasks
        self.container = None
        self.block = None
        self.glyph = None
        self.preview_revision = 0
        with ui.column().classes('panel w-full gap-3'):
            self.path = path_field('UIFONT file', mode='file', suffix='.uifont')
            self.path.on('keydown.enter', self.load)
            with ui.row().classes('w-full items-center gap-2'):
                ui.button('Load UIFONT', icon='folder_open', on_click=self.load).props('unelevated')
                self.blocks = ui.select({}, label='Font block', on_change=self.change_block).props('outlined dense').classes('grow')
                self.query = ui.input('Glyph or codepoint', on_change=self.render_glyphs).props('outlined dense debounce=180')
            self.status = ui.label('Choose a UIFONT file.').classes('muted break-all')
        with ui.element('div').classes('inspection-layout'):
            with ui.column().classes('panel min-w-0 gap-3'):
                ui.label('Glyphs').classes('panel-title')
                self.table = EntryTable((('codepoint', 'Codepoint'), ('glyph', 'Glyph'), ('page', 'Page'), ('size', 'Ink size')), self.select_glyph)
                self.details = ui.column().classes('w-full gap-2')
            with ui.column().classes('panel min-w-0 gap-3'):
                with ui.row().classes('w-full items-center justify-between'):
                    ui.label('Atlas').classes('panel-title')
                    self.crop = ui.toggle({'full': 'Full atlas', 'crop': 'Glyph crop'}, value='full', on_change=self.request_preview)
                with ui.label('Load a UIFONT to see its atlas.').classes('muted break-all') as self.atlas_info:
                    self.atlas_tip = ui.tooltip('')
                self.atlas = ui.image().props('fit=contain').classes('font-atlas w-full')
                self.atlas.set_visibility(False)

    async def load(self) -> None:
        try:
            path = local_path(self.path.value)
        except ValueError as error:
            show_error('Load UIFONT', str(error))
            return
        container = await self.tasks.run('Opening UIFONT', lambda _: parse_uifont(path))
        if container is not None:
            self.container = container
            self.query.set_value('')
            page_count = len(container.nut1_paths.keys() | container.atlas_paths.keys())
            self.status.set_text(
                f'{len(container.blocks):,} blocks · {page_count:,} atlas {"page" if page_count == 1 else "pages"}'
            )
            selected = next((block for block in container.blocks if block.glyphs), None)
            if selected is None and container.blocks:
                selected = container.blocks[0]
            self.block = selected
            self.blocks.set_options(
                {block.block_index: f'{block.block_index} · {block.name} ({block.glyph_count:,} glyphs)' for block in container.blocks},
                value=selected.block_index if selected else None,
            )
            self.render_glyphs()

    def change_block(self) -> None:
        if self.container is not None:
            self.block = next((block for block in self.container.blocks if block.block_index == self.blocks.value), None)
            self.render_glyphs()

    def render_glyphs(self) -> None:
        query = self.query.value.strip().casefold()
        glyphs = self.block.glyphs if self.block is not None else []
        rows = [
            dict(id=index, codepoint=codepoint_label(glyph.codepoint), glyph=glyph_char(glyph.codepoint),
                 page=glyph.atlas_page_index, size=f'{glyph.ink_width_px} × {glyph.ink_height_px}')
            for index, glyph in enumerate(glyphs)
            if not query or query in codepoint_label(glyph.codepoint).casefold() or query == glyph_char(glyph.codepoint).casefold()
            or query == f'0x{glyph.codepoint:04x}'
        ]
        visible = [row['id'] for row in rows if glyphs[row['id']].ink_width_px and glyphs[row['id']].ink_height_px]
        initial = next((index for index in visible if glyphs[index].codepoint == ord('A')), None)
        if initial is None:
            initial = visible[0] if visible else (rows[0]['id'] if rows else None)
        self.table.replace(rows, initial)
        self.select_glyph(initial)

    def select_glyph(self, index: int | None) -> None:
        block = self.block
        self.glyph = block.glyphs[index] if block is not None and index is not None else None
        self.details.clear()
        with self.details:
            if block is not None:
                with ui.expansion('Font block metadata').classes('w-full'):
                    key_values((
                        ('Name', block.name), ('Offset', hex(block.block_offset)), ('Next block', hex(block.next_offset)),
                        ('Glyph data offset', hex(block.glyph_data_offset)), ('Metrics', block.metrics_raw),
                        ('Page entries', ', '.join(f'{entry.page_index}: {entry.start}+{entry.count}' for entry in block.page_entries)),
                    ))
            if self.glyph is not None:
                glyph = self.glyph
                key_values((
                    ('Codepoint', codepoint_label(glyph.codepoint)), ('Atlas position', f'{glyph.atlas_x}, {glyph.atlas_y}'),
                    ('Offset X', glyph.offset_x_px), ('Ascent', glyph.ascent_px), ('Advance X', glyph.advance_x_px),
                    ('Class', hex(glyph.class_byte)), ('Raw record', glyph.raw_bytes.hex(' ')),
                ))
        self.request_preview()

    def request_preview(self) -> None:
        self.preview_revision += 1
        background_tasks.create(self.render_preview(self.preview_revision))

    async def render_preview(self, revision: int) -> None:
        block, glyph, container = self.block, self.glyph, self.container
        source = (glyph.nut1_path or glyph.atlas_path) if glyph is not None else ''
        if not source and block is not None:
            source = block.nut1_path or block.atlas_path
        if not source and container is not None:
            source = container.nut1_path or container.atlas_path
        if not source:
            self.atlas.set_visibility(False)
            self.atlas_info.set_text('No sibling NUT or PNG atlas found.' if container else 'Load a UIFONT to see its atlas.')
            self.atlas_tip.set_text('')
            return
        try:
            rendered = await run.io_bound(build_atlas_preview, Path(source), glyph, self.crop.value == 'crop')
        except (OSError, ValueError) as error:
            if revision == self.preview_revision:
                self.atlas.set_visibility(False)
                self.atlas_info.set_text(f'Cannot preview {Path(source).name} · {error}')
            return
        if rendered is not None and revision == self.preview_revision:
            data, (width, height) = rendered
            self.atlas.set_source(data)
            self.atlas.set_visibility(True)
            path = Path(source)
            glyph_size = f' · {glyph.ink_width_px} × {glyph.ink_height_px} glyph' if glyph and self.crop.value == 'crop' else ''
            self.atlas_info.set_text(f'{path.name} · {width:,} × {height:,} atlas{glyph_size}')
            self.atlas_tip.set_text(source)
