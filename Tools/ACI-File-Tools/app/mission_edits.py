from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
import json
from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory

from app.aci_text_tools.ace_table_parser import LVST_COLUMN_INFO_SIZE, parse_ace_table_bytes
from app.aci_text_tools.ace_text_builder import ACETextJsonImport, build_ace_text_binary
from app.aci_text_tools.ace_text_parser import parse_ace_text_data
from app.archive_workspace import hash_label
from app.mission_data import (
    COOP_RULE, EDITABLE_FIELDS, MAP_ID, MENU_ROOT, MISSION_ID, MISSION_ITEM, MISSION_MODES, MISSION_NAME,
    MISSION_ROOT, MISSION_TEXT_ROOTS, MODE, ORDER, RAID, RELEASE, RULE, STAGE, SUB_STAGE,
    Mission, MissionList, _resource, archive_signature,
)
from app.mission_thumbnail import add_thumbnail_aliases
from app.pac_parser import get_item_payload

MISSION_COLUMNS_END = 0x745DB6AD
COOP_WHITELIST = 0x489B0CAB  # MissionId_RankEvent1500
TITLE_PATH = Path('0/0.act')
THUMBNAIL_PATH = Path('0/11/1.lua')
MISSION_PATH = Path(f'{MISSION_ITEM}.lvst')
TEXT_KEYS = (
    'MsnName_', 'MsnNameLocal_', 'MsnSDesc_', 'MsnDesc_', 'MsnCapDesc_', 'LoadMsg_',
    'MsnMsg_Clear_', 'MsnMsg_BestClear_', 'MsnMsg_Fail_', 'MsnMsg_CompletelyFail_',
)


def is_coop_raid(mission: Mission) -> bool:
    return mission.fields.keys() >= EDITABLE_FIELDS.keys() and (
        mission.fields[MODE], mission.fields[RULE], mission.fields[RAID], mission.fields[SUB_STAGE]
    ) == (2, COOP_RULE, 1, 0)


def update_mission(mission: Mission, fields: dict[int, int], maps: dict[int, str]) -> Mission:
    if not fields.keys() <= mission.fields.keys() & EDITABLE_FIELDS.keys():
        raise ValueError('An edited field is missing from the mission row.')
    for key, value in fields.items():
        if type(value) is not int or not 0 <= value <= 0x7FFFFFFF or (key in (RELEASE, RAID) and value not in (0, 1)):
            raise ValueError(f'{EDITABLE_FIELDS[key]} is outside its supported range.')
    changed = {**mission.fields, **fields}
    return replace(
        mission, fields=changed, mode=MISSION_MODES.get(changed.get(MODE), 'Other'),
        map_name=maps.get(changed.get(MAP_ID), mission.map_name if MAP_ID not in fields else ''),
    )


def coop_copies(
    dataset: MissionList, rows: Iterable[int], current: Iterable[Mission],
) -> list[Mission]:
    template = {mission.row: mission for mission in dataset.missions}
    current = list(current)
    names = {mission.code.casefold() for mission in current}
    ids = {mission.mission_id for mission in current}
    stages = {mission.fields.get(STAGE) for mission in current
              if (mission.fields.get(MODE), mission.fields.get(RULE)) == (2, COOP_RULE)}
    orders = {mission.fields.get(ORDER) for mission in current}
    free_ids = (value for value in range(520, 701) if value not in ids)
    free_stages = (value for value in (*range(32, 51), 30, *range(13, 21)) if value not in stages)
    order = max((v for v in orders if v is not None and 1109 <= v < 2000), default=1109)
    copies = []
    for row in sorted(set(rows)):
        source = template.get(row)
        if source is None or not is_coop_raid(source):
            raise ValueError('Select original Special Raid Mission rows.')
        name = f'{source.code}coop'
        if name.casefold() in names:
            raise ValueError(f'{name} is already in the mission table.')
        if len(name.encode('utf-8')) >= 17:
            raise ValueError(f'{name} does not fit in MissionName.')
        try:
            mission_id, stage = next(free_ids), next(free_stages)
        except StopIteration as error:
            raise ValueError('There are no free regular co-op slots or mission IDs in the preset range.') from error
        order += 1
        names.add(name.casefold())
        changed = update_mission(source, {STAGE: stage, ORDER: order, RELEASE: 1, RAID: 0}, dataset.maps)
        copies.append(replace(changed, code=name, mission_id=mission_id))
    return copies


