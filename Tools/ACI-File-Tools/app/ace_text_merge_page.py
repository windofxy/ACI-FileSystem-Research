from __future__ import annotations

from pathlib import Path
import re

from nicegui import ui

from app.aci_text_tools.ace_text_merge import SHARED_ACTS, FolderMergePlan, apply_merge, prepare_folder_merge
from app.localization import read_json
from app.translation_page import TRANSLATION_CONFIG, read_sources
from app.ui_common import OUTPUT_DIR, Tasks, columns, confirm, local_path, path_field, show_error


def relative_act_path(value: str) -> Path:
    path = local_path(value)
    for index, part in enumerate(path.parts):
        if re.fullmatch(r'0x[0-9a-f]{1,8}', part, re.IGNORECASE):
            relative = Path(*path.parts[index:])
            if relative.suffix.lower() == '.act' and '..' not in relative.parts:
                return relative
            break
    raise ValueError(f'The configured ACT path must include its FHM root hash: {path}')


class ACETextMergePage:
    def __init__(self, tasks: Tasks) -> None:
        self.tasks = tasks
        self.plan: FolderMergePlan | None = None
        self.revision = 0

        with ui.column().classes('panel w-full gap-3'):
            with ui.row().classes('w-full items-center gap-2'):
                with ui.column().classes('grow gap-0'):
                    self.config = path_field('ACEText Translate configuration', mode='file', suffix='.json')
                    self.config.set_value(str(TRANSLATION_CONFIG))
                ui.button('Load config', icon='folder_open', on_click=self.load_config).props('outline')
            with ui.element('div').classes('form-grid'):
                self.output = path_field('Output folder containing translated ACTs', mode='folder', start=OUTPUT_DIR)
                self.reference = path_field('Original ACT reference folder (required)', mode='folder', start=OUTPUT_DIR)
            self.restore = ui.checkbox('Restore included ACTs from the reference folder after merging')
            ui.label(
                'All shared ACT targets keep their current translations. Excluding a shared ACT skips it as a source.',
            ).classes('muted')
            with ui.row().classes('w-full items-center gap-2'):
                ui.button('Preview merge', icon='preview', on_click=self.preview).props('unelevated')
                self.apply = ui.button('Apply merge', icon='merge', on_click=self.apply_plan).props('outline')
                self.apply.disable()
            self.status = ui.label('Choose the reference and output folders.').classes('muted break-all')

        with ui.column().classes('panel w-full gap-2'):
            with ui.row().classes('w-full items-center gap-2'):
                ui.label('ACTs to exclude from merging').classes('panel-title grow')
                ui.button('Clear exclusions', on_click=self.clear_exclusions).props('flat')
            self.table = ui.table(
                columns=columns(('description', 'Description'), ('path', 'ACT path')),
                rows=[], row_key='path', selection='multiple', pagination=15, on_select=self.invalidate,
            ).classes('w-full')
        self.details = ui.column().classes('w-full gap-2')
        self.config.on_value_change(self.config_changed)
        self.reference.on_value_change(self.invalidate)
        self.output.on_value_change(self.invalidate)
        self.restore.on_value_change(self.invalidate)
        if TRANSLATION_CONFIG.is_file():
            self.load_config()

    def invalidate(self) -> None:
        self.revision += 1
        if self.plan is not None:
            self.status.set_text('Preview the current folders and exclusions before applying the merge.')
        self.plan = None
        self.apply.disable()
        self.details.clear()

    def config_changed(self) -> None:
        self.invalidate()
        self.table.update_rows([])
        self.table.selected = []
        self.status.set_text('Load the selected configuration.')

    def load_config(self) -> None:
        self.config_changed()
        try:
            payload = read_json(local_path(self.config.value))
            sources = read_sources(payload)
            settings = payload.get('merge', {})
            if not isinstance(settings, dict):
                raise ValueError('The merge configuration must be a JSON object.')
            reference = settings.get('reference_dir', '')
            output = settings.get('output_dir', '')
            restore = settings.get('restore_originals', False)
            excluded_paths = settings.get('excluded_acts', [])
            if not isinstance(reference, str) or not isinstance(output, str) or not isinstance(restore, bool):
                raise ValueError('Merge folders must be paths and restore_originals must be a boolean.')
            if not isinstance(excluded_paths, list) or any(not isinstance(path, str) for path in excluded_paths):
                raise ValueError('excluded_acts must be a list of ACT paths.')
            excluded = {relative_act_path(path).as_posix().casefold() for path in excluded_paths}
            rows = []
            found = set()
            for source in sources:
                if not source.output_path:
                    continue
                path = relative_act_path(source.output_path).as_posix()
                if path.casefold() in found:
                    raise ValueError(f'Duplicate configured ACT path: {path}')
                found.add(path.casefold())
                rows.append({'description': source.description or path, 'path': path})
        except (AttributeError, OSError, TypeError, ValueError) as error:
            show_error('Load ACEText Translate configuration', str(error))
            return
        self.table.update_rows(rows)
        self.table.selected = [row for row in rows if row['path'].casefold() in excluded]
        self.reference.set_value(reference)
        self.output.set_value(output)
        self.restore.set_value(restore)
        self.status.set_text(f'Loaded {len(rows):,} ACTs · {len(self.table.selected):,} excluded.')

    def clear_exclusions(self) -> None:
        self.table.selected = []
        self.invalidate()

    async def preview(self) -> None:
        self.invalidate()
        try:
            if not self.table.rows:
                raise ValueError('Load an ACEText Translate configuration with ACT sources first.')
            reference = local_path(self.reference.value)
            output = local_path(self.output.value)
        except ValueError as error:
            show_error('Preview ACEText merge', str(error))
            return
        revision = self.revision
        excluded = {row['path'] for row in self.table.selected}
        sources = [(row['description'], Path(row['path'])) for row in self.table.rows if row['path'] not in excluded]
        restore = self.restore.value
        plan = await self.tasks.run(
            'Previewing ACEText merge',
            lambda report: prepare_folder_merge(reference, output, sources, restore=restore, report=report),
            cancellable=True,
        )
        if revision != self.revision:
            return
        if plan is None:
            self.status.set_text('Preview did not complete.')
            return
        self.plan = plan
        self.status.set_text(
            f'{len(plan.outputs):,} shared targets · {len(excluded):,} sources excluded · '
            f'{len(plan.restore):,} ACTs to restore · {len(plan.delete):,} ACTs to delete',
        )
        with self.details:
            for (name, _), target in zip(SHARED_ACTS, plan.outputs, strict=True):
                with ui.column().classes('panel w-full gap-2'):
                    ui.label(name).classes('panel-title')
                    ui.label(
                        f'{target.added_rows:,} added rows · {target.updated_rows:,} updated rows · '
                        f'{len(target.conflicts):,} skipped hashes · '
                        f'DataVersion {target.data_version}',
                    )
                    if target.conflicts:
                        ui.table(
                            columns=columns(('conflict', 'Skipped hash and reason')),
                            rows=[{'id': i, 'conflict': conflict} for i, conflict in enumerate(target.conflicts)],
                            row_key='id', pagination=10,
                        ).classes('w-full')
                    ui.label(str(target.output)).classes('muted break-all')
        self.apply.enable()

    async def apply_plan(self) -> None:
        plan = self.plan
        if plan is None:
            return
        messages = [str(target.output) for target in plan.outputs]
        messages.append(f'{len(plan.restore):,} ACTs will be restored from the reference folder.')
        messages.append(f'{len(plan.delete):,} ACTs without metadata will be deleted.')
        if plan.delete:
            messages.append('FHM directories left empty by these deletions will be removed.')
        if plan.restore and any(target.conflicts for target in plan.outputs):
            messages.append('Included ACTs with skipped hashes will also be restored.')
        messages.append('Replaced files will be backed up.')
        if not await confirm('Apply ACEText merge?', '\n'.join(messages), 'Write ACTs'):
            return
        if plan is not self.plan:
            return
        result = await self.tasks.run(
            'Applying ACEText merge', lambda report: (apply_merge(plan, OUTPUT_DIR / 'Temp', report),),
        )
        if result is None:
            return
        self.apply.disable()
        self.plan = None
        backup, = result
        if backup is None:
            self.status.set_text('The shared and included ACTs already match the preview.')
        else:
            self.status.set_text(
                f'Applied merge to {len(plan.outputs):,} shared ACTs · Restored {len(plan.restore):,} ACTs · '
                f'Deleted {len(plan.delete):,} ACTs · Backup {backup}',
            )
