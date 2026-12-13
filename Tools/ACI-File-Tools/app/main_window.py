from functools import partial

from nicegui import ui

from app.diff_page import DiffPage
from app.explorer import ExplorerPage
from app.packer import PackerPage
from app.theme import APP_STYLE
from app.ui_common import Tasks


TOOLS = {
    'PAC Explorer': ('inventory_2', 'Inspect PAC files or merge a directory of DATA archives.'),
    'TSS Explorer': ('folder_copy', 'Inspect TSS packages, nested FHM containers and resources.'),
    'FHM Explorer': ('account_tree', 'Inspect and export items from standalone FHM files.'),
    'PAC Packer': ('archive', 'Rebuild a single root or an entire PAC from exported files and metadata.'),
    'TSS Packer': ('layers', 'Rebuild a TSS package or batch from exported folders.'),
    'FHM Packer': ('create_new_folder', 'Build a standalone FHM from a local folder tree.'),
    'PAC Diff': ('difference', 'Compare original and rebuilt PAC roots by HashID.'),
}


def index() -> None:
    ui.add_css(APP_STYLE)
    ui.colors(primary='#f1b874', secondary='#8ea8b3', accent='#80c4c0')
    tasks = Tasks()
    views = {}
    nav_buttons = {}
    selected = None

    def switch(name: str) -> None:
        nonlocal selected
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
                    ExplorerPage(name.split()[0], tasks)
                elif name.endswith('Packer'):
                    PackerPage(name.split()[0], tasks)
                else:
                    DiffPage(tasks)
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
            ('Explore', ('PAC Explorer', 'TSS Explorer', 'FHM Explorer')),
            ('Pack', ('PAC Packer', 'TSS Packer', 'FHM Packer')),
            ('Compare', ('PAC Diff',)),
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
    switch('PAC Explorer')