def validate_stage(mission: Mission, others: Iterable[Mission]) -> None:
    def stage_key(item: Mission) -> tuple[int | None, ...]:
        return tuple(item.fields.get(key) for key in (MODE, RULE, STAGE, SUB_STAGE))

    coordinate = stage_key(mission)
    if coordinate[0] == 2 and all(value is not None for value in coordinate) and coordinate[2] and any(
        stage_key(other) == coordinate for other in others
    ):
        raise ValueError(f'Stage {coordinate[2]}, substage {coordinate[3]} is already used in rule {coordinate[1]}.')


def build_mission_table(dataset: MissionList, edits: dict[int, Mission], copies: list[Mission]) -> bytes:
    data = dataset.data
    table = parse_ace_table_bytes(data, dataset.source)
    original = {mission.row: mission for mission in dataset.missions}
    columns = {column.hash_id: column for column in table.columns}
    if not edits.keys() <= original.keys() or any(copy.row not in original for copy in copies):
        raise ValueError('A source mission no longer exists in the loaded table.')

    patches = {}
    current = {**original, **edits}
    for row, mission in edits.items():
        previous = original[row]
        if (mission.row, mission.code, mission.mission_id, mission.variant) != (
            row, previous.code, previous.mission_id, previous.variant
        ):
            raise ValueError('Editing an existing row requires its original mission identity.')
        update_mission(previous, mission.fields, dataset.maps)
        changed = {key: value for key, value in mission.fields.items() if value != previous.fields[key]}
        if {MODE, RULE, STAGE, SUB_STAGE} & changed.keys():
            validate_stage(mission, (other for key, other in current.items() if key != row))
        for key, value in changed.items():
            patches[(row, key)] = pack('>i', value)

    names = {mission.code.casefold() for mission in current.values()}
    ids = {mission.mission_id for mission in current.values()}
    for index, mission in enumerate(copies):
        source = original[mission.row]
        if (not is_coop_raid(source) or mission.code != f'{source.code}coop' or mission.variant != source.variant
                or mission.fields.get(RAID) != 0 or mission.fields.get(RULE) != COOP_RULE
                or mission.fields.get(MODE) != 2):
            raise ValueError(f'{mission.code} must reuse its raid resources as a regular co-op entry.')
        update_mission(source, mission.fields, dataset.maps)
        if mission.code.casefold() in names or mission.mission_id in ids:
            raise ValueError(f'Duplicate mission name or ID for {mission.code}.')
        names.add(mission.code.casefold())
        ids.add(mission.mission_id)
        validate_stage(mission, (*current.values(), *copies[:index]))

    physical = sorted(table.columns, key=lambda column: column.data_offset)
    offsets_start = 0x18 + 4 * len(physical)
    ends = [column.data_offset for column in physical[1:]] + [len(data)]
    if not physical or physical[0].data_offset < offsets_start + 4 * len(physical):
        raise ValueError('Invalid mission LVST column offsets.')
    row_columns = set()
    if copies:
        start, end = columns[MISSION_NAME].index, columns.get(MISSION_COLUMNS_END)
        if end is None or end.index < start:
            raise ValueError('This LVST does not have the supported mission-row layout for cloning.')
        mission_columns = table.columns[start:end.index + 1]
        if any(column.row_count != len(original) for column in mission_columns):
            raise ValueError('Mission-row columns differ in length. The table cannot be cloned safely.')
        row_columns = {column.hash_id for column in mission_columns}

    output = bytearray(data[:physical[0].data_offset])
    for column, end in zip(physical, ends, strict=True):
        start = column.data_offset
        width = column.element_size * column.element_count
        stop = start + LVST_COLUMN_INFO_SIZE + column.row_count * width
        if column.row_count < 0 or not start < stop <= end:
            raise ValueError(f'Invalid bounds for mission column {column.hash_name}.')
        pack_into('>I', output, offsets_start + column.index * 4, len(output))
        if column.hash_id not in row_columns:
            block = bytearray(data[start:end])
            for (row, key), payload in patches.items():
                if key == column.hash_id:
                    offset = LVST_COLUMN_INFO_SIZE + row * width
                    block[offset:offset + width] = payload
            output.extend(block)
            continue

        trailing = data[stop:end]
        if trailing != bytes((-stop) % 4):
            raise ValueError(f'Unexpected padding in mission column {column.hash_name}.')
        block = bytearray(data[start:stop])
        pack_into('>I', block, 4, column.row_count + len(copies))
        for (row, key), payload in patches.items():
            if key == column.hash_id:
                offset = LVST_COLUMN_INFO_SIZE + row * width
                block[offset:offset + width] = payload
        for mission in copies:
            key = column.hash_id
            value = table.rows[mission.row].raw_values[key]
            if key == MISSION_NAME:
                value = mission.code.encode('utf-8')
                if len(value) >= width:
                    raise ValueError(f'{mission.code} does not fit in this mission table.')
                value = value.ljust(width, b'\0')
            elif key == MISSION_ID:
                value = pack('>i', mission.mission_id)
            elif key in mission.fields and mission.fields[key] != original[mission.row].fields[key]:
                value = pack('>i', mission.fields[key])
            block.extend(value)
        output.extend(block)
        output.extend(bytes((-len(output)) % 4))

    result = bytes(output)
    verified = parse_ace_table_bytes(result, dataset.source)
    for (row, key), value in patches.items():
        if verified.rows[row].raw_values[key] != value:
            raise ValueError('A mission field did not survive rebuilding.')
    for row, planned in zip(verified.rows[len(original):len(original) + len(copies)], copies, strict=True):
        if (row.values[MISSION_NAME], row.values[MISSION_ID]) != (planned.code, planned.mission_id):
            raise ValueError(f'The new row did not survive rebuilding: {planned.code}.')
    return result


