from __future__ import annotations

from nicegui import ui

from app.archive_workspace import hash_label
from app.pac_diff import compare_pac_files
from app.ui_common import EntryTable, Tasks, bytes_label, columns, key_values, local_path, metrics, path_field, show_error


class DiffPage:
    def __init__(self, tasks: Tasks) -> None:
        self.tasks = tasks
        self.result = None
        self.roots = []
        with ui.column().classes('panel w-full gap-3'):
            with ui.element('div').classes('form-grid'):
                self.original = path_field('Original PAC', mode='file', suffix='.pac')
                self.repacked = path_field('Repacked PAC', mode='file', suffix='.pac')
            with ui.row().classes('w-full items-center gap-3'):
                ui.button('Compare PACs', icon='difference', on_click=self.compare).props('unelevated')
                self.status = ui.label('Compare root headers and compression layouts by HashID.').classes('muted')
            self.original.on('keydown.enter', self.compare)
            self.repacked.on('keydown.enter', self.compare)

        self.summary = ui.column().classes('w-full')
        with ui.element('div').classes('inspection-layout'):
            with ui.column().classes('panel min-w-0 gap-3'):
                with ui.row().classes('w-full items-center justify-between'):
                    ui.label('Root comparison').classes('panel-title')
                    self.filter = ui.select(
                        ['All roots', 'Differences', 'High risk', 'Matches'],
                        value='All roots', on_change=self.render_table,
                    ).props('outlined dense')
                self.table = EntryTable(
                    (('risk', 'Risk'), ('status', 'Status'), ('hash', 'HashID'), ('group', 'Group'), ('summary', 'Summary')),
                    self.select_root,
                )
                self.table.table.add_slot('body-cell-risk', '''
                    <q-td :props="props">
                        <q-badge :color="{High:'negative', Medium:'orange-9', Low:'blue-grey-7'}[props.value] || 'grey-8'">
                            {{ props.value }}
                        </q-badge>
                    </q-td>
                ''')
            with ui.column().classes('panel inspector min-w-0'):
                ui.label('Root details').classes('panel-title')
                self.details = ui.column().classes('w-full gap-3')
        self.select_root(None)

    async def compare(self) -> None:
        try:
            original = local_path(self.original.value)
            repacked = local_path(self.repacked.value)
        except ValueError as error:
            show_error('Compare PACs', str(error))
            return
        result = await self.tasks.run(
            'Comparing PACs', lambda report: compare_pac_files(original, repacked, report), cancellable=True,
        )
        if result is None:
            return
        self.result = result
        self.status.set_text(
            f'{bytes_label(result.original_pac.file_size)} original · {bytes_label(result.repacked_pac.file_size)} repacked'
        )
        self.summary.clear()
        with self.summary:
            metrics((
                ('Original roots', f'{result.original_root_count:,}'), ('Repacked roots', f'{result.repacked_root_count:,}'),
                ('Matches', f'{result.match_count:,}'), ('Changed', f'{result.changed_count:,}'),
                ('Missing in repacked', f'{result.missing_in_repacked_count:,}'),
                ('Missing in original', f'{result.missing_in_original_count:,}'), ('High risk', f'{result.high_risk_count:,}'),
            ))
        self.render_table()

    def render_table(self) -> None:
        if self.result is None:
            return
        predicates = {
            'All roots': lambda _: True,
            'Differences': lambda root: root.status != 'Match',
            'High risk': lambda root: root.risk_level == 'High',
            'Matches': lambda root: root.status == 'Match',
        }
        self.roots = [root for root in self.result.roots if predicates[self.filter.value](root)]
        rows = []
        for index, root in enumerate(self.roots):
            original = root.group_id_original if root.group_id_original is not None else '—'
            repacked = root.group_id_repacked if root.group_id_repacked is not None else '—'
            group = str(original) if original == repacked else f'{original} → {repacked}'
            rows.append(dict(id=index, risk=root.risk_level, status=root.status, hash=hash_label(root.hash_id), group=group, summary=root.summary))
        selected = 0 if rows else None
        self.table.replace(rows, selected)
        self.select_root(selected)

    def select_root(self, index: int | None) -> None:
        self.details.clear()
        with self.details:
            if index is None:
                ui.label('Select a root to inspect its differences.').classes('muted')
                return
            root = self.roots[index]
            ui.label(hash_label(root.hash_id)).classes('item-title')
            key_values((('Status', root.status), ('Risk', root.risk_level), ('Summary', root.summary)))
            if root.differences:
                rows = [
                    dict(field=diff.field_name, risk=diff.risk_level, original=diff.original_value, repacked=diff.repacked_value, note=diff.note)
                    for diff in root.differences
                ]
                ui.table(
                    columns=columns(
                        ('field', 'Field'), ('risk', 'Risk'), ('original', 'Original'), ('repacked', 'Repacked'), ('note', 'Note'),
                    ),
                    rows=rows, row_key='field', pagination=15,
                ).classes('w-full diff-values')
