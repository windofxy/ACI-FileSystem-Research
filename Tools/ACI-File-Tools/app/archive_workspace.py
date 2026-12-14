from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

from aci_game_event_tools.tss_runtime import TSS_PROFILES, runtime_package_slot
from app.fhm_precedence import TSS_PRIORITY
from app.pac_parser import (
    DPLCompressionHeader,
    FHMItem,
    PACDirectoryEntry,
    PACFile,
    ParsedFHMContainer,
    TSSFile,
    build_fhm_item_metadata,
    build_root_fhm_metadata,
    export_container_as_standalone_fhm,
    export_container_tree_to_directory,
    get_child_container,
    get_item_payload,
    parse_fhm_container,
    parse_pac_directory_merged,
    parse_pac_file,
    parse_tss_directory,
    parse_tss_file,
    read_fhm_blob_with_compression_headers,
    read_fhm_blob_with_compression_headers_from_buffer,
    resolve_fhm_roots,
    write_export_metadata_json,
    write_pac_archive_metadata_json,
)


def hash_label(value: int) -> str:
    return f'0x{value:08x}'


@dataclass(frozen=True)
class Location:
    package_index: int | None = None
    root_index: int | None = None
    children: tuple[int, ...] = ()

    def child(self, index: int) -> Location:
        return Location(self.package_index, self.root_index, (*self.children, index))

    def parent(self) -> Location:
        if self.children:
            return Location(self.package_index, self.root_index, self.children[:-1])
        if self.root_index is not None:
            return Location(self.package_index)
        return Location()


@dataclass(frozen=True)
class Entry:
    kind: str
    name: str
    location: Location
    item: FHMItem | None = None


@dataclass(frozen=True)
class ContainerView:
    blob: bytes
    container: ParsedFHMContainer
    metadata: dict | None


