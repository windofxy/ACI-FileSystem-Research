from __future__ import annotations

from pathlib import Path

from nicegui import ui

from aci_game_event_tools.event_edits import EventRowKey, export_events, export_targets, row_key
from aci_game_event_tools.event_parser import EVENT_KINDS, EventDataset, EventRow, RuntimeEvents, hash_text, load_events
from aci_game_event_tools.event_time import EventWindow, parse_window
from aci_game_event_tools.tss_runtime import REGIONAL_TSS_PROFILES, package_number
from app.ui_common import OUTPUT_DIR, EntryTable, Tasks, columns, confirm, key_values, local_path, path_field, pick_path, show_error


class GameEventPage:
    def __init__(self, tasks: Tasks, open_table) -> None:
        self.tasks = tasks
        self.open_table = open_table
        self.dataset: EventDataset | None = None
        self.runtime: RuntimeEvents | None = None
        self.groups: list[list[EventRow]] = []
        self.selection: int | None = None
        self.edits: dict[EventRowKey, EventWindow] = {}
        self.kind = EVENT_KINDS[0]

        with ui.column().classes('panel w-full gap-3'):
            self.source = path_field('Unpacked TSS folder', mode='folder', start=OUTPUT_DIR)
            self.source.on('keydown.enter', self.load)
            with ui.expansion('Text sources', icon='translate').classes('w-full'):
                with ui.row().classes('w-full items-center no-wrap gap-1'):
                    self.act_source = path_field('External ACT file or folder', mode='file', suffix='.act', start=OUTPUT_DIR)
                    ui.button(icon='drive_file_move', on_click=self.choose_act_folder).props(
                        'round flat aria-label="Browse ACT folder"',
                    ).tooltip('Browse ACT folder')
                with ui.element('div').classes('form-grid'):
                    self.act_json = path_field('Full Game ACT JSON', mode='file', suffix='.json', start=OUTPUT_DIR)
                    self.paratranz = path_field('ParaTranz JSON', mode='file', suffix='.json', start=OUTPUT_DIR)
            with ui.row().classes('w-full items-center gap-2'):
                ui.button('Load configuration', icon='folder_open', on_click=self.load).props('unelevated')
                self.export_button = ui.button('Export modified LVST', icon='file_download', on_click=self.export).props('outline')
                self.reset_all_button = ui.button('Clear pending edits', on_click=self.reset_all).props('flat')
                self.warnings_button = ui.button('Load warnings', on_click=self.warnings).props('flat')
            self.status = ui.label('Choose an unpacked TSS package or a folder containing packages.').classes('muted break-all')
            self.edits_status = ui.label('').classes('muted')

        self.tabs = ui.tabs(value=self.kind, on_change=self.change_kind).props('align=left no-caps').classes('w-full')
        with self.tabs:
            for kind in EVENT_KINDS:
                ui.tab(kind)
        with ui.element('div').classes('inspection-layout'):
            with ui.column().classes('panel min-w-0 gap-3'):
                with ui.row().classes('w-full items-center gap-2'):
                    self.packages = ui.select({'': 'All packages'}, label='Package', value='', on_change=self.refresh).props('outlined dense').classes('grow min-w-40')
                    self.mode = ui.select(
                        {'content': 'Group matching fields', 'runtime': 'Runtime TSS roots', 'raw': 'Raw rows'},
                        label='View', value='content', on_change=self.refresh,
                    ).props('outlined dense').classes('grow min-w-40')
                    self.profile = ui.select(
                        {
                            'region_0': 'Region 0 · 0 → 5 → 6',
                            'regions_1_3_4': 'Regions 1 / 3 / 4 · 0 → 1 → 2',
                            'region_2': 'Region 2 · 0 → 9 → 10',
                            'full_scan': 'Full-slot path · 0 → 15',
                            'full_scan_after_region_0': 'Full-slot path after region 0',
                            'full_scan_after_regions_1_3_4': 'Full-slot path after regions 1 / 3 / 4',
                            'full_scan_after_region_2': 'Full-slot path after region 2',
                        },
                        label='TSS load profile', value='region_0', on_change=self.refresh,
                    ).props('outlined dense').classes('grow min-w-40')
                self.runtime_status = ui.label('').classes('muted break-words')
                self.query = ui.input('Search ID, title or source', on_change=self.refresh).props('outlined dense debounce=160').classes('w-full')
                self.table = EntryTable(
                    (('id_label', 'ID'), ('title', 'Title / record'), ('start', 'Start'), ('end', 'End'), ('source', 'Source')),
                    self.select, self.activate,
                )
                self.table.table.classes('event-list')
            with ui.column().classes('panel inspector min-w-0'):
                ui.label('Record details').classes('panel-title')
                self.details = ui.column().classes('w-full gap-3')
        self.update_edits()
        self.profile.set_visibility(False)
        self.runtime_status.set_visibility(False)
        self.warnings_button.disable()
        self.select(None)

    async def choose_act_folder(self) -> None:
        path = await pick_path(self.act_source.value, mode='folder', start=OUTPUT_DIR)
        if path is not None:
            self.act_source.set_value(str(path))

    async def load(self) -> None:
        if self.edits and not await confirm('Load another configuration?', 'The current dataset has pending edits.', 'Load configuration'):
            return
        try:
            source = local_path(self.source.value)
            optional = [
                local_path(field.value) if field.value.strip() else None
                for field in (self.act_source, self.act_json, self.paratranz)
            ]
        except ValueError as error:
            show_error('Load game events', str(error))
            return
        dataset = await self.tasks.run(
            'Reading game event configuration', lambda report: load_events(source, *optional, report=report), cancellable=True,
        )
        if dataset is None:
            return
        self.dataset = dataset
        self.edits.clear()
        self.selection = None
        self.packages.set_options({'': 'All packages', **{name: name for name in dataset.packages}}, value='')
        available = {package_number(name) for name in dataset.roots_by_package}
        matches = {name: len(available.intersection(slots[1:])) for name, slots in REGIONAL_TSS_PROFILES.items()}
        profile = max(matches, key=matches.__getitem__)
        self.profile.set_value('full_scan' if available - {0} and not matches[profile] else profile)
        self.warnings_button.set_enabled(bool(dataset.warnings))
        self.status.set_text(
            f'{len(dataset.packages):,} packages · {len(dataset.rows["Schedules"]):,} schedule rows · '
            f'{dataset.act_count:,} ACT files · {dataset.table_count:,} LVST files'
        )
        self.update_edits()
        self.refresh()

    def warnings(self) -> None:
        if self.dataset and self.dataset.warnings:
            show_error(f'{len(self.dataset.warnings):,} load warnings', '\n'.join(self.dataset.warnings[:30]))

    def change_kind(self, event) -> None:
        if event.value not in EVENT_KINDS:
            return
        self.kind = event.value
        self.selection = None
        self.refresh()

    def window(self, row: EventRow) -> EventWindow | None:
        return self.edits.get(row_key(row), row.window)

    def title(self, row: EventRow) -> str:
        if row.schema.kind != 'Schedules' or row.title.display:
            if row.schema.kind == 'Drop rewards':
                item = next((value for name, _, value in row.values if name == 'Item ID'), None)
                return f'{row.schema.group} reward · item {item}' if item is not None else f'{row.schema.group} reward'
            return row.title_label
        rules = self.links(row, 'Ranking rules')
        proxies = {rule.title.display for rule in rules if rule.title.display}
        return f'{next(iter(proxies))} (rule menu)' if len(proxies) == 1 else row.title_label

    def refresh(self) -> None:
        runtime_requested = self.mode.value == 'runtime'
        self.profile.set_visibility(runtime_requested)
        self.packages.set_visibility(not runtime_requested)
        self.runtime_status.set_visibility(runtime_requested)
        dataset = self.dataset
        if dataset is None:
            return
        selected = self.selected_rows()
        key = row_key(selected[0]) if selected else None
        self.runtime = dataset.runtime_view(self.profile.value) if runtime_requested and dataset.roots_by_package else None
        if self.runtime is not None:
            rows = self.runtime.rows[self.kind]
            self.show_runtime_status(self.runtime)
        elif runtime_requested:
            rows = []
            self.runtime_status.set_text('Runtime view requires unpacked folders named NPWR04428_00-<slot>.')
        else:
            rows = [row for row in dataset.rows[self.kind] if not self.packages.value or row.package == self.packages.value]

        query = self.query.value.strip().casefold()
        groups = {}
        for row in rows:
            content = (row.content_key, self.window(row)) if self.mode.value == 'content' else row_key(row)
            groups.setdefault(content, []).append(row)
        self.groups = [
            sorted(group, key=lambda row: (-package_number(row.package), row.relative.as_posix(), row.index))
            for group in groups.values()
            if not query or any(self.matches(row, query) for row in group)
        ]
        self.groups.sort(key=lambda group: self.sort_key(group[0]))
        display_rows = []
        selected_index = None
        for index, group in enumerate(self.groups):
            row = group[0]
            window = self.window(row)
            if key is not None and any(row_key(candidate) == key for candidate in group):
                selected_index = index
            identifier = str(row.record_id)
            if row.parent_id is not None and row.parent_id != row.record_id:
                identifier += f' → {row.parent_id}'
            source = row.source_label if len(group) == 1 else f'{len(group)} source rows · {row.package}'
            if any(row_key(candidate) in self.edits for candidate in group):
                source += ' · edited'
            display_rows.append(dict(
                id=index, id_label=identifier, title=self.title(row), start=window.start if window else '—',
                end=window.end if window else '—', source=source,
            ))
        if selected_index is None and display_rows:
            selected_index = 0
        self.table.replace(display_rows, selected_index)
        self.select(selected_index)

    def show_runtime_status(self, runtime: RuntimeEvents) -> None:
        labels = []
        for name, hash_id in (('Info', 0x3F20632F), ('Drop', 0x761B5E0D), ('ACT', 0x58CF00C0)):
            root = runtime.roots.get(hash_id)
            if hash_id in runtime.unresolved:
                status = 'missing or invalid FHM metadata'
            elif root is None:
                status = 'unavailable'
            else:
                status = f'#{package_number(root.package)}' + (' (deleted)' if root.deleted else '')
            labels.append(f'{name} {status}')
        if runtime.missing_slots:
            slots = ', '.join(str(slot) for slot in runtime.missing_slots)
            labels.append(f'Incomplete input · missing slot(s) {slots}')
        self.runtime_status.set_text(' · '.join(labels))

    def links(self, row: EventRow, kind: str, target: int | None = None) -> list[EventRow]:
        return (self.runtime or self.dataset).links(row, kind, target)

    def matches(self, row: EventRow, query: str) -> bool:
        candidates = [str(row.record_id), str(row.parent_id) if row.parent_id is not None else '', self.title(row), row.source_label]
        candidates.extend(str(value) for _, _, value in row.values if value is not None)
        candidates.extend(text.display for _, text in row.texts if text.display)
        return any(query in candidate.casefold() for candidate in candidates)

    def sort_key(self, row: EventRow) -> tuple:
        window = self.window(row)
        return (
            (window.date_from or 99999999, window.time_from) if window is not None else (0, 0),
            row.record_id, -package_number(row.package), row.index,
        )

    def selected_rows(self) -> list[EventRow]:
        if self.selection is None or not 0 <= self.selection < len(self.groups):
            return []
        return self.groups[self.selection]

    def select(self, index: int | None) -> None:
        self.selection = index
        rows = self.selected_rows()
        self.details.clear()
        with self.details:
            if not rows:
                ui.label('Select a record to inspect its source and links.').classes('muted')
                return
            row = rows[0]
            ui.label(f'{row.record_id} · {self.title(row)}').classes('item-title break-words')
            with ui.row().classes('w-full gap-2'):
                ui.button('Inspect LVST', icon='table_rows', on_click=lambda: self.open_table(row.source)).props('flat dense')
                if row.window is not None:
                    ui.button('Edit window', icon='edit_calendar', on_click=lambda: self.edit_window(rows)).props('outline dense')
                if any(row_key(item) in self.edits for item in rows):
                    ui.button('Reset window edits', on_click=lambda: self.reset_rows(rows)).props('flat dense')
            window = self.window(row)
            fields = [('Source and physical row', row.source_label), ('Field for ID', hash_text(row.schema.id_column))]
            if row.schema.group:
                fields.append(('Group', row.schema.group))
            if row.parent_id is not None:
                fields.append(('Referenced ID', row.parent_id))
            if window is not None:
                fields.extend((
                    ('Start', window.start), ('End', window.end),
                    ('Stored date/time values', ' / '.join(str(value) for value in window.raw)),
                ))
            key_values(fields)
            if len(rows) > 1:
                with ui.expansion(f'All source rows ({len(rows)})').classes('w-full'):
                    for item in rows:
                        ui.label(item.source_label).classes('break-all muted')
            if row.texts:
                with ui.expansion('ACT references', value=True).classes('w-full'):
                    for name, ref in row.texts:
                        if not ref.display:
                            continue
                        with ui.column().classes('w-full gap-1 pb-3'):
                            ui.label(name).classes('item-title')
                            context = ' · '.join(value for value in (hash_text(ref.hash_id), ref.label, ref.origin) if value)
                            ui.label(context).classes('muted break-all')
                            values = [(language, value) for language, value in (
                                ('Translation', ref.translated), ('US', ref.us), ('JP', ref.jp),
                            ) if value]
                            if values:
                                key_values(values)
            if row.values:
                with ui.expansion('Configuration fields').classes('w-full'):
                    key_values((f'{name} ({hash_text(hash_id)})', value) for name, hash_id, value in row.values if value is not None)
            self.show_links(row, window)

    def show_links(self, row: EventRow, window: EventWindow | None) -> None:
        if row.schema.kind == 'Schedules':
            rules = self.links(row, 'Ranking rules')
            challenges = self.links(row, 'Challenges')
            with ui.expansion(f'Ranking rules ({len(rules)})').classes('w-full'):
                self.link_table(rules, lambda _: 'Same root and ID' if self.runtime else 'Same package and ID')
            with ui.expansion(f'Challenges ({len(challenges)})', value=bool(challenges)).classes('w-full'):
                def relation(challenge):
                    other = self.window(challenge)
                    return window.compare(other) if window is not None and other is not None else 'Incomplete window'
                self.link_table(challenges, relation)
        elif row.schema.kind == 'Drop schedules':
            rewards = [reward for reward in self.links(row, 'Drop rewards') if reward.source == row.source]
            with ui.expansion(f'Candidate rewards ({len(rewards)})', value=bool(rewards)).classes('w-full'):
                self.link_table(rewards, lambda _: 'Same file and drop ID')
        elif row.schema.kind in ('Challenges', 'Ranking rules', 'Drop rewards'):
            linked_kind = 'Drop schedules' if row.schema.kind == 'Drop rewards' else 'Schedules'
            parent_id = row.parent_id if row.parent_id is not None else row.record_id
            parents = self.links(row, linked_kind, parent_id)
            if linked_kind == 'Drop schedules':
                parents = [parent for parent in parents if parent.source == row.source]
            with ui.expansion(f'Direct schedule matches ({len(parents)})').classes('w-full'):
                self.link_table(parents, lambda _: 'Same ID')

    def link_table(self, rows: list[EventRow], describe) -> None:
        if not rows:
            ui.label('No matching rows in this source package.').classes('muted')
            return
        entries = [
            dict(id=index, record=row.record_id, row=row.index, title=self.title(row), relation=describe(row))
            for index, row in enumerate(rows)
        ]
        ui.table(
            columns=columns(('record', 'ID'), ('row', 'Row'), ('title', 'Record'), ('relation', 'Link')),
            rows=entries, pagination=8,
        ).props('flat dense').classes('w-full event-links')

    async def activate(self, event) -> None:
        if 0 <= event.args < len(self.groups):
            rows = self.groups[event.args]
            if rows[0].window is not None:
                await self.edit_window(rows)

    async def edit_window(self, rows: list[EventRow]) -> None:
        first = rows[0]
        window = self.window(first)
        if window is None:
            return
        labels = ('Start date', 'Start time', 'End date', 'End time')
        formats = ('YYYY-MM-DD', 'HH:MM:SS', 'YYYY-MM-DD', 'HH:MM:SS')
        with ui.dialog() as dialog, ui.card().classes('operation-card'):
            ui.label(f'Edit window · {first.record_id}').classes('panel-title')
            targets = ui.select(
                {index: row.source_label for index, row in enumerate(rows)}, value=[0], multiple=True, label='Source rows',
            ).props('outlined dense use-chips').classes('w-full')
            with ui.element('div').classes('form-grid'):
                controls = [
                    ui.input(label, value=value, placeholder=placeholder).props('outlined dense')
                    for label, value, placeholder in zip(labels, window.fields, formats)
                ]
            error_label = ui.label().classes('text-negative')

            def apply() -> None:
                if not targets.value:
                    error_label.set_text('Select at least one source row.')
                    return
                try:
                    edited = parse_window(tuple(field.value for field in controls), window)
                except ValueError as error:
                    error_label.set_text(str(error))
                    return
                dialog.submit((targets.value, edited))

            with ui.row().classes('self-end'):
                ui.button('Cancel', on_click=lambda: dialog.submit(None)).props('flat')
                ui.button('Apply edits', on_click=apply).props('unelevated')
        try:
            result = await dialog
        finally:
            dialog.delete()
        if result is not None:
            indexes, new_window = result
            for index in indexes:
                record = rows[index]
                key = row_key(record)
                if new_window == record.window:
                    self.edits.pop(key, None)
                else:
                    self.edits[key] = new_window
            self.update_edits()
            self.refresh()

    def reset_rows(self, rows: list[EventRow]) -> None:
        for row in rows:
            self.edits.pop(row_key(row), None)
        self.update_edits()
        self.refresh()

    async def reset_all(self) -> None:
        if self.edits and await confirm('Clear pending edits?', f'{len(self.edits):,} edited windows will be restored.', 'Clear edits'):
            self.edits.clear()
            self.update_edits()
            self.refresh()

    def update_edits(self) -> None:
        self.export_button.set_enabled(bool(self.edits))
        self.reset_all_button.set_enabled(bool(self.edits))
        self.edits_status.set_text(f'{len(self.edits):,} edited windows' if self.edits else '')

    async def export(self) -> None:
        if not self.edits or self.dataset is None:
            return
        dataset, edits = self.dataset, self.edits.copy()
        output = await pick_path(OUTPUT_DIR / 'event_edits', mode='folder', start=OUTPUT_DIR)
        if output is None:
            return
        try:
            targets = export_targets(dataset, edits, output)
        except (OSError, ValueError) as error:
            show_error('Export modified LVST', str(error))
            return
        existing = {target for target in targets.values() if target.exists()}
        if existing and not await confirm('Overwrite exported LVST?', '\n'.join(str(path) for path in sorted(existing)[:12]), 'Export'):
            return
        result = await self.tasks.run(
            'Exporting modified LVST', lambda report: export_events(dataset, edits, output, existing, report),
        )
        if result is not None:
            self.status.set_text(f'Exported {len(result):,} modified LVST files to {output}')
