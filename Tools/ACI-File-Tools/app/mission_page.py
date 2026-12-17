from __future__ import annotations

from nicegui import ui

from app.aci_game_event_tools.tss_runtime import TSS_PROFILE_LABELS
from app.mission_data import EDITABLE_FIELDS, MISSION_MODES, MODE, RAID, RELEASE, RULE, STAGE, SUB_STAGE, Mission, MissionList, load_missions
from app.mission_edits import coop_copies, export_missions, is_coop_raid, update_mission, validate_stage
from app.ui_common import OUTPUT_DIR, ArchiveInputs, EntryTable, Tasks, confirm, key_values, pick_path, show_error


class MissionPage:
    def __init__(self, tasks: Tasks) -> None:
        self.tasks = tasks
        self.dataset: MissionList | None = None
        self.selection: int | None = None
        self.edits: dict[int, Mission] = {}
        self.copies: dict[int, Mission] = {}

        with ui.column().classes('panel w-full gap-3'):
            self.inputs = ArchiveInputs(self.load)
            with ui.row().classes('w-full items-center gap-2'):
                ui.button('Load configuration', icon='folder_open', on_click=self.load).props('unelevated')
                self.add_button = ui.button('Add regular co-op entries', icon='add', on_click=self.add).props('outline')
                self.export_button = ui.button('Export packer source', icon='file_download', on_click=self.export).props('outline')
                self.clear_button = ui.button('Clear pending edits', on_click=self.clear).props('flat')
            self.status = ui.label('Choose a PAC folder, a TSS folder, or both.').classes('muted break-all')
            self.notices = ui.label().classes('muted whitespace-pre-wrap break-words')
            self.notices.set_visibility(False)
            self.pending = ui.label().classes('muted')

        with ui.element('div').classes('inspection-layout'):
            with ui.column().classes('panel min-w-0 gap-3'):
                with ui.row().classes('w-full items-center gap-2'):
                    self.query = ui.input('Search mission ID, name, variant or map', on_change=self.refresh).props(
                        'outlined dense debounce=160',
                    ).classes('grow')
                    self.mode = ui.select(
                        {'': 'All modes', **{name: name for name in (*MISSION_MODES.values(), 'Other')}},
                        value='', label='Mode', on_change=self.refresh,
                    ).props('outlined dense').classes('min-w-36')
                self.table = EntryTable(
                    (('mission_id', 'ID'), ('title', 'Title'), ('code', 'Mission'), ('mode', 'Mode'), ('state', 'Changes')),
                    self.select, self.activate,
                )
            with ui.column().classes('panel inspector min-w-0'):
                ui.label('Mission details').classes('panel-title')
                self.details = ui.column().classes('w-full gap-3')
        self.refresh()

    async def load(self) -> None:
        if (self.edits or self.copies) and not await confirm(
            'Load another configuration?', 'The current configuration has pending edits.', 'Load configuration',
        ):
            return
        try:
            pac, tss, profile, preload = self.inputs.values()
        except ValueError as error:
            show_error('Load missions', str(error))
            return
        dataset = await self.tasks.run(
            'Reading mission configuration',
            lambda report: load_missions(pac, tss, profile, preload_slot_15=preload, report=report),
            cancellable=True,
        )
        if dataset is None:
            return
        self.dataset = dataset
        self.selection = None
        self.edits.clear()
        self.copies.clear()
        labels = [f'{len(dataset.missions):,} mission records']
        if dataset.source:
            labels.append(dataset.source)
        if dataset.slots:
            order = ' → '.join(map(str, dataset.slots))
            labels.append(f'{TSS_PROFILE_LABELS[profile].split(" · ", 1)[0]} · TSS order {order}')
        self.status.set_text(' | '.join(labels))
        self.notices.set_text('\n'.join(dataset.notices))
        self.notices.set_visibility(bool(dataset.notices))
        self.refresh()

    def rows(self) -> dict[int, Mission]:
        if self.dataset is None:
            return {}
        return {**{mission.row: self.edits.get(mission.row, mission) for mission in self.dataset.missions}, **self.copies}

    def candidates(self) -> list[Mission]:
        rows = self.rows()
        names = {mission.code.casefold() for mission in rows.values()}
        return [mission for key, mission in rows.items() if key >= 0 and is_coop_raid(mission)
                and f'{mission.code}coop'.casefold() not in names]

    def refresh(self) -> None:
        query = (self.query.value or '').strip().casefold()
        mode = self.mode.value
        visible = [
            dict(
                id=key, mission_id=mission.mission_id, title=mission.title or mission.code, code=mission.code, mode=mission.mode,
                state='Added' if key < 0 else 'Edited' if key in self.edits else '',
            )
            for key, mission in self.rows().items()
            if (not mode or mission.mode == mode) and any(query in field.casefold() for field in (
                str(mission.mission_id), mission.title, mission.code, mission.variant, mission.map_name,
            ))
        ]
        if self.selection not in {row['id'] for row in visible}:
            self.selection = visible[0]['id'] if visible else None
        self.table.replace(visible, self.selection)
        self.select(self.selection)
        pending = bool(self.edits or self.copies)
        self.pending.set_text(f'{len(self.edits)} edited · {len(self.copies)} added')
        self.pending.set_visibility(pending)
        self.add_button.set_enabled(bool(self.candidates()))
        self.export_button.set_enabled(pending)
        self.clear_button.set_enabled(pending)

    def select(self, key: int | None) -> None:
        self.selection = key
        row = self.rows().get(key)
        self.details.clear()
        with self.details:
            if row is None:
                ui.label('Select a mission to inspect its configuration.').classes('muted')
                return
            ui.label(f'{row.mission_id} · {row.title or row.code}').classes('item-title break-words')
            key_values((('Mission name', row.code), ('Resource name', row.variant), ('Source row', row.row), ('Map', row.map_name or '—')))
            key_values((label, row.fields[column]) for column, label in EDITABLE_FIELDS.items() if column in row.fields)
            with ui.row().classes('gap-2'):
                if row.fields:
                    ui.button('Edit configuration', icon='edit', on_click=lambda: self.edit(key)).props('outline dense')
                if key in self.edits or key in self.copies:
                    ui.button('Reset edit' if key in self.edits else 'Remove pending entry',
                              on_click=lambda: self.reset(key)).props('flat dense')

    async def activate(self, event) -> None:
        await self.edit(event.args)

    def reset(self, key: int) -> None:
        self.edits.pop(key, None)
        self.copies.pop(key, None)
        self.refresh()

    def clear(self) -> None:
        self.edits.clear()
        self.copies.clear()
        self.refresh()

    async def edit(self, key: int) -> None:
        dataset = self.dataset
        row = self.rows().get(key)
        if dataset is None or row is None or not row.fields:
            return
        with ui.dialog() as dialog, ui.card().classes('operation-card'):
            ui.label(f'Edit mission · {row.code}').classes('panel-title')
            controls = {}
            with ui.element('div').classes('form-grid w-full'):
                for column, label in EDITABLE_FIELDS.items():
                    if column not in row.fields:
                        continue
                    value = row.fields[column]
                    choices = MISSION_MODES if column == MODE else (
                        {0: 'No', 1: 'Yes'} if column in (RAID, RELEASE) else None
                    )
                    if choices is not None:
                        field = ui.select({value: str(value), **choices}, value=value, label=label)
                    else:
                        field = ui.input(label, value=str(value))
                    field.props('outlined dense')
                    if key < 0 and column in (MODE, RULE, RAID, SUB_STAGE):
                        field.disable()
                    controls[column] = field
            error_label = ui.label().classes('text-negative')

            def apply() -> None:
                try:
                    values = {column: int(field.value) for column, field in controls.items()}
                    edited = update_mission(row, values, dataset.maps)
                    placement = (MODE, RULE, STAGE, SUB_STAGE)
                    if any(row.fields.get(column) != edited.fields.get(column) for column in placement):
                        validate_stage(edited, (mission for index, mission in self.rows().items() if index != key))
                except (TypeError, ValueError) as error:
                    error_label.set_text(str(error))
                    return
                dialog.submit(edited)

            with ui.row().classes('self-end'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
                ui.button('Apply edit', on_click=apply).props('unelevated')
        try:
            result = await dialog
        finally:
            dialog.delete()
        if result is None:
            return
        if key < 0:
            self.copies[key] = result
        elif result == dataset.missions[key]:
            self.edits.pop(key, None)
        else:
            self.edits[key] = result
        self.refresh()

    async def add(self) -> None:
        dataset = self.dataset
        eligible = self.candidates()
        if dataset is None or not eligible:
            return
        with ui.dialog() as dialog, ui.card().classes('operation-card'):
            ui.label('Add regular co-op entries').classes('panel-title')
            ui.label('Reuse the selected raids’ resources, text and thumbnails. Add the new names to the room whitelist.').classes('muted')
            choices = {mission.row: f'{mission.code} · {mission.title or mission.variant}' for mission in eligible}
            selected = ui.select(choices, value=[], multiple=True, label='Special Raid Missions', with_input=True).props(
                'outlined dense use-chips',
            ).classes('w-full')
            ui.button('Select all', on_click=lambda: selected.set_value(list(choices))).props('flat dense')
            error_label = ui.label().classes('text-negative')

            def apply() -> None:
                if not selected.value:
                    error_label.set_text('Select at least one Special Raid Mission.')
                    return
                try:
                    dialog.submit(coop_copies(dataset, selected.value, self.rows().values()))
                except ValueError as error:
                    error_label.set_text(str(error))

            with ui.row().classes('self-end'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
                ui.button('Add entries', on_click=apply).props('unelevated')
        try:
            copies = await dialog
        finally:
            dialog.delete()
        if copies:
            next_key = min(self.copies, default=0) - 1
            self.copies.update({next_key - index: mission for index, mission in enumerate(copies)})
            self.selection = next_key
            self.refresh()

    async def export(self) -> None:
        dataset = self.dataset
        if dataset is None or not (self.edits or self.copies):
            return
        destination = await pick_path(None, mode='folder', start=OUTPUT_DIR)
        if destination is None:
            return
        edits, copies = self.edits.copy(), list(self.copies.values())
        path = await self.tasks.run(
            'Exporting mission configuration',
            lambda report: export_missions(dataset, edits, copies, destination, report),
            cancellable=True,
        )
        if path is not None:
            self.status.set_text(f'Exported packer source · {path}')
            ui.notify('Mission configuration exported.', type='positive')