class ArchiveWorkspace:
    def __init__(self, format_name: str, path: Path, tss_overlay: Path | None = None) -> None:
        self.format = format_name
        self.path = path
        self.pac: PACFile | None = None
        self.packages: list[TSSFile] = []
        self.roots: list[PACDirectoryEntry] = []
        self.start = Location()
        self.standalone: ContainerView | None = None
        self.package_roots: list[list[PACDirectoryEntry]] = []
        self.package_name_counts: Counter[str] = Counter()
        self.package_folder = path if path.is_dir() else path.parent
        self.slot_packages: dict[int, int] = {}
        self._runtime_entries: dict[str, list[Entry]] = {}
        if tss_overlay is not None and (format_name != 'PAC' or not path.is_dir()):
            raise ValueError('Choose a PAC folder to load a TSS overlay.')

        if format_name == 'FHM':
            blob = path.read_bytes()
            self.standalone = ContainerView(blob, parse_fhm_container(blob), None)
        elif format_name == 'TSS':
            self.packages = parse_tss_directory(path) if path.is_dir() else [parse_tss_file(path)]
            if not path.is_dir():
                self.start = Location(0)
        elif path.is_dir():
            self.roots = parse_pac_directory_merged(path, include_deleted=True)
            if tss_overlay is not None:
                self.package_folder = tss_overlay
                self.packages = [
                    parse_tss_file(candidate) for candidate in sorted(tss_overlay.iterdir())
                    if candidate.suffix.casefold() == '.tss' and runtime_package_slot(candidate.stem) is not None
                    and candidate.is_file()
                ]
                if not self.packages:
                    raise ValueError(f'No numbered NPWR04428_00 TSS files found in {tss_overlay}.')
        else:
            self.pac = parse_pac_file(path)
            self.roots = [PACDirectoryEntry(self.pac, header, 0, path.name) for header in self.pac.fhm_headers]

        for index, package in enumerate(self.packages):
            relative = package.path.relative_to(self.package_folder)
            self.package_roots.append([
                PACDirectoryEntry(package.pac_file, header, TSS_PRIORITY, str(relative), index)
                for header in package.pac_file.fhm_headers
            ])
            self.package_name_counts[package.path.stem.casefold()] += 1
            slot = runtime_package_slot(package.path.stem)
            if slot is not None and relative.parent == Path('.'):
                if slot in self.slot_packages:
                    raise ValueError(f'Multiple TSS files in {self.package_folder} use slot {slot}.')
                self.slot_packages[slot] = index

    def runtime_entries(self, profile: str) -> list[Entry]:
        if profile not in self._runtime_entries:
            slots = TSS_PROFILES[profile]
            tss_sources = (self.package_roots[self.slot_packages[slot]] for slot in slots if slot in self.slot_packages)
            winners = resolve_fhm_roots(chain(self.roots, *tss_sources))
            pac_indexes = {entry.header.hash_id: index for index, entry in enumerate(self.roots)}
            entries = []
            for root in winners:
                hash_id = root.header.hash_id
                index = root.header.index if root.package_index is not None else pac_indexes[hash_id]
                entries.append(Entry('root', hash_label(hash_id), Location(root.package_index, index)))
            self._runtime_entries[profile] = entries
        return self._runtime_entries[profile]

    def root(self, location: Location) -> PACDirectoryEntry:
        assert location.root_index is not None
        roots = self.roots if location.package_index is None else self.package_roots[location.package_index]
        return roots[location.root_index]

    def listing(self, location: Location, view: ContainerView | None) -> list[Entry]:
        if view is not None:
            return [Entry('item', item.display_name, location, item) for item in view.container.items]
        if self.format == 'TSS' and self.packages and location.package_index is None:
            return [Entry('package', package.path.name, Location(index)) for index, package in enumerate(self.packages)]
        roots = self.roots if location.package_index is None else self.package_roots[location.package_index]
        return [
            Entry('root', hash_label(root.header.hash_id), Location(location.package_index, index))
            for index, root in enumerate(roots)
        ]

    def breadcrumb(self, location: Location) -> str:
        parts = [self.path.name]
        if self.path.is_dir() and location.package_index is not None:
            parts.append(str(self.packages[location.package_index].path.relative_to(self.package_folder)))
        if location.root_index is not None:
            parts.append(hash_label(self.root(location).header.hash_id))
        parts.extend(str(index) for index in location.children)
        return ' / '.join(parts)

    def reader(self) -> ArchiveReader:
        return ArchiveReader(self)

    def package_target(self, base: Path, package_index: int) -> Path:
        package = self.packages[package_index]
        if self.package_name_counts[package.path.stem.casefold()] > 1:
            return base / package.path.relative_to(self.package_folder).with_suffix('')
        return base / package.path.stem

    def write_archive_metadata(self, base: Path, package_index: int | None) -> None:
        if package_index is not None:
            package = self.packages[package_index]
            target = self.package_target(base, package_index)
            target.mkdir(parents=True, exist_ok=True)
            write_pac_archive_metadata_json(target, package.pac_file, tss_offset=package.inner_offset)
        elif self.pac is not None:
            base.mkdir(parents=True, exist_ok=True)
            write_pac_archive_metadata_json(base, self.pac)