def aci_hash(label: str) -> int:
    value = 0xFFFFFFFF
    for byte in label.encode('ascii'):
        value ^= byte << 24
        for _ in range(8):
            value = ((value << 1) ^ (0x04C11DB7 if value & 0x80000000 else 0)) & 0xFFFFFFFF
    return value ^ 0xFFFFFFFF


def patch_mission_text(
    data: bytes, source: str, aliases: dict[str, str],
) -> tuple[bytes, set[str], set[str]]:
    table = parse_ace_text_data(data, source)
    if not table.header.is_big_endian:
        raise ValueError(f'Unsupported ACT byte order in {source}.')
    entries = list(table.entries)
    by_hash = {entry.hash_value: entry for entry in entries}
    by_label = {entry.hash_label.casefold(): entry for entry in entries if entry.hash_label}
    titles, allowlisted = set(), set()
    for alias, original in aliases.items():
        for prefix in TEXT_KEYS:
            original_label = (prefix + original).casefold()
            entry = by_label.get(original_label)
            if entry is None:
                continue
            label = entry.hash_label[:-len(original)] + alias
            key = aci_hash(label)
            existing = by_hash.get(key)
            if existing is not None:
                if existing.hash_label != label or existing.value_code_units != entry.value_code_units:
                    raise ValueError(f'Conflicting ACT entry {label} in {source}.')
            else:
                extra = replace(entry, hash_value=key, hash_label=label)
                entries.append(extra)
                by_hash[key] = extra
            if prefix == 'MsnName_':
                titles.add(alias)

    names = [language.name for language in table.languages]
    whitelist = by_hash.get(COOP_WHITELIST)
    overrides = {}
    if whitelist is not None:
        if sum(entry.text_index == whitelist.text_index for entry in table.entries) != 1:
            raise ValueError(f'The co-op whitelist shares an ACT text slot in {source}.')
        values = {}
        for language, offset in zip(names, whitelist.text_offsets, strict=True):
            if not offset:
                continue
            original = json.loads(whitelist.values[language])
            if not isinstance(original, list) or any(not isinstance(value, str) for value in original):
                raise ValueError(f'Invalid co-op whitelist for {language} in {source}.')
            additions = [alias for alias in aliases if alias not in original]
            allowlisted.update(aliases)
            if additions:
                values[language] = list(map(ord, json.dumps(original + additions, ensure_ascii=False, indent=2)))
        if values:
            overrides[whitelist.text_index] = values

    if len(entries) == len(table.entries) and not overrides:
        return data, titles, allowlisted
    absent = {(ref.text_index, language) for ref in table.texts
              for language, offset in zip(names, ref.text_offsets, strict=True) if not offset}
    rebuilt = build_ace_text_binary(
        replace(table, entries=sorted(entries, key=lambda entry: entry.hash_value)),
        ACETextJsonImport(source, {}, overrides), absent_values=absent, template_data=data,
    )
    verified = parse_ace_text_data(rebuilt, source)
    if len(verified.entries) != len(entries):
        raise ValueError(f'ACT row count changed while rebuilding {source}.')
    return rebuilt, titles, allowlisted


