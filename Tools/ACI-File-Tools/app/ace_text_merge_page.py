from __future__ import annotations

from pathlib import Path
import re

from nicegui import ui

from app.aci_text_tools.ace_text_merge import MergePlan, MergeSource, apply_merge, prepare_merge
from app.localization import read_json
from app.translation_page import TRANSLATION_CONFIG, TranslationSource, read_sources
from app.ui_common import OUTPUT_DIR, Tasks, columns, confirm, local_path, path_field, show_error


MISSION_PRESET = re.compile(r'(?:Campaign \d+|Multiplayer \S+) Localization', re.IGNORECASE)


class ACETextMergePage:
    def __init__(self, tasks: Tasks) -> None:
        self.tasks = tasks
        self.sources: dict[int, TranslationSource] = {}
        self.plan: MergePlan | None = None
        with ui.column().classes('panel w-full gap-3'):
            with ui.row().classes('w-full items-center gap-2'):
                with ui.column().classes('grow gap-0'):
                    self.config = path_field('ACEText Translate configuration', mode='file', suffix='.json')
                    self.config.set_value(str(TRANSLATION_CONFIG))
                ui.button('Load config', icon='folder_open', on_click=self.load_config).props('outline')
            with ui.element('div').classes('form-grid'):
                self.base = ui.select({}, label='Base translated ACT', with_input=True).props('outlined dense').classes('w-full')
                self.output = path_field('Merged ACT output', mode='save', suffix='.act', start=OUTPUT_DIR)
            self.restore = ui.checkbox('Restore selected translated ACTs from the configured originals')
            with ui.row().classes('w-full items-center gap-2'):
                ui.button('Preview merge', icon='preview', on_click=self.preview).props('unelevated')
                self.apply = ui.button('Apply merge', icon='merge', on_click=self.apply_plan).props('outline')
                self.apply.disable()
            self.status = ui.label('Load a Translate configuration and select the ACTs to merge.').classes('muted break-all')

        with ui.column().classes('panel w-full gap-2'):
            with ui.row().classes('w-full items-center gap-2'):
                ui.label('Translated ACTs').classes('panel-title grow')
                ui.button('Select campaign and multiplayer', on_click=self.select_missions).props('flat')
                ui.button('Clear selection', on_click=self.clear_selection).props('flat')
            self.table = ui.table(
                columns=columns(('description', 'Description'), ('path', 'Translated ACT')),
                rows=[], row_key='id', selection='multiple', pagination=15, on_select=self.invalidate,
            ).classes('w-full')
        self.details = ui.column().classes('w-full gap-2')
        self.config.on_value_change(self.config_changed)
        self.base.on_value_change(self.base_changed)
        self.output.on_value_change(self.invalidate)
        self.restore.on_value_change(self.invalidate)
        if TRANSLATION_CONFIG.is_file():
            self.load_config()

    def invalidate(self) -> None:
        if self.plan is not None:
            self.status.set_text('Preview the current selection before applying the merge.')
        self.plan = None
        self.apply.disable()
        self.details.clear()

    def config_changed(self) -> None:
        self.invalidate()
        self.sources.clear()
        self.base.set_options({}, value=None)
        self.table.update_rows([])
        self.status.set_text('Load the selected configuration.')

    def load_config(self) -> None:
        self.invalidate()
        try:
            sources = read_sources(read_json(local_path(self.config.value)))
        except (AttributeError, OSError, TypeError, ValueError) as error:
            show_error('Load ACEText Translate configuration', str(error))
            return
        self.sources = {index: source for index, source in enumerate(sources) if source.act_path and source.output_path}
        options = {index: source.description or Path(source.output_path).name for index, source in self.sources.items()}
        base = next((index for index, title in options.items() if title == 'HUD Localization'), next(iter(options), None))
        self.base.set_options(options, value=base)
        self.base_changed()
        self.select_missions()
        self.status.set_text(f'Loaded {len(options):,} ACT sources.')

    def base_changed(self) -> None:
        self.invalidate()
        ids = {row['id'] for row in self.table.selected}
        self.table.update_rows([
            {'id': index, 'description': source.description, 'path': source.output_path}
            for index, source in self.sources.items() if index != self.base.value
        ])
        self.table.selected = [row for row in self.table.rows if row['id'] in ids]
        selected = self.sources.get(self.base.value)
        self.output.set_value(selected.output_path if selected is not None else '')

    def select_missions(self) -> None:
        self.table.selected = [row for row in self.table.rows if MISSION_PRESET.fullmatch(row['description'])]
        self.invalidate()

    def clear_selection(self) -> None:
        self.table.selected = []
        self.invalidate()

    async def preview(self) -> None:
        self.invalidate()
        try:
            selected = self.sources.get(self.base.value)
            if selected is None:
                raise ValueError('Select a base translated ACT.')
            base = local_path(selected.output_path)
            output = local_path(self.output.value)
            if output.suffix.casefold() != '.act':
                raise ValueError('The merge output must use the .act extension.')
            if output.resolve() in {local_path(source.act_path).resolve() for source in self.sources.values()}:
                raise ValueError('Choose an output path that preserves the configured original ACTs.')
            ids = {row['id'] for row in self.table.selected}
            sources = [
                MergeSource(source.description, local_path(source.act_path), local_path(source.output_path))
                for index, source in self.sources.items() if index in ids
            ]
        except ValueError as error:
            show_error('Preview ACEText merge', str(error))
            return

        restore = self.restore.value
        self.plan = await self.tasks.run(
            'Previewing ACEText merge', lambda report: prepare_merge(base, sources, output, restore=restore, report=report),
            cancellable=True,
        )
        if self.plan is None:
            self.status.set_text('Preview did not complete.')
            return
        plan = self.plan
        self.status.set_text(
            f'{len(sources):,} source ACTs · {plan.merged_hashes:,} merged hashes · '
            f'{plan.added_rows:,} added rows · {len(plan.conflicts):,} skipped hashes · '
            f'{len(plan.restore):,} files to restore',
        )
        with self.details, ui.column().classes('panel w-full gap-2'):
            ui.label(f'DataVersion {plan.data_version} · {plan.repeated_rows:,} additional rows with repeated hashes')
            if plan.conflicts:
                ui.label('Skipped hashes').classes('text-warning')
                ui.table(
                    columns=columns(('conflict', 'Conflict')),
                    rows=[{'id': i, 'conflict': conflict} for i, conflict in enumerate(plan.conflicts)],
                    row_key='id', pagination=10,
                ).classes('w-full')
            ui.label(str(plan.output)).classes('muted break-all')
            self.apply.enable()

    async def apply_plan(self) -> None:
        plan = self.plan
        if plan is None:
            return
        skipped = f'\n{len(plan.conflicts):,} conflicting hashes will be skipped.' if plan.conflicts else ''
        if not await confirm(
            'Apply ACEText merge?',
            f'{plan.output}\n{len(plan.restore):,} translated ACTs will be restored from their originals. '
            f'Replaced files will be backed up.{skipped}',
            'Write ACTs',
        ):
            return
        if plan is not self.plan:
            return
        result = await self.tasks.run(
            'Applying ACEText merge', lambda report: (apply_merge(plan, OUTPUT_DIR / 'Temp', report),),
        )
        if result is None:
            return
        self.plan = None
        self.apply.disable()
        backup, = result
        if backup is None:
            self.status.set_text('The output and selected files already match the preview.')
        else:
            self.status.set_text(
                f'Wrote {plan.output} · Restored {len(plan.restore):,} ACTs · '
                f'Skipped {len(plan.conflicts):,} hashes · Backup {backup}',
            )