class ArchiveReader:
    """Keep at most one decoded root and one inner TSS archive per operation."""

    def __init__(self, workspace: ArchiveWorkspace) -> None:
        self.workspace = workspace
        self.package_index: int | None = None
        self.package_bytes = b''
        self.root_location: Location | None = None
        self.root_view: ContainerView | None = None

    def root_bytes(self, location: Location) -> tuple[bytes, list[DPLCompressionHeader]]:
        root = self.workspace.root(location)
        if location.package_index is None:
            return read_fhm_blob_with_compression_headers(root.pac_file, root.header)
        if self.package_index != location.package_index:
            package = self.workspace.packages[location.package_index]
            with package.path.open('rb') as stream:
                stream.seek(package.inner_offset)
                self.package_bytes = stream.read()
            self.package_index = location.package_index
        return read_fhm_blob_with_compression_headers_from_buffer(self.package_bytes, root.header)

    def container(self, location: Location) -> ContainerView:
        workspace = self.workspace
        root_location = Location(location.package_index, location.root_index)
        if workspace.standalone is not None:
            view = workspace.standalone
        else:
            if self.root_location != root_location or self.root_view is None:
                blob, blocks = self.root_bytes(location)
                header = workspace.root(location).header
                self.root_view = ContainerView(blob, parse_fhm_container(blob), build_root_fhm_metadata(header, blocks))
                self.root_location = root_location
            view = self.root_view
        for index in location.children:
            item = view.container.items[index]
            child = get_child_container(view.blob, view.container, index)
            view = ContainerView(view.blob, child, build_fhm_item_metadata(item))
        return view

    def recursive_entries(self, location: Location, view: ContainerView):
        pending = [(location, view.container, iter(view.container.items))]
        while pending:
            parent, container, items = pending[-1]
            item = next(items, None)
            if item is None:
                pending.pop()
                continue
            if item.header.is_child:
                child = get_child_container(view.blob, container, item.index)
                if any(ancestor.offset == child.offset for _, ancestor, _ in pending):
                    raise ValueError('An FHM child points back to an ancestor container.')
                pending.append((parent.child(item.index), child, iter(child.items)))
            else:
                yield Entry('item', item.display_name, parent, item)

    def suggested_file(self, entry: Entry) -> str:
        if entry.kind == 'root':
            header = self.workspace.root(entry.location).header
            return f'{entry.name}.metadata.json' if header.is_deleted else f'{header.group_id}.fhm'
        return entry.name

    def export_file(self, entry: Entry, target: Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        if entry.kind == 'root':
            header = self.workspace.root(entry.location).header
            if header.is_deleted:
                return write_export_metadata_json(target.parent / entry.name, build_root_fhm_metadata(header, []))
            payload, blocks = self.root_bytes(entry.location)
            metadata = build_root_fhm_metadata(header, blocks)
        else:
            assert entry.item is not None
            view = self.container(entry.location)
            item = entry.item
            metadata = build_fhm_item_metadata(item)
            if item.header.is_child:
                child = get_child_container(view.blob, view.container, item.index)
                payload = export_container_as_standalone_fhm(view.blob, child)
            else:
                payload = get_item_payload(view.blob, item)
        target.write_bytes(payload)
        write_export_metadata_json(target, metadata)
        return target

    def export_container(self, location: Location, target: Path, progress=None) -> tuple[int, int]:
        if location.root_index is not None:
            header = self.workspace.root(location).header
            if header.is_deleted:
                target.parent.mkdir(parents=True, exist_ok=True)
                write_export_metadata_json(target, build_root_fhm_metadata(header, []))
                return 0, 0
        view = self.container(location)
        return export_container_tree_to_directory(
            view.blob, view.container, target, root_metadata=view.metadata, progress_callback=progress,
        )

    def tree_target(self, base: Path, location: Location) -> Path:
        workspace = self.workspace
        if location.package_index is not None:
            base = workspace.package_target(base, location.package_index)
        name = workspace.path.stem if workspace.standalone is not None else hash_label(workspace.root(location).header.hash_id)
        return base.joinpath(name, *(str(index) for index in location.children))

    def export_filtered(self, entries: list[Entry], base: Path, progress) -> None:
        metadata_written: set[Location] = set()
        for number, entry in enumerate(entries, 1):
            progress(number - 1, len(entries), entry.name)
            location = entry.location
            if entry.kind == 'root':
                self.export_container(location, self.tree_target(base, location))
                continue
            assert entry.item is not None
            ancestor = location
            while ancestor not in metadata_written:
                folder = self.tree_target(base, ancestor)
                folder.mkdir(parents=True, exist_ok=True)
                view = self.container(ancestor)
                if view.metadata is not None:
                    write_export_metadata_json(folder, view.metadata)
                metadata_written.add(ancestor)
                if not ancestor.children:
                    break
                ancestor = ancestor.parent()
            if entry.item.header.is_child:
                child = location.child(entry.item.index)
                self.export_container(child, self.tree_target(base, child))
            else:
                self.export_file(entry, self.tree_target(base, location) / entry.name)
