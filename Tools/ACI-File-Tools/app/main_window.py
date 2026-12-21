from functools import partial
from pathlib import Path

from nicegui import ui

from app.ace_text_merge_page import ACETextMergePage
from app.diff_page import DiffPage
from app.explorer import ExplorerPage
from app.font_create import UIFontCreatePage
from app.font_view import UIFontViewPage
from app.game_event_page import GameEventPage
from app.lua_editor import LuaEditorPage
from app.mission_page import MissionPage
from app.packer import PackerPage
from app.text_pages import ACETablePage, ACETextPage
from app.theme import APP_STYLE
from app.translation_page import TranslationPage
from app.ui_common import Tasks


TOOLS = {
    'PAC/TSS Explorer': ('inventory_2', 'Browse the effective FHM roots from PAC and TSS folders.'),
    'FHM Explorer': ('account_tree', 'Inspect and export items from standalone FHM files.'),
    'Mission': ('flight', 'Inspect and edit missions or add regular co-op entries for Special Raid Missions.'),
    'PAC/TSS Packer': ('archive', 'Preview exported FHM roots and pack them as PAC or TSS.'),
    'FHM Packer': ('create_new_folder', 'Build a standalone FHM from a local folder tree.'),
    'PAC Diff': ('difference', 'Compare original and rebuilt PAC roots by HashID.'),
    'UIFont View': ('font_download', 'Inspect UIFONT blocks, glyph metrics and NUT atlas pages.'),
    'UIFont Create': ('format_size', 'Create a standalone atlas or rebuild a UIFONT package from a template.'),
    'ACEText View': ('subtitles', 'Inspect ACT strings and convert between ACT, JSON and ParaTranz.'),
    'ACEText Translate': ('translate', 'Apply ParaTranz translations to multiple ACTs and export UTF-16BE charsets.'),
    'ACEText Merge': ('merge', 'Merge translated ACT entries into a shared ACT and optionally restore the originals.'),
    'ACETable View': ('table_rows', 'Inspect LVST rows and columns and export JSON.'),
    'ACETable Edit': ('edit_note', 'Edit LVST cells, validate their encoding and export a rebuilt table.'),
    'Game Events': ('event_available', 'Inspect effective PAC/TSS event configuration and edit activity windows.'),
    'Lua Editor': ('code', 'Edit Lua source and decompile or compile ACI Lua 5.1 bytecode.'),
}


def index() -> None:
    ui.add_css(APP_STYLE)
    ui.colors(primary='#f1b874', secondary='#8ea8b3', accent='#80c4c0')
    tasks = Tasks()
    views = {}
    nav_buttons = {}
    selected = None
    table_editor = None
    table_viewer = None

    async def open_table_editor(path: Path, *, packed_time: bool = False, source_data: bytes | None = None) -> None:
        switch('ACETable Edit')
        assert table_editor is not None
        await table_editor.open_file(path, packed_time=packed_time, source_data=source_data)

    async def open_table_viewer(path: Path, *, source_data: bytes | None = None) -> None:
        switch('ACETable View')
        assert table_viewer is not None
        await table_viewer.open_file(path, packed_time=True, source_data=source_data)

    def switch(name: str) -> None:
        nonlocal selected, table_editor, table_viewer
        if name == selected:
            return
        if selected is not None:
            views[selected].set_visibility(False)
            nav_buttons[selected].classes(remove='active')
            nav_buttons[selected].props(remove='aria-current=page')
        selected = name
        title.set_text(name)
        description.set_text(TOOLS[name][1])
        if name not in views:
            with body, ui.column().classes('w-full gap-4') as view:
                if name.endswith('Explorer'):
                    ExplorerPage(tasks, standalone=name == 'FHM Explorer')
                elif name == 'Mission':
                    MissionPage(tasks)
                elif name == 'FHM Packer':
                    PackerPage(tasks, standalone=True)
                elif name == 'PAC Diff':
                    DiffPage(tasks)
                elif name == 'UIFont View':
                    UIFontViewPage(tasks)
                elif name == 'UIFont Create':
                    UIFontCreatePage(tasks)
                elif name == 'ACEText View':
                    ACETextPage(tasks)
                elif name == 'ACEText Translate':
                    TranslationPage(tasks)
                elif name == 'ACEText Merge':
                    ACETextMergePage(tasks)
                elif name == 'ACETable View':
                    table_viewer = ACETablePage(tasks, edit=False, open_editor=open_table_editor)
                elif name == 'ACETable Edit':
                    table_editor = ACETablePage(tasks, edit=True)
                elif name == 'Game Events':
                    GameEventPage(tasks, open_table_viewer)
                elif name == 'Lua Editor':
                    LuaEditorPage(tasks)
            views[name] = view
        views[name].set_visibility(True)
        nav_buttons[name].classes(add='active').props('aria-current=page')

    with ui.left_drawer(value=True, fixed=True).props('width=238 breakpoint=850 bordered').classes('sidebar') as drawer:
        with ui.row().classes('brand items-center no-wrap gap-3'):
            ui.icon('folder_zip').classes('brand-icon')
            with ui.column().classes('gap-0'):
                ui.label('ACI File Tools').classes('brand-title')
                ui.label('Ace Combat Infinity').classes('brand-subtitle')
        for group, names in (
            ('Explore', ('PAC/TSS Explorer', 'FHM Explorer')),
            ('Pack', ('PAC/TSS Packer', 'FHM Packer')),
            ('Compare', ('PAC Diff',)),
            ('Game Configuration', ('Mission', 'Game Events')),
            ('Fonts', ('UIFont View', 'UIFont Create')),
            ('Text', ('ACEText View', 'ACEText Translate', 'ACEText Merge', 'ACETable View', 'ACETable Edit')),
            ('Scripts', ('Lua Editor',)),
        ):
            with ui.column().classes('nav-group w-full gap-1'):
                ui.label(group).classes('nav-title')
                for name in names:
                    nav_buttons[name] = ui.button(name, icon=TOOLS[name][0], color=None, on_click=partial(switch, name)).props(
                        'flat no-caps align=left',
                    ).classes('nav-button w-full')
    with ui.column().classes('workbench'):
        with ui.row().classes('page-header items-start no-wrap'):
            ui.button(icon='menu', on_click=drawer.toggle).props('round flat aria-label="Toggle navigation"').classes('menu-button').tooltip('Toggle navigation')
            with ui.column().classes('gap-1'):
                title = ui.label().classes('page-title')
                description = ui.label().classes('page-description')
        body = ui.column().classes('w-full')
    with body, ui.column().classes('w-full gap-4') as packer_view:
        PackerPage(tasks)
    packer_view.set_visibility(False)
    views['PAC/TSS Packer'] = packer_view
    switch('PAC/TSS Explorer')
