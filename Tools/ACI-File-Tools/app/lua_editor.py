from __future__ import annotations

from asyncio import Lock
from dataclasses import dataclass
from pathlib import Path

from nicegui import ui

from app.aci_lua import LUA_BYTECODE_SIGNATURE, compile_aci_lua, decompile_aci_lua
from app.localization import write_file
from app.ui_common import INPUT_DIR, OUTPUT_DIR, Tasks, confirm, local_path, path_field, pick_path, show_error


UTF8_BOM = b'\xef\xbb\xbf'


def decode_lua_source(data: bytes) -> tuple[str, bool, str]:
    if data.startswith(LUA_BYTECODE_SIGNATURE):
        raise ValueError('Expected Lua source, found compiled Lua bytecode.')

    has_bom = data.startswith(UTF8_BOM)
    source_bytes = data[len(UTF8_BOM):] if has_bom else data
    try:
        text = source_bytes.decode('utf-8')
    except UnicodeDecodeError as error:
        raise ValueError('Lua source must be encoded as UTF-8.') from error

    newline = '\r\n' if b'\r\n' in source_bytes else '\n'
    return text.replace('\r\n', '\n').replace('\r', '\n'), has_bom, newline


def encode_lua_source(text: str, *, has_bom: bool, newline: str) -> bytes:
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    if newline != '\n':
        normalized = normalized.replace('\n', newline)
    encoded = normalized.encode('utf-8')
    return UTF8_BOM + encoded if has_bom else encoded


@dataclass(frozen=True)
class LuaDocument:
    text: str
    has_bom: bool = False
    newline: str = '\n'
    bytecode: bool = False
    assembly: bool = False


def load_lua(path: Path, *, disassemble: bool = False) -> LuaDocument:
    data = path.read_bytes()
    if disassemble or data.startswith(LUA_BYTECODE_SIGNATURE):
        text = decompile_aci_lua(data, disassemble=disassemble)
        return LuaDocument(text, bytecode=True, assembly=disassemble)
    return LuaDocument(*decode_lua_source(data), assembly=path.suffix.lower() == '.lasm')


def write_lua_source(path: Path, payload: bytes) -> Path:
    try:
        with path.open('rb') as file:
            if file.read(len(LUA_BYTECODE_SIGNATURE)) == LUA_BYTECODE_SIGNATURE:
                raise ValueError('Choose a source file path. Use Compile ACI Lua to replace bytecode.')
    except FileNotFoundError:
        pass
    return write_file(path, lambda staged: staged.write_bytes(payload))


