from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.aci_text_tools.ace_table_parser import LVSTColumnType, parse_ace_table_bytes
from app.aci_text_tools.ace_text_parser import parse_ace_text_data
from app.aci_game_event_tools.tss_runtime import tss_load_slots
from app.archive_workspace import ArchiveWorkspace, Location
from app.pac_parser import PACDirectoryEntry, get_child_container, get_item_payload, parse_fhm_container, read_fhm_blob


MISSION_ROOT = 0xE82647A1  # DPL_INFORMATION
MISSION_ITEM = 8
TITLE_ROOTS = (0xFCC2AC23, 0x0AC159B1)  # UI and in-game text, both at 0/0.act
MISSION_TEXT_ROOTS = (*TITLE_ROOTS, 0x42C1402C, 0x4C604A8D, 0x6B2E70BE, 0x871DEA9B, 0xAA54D953, 0xCC2F0024)
MENU_ROOT = 0x375BA2DC

# ACETable column IDs are the hashes of the field names.
MISSION_NAME = 0x2EF598F4
MISSION_UNIQUE_NAME = 0xF83FE3E6
MISSION_ID = 0xB91C9F47
MODE = 0x69CBB8DB
MAP_ID = 0x87A0CFFF
MASTER_MAP_ID = 0x471B5ECC
MASTER_MAP_NAME = 0x6D9F2DE4
MISSION_MODES = {1: 'Campaign', 2: 'Multiplayer', 3: 'Free Flight'}
RULE = 0xE101450D
STAGE = 0x25B2EC89
SUB_STAGE = 0x0B6F1BC2
ORDER = 0x1A8D8BDC
RELEASE = 0x56E9E2DE
RAID = 0x6815C2A3
COOP_RULE = 5
EDITABLE_FIELDS = {
    MODE: 'Mode', RULE: 'Rule', STAGE: 'Stage number', SUB_STAGE: 'Substage number',
    MAP_ID: 'Map ID', ORDER: 'Menu order', RELEASE: 'Released', RAID: 'Special Raid',
}


@dataclass(frozen=True)
class Mission:
    row: int
    mission_id: int
    code: str
    variant: str
    title: str
    mode: str
    map_name: str
    fields: dict[int, int] = field(default_factory=dict)


@dataclass(frozen=True)
class MissionList:
    missions: list[Mission]
    source: str
    notices: list[str]
    workspace: ArchiveWorkspace | None = None
    locations: dict[int, Location] = field(default_factory=dict)
    data: bytes = b''
    archive_signatures: dict[Path, tuple[int, int]] = field(default_factory=dict)
    maps: dict[int, str] = field(default_factory=dict)
    slots: tuple[int, ...] = ()


def _resource(root: PACDirectoryEntry, index: int, *, child_index: int | None = None) -> bytes:
    blob = read_fhm_blob(root.pac_file, root.header)
    container = parse_fhm_container(blob)
    if child_index is not None:
        if child_index >= container.count or not container.items[child_index].header.is_child:
            raise ValueError(f'Child FHM {child_index} is missing.')
        container = get_child_container(blob, container, child_index)
    if index >= container.count or container.items[index].data_header is None:
        raise ValueError(f'Resource item {index} is missing.')
    return get_item_payload(blob, container.items[index])


def _read_titles(roots: list[PACDirectoryEntry], notices: list[str]) -> dict[str, str]:
    values: dict[str, tuple[int, str]] = {}
    for root in roots:
        if root.header.is_deleted:
            continue
        source = f'{root.relative_path} / 0x{root.header.hash_id:08X} / 0/0.act'
        try:
            table = parse_ace_text_data(_resource(root, 0, child_index=0), source)
        except (OSError, ValueError) as error:
            notices.append(f'Could not read mission titles from {source} · {error}')
            continue
        for entry in table.entries:
            label = entry.hash_label.casefold()
            if not label.startswith(('msnnamelocal_', 'msnname_')):
                continue
            # Skip encrypted values. The mission code remains available without an ACT.
            title = next((
                entry.values[lang].strip() for lang in ('US', 'JP')
                if entry.values.get(lang, '').strip() and entry.value_code_units[lang][:1] != [0xE020]
            ), '')
            priority = table.header.data_version
            if title and (label not in values or priority > values[label][0]):
                values[label] = (priority, title)
    return {label: title for label, (_, title) in values.items()}


