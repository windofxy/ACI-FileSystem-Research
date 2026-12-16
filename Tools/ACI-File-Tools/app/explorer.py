from __future__ import annotations

from pathlib import Path

from nicegui import ui

from app.aci_game_event_tools.tss_runtime import TSS_PROFILE_LABELS, TSS_PROFILES
from app.archive_workspace import ArchiveReader, ArchiveWorkspace, ContainerView, Entry, Location
from app.pac_parser import build_fhm_item_metadata, build_root_fhm_metadata, format_ace_date, format_ace_date_rev, list_resource_type_infos
from app.ui_common import (
    INPUT_DIR, OUTPUT_DIR, EntryTable, Tasks, bytes_label, columns, confirm, key_values, local_path, path_field, pick_path, show_error,
)


class ExplorerPage:
    def __init__(self, tasks: Tasks, *, standalone: bool = False) -> None:
        self.standalone = standalone
        self.tasks = tasks
        self.workspace: ArchiveWorkspace | None = None
        self.reader: ArchiveReader | None = None
        self.location = Location()
        self.view: ContainerView | None = None
        self.entries: list[Entry] = []
        self.selected: Entry | None = None
        self.recursive_results = False
        self.output_dir: Path | None = None
        self.fhm_path: ui.input | None = None
        self.pac_folder: ui.input | None = None
        self.tss_folder: ui.input | None = None
        self.tss_profile: ui.select | None = None
        self.profile_status: ui.label | None = None

        with ui.column().classes('panel w-full gap-3'):
            if standalone:
                with ui.row().classes('w-full items-center gap-2'):
                    self.fhm_path = ui.input('FHM path').props('outlined dense').classes('archive-path')
                    self.fhm_path.on('keydown.enter', self.load_path)
                    ui.button('Load', on_click=self.load_path).props('unelevated')
                    ui.button('Open file', icon='insert_drive_file', on_click=self.open_file).props('outline')
            else:
                with ui.element('div').classes('form-grid'):
                    self.pac_folder = path_field('PAC folder', mode='folder')
                    self.tss_folder = path_field('TSS folder', mode='folder')
                    self.pac_folder.on('keydown.enter', self.load_path)
                    self.tss_folder.on('keydown.enter', self.load_path)
                ui.button('Load', on_click=self.load_path).props('unelevated')
            instruction = 'Open an FHM file to inspect its contents.' if standalone else 'Choose a PAC folder, a TSS folder, or both.'
            self.status = ui.label(instruction).classes('muted break-all')

        with ui.element('div').classes('inspection-layout'):
            with ui.column().classes('panel gap-3 min-w-0'):
                with ui.row().classes('w-full items-center gap-2'):
                    self.back = ui.button(icon='arrow_back', on_click=self.go_back).props('flat round aria-label=Back').tooltip('Back')
                    self.crumb = ui.label('Entries').classes('panel-title break-all grow')
                    self.open_entry = ui.button('Open entry', icon='arrow_forward', on_click=self.activate_selected).props('flat')
                if not standalone:
                    self.tss_profile = ui.select(
                        TSS_PROFILE_LABELS, label='TSS load profile', value='full_scan', on_change=self.change_profile,
                    ).props('outlined dense').classes('w-full')
                    self.tss_profile.set_visibility(False)
                    self.profile_status = ui.label('').classes('muted')
                    self.profile_status.set_visibility(False)
                with ui.row().classes('w-full items-center gap-2'):
                    self.query = ui.input('Search entries').props('outlined dense').classes('query-field')
                    self.query.on('keydown.enter', self.search)
                    types = {'*': 'All types', 'child': 'Child FHM', 'unknown': 'Unknown'}
                    types.update({info.magic_display: info.combo_label for info in list_resource_type_infos()})
                    self.resource = ui.select(types, value='*', label='Resource type').props('outlined dense options-dense').classes('type-field')
                    ui.button('Search', icon='search', on_click=self.search).props('flat')
                with ui.row().classes('items-center gap-4'):
                    self.exact = ui.checkbox('Exact match')
                    self.recursive = ui.checkbox('Recursive search')
                self.table = EntryTable(
                    (('name', 'Entry'), ('kind', 'Type'), ('size', 'Size'), ('source', 'Source / Group')),
                    self.select_entry, self.activate_row,
                )
            with ui.column().classes('panel inspector min-w-0'):
                ui.label('Inspector').classes('panel-title')
                self.details = ui.column().classes('w-full gap-3')
                ui.separator()
                with ui.row().classes('gap-2'):
                    self.export_selected_button = ui.button('Export selected', on_click=self.export_selected).props('outline')
                    self.export_tree_button = ui.button('Export tree', on_click=self.export_tree).props('outline')
                    self.export_filtered_button = ui.button('Export filtered', on_click=self.export_filtered).props('outline')
                    self.export_all_button = ui.button('Export all', icon='file_download', on_click=self.export_all).props('unelevated')
        self.refresh()

    async def open_file(self) -> None:
        assert self.fhm_path is not None
        path = await pick_path(self.fhm_path.value, mode='file', suffix='.fhm', start=INPUT_DIR)
        if path is not None:
            self.fhm_path.set_value(str(path))
            await self.load_path()

    async def load_path(self) -> None:
        try:
            fhm_file = local_path(self.fhm_path.value) if self.fhm_path is not None else None
            pac_value = (self.pac_folder.value or '').strip() if self.pac_folder is not None else ''
            tss_value = (self.tss_folder.value or '').strip() if self.tss_folder is not None else ''
            pac_folder = local_path(pac_value) if pac_value else None
            tss_folder = local_path(tss_value) if tss_value else None
            if fhm_file is None and pac_folder is None and tss_folder is None:
                raise ValueError('Choose a PAC folder, a TSS folder, or both.')
        except ValueError as error:
            show_error('Open source', str(error))
            return
        workspace = await self.tasks.run(
            'Opening FHM' if self.standalone else 'Merging PAC and TSS roots',
            lambda _: ArchiveWorkspace(pac_folder=pac_folder, tss_folder=tss_folder, fhm_file=fhm_file),
        )
        if workspace is None:
            return
        self.workspace = workspace
        self.reader = workspace.reader()
        self.location = workspace.start
        self.view = workspace.standalone
        self.status.set_text(str(fhm_file) if fhm_file is not None else '')
        if self.tss_profile is not None:
            self.tss_profile.set_visibility(bool(workspace.packages))
            self.update_profile_status()
        self.refresh()

    @property
    def profile(self) -> str:
        return self.tss_profile.value if self.tss_profile is not None else 'full_scan'

    def change_profile(self) -> None:
        workspace = self.workspace
        if workspace is not None:
            self.location, self.view = workspace.start, workspace.standalone
            self.reader = workspace.reader()
            self.update_profile_status()
            self.refresh()

    def update_profile_status(self) -> None:
        workspace = self.workspace
        if self.profile_status is None or workspace is None:
            return
        slots = [str(slot) for slot in TSS_PROFILES[self.profile] if slot not in workspace.slot_packages] if workspace.packages else []
        self.profile_status.set_visibility(bool(slots))
        self.profile_status.set_text(f'Slots absent from the input · {", ".join(slots)}' if slots else '')

    def refresh(self, selected_index: int | None = None) -> None:
        self.query.set_value('')
        self.resource.set_value('*')
        self.exact.set_value(False)
        self.recursive.set_value(False)
        self.recursive_results = False
        if self.workspace is None:
            self.crumb.set_text('Entries')
            self.back.disable()
            self.set_entries([])
            return
        self.crumb.set_text(self.workspace.breadcrumb(self.location))
        self.back.set_enabled(self.location != self.workspace.start)
        entries = self.workspace.listing(self.location, self.view, self.profile)
        self.set_entries(entries, selected_index)

    def set_entries(self, entries: list[Entry], selected_index: int | None = None) -> None:
        self.entries = entries
        rows = [self.row(index, entry) for index, entry in enumerate(entries)]
        self.table.replace(rows, selected_index)
        self.select_entry(selected_index)

    def row(self, index: int, entry: Entry) -> dict:
        workspace = self.workspace
        assert workspace is not None
        if entry.kind == 'root':
            root = workspace.root(entry.location)
            kind = 'Deleted root' if root.header.is_deleted else 'Root FHM'
            size = bytes_label(root.header.disk_size)
            source = f'{root.relative_path} / {root.header.group_id}'
        else:
            item = entry.item
            assert item is not None
            kind = 'Child FHM' if item.header.is_child else (item.resource_type_name or 'Unknown')
            size = bytes_label(item.data_header.size) if item.data_header else '—'
            source = workspace.breadcrumb(entry.location) if self.recursive_results else ''
        return dict(id=index, name=entry.name, kind=kind, size=size, source=source)

    async def search(self) -> None:
        workspace = self.workspace
        if workspace is None:
            return
        query = self.query.value.strip().casefold()
        exact = self.exact.value
        resource = self.resource.value
        recursive = self.recursive.value
        location, view = self.location, self.view

        def matches(entry: Entry) -> bool:
            if entry.item is not None:
                item = entry.item
                kind = 'child' if item.header.is_child else (item.resource_magic or 'unknown')
                if resource != '*' and kind != resource:
                    return False
                names = (entry.name, item.resource_extension, item.resource_type_name or '')
            else:
                root = workspace.root(entry.location)
                if query.startswith('0x'):
                    try:
                        return int(query, 16) == root.header.hash_id
                    except ValueError:
                        return False
                names = (entry.name, str(root.header.group_id), root.relative_path)
            terms = (value.casefold() for value in names)
            return not query or any(query == value if exact else query in value for value in terms)

        if recursive:
            roots = workspace.effective_roots(self.profile) if view is None else []

            def find(report):
                reader = workspace.reader()
                if view is not None:
                    return collect(reader.recursive_entries(location, view), report)
                found = []
                for index, root in enumerate(roots, 1):
                    report(index, len(roots), root.name)
                    root_location = root.location
                    if not workspace.root(root_location).header.is_deleted:
                        found.extend(collect(reader.recursive_entries(root_location, reader.container(root_location)), report))
                return found

            def collect(items, report):
                result = []
                for index, item in enumerate(items):
                    if view is not None and index % 256 == 0:
                        report(0, 0, f'{index:,} entries scanned')
                    if matches(item):
                        result.append(item)
                return result

            found = await self.tasks.run('Searching FHM resources', find, cancellable=True)
            if found is None:
                return
        else:
            found = [entry for entry in workspace.listing(location, view, self.profile) if matches(entry)]
        self.recursive_results = recursive
        self.set_entries(found)

    def select_entry(self, index: int | None) -> None:
        self.selected = self.entries[index] if index is not None and 0 <= index < len(self.entries) else None
        selected = self.selected
        workspace = self.workspace
        loaded = workspace is not None
        is_container = self.view is not None
        deleted = bool(loaded and selected and selected.kind == 'root' and workspace.root(selected.location).header.is_deleted)
        child = bool(selected and selected.item and selected.item.header.is_child)
        self.open_entry.set_enabled(bool(selected and not deleted and (selected.kind != 'item' or child or self.recursive_results)))
        self.export_selected_button.set_enabled(selected is not None)
        self.export_tree_button.set_enabled(bool(is_container or selected and selected.kind == 'root') or child)
        self.export_filtered_button.set_enabled(bool(self.entries))
        self.export_all_button.set_enabled(bool(loaded and (workspace.standalone is not None or workspace.effective_roots(self.profile))))
        self.render_details()

    def render_details(self) -> None:
        self.details.clear()
        workspace, selected = self.workspace, self.selected
        with self.details:
            if workspace is None:
                ui.label('Select a local archive to begin.').classes('muted')
            elif selected is not None and selected.kind == 'item':
                item = selected.item
                assert item is not None
                ui.label(selected.name).classes('item-title')
                key_values((
                    ('Resource type', item.resource_type_name or ('Child FHM' if item.header.is_child else 'Unknown')),
                    ('Magic', item.resource_magic or '—'),
                    ('Path', workspace.breadcrumb(selected.location)),
                ))
                self.metadata(build_fhm_item_metadata(item))
            elif selected is not None and selected.kind == 'root':
                root = workspace.root(selected.location)
                ui.label(selected.name).classes('item-title')
                values = [('Source', root.relative_path), ('Source priority', root.priority)]
                if root.header.is_deleted:
                    values.append(('Lookup result', 'Deletion marker masks other versions'))
                key_values(values)
                with ui.expansion('Source archive').classes('w-full'):
                    if root.package_index is not None:
                        package = workspace.packages[root.package_index]
                        key_values((('DPL offset', hex(package.inner_offset)), ('Wrapper', (package.wrapper_text or '—').strip())))
                    self.dpl_details(root.pac_file)
                self.metadata(build_root_fhm_metadata(root.header, []))
            elif self.view is not None:
                key_values((('FHM entries', self.view.container.count), ('Offset', hex(self.view.container.offset))))
                self.metadata(self.view.metadata or {})
            else:
                key_values((('Effective roots', f'{len(workspace.effective_roots(self.profile)):,}'),))

    @staticmethod
    def dpl_details(pac) -> None:
        key_values((
            ('Magic', pac.header.magic), ('Byte order', 'Big-endian' if pac.header.is_big_endian else 'Little-endian'),
            ('Version', format_ace_date(pac.header.version_raw)), ('Date', format_ace_date_rev(pac.header.date_raw)),
            ('Roots', pac.header.count), ('DPL size', bytes_label(pac.header.size)), ('File size', bytes_label(pac.file_size)),
        ))

    @staticmethod
    def metadata(metadata: dict) -> None:
        for title, data in metadata.items():
            if isinstance(data, dict):
                with ui.expansion(title, value=True).classes('w-full metadata-section'):
                    key_values(
                        (key, f'0x{value:08x}' if key == 'HashID' else hex(value) if 'Offset' in key else value)
                        for key, value in data.items()
                    )
            elif data:
                with ui.expansion(title.removesuffix('[]')).classes('w-full metadata-section'):
                    fields = tuple((key, key) for key in data[0])
                    ui.table(columns=columns(*fields), rows=data, pagination=10).classes('w-full')

    async def activate_selected(self) -> None:
        if self.selected is not None:
            await self.activate(self.selected)

    async def activate_row(self, event) -> None:
        if 0 <= event.args < len(self.entries):
            await self.activate(self.entries[event.args])

    async def activate(self, entry: Entry) -> None:
        workspace = self.workspace
        assert workspace is not None
        if entry.kind == 'root' and workspace.root(entry.location).header.is_deleted:
            return
        location, selected_index = entry.location, None
        if entry.item is not None:
            if entry.item.header.is_child:
                location = location.child(entry.item.index)
            elif self.recursive_results:
                selected_index = entry.item.index
            else:
                return
        await self.navigate(location, selected_index)

    async def go_back(self) -> None:
        if self.workspace is not None and self.location != self.workspace.start:
            await self.navigate(self.location.parent())

    async def navigate(self, location: Location, selected_index: int | None = None) -> None:
        workspace = self.workspace
        reader = self.reader
        assert workspace is not None and reader is not None
        view = None
        if workspace.standalone is not None or location.root_index is not None:
            view = await self.tasks.run('Opening FHM container', lambda _: reader.container(location))
            if view is None:
                return
        else:
            self.reader = workspace.reader()
        self.location, self.view = location, view
        self.refresh(selected_index)

    async def export_selected(self) -> None:
        workspace, entry = self.workspace, self.selected
        if workspace is None or entry is None:
            return
        reader = workspace.reader()
        name = reader.suggested_file(entry)
        if entry.kind == 'root' and workspace.root(entry.location).header.is_deleted:
            folder = await pick_path(OUTPUT_DIR, mode='folder', start=OUTPUT_DIR)
            if folder is None:
                return
            target = folder / name
        else:
            target = await pick_path(OUTPUT_DIR / name, mode='save', start=OUTPUT_DIR)
            if target is None:
                return
        if (target.exists() or target.with_name(f'{target.stem}.metadata.json').exists()) and not await confirm(
            'Overwrite files?', str(target), 'Overwrite',
        ):
            return
        source = workspace.fhm_file or workspace.root(entry.location).pac_file.path
        if target.resolve() == source.resolve():
            show_error('Export selected', 'Choose a different path from the source archive.')
            return
        result = await self.tasks.run('Exporting selected entry', lambda _: reader.export_file(entry, target))
        if result is not None:
            self.status.set_text(f'Exported {result}')

    async def export_tree(self) -> None:
        workspace = self.workspace
        if workspace is None:
            return
        entry = self.selected
        location = self.location
        if entry is not None:
            if entry.kind == 'root':
                location = entry.location
            elif entry.item is not None and entry.item.header.is_child:
                location = entry.location.child(entry.item.index)
        if workspace.standalone is None and location.root_index is None:
            return
        base = await self.export_base()
        if base is None:
            return
        reader = workspace.reader()
        target = reader.tree_target(base, location)
        if location.package_index is None and location.children:
            stem = reader.tree_target(base, Location(location.package_index, location.root_index)).name
            target = base / (stem + '_' + '_'.join(map(str, location.children)))
        result = await self.tasks.run(
            'Exporting FHM tree', lambda report: reader.export_container(location, target, report), cancellable=True,
        )
        if result is not None:
            self.status.set_text(f'Exported {result[0]:,} files and {result[1]:,} containers to {target}')

    async def export_all(self) -> None:
        workspace = self.workspace
        if workspace is None:
            return
        if workspace.standalone is not None:
            self.select_entry(None)
            self.table.table.selected = []
            await self.export_tree()
        else:
            await self.export_roots(workspace.effective_roots(self.profile))

    async def export_roots(self, entries: list[Entry]) -> None:
        workspace = self.workspace
        assert workspace is not None
        base = await self.export_base()
        if base is None:
            return
        reader = workspace.reader()

        def write(report):
            packages = {entry.location.package_index for entry in entries}
            for package_index in packages:
                workspace.write_archive_metadata(base, package_index)
            failures = []
            for index, entry in enumerate(entries, 1):
                report(index - 1, len(entries), entry.name)
                try:
                    reader.export_container(entry.location, reader.tree_target(base, entry.location))
                except (OSError, ValueError) as error:
                    failures.append(f'{workspace.breadcrumb(entry.location)} · {error}')
            return failures

        failures = await self.tasks.run('Exporting root FHM entries', write, cancellable=True)
        if failures is not None:
            self.status.set_text(f'Exported {len(entries) - len(failures):,} of {len(entries):,} roots to {base}')
            if failures:
                show_error(f'{len(failures):,} roots failed to export', '\n'.join(failures[:20]))

    async def export_filtered(self) -> None:
        workspace = self.workspace
        if workspace is None or not self.entries:
            return
        entries = self.entries.copy()
        if entries[0].kind == 'root':
            await self.export_roots(entries)
            return
        base = await self.export_base()
        if base is None:
            return
        reader = workspace.reader()

        def write(report):
            for package_index in {entry.location.package_index for entry in entries}:
                workspace.write_archive_metadata(base, package_index)
            reader.export_filtered(entries, base, report)
            return len(entries)

        result = await self.tasks.run('Exporting filtered entries', write, cancellable=True)
        if result is not None:
            self.status.set_text(f'Exported {result:,} {"entry" if result == 1 else "entries"} to {base}')

    async def export_base(self) -> Path | None:
        workspace = self.workspace
        assert workspace is not None
        default = self.output_dir or (OUTPUT_DIR / workspace.pac_folder.name if workspace.pac_folder is not None else OUTPUT_DIR)
        target = await pick_path(default, mode='folder', start=OUTPUT_DIR)
        if target is not None:
            self.output_dir = target
        return target