class LuaEditorPage:
    def __init__(self, tasks: Tasks) -> None:
        self.tasks = tasks
        self.operation = Lock()
        self.path: Path | None = None
        self.bytecode_path: Path | None = None
        self.has_bom = False
        self.newline = '\n'
        self.assembly = False
        self.saved_text = ''

        with ui.column().classes('panel w-full gap-3'):
            self.path_field = path_field('Lua file', mode='file', start=INPUT_DIR)
            self.path_field.on('keydown.enter', self.open_file)
            with ui.row().classes('w-full items-center gap-2'):
                ui.button('Open / Decompile', icon='folder_open', on_click=self.open_file).props('unelevated')
                ui.button('Open as assembly', on_click=lambda: self.open_file(disassemble=True)).props('flat')
                self.save_button = ui.button('Save', icon='save', on_click=self.save).props('outline').disable()
                ui.button('Save source as', icon='drive_file_rename_outline', on_click=self.save_as).props('outline')
                self.compile_button = ui.button('Compile ACI Lua', icon='build', on_click=self.compile).props('outline')
            self.status = ui.label('Open Lua source or ACI bytecode.').classes('muted break-all')
            self.modified = ui.label('Unsaved source changes').classes('text-primary')
            self.modified.set_visibility(False)
            self.editor = ui.codemirror(
                value='', language='lua', theme='dark', line_wrapping=True, on_change=lambda _: self.update_dirty(),
            ).classes('w-full lua-editor')

    async def open_file(self, *, disassemble: bool = False) -> None:
        async with self.operation:
            try:
                path = local_path(self.path_field.value)
            except ValueError as error:
                show_error('Open Lua', str(error))
                return
            result = await self.tasks.run('Opening Lua', lambda _: load_lua(path, disassemble=disassemble))
            if result is None:
                return
            if self.editor.value != self.saved_text and not await confirm(
                'Discard unsaved changes?', 'The current Lua source has unsaved changes.', 'Discard',
            ):
                return
            self.path = None if result.bytecode else path
            self.bytecode_path = path if result.bytecode else None
            self.has_bom, self.newline = result.has_bom, result.newline
            self.assembly = result.assembly
            self.saved_text = result.text
            self.editor.set_language(None if result.assembly else 'lua')
            self.editor.set_value(result.text)
            self.compile_button.set_text('Assemble ACI Lua' if result.assembly else 'Compile ACI Lua')
            self.update_dirty()
            if disassemble:
                self.status.set_text(f'Disassembled {path}')
            elif result.bytecode:
                self.status.set_text(f'Decompiled {path} · Review the recovered source or use assembly for direct bytecode edits.')
            else:
                self.status.set_text(f'Opened {path}')

    def update_dirty(self) -> None:
        dirty = self.editor.value != self.saved_text
        self.save_button.set_enabled(dirty and self.path is not None)
        self.modified.set_visibility(dirty)

    async def save(self) -> None:
        async with self.operation:
            if self.path is not None:
                await self.write_current(self.path)

    async def save_as(self) -> None:
        async with self.operation:
            suffix = '.lasm' if self.assembly else '.lua'
            stem = self.bytecode_path.stem if self.bytecode_path else 'script'
            name = f'{stem}.decompiled.lua' if self.bytecode_path and not self.assembly else stem + suffix
            target = await self.pick_output(self.path or OUTPUT_DIR / name, suffix)
            if target is None:
                return
            same_file = self.path is not None and target.resolve() == self.path.resolve()
            if target.exists() and not same_file and not await confirm('Overwrite Lua source?', str(target), 'Overwrite'):
                return
            await self.write_current(target)

    async def write_current(self, target: Path) -> None:
        text = self.editor.value
        payload = encode_lua_source(text, has_bom=self.has_bom, newline=self.newline)
        result = await self.tasks.run('Saving Lua source', lambda _: write_lua_source(target, payload))
        if result is None:
            return

        self.path = target
        self.path_field.set_value(str(target))
        self.saved_text = text
        self.update_dirty()
        self.status.set_text(f'Saved source to {target}')

    async def compile(self) -> None:
        async with self.operation:
            source = self.editor.value
            stem = self.path.stem if self.path else 'script'
            name = self.bytecode_path.name if self.bytecode_path else f'{stem}.compiled.lua'
            target = await self.pick_output(OUTPUT_DIR / name, '.lua')
            if target is None:
                return
            if target.exists() and not await confirm('Overwrite with ACI bytecode?', str(target), 'Overwrite'):
                return

            def build(_):
                data = compile_aci_lua(source, assembly=self.assembly)
                return write_file(target, lambda staged: staged.write_bytes(data))

            action = 'Assembling' if self.assembly else 'Compiling'
            if await self.tasks.run(f'{action} ACI Lua', build) is not None:
                self.status.set_text(f'Wrote ACI Lua 5.1 bytecode to {target}')

    @staticmethod
    async def pick_output(default: Path, suffix: str) -> Path | None:
        target = await pick_path(default, mode='save', suffix=suffix, start=default.parent)
        if target is not None and target.suffix.lower() != suffix:
            show_error('Choose Lua output', f'Choose a file name ending in {suffix}.')
            return None
        return target