def _mission_rows(data: bytes, source: str, titles: dict[str, str]) -> tuple[list[Mission], dict[int, str]]:
    table = parse_ace_table_bytes(data, source)
    columns = {column.hash_id: column for column in table.columns}

    def count(key: int, kind: int) -> int:
        column = columns.get(key)
        if column is None or column.column_type != kind or column.element_count < 1:
            return 0
        if kind == LVSTColumnType.INT and (column.element_size, column.element_count) != (4, 1):
            return 0
        return max(0, column.row_count)

    mission_count = count(MISSION_ID, LVSTColumnType.INT)
    name_count = count(MISSION_NAME, LVSTColumnType.STRING)
    variant_count = count(MISSION_UNIQUE_NAME, LVSTColumnType.STRING)
    if not mission_count or min(name_count, variant_count) < mission_count:
        raise ValueError(f'{source} does not contain matching MissionId, MissionName and MissionUniqueName rows.')
    map_count = min(count(MASTER_MAP_ID, LVSTColumnType.INT), count(MASTER_MAP_NAME, LVSTColumnType.STRING))
    maps = {int(row.values[MASTER_MAP_ID]): str(row.values[MASTER_MAP_NAME]) for row in table.rows[:map_count]}
    field_counts = {key: count(key, LVSTColumnType.INT) for key in EDITABLE_FIELDS}
    missions = []
    for row in table.rows[:mission_count]:
        code = str(row.values[MISSION_NAME]).strip()
        variant = str(row.values[MISSION_UNIQUE_NAME]).strip()
        title = next((
            titles[key] for name in (variant, code)
            for prefix in ('msnnamelocal_', 'msnname_')
            if (key := prefix + name.casefold()) in titles
        ), '')
        fields = {key: int(row.values[key]) for key, rows in field_counts.items() if row.index < rows}
        mode = MISSION_MODES.get(fields.get(MODE), 'Other')
        missions.append(Mission(
            row.index, int(row.values[MISSION_ID]), code, variant, title, mode, maps.get(fields.get(MAP_ID), ''), fields,
        ))
    return missions, maps


def archive_signature(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def load_missions(
    pac_folder: Path | None,
    tss_folder: Path | None,
    profile: str = 'full_scan',
    *,
    preload_slot_15: bool = False,
    report: Callable[[int, int, str], None] | None = None,
) -> MissionList:
    if report is not None:
        report(0, 3, 'Opening PAC/TSS catalogues')
    workspace = ArchiveWorkspace(pac_folder=pac_folder, tss_folder=tss_folder)
    slots = tss_load_slots(profile, preload_slot_15=preload_slot_15) if tss_folder else ()
    notices = [f'Missing TSS slots: {", ".join(map(str, missing))}.'] if (
        missing := [slot for slot in slots if slot not in workspace.slot_packages]
    ) else []
    roots, locations = {}, {}
    for entry in workspace.effective_roots(profile, preload_slot_15=preload_slot_15):
        root = workspace.root(entry.location)
        hash_id = root.header.hash_id
        if hash_id in (MISSION_ROOT, MENU_ROOT, *MISSION_TEXT_ROOTS):
            roots[hash_id] = root
            if not root.header.is_deleted:
                locations[hash_id] = entry.location
    config = roots.get(MISSION_ROOT)
    if config is None:
        return MissionList([], '', [*notices, 'DPL_INFORMATION (0xE82647A1) is missing from the selected archives and load profile.'], slots=slots)
    source = f'{config.relative_path} / 0x{MISSION_ROOT:08X} / {MISSION_ITEM}.lvst'
    if config.header.is_deleted:
        return MissionList([], source, ['The selected root is marked deleted.', *notices], slots=slots)

    signatures = {path: archive_signature(path) for path in {roots[key].pac_file.path for key in locations}}
    if report is not None:
        report(1, 3, 'Reading mission configuration')
    try:
        data = _resource(config, MISSION_ITEM)
    except (OSError, ValueError) as error:
        raise ValueError(f'Could not read {source} · {error}') from error
    if report is not None:
        report(2, 3, 'Reading mission titles')
    titles = _read_titles([roots[key] for key in TITLE_ROOTS if key in roots], notices)
    if not titles:
        notices.append('Mission title text is unavailable. The list shows the configured mission codes.')
    missions, maps = _mission_rows(data, source, titles)
    if any(archive_signature(path) != signature for path, signature in signatures.items()):
        raise ValueError('A source archive changed while loading. Load the configuration again.')
    return MissionList(missions, source, notices, workspace, locations, data, signatures, maps, slots)
