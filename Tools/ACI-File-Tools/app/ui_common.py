from __future__ import annotations

import logging
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event
from typing import Callable, TypeVar

from nicegui import app, run, ui

from app.aci_game_event_tools.tss_runtime import TSS_PROFILE_LABELS


PROJECT_DIR = Path(__file__).resolve().parents[1]
INPUT_DIR = PROJECT_DIR / 'input'
OUTPUT_DIR = PROJECT_DIR / 'output'
T = TypeVar('T')
Progress = Callable[[int, int, str], None]


class OperationCancelled(Exception):
    pass


class Tasks:
    def __init__(self) -> None:
        self.busy = False

    async def run(
        self, title: str, work: Callable[[Progress], T], *, cancellable: bool = False,
    ) -> T | None:
        if self.busy:
            return None
        self.busy = True
        updates: SimpleQueue[tuple[int, int, str]] = SimpleQueue()
        cancelled = Event()

        def report(current: int, total: int, label: str) -> None:
            if cancelled.is_set():
                raise OperationCancelled
            updates.put((current, total, label))

        def update_progress() -> None:
            latest = None
            try:
                while True:
                    latest = updates.get_nowait()
            except Empty:
                pass
            if latest is not None and not cancelled.is_set():
                current, total, label = latest
                message.set_text(f'{current:,} / {total:,} · {label}' if total else label)
                if total:
                    progress.props(remove='indeterminate')
                    progress.set_value(current / total)
                else:
                    progress.props('indeterminate')

        def cancel() -> None:
            cancelled.set()
            message.set_text('Stopping at the next safe point…')
            cancel_button.disable()

        with ui.dialog().props('persistent') as dialog, ui.card().classes('operation-card'):
            ui.label(title).classes('panel-title')
            message = ui.label('Working…').classes('muted break-all')
            progress = ui.linear_progress().props('indeterminate').classes('w-full')
            if cancellable:
                cancel_button = ui.button('Cancel', on_click=cancel).props('flat').classes('self-end')
            timer = ui.timer(0.15, update_progress)
        dialog.open()
        try:
            return await run.io_bound(work, report)
        except OperationCancelled:
            ui.notify(f'{title} cancelled.', type='warning')
        except Exception as error:
            logging.getLogger(__name__).exception('%s failed', title)
            show_error(title, str(error))
        finally:
            timer.cancel()
            dialog.delete()
            self.busy = False
        return None


def show_error(title: str, message: str) -> None:
    with ui.dialog() as dialog, ui.card().classes('operation-card'):
        ui.label(title).classes('panel-title')
        ui.label(message).classes('whitespace-pre-wrap break-all')
        ui.button('Close', on_click=dialog.close).props('flat').classes('self-end')
    dialog.on('hide', dialog.delete)
    dialog.open()


async def confirm(title: str, message: str, action: str) -> bool:
    with ui.dialog() as dialog, ui.card().classes('operation-card'):
        ui.label(title).classes('panel-title')
        ui.label(message).classes('whitespace-pre-wrap break-all')
        with ui.row().classes('justify-end w-full'):
            ui.button('Cancel', on_click=lambda: dialog.submit(False)).props('flat')
            ui.button(action, on_click=lambda: dialog.submit(True)).props('unelevated')
    try:
        return bool(await dialog)
    finally:
        dialog.delete()


def local_path(value: str | None) -> Path:
    value = (value or '').strip().strip('"')
    if not value:
        raise ValueError('Enter a local path first.')
    path = Path(value).expanduser()
    return path if path.is_absolute() else PROJECT_DIR / path


async def pick_path(
    current: str | Path | None, *, mode: str, suffix: str = '', start: Path = INPUT_DIR,
) -> Path | None:
    try:
        initial = local_path(str(current)) if current else start
        folder = initial if initial.is_dir() else initial.parent
        while not folder.is_dir() and folder != folder.parent:
            folder = folder.parent
        if not folder.is_dir():
            folder = Path.home()
        if app.native.main_window is not None:
            from webview import FileDialog

            dialog_type = {'file': FileDialog.OPEN, 'folder': FileDialog.FOLDER, 'save': FileDialog.SAVE}[mode]
            result = await app.native.main_window.create_file_dialog(
                dialog_type=dialog_type,
                directory=str(folder),
                save_filename=initial.name if mode == 'save' and not initial.is_dir() else '',
                file_types=(f'{suffix.upper()[1:]} files (*{suffix})', 'All files (*.*)') if suffix else (),
            )
            return Path(result[0]) if result else None
        return await browser_path_dialog(folder, initial, mode, suffix)
    except (OSError, ValueError, RuntimeError) as error:
        show_error('Browse local files', str(error))
        return None