def export_missions(dataset: MissionList, edits: dict[int, Mission], copies: list[Mission], destination: Path, report) -> Path:
    workspace = dataset.workspace
    if workspace is None or not (edits or copies):
        raise ValueError('Load a mission configuration and apply an edit first.')
    destination = destination.resolve()
    if any(destination.is_relative_to(folder.resolve()) for folder in (workspace.pac_folder, workspace.tss_folder) if folder):
        raise ValueError('Choose an export folder outside the archive inputs.')
    target = destination / 'Mission Export'
    suffix = 2
    while target.exists():
        target = destination / f'Mission Export {suffix}'
        suffix += 1

    def verify_sources() -> None:
        if any(archive_signature(path) != signature for path, signature in dataset.archive_signatures.items()):
            raise ValueError('A source archive changed after loading. Reload the configuration before exporting.')

    verify_sources()
    report(0, 0, 'Building mission LVST')
    payloads = {MISSION_ROOT: (MISSION_PATH, build_mission_table(dataset, edits, copies))}
    if copies:
        source_missions = {mission.row: mission for mission in dataset.missions}
        alias_names = {item.code: source_missions[item.row].code for item in copies}
        alias_ids = {item.code: source_missions[item.row].mission_id for item in copies}
        titles, allowlisted = set(), set()
        if MENU_ROOT not in dataset.locations:
            raise ValueError('DPL_UI_MENU is missing. Include the PAC containing the original menu or a TSS with that root.')
        for hash_id in MISSION_TEXT_ROOTS:
            location = dataset.locations.get(hash_id)
            if location is None:
                continue
            report(0, 0, f'Linking co-op ACT entries in {hash_label(hash_id)}')
            root = workspace.root(location)
            data = _resource(root, 0, child_index=0)
            patched, named, allowed = patch_mission_text(data, f'{root.relative_path}/{hash_label(hash_id)}/0/0.act', alias_names)
            titles.update(named)
            allowlisted.update(allowed)
            if patched != data:
                payloads[hash_id] = TITLE_PATH, patched
        if titles != alias_names.keys() or allowlisted != alias_names.keys():
            raise ValueError('Mission titles or the regular co-op whitelist are missing. Include the PAC or TSS with the public mission ACT.')
        reader = workspace.reader()
        view = reader.container(dataset.locations[MENU_ROOT].child(0).child(11))
        item = view.container.items[1]
        data = get_item_payload(view.blob, item)
        payloads[MENU_ROOT] = THUMBNAIL_PATH, add_thumbnail_aliases(data, alias_ids)

    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.aci-missions-', dir=destination) as temporary:
        staged = Path(temporary) / 'roots'
        reader = workspace.reader()
        for index, (hash_id, (relative, data)) in enumerate(payloads.items()):
            label = hash_label(hash_id)
            report(index, len(payloads), f'Exporting {label}')
            folder = staged / label
            location = dataset.locations[hash_id]
            reader.export_container(location, folder)
            file = folder / relative
            if not file.is_file():
                raise FileNotFoundError(f'The expected archive member was not exported: {label}/{relative.as_posix()}')
            file.write_bytes(data)
        verify_sources()
        report(len(payloads), len(payloads), 'Publishing packer source')
        staged.rename(target)
    return target
