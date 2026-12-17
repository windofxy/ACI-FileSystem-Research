from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

from app.aci_text_tools.ace_text_parser import parse_ace_text_data
from app.archive_workspace import ArchiveWorkspace, ContainerView, hash_label
from app.pac_parser import PACDirectoryEntry, get_child_container, get_item_payload, parse_fhm_container, read_fhm_blob

from .event_parser import EVENT_KINDS, EventRow, EventText, TextIndex, _read_events
from .tss_runtime import path_root, tss_load_slots


INFO_ROOT = 0x3F20632F
DROP_ROOT = 0x761B5E0D
ANNOUNCEMENT_ROOT = 0x58CF00C0
TEXT_ROOTS = (ANNOUNCEMENT_ROOT, 0xFCC2AC23, 0x0AC159B1, 0x375BA2DC)
TABLE_ROOTS = (INFO_ROOT, DROP_ROOT)


@dataclass(frozen=True, slots=True)
class ArchiveEventFile:
    root: PACDirectoryEntry
    items: tuple[int, ...]

    def read(self) -> bytes:
        blob = read_fhm_blob(self.root.pac_file, self.root.header)
        container = parse_fhm_container(blob)
        for index in self.items[:-1]:
            container = get_child_container(blob, container, index)
        if self.items[-1] >= container.count:
            raise ValueError('The source LVST is no longer at its original archive location. Reload the archives.')
        return get_item_payload(blob, container.items[self.items[-1]])


@dataclass(slots=True)
class ArchiveEvents:
    input_folders: tuple[Path, ...]
    slots: tuple[int, ...]
    missing_slots: tuple[int, ...]
    roots: dict[int, PACDirectoryEntry]
    rows: dict[str, list[EventRow]]
    related: dict[tuple[int, str, int], list[EventRow]]
    file_hashes: dict[Path, str]
    files: dict[Path, ArchiveEventFile]
    warnings: list[str]

    def links(self, row: EventRow, kind: str, target: int | None = None) -> list[EventRow]:
        root = path_root(row.relative)
        return self.related.get((root, kind, row.record_id if target is None else target), []) if root is not None else []

    def export_relative(self, source: Path) -> Path:
        root = self.files[source].root
        return Path(root.relative_path).with_suffix('') / source.relative_to(root.pac_file.path)

    def read_source(self, source: Path) -> bytes:
        return self.files[source].read()


def load_archive_events(
    pac_folder: Path | None,
    tss_folder: Path | None,
    profile: str,
    *,
    preload_slot_15: bool = False,
    report=lambda *_: None,
) -> ArchiveEvents:
    pac_folder = pac_folder.resolve() if pac_folder else None
    tss_folder = tss_folder.resolve() if tss_folder else None
    report(0, 0, 'Opening PAC/TSS catalogues')
    workspace = ArchiveWorkspace(pac_folder=pac_folder, tss_folder=tss_folder)
    slots = tss_load_slots(profile, preload_slot_15=preload_slot_15) if tss_folder else ()
    missing = tuple(slot for slot in slots if slot not in workspace.slot_packages)
    hashes = (*TEXT_ROOTS, *TABLE_ROOTS)
    selected = {}
    for entry in workspace.effective_roots(profile, preload_slot_15=preload_slot_15):
        root = workspace.root(entry.location)
        if root.header.hash_id in hashes:
            selected[root.header.hash_id] = root, entry.location

    reader = workspace.reader()
    empty = TextIndex()
    indexes = {
        key: (TextIndex(), f'{selected[key][0].relative_path}/{hash_label(key)}')
        for key in TEXT_ROOTS if key in selected and not selected[key][0].header.is_deleted
    }
    texts = EventText(empty, [], None, None, archive_indexes=indexes.values())
    rows: dict[str, list[EventRow]] = {kind: [] for kind in EVENT_KINDS}
    related: dict[tuple[int, str, int], list[EventRow]] = defaultdict(list)
    fingerprints: dict[Path, str] = {}
    files: dict[Path, ArchiveEventFile] = {}
    warnings: list[str] = []

    for step, hash_id in enumerate(hashes):
        if hash_id not in selected:
            continue
        root, location = selected[hash_id]
        if root.header.is_deleted:
            continue
        label = hash_label(hash_id)
        origin = f'{root.relative_path}/{label}'
        report(step, len(hashes), f'Reading {origin}')
        index = indexes[hash_id][0] if hash_id in indexes else None
        archive = root.pac_file.path
        try:
            blob = read_fhm_blob(root.pac_file, root.header)
            view = ContainerView(blob, parse_fhm_container(blob), None)
            for entry in reader.recursive_entries(location, view):
                item = entry.item
                assert item is not None
                if not entry.name.endswith('.act' if index is not None else '.lvst'):
                    continue
                children = entry.location.children
                relative = Path(label).joinpath(*(str(child) for child in children), entry.name)
                source = archive / relative
                try:
                    data = get_item_payload(blob, item)
                    if index is not None:
                        index.add(parse_ace_text_data(data, relative).entries)
                        continue
                    records = _read_events(archive, source, data, empty, texts)
                except (OSError, ValueError) as error:
                    warnings.append(f'{root.relative_path}/{relative.as_posix()} · {error}')
                    continue
                if records:
                    fingerprints[source] = sha256(data).hexdigest()
                    files[source] = ArchiveEventFile(root, (*children, item.index))
                for row in records:
                    row = replace(row, package=root.relative_path)
                    rows[row.schema.kind].append(row)
                    key = row.parent_id if row.parent_id is not None else row.record_id
                    related[(hash_id, row.schema.kind, key)].append(row)
        except (OSError, ValueError) as error:
            warnings.append(f'{origin} · {error}')
    return ArchiveEvents(
        tuple(folder for folder in (pac_folder, tss_folder) if folder is not None), slots, missing,
        {key: root for key, (root, _) in selected.items()},
        rows, related, fingerprints, files, warnings,
    )