def list_paths(folder: Path, mode: str, suffix: str) -> list[dict]:
    rows = []
    for path in folder.iterdir():
        try:
            is_folder = path.is_dir()
            if is_folder or mode != 'folder' and (not suffix or path.suffix.lower() == suffix):
                rows.append({'name': path.name, 'kind': 'Folder' if is_folder else 'File'})
        except OSError:
            continue
    return sorted(rows, key=lambda row: (row['kind'] != 'Folder', row['name'].casefold()))


async def browser_path_dialog(folder: Path, initial: Path, mode: str, suffix: str) -> Path | None:
    async def change_folder(path: Path) -> None:
        nonlocal folder
        try:
            rows = await run.io_bound(list_paths, path, mode, suffix)
            folder = path
            address.set_value(str(path))
            listing.rows = rows
            listing.pagination = {'page': 1, 'rowsPerPage': 10}
            message.set_text('')
        except OSError as error:
            message.set_text(str(error))

    async def visit_address() -> None:
        try:
            path = local_path(address.value)
            if path.is_dir():
                await change_folder(path)
            elif mode in ('file', 'save') and path.is_file():
                dialog.submit(path)
            elif mode != 'file' and not path.exists():
                dialog.submit(path)
            else:
                message.set_text('Choose an existing folder or file.')
        except (OSError, ValueError) as error:
            message.set_text(str(error))

    async def click_row(event) -> None:
        row = event.args
        path = folder / row['name']
        if row['kind'] == 'Folder':
            await change_folder(path)
        elif mode == 'file':
            dialog.submit(path)
        else:
            filename.set_value(path.name)

    def choose() -> None:
        if mode == 'folder':
            dialog.submit(folder)
        elif mode == 'save':
            name = (filename.value or '').strip()
            if name and Path(name).name == name and name not in ('.', '..'):
                dialog.submit(folder / name)
            else:
                message.set_text('Enter a valid file name.')

    with ui.dialog() as dialog, ui.card().classes('picker-card'):
        ui.label('Browse local files').classes('panel-title')
        with ui.row().classes('w-full items-center no-wrap'):
            ui.button(icon='arrow_upward', on_click=lambda: change_folder(folder.parent)).props('flat round aria-label="Parent folder"').tooltip('Parent folder')
            address = ui.input('Local path', value=str(folder)).props('outlined dense').classes('flex-1 min-w-0')
            address.on('keydown.enter', visit_address)
            ui.button('Go', on_click=visit_address).props('flat')
        listing = ui.table(
            columns=columns(('name', 'Name'), ('kind', 'Kind')), rows=[], row_key='name', pagination=10,
        ).classes('w-full cursor-pointer')
        listing.on('rowClick', click_row, js_handler='(_, row) => emit(row)')
        if mode == 'save':
            filename = ui.input('File name', value=initial.name if not initial.is_dir() else '').props('outlined dense').classes('w-full')
            filename.on('keydown.enter', choose)
        message = ui.label().classes('text-negative')
        with ui.row().classes('w-full justify-end'):
            ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
            if mode != 'file':
                ui.button('Choose folder' if mode == 'folder' else 'Save here', on_click=choose)
    try:
        await change_folder(folder)
        return await dialog
    finally:
        dialog.delete()


def path_field(label: str, *, mode: str, suffix: str = '', start: Path = INPUT_DIR) -> ui.input:
    with ui.row().classes('w-full items-center no-wrap gap-2'):
        field = ui.input(label).props('outlined dense').classes('flex-1 min-w-0')

        async def browse() -> None:
            path = await pick_path(field.value, mode=mode, suffix=suffix, start=start)
            if path is not None:
                field.set_value(str(path))

        ui.button(icon='folder_open', on_click=browse).props(f'flat round aria-label="Browse {label.lower()}"').tooltip(f'Browse {label.lower()}')
    return field


class ArchiveInputs:
    def __init__(self, load: Callable) -> None:
        with ui.element('div').classes('form-grid'):
            self.pac = path_field('PAC folder', mode='folder')
            self.tss = path_field('TSS folder', mode='folder')
        self.pac.on('keydown.enter', load)
        self.tss.on('keydown.enter', load)
        with ui.row().classes('w-full items-center gap-2') as tss_controls:
            self.profile = ui.select(
                {key: label for key, label in TSS_PROFILE_LABELS.items() if key != 'regions_1_3_4'},
                label='Console region and TSS load path', value='region_0',
            ).props('outlined dense').classes('min-w-64')
            self.preload = ui.checkbox('Preload TSS slot 15').tooltip('Match the RPCS3 startup preload patch')
        tss_controls.set_visibility(False)
        self.tss.on_value_change(lambda event: tss_controls.set_visibility(bool((event.value or '').strip())))

    def values(self) -> tuple[Path | None, Path | None, str, bool]:
        pac = local_path(self.pac.value) if (self.pac.value or '').strip() else None
        tss = local_path(self.tss.value) if (self.tss.value or '').strip() else None
        if pac is None and tss is None:
            raise ValueError('Choose a PAC folder, a TSS folder, or both.')
        return pac, tss, self.profile.value, bool(tss and self.preload.value)


def columns(*fields: tuple[str, str]) -> list[dict]:
    return [{'name': name, 'label': label, 'field': name, 'align': 'left'} for name, label in fields]


class EntryTable:
    def __init__(self, fields, select, activate=None) -> None:
        self.select = select
        self.rows: list[dict] = []
        self.page = 0
        self.page_size = 40
        self.table = ui.table(
            columns=columns(*fields), rows=[], selection='single',
            on_select=lambda event: select(event.selection[0]['id'] if event.selection else None),
            pagination=0,
        ).props('flat hide-bottom').classes('w-full entry-table')
        self.table.on('rowClick', lambda event: select_row(event.args), js_handler='(_, row) => emit(row)')
        if activate is not None:
            self.table.on('rowDblclick', activate, js_handler='(_, row) => emit(row.id)')

        def select_row(row) -> None:
            self.table.selected = [row]
            select(row['id'])

        with ui.row().classes('w-full items-center justify-between pager'):
            self.count = ui.label().classes('muted')
            with ui.row().classes('gap-0'):
                self.prev = ui.button(icon='chevron_left', on_click=lambda: self._turn(-1)).props('flat round aria-label="Previous page"').tooltip('Previous page')
                self.next = ui.button(icon='chevron_right', on_click=lambda: self._turn(1)).props('flat round aria-label="Next page"').tooltip('Next page')
        self._render()

    def replace(self, rows: list[dict], selected_id: int | None = None) -> None:
        self.rows = rows
        self.page = 0
        if selected_id is not None:
            index = next((index for index, row in enumerate(rows) if row['id'] == selected_id), 0)
            self.page = index // self.page_size
        self._render(selected_id)

    def _turn(self, amount: int) -> None:
        self.page += amount
        selected = self.table.selected
        self._render(selected[0]['id'] if selected else None)
        if selected and not self.table.selected:
            self.select(None)

    def _render(self, selected_id: int | None = None) -> None:
        start = self.page * self.page_size
        end = min(start + self.page_size, len(self.rows))
        self.table.rows = self.rows[start:end]
        self.table.selected = [row for row in self.rows[start:end] if row['id'] == selected_id]
        self.prev.set_enabled(start > 0)
        self.next.set_enabled(end < len(self.rows))
        self.count.set_text(f'{start + 1:,}–{end:,} of {len(self.rows):,}' if self.rows else '0 entries')


def key_values(fields) -> None:
    with ui.element('dl').classes('metadata'):
        for key, value in fields:
            with ui.element('dt'):
                ui.label(str(key))
            with ui.element('dd'):
                ui.label(str(value))


def metrics(fields) -> None:
    with ui.row().classes('metrics'):
        for label, value in fields:
            with ui.column().classes('metric'):
                ui.label(str(value)).classes('metric-value')
                ui.label(label).classes('muted')


def bytes_label(size: int) -> str:
    for unit, factor in (('GiB', 1024**3), ('MiB', 1024**2), ('KiB', 1024)):
        if size >= factor:
            return f'{size / factor:,.2f} {unit}'
    return f'{size:,} B'
