from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re

from aci_text_tools.ace_table_parser import ACETableColumn, ACETableRow, LVSTColumnType, parse_ace_table_bytes
from aci_text_tools.ace_text_parser import ACETextEntry, parse_ace_text
from .event_time import EventWindow


PACKAGE_NAME = re.compile(r'NPWR04428_00-(\d+)', re.IGNORECASE)
TIME_TYPES = (LVSTColumnType.DATE, LVSTColumnType.TIME, LVSTColumnType.DATE, LVSTColumnType.TIME)
STANDARD_WINDOW = (0x72B5C53E, 0xC3649538, 0xEC64C9A0, 0x5DB599A6)
SCHEDULE_WINDOW = (0xC9593D6F, 0xDF8C1FB7, 0x8CA04356, 0x38A4B1DD)
KNOWN_LABELS = {0x184A15D3: 'DebugRegulationName_cw1', 0x1509330A: 'DebugRegulationName_cw2', 0x55BE208C: 'DebugRegulationName_tc1'}


@dataclass(frozen=True, slots=True)
class EventSchema:
    kind: str
    group: str
    id_column: int
    required: tuple[int, ...] = ()
    window: tuple[int, ...] = ()
    parent: int | None = None
    text: tuple[tuple[str, int], ...] = ()
    fields: tuple[tuple[str, int], ...] = ()
    archive: str = ''

    def physical_count(self, columns: dict[int, ACETableColumn]) -> int:
        hashes = (self.id_column, *self.required, *self.window)
        if any(hash_id not in columns for hash_id in hashes):
            return 0
        for hash_id, column_type in zip(self.window, TIME_TYPES):
            column = columns[hash_id]
            if (column.column_type, column.element_size, column.element_count) != (column_type, 4, 1):
                return 0
        return min(columns[hash_id].row_count for hash_id in hashes)


SCHEMAS = (
    EventSchema('Schedules', '', 0x59FEC50B, window=SCHEDULE_WINDOW,
                text=(('Schedule message', 0x67D3BFDF),), fields=(('Order', 0x50039A17), ('Extra', 0x0DDCC047))),
    EventSchema('Ranking rules', '', 0x5CBA6059, (0xC6B3F27B, 0x469A8F16, 0x94D96AA2, 0xD89CE092),
                text=(('Menu', 0x469A8F16), ('Description', 0x94D96AA2), ('Mission', 0xD89CE092), ('Aircraft', 0xE3CB71BA)),
                fields=(('Variant ID', 0xC6B3F27B), ('Rule type A', 0x98AABE82), ('Rule type B', 0x8CD486DF), ('Metric', 0xE6F659E2))),
    EventSchema('Challenges', '', 0x56CB07C4, (0xF7740E1D, 0x26B6DAC0, 0xF67C9878), STANDARD_WINDOW, 0xF7740E1D,
                (('Title', 0x26B6DAC0), ('Message', 0xF67C9878), ('Extra text', 0xE5B9FE19)),
                (('Type field', 0xA0DF1C55), ('Condition field', 0x0D6BDED7))),
    EventSchema('Drop schedules', '', 0xFAE44CAC, (0x66A9F6E3,), STANDARD_WINDOW,
                text=(('Title', 0x66A9F6E3),), fields=(('Flag A', 0x535350D8), ('Flag B', 0x582550E2), ('Flag C', 0x28F3D7F7)),
                archive='0x761b5e0d'),
    EventSchema('Drop rewards', 'Main', 0xED3F9249, (0x597E3E2F, 0xA11C8F88), parent=0x597E3E2F,
                fields=(('Item ID', 0xA11C8F88), ('Amount field', 0x202AF4FF), ('Weight field', 0x98A33E0A),
                        ('Parameter', 0x30B22214), ('Related ID', 0x8E9F12E1), ('Flag', 0xD0BB76C9),
                        ('Second item ID', 0x155D23EE), ('Second amount field', 0xCFBC695D), ('Second weight field', 0xF3D807CE),
                        ('Second parameter', 0x5BCFB279), ('Second related ID', 0x74E17217), ('Second flag', 0xBBC6E6A4)),
                archive='0x761b5e0d'),
    EventSchema('Drop rewards', 'Secondary', 0x45573124, (0xE837AF5F, 0x3FD28994, 0x148033C7), parent=0x45573124,
                fields=(('Item ID', 0xE837AF5F), ('Amount field', 0x3FD28994), ('Weight field', 0x148033C7),
                        ('Parameter', 0xE5FF084E), ('Related ID', 0xC5EB6863), ('Flag', 0x05F65C93), ('Related item', 0x2AC423F3)),
                archive='0x761b5e0d'),
    EventSchema('Reward catalog', 'Main', 0x2169275B, (0xEA135027, 0x0772A233, 0x02546AE7),
                text=(('Name', 0x0772A233), ('Description', 0x02546AE7)),
                fields=(('Visible', 0x1F579B18), ('Sort ID', 0x233E40C9), ('Group ID', 0xDD3BA8C2), ('Second item ID', 0x1BF0FD45),
                        ('Category', 0xEA135027), ('Content ID', 0xC3B1A215), ('Packed ID', 0x9C4E3B0A),
                        ('Price A', 0x303B4E1D), ('Price B', 0x9768703A), ('Limit flag', 0x7FA3C486),
                        ('Multiplier', 0xAD6CE22E), ('Flag', 0x743282A0)), archive='0x3f20632f'),
    EventSchema('Reward catalog', 'Sub', 0x4BDA5325, (0x73076217, 0x65F376FC, 0x60D5BE28),
                text=(('Name', 0x65F376FC), ('Description', 0x60D5BE28)),
                fields=(('Visible', 0x75E4EF66), ('Sort ID', 0x49D0C120), ('Group ID', 0xA52E91FE), ('Second item ID', 0xF0AAF6EE),
                        ('Category', 0x73076217), ('Content ID', 0xD0575984), ('Packed ID', 0xB8BD09F3),
                        ('Price A', 0xE3BE8242), ('Price B', 0xF5E9A4F5), ('Limit flag', 0xCB4A829E),
                        ('Multiplier', 0x7EE92E71), ('Flag', 0x47A383E4)), archive='0x3f20632f'),
)
EVENT_KINDS = tuple(dict.fromkeys(schema.kind for schema in SCHEMAS))


def hash_int(value) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r'0x[0-9a-f]{1,8}', value, re.IGNORECASE):
        return int(value, 16)
    return None


def hash_text(value: int | None) -> str:
    return f'0x{value:08X}' if value is not None else ''


def package_number(name: str) -> int:
    match = PACKAGE_NAME.fullmatch(name)
    return int(match[1]) if match else -1


@dataclass(frozen=True, slots=True)
class TextReference:
    hash_id: int | None
    label: str = ''
    us: str = ''
    jp: str = ''
    translated: str = ''
    origin: str = ''

    @property
    def display(self) -> str:
        return self.translated or self.us or self.jp or self.label or hash_text(self.hash_id)


def _plaintext(entry: ACETextEntry, language: str) -> str:
    if entry.value_code_units.get(language, [])[:2] == [0xE020, 0x0001]:
        return ''
    return entry.values.get(language, '').strip()


class TextIndex:
    def __init__(self) -> None:
        self.hashes: dict[int, list[ACETextEntry]] = defaultdict(list)
        self.labels: dict[str, list[ACETextEntry]] = defaultdict(list)

    def read(self, paths: list[Path], warnings: list[str]) -> None:
        for path in paths:
            try:
                container = parse_ace_text(path)
            except (OSError, ValueError) as error:
                warnings.append(f'{path}: {error}')
                continue
            for entry in container.entries:
                self.hashes[entry.hash_value].append(entry)
                if entry.hash_label:
                    self.labels[entry.hash_label].append(entry)


class EventText:
    def __init__(self, external: TextIndex, siblings: list[TextIndex], act_json: Path | None, paratranz: Path | None) -> None:
        self.external = external
        self.siblings = siblings
        self.aliases: dict[int, list[str]] = defaultdict(list)
        self.translations: dict[str, str] = {}
        if act_json is not None:
            payload = json.loads(act_json.read_text(encoding='utf-8-sig'))
            if not isinstance(payload, dict):
                raise ValueError('Full Game ACT JSON must contain an object keyed by text label.')
            for key, entry in payload.items():
                hash_id = hash_int(entry.get('Hash')) if isinstance(entry, dict) else None
                if hash_id is not None:
                    self.aliases[hash_id].append(key)
        if paratranz is not None:
            payload = json.loads(paratranz.read_text(encoding='utf-8-sig'))
            if not isinstance(payload, list):
                raise ValueError('ParaTranz JSON must contain a list.')
            for entry in payload:
                if not isinstance(entry, dict) or not isinstance(entry.get('key'), str):
                    continue
                for field in ('translation', 'original'):
                    value = entry.get(field)
                    if isinstance(value, str) and value.strip() and not value.startswith(('\uE020\x01', '[[U+E020]][[U+0001]]')):
                        self.translations[entry['key']] = value
                        break

    def resolve(self, local: TextIndex, value=None, *, label: str = '') -> TextReference:
        hash_id = hash_int(value)
        if label:
            entries = local.labels.get(label) or self.external.labels.get(label) or []
            if not entries:
                candidates = {entry.hash_value for index in self.siblings for entry in index.labels.get(label, ())}
                if len(candidates) == 1:
                    hash_id = next(iter(candidates))
            if entries:
                hash_id = entries[0].hash_value
        local_entries = local.hashes.get(hash_id, [])
        external_entries = self.external.hashes.get(hash_id, [])
        candidates = local_entries or external_entries
        if not label:
            labels = {entry.hash_label for entry in candidates if entry.hash_label}
            label = next(iter(labels)) if len(labels) == 1 else KNOWN_LABELS.get(hash_id, '')

        language_values = {}
        origins = set()
        for language in ('US', 'JP'):
            for group, source in ((local_entries, 'Package ACT'), (external_entries, 'External ACT')):
                texts = {_plaintext(entry, language) for entry in group if not label or entry.hash_label == label} - {''}
                if len(texts) == 1:
                    language_values[language] = next(iter(texts))
                    origins.add(source)
                    break
            else:
                if label and hash_id is not None:
                    copies = {
                        _plaintext(entry, language)
                        for index in self.siblings if index is not local
                        for entry in index.hashes.get(hash_id, ()) if entry.hash_label == label
                    } - {''}
                    if len(copies) == 1:
                        language_values[language] = next(iter(copies))
                        origins.add('Sibling ACT')
        translated = self.translations.get(label, '')
        if not translated and hash_id is not None:
            matches = {self.translations[key] for key in self.aliases.get(hash_id, ()) if key in self.translations}
            if len(matches) == 1:
                translated = next(iter(matches))
        if translated:
            origins.add('ParaTranz JSON')
        return TextReference(
            hash_id, label, language_values.get('US', ''), language_values.get('JP', ''), translated, ', '.join(sorted(origins)),
        )


@dataclass(frozen=True, slots=True)
class EventRow:
    schema: EventSchema
    package: str
    source: Path
    relative: Path
    index: int
    record_id: int
    parent_id: int | None
    window: EventWindow | None
    title: TextReference
    texts: tuple[tuple[str, TextReference], ...]
    values: tuple[tuple[str, int, object], ...]

    @property
    def source_label(self) -> str:
        return f'{self.package}/{self.relative.as_posix()} · #{self.index}'

    @property
    def title_label(self) -> str:
        return self.title.display or ('Unresolved title' if self.schema.kind == 'Schedules' else '—')

    @property
    def logical_key(self) -> tuple:
        if self.schema.kind == 'Ranking rules':
            variant = next((value for name, _, value in self.values if name == 'Variant ID'), None)
            return self.schema.kind, self.record_id, variant
        return self.schema.kind, self.schema.group, self.record_id

    @property
    def content_key(self) -> tuple:
        return (
            self.logical_key, self.parent_id, self.window, self.title.hash_id, self.title.label,
            tuple((name, ref.hash_id) for name, ref in self.texts), self.values,
        )


@dataclass(slots=True)
class EventDataset:
    root: Path
    packages: list[str]
    rows: dict[str, list[EventRow]]
    file_hashes: dict[Path, str]
    warnings: list[str]
    act_count: int
    table_count: int
    related: dict[tuple[str, str, int], list[EventRow]]

    def links(self, row: EventRow, kind: str, target: int | None = None) -> list[EventRow]:
        return self.related.get((row.package, kind, row.record_id if target is None else target), [])


def _paths(folder: Path, suffix: str) -> list[Path]:
    return sorted(path for path in folder.rglob('*') if path.suffix.casefold() == suffix and path.is_file())


def _package_dirs(root: Path) -> list[Path]:
    found = [path for path in root.iterdir() if PACKAGE_NAME.fullmatch(path.name) and path.is_dir()]
    return sorted(found, key=lambda path: package_number(path.name)) or [root]


def _value(row: ACETableRow, columns: dict[int, ACETableColumn], hash_id: int | None):
    column = columns.get(hash_id)
    return row.values.get(hash_id) if column is not None and row.index < column.row_count else None


def _read_window(schema: EventSchema, row: ACETableRow) -> EventWindow | None:
    if schema.window:
        return EventWindow(*(int.from_bytes(row.raw_values[hash_id], 'big') for hash_id in schema.window))
    return None


def _read_events(package: Path, path: Path, data: bytes, local: TextIndex, texts: EventText) -> list[EventRow]:
    table = parse_ace_table_bytes(data, path)
    columns = {column.hash_id: column for column in table.columns}
    if len(columns) != len(table.columns):
        raise ValueError('LVST contains duplicate column hashes.')
    result = []
    for schema in SCHEMAS:
        if schema.archive and schema.archive not in {parent.name.casefold() for parent in path.parents}:
            continue
        count = schema.physical_count(columns)
        for row in table.rows[:count]:
            row_id = _value(row, columns, schema.id_column)
            if not isinstance(row_id, int) or row_id <= 0:
                continue
            references = tuple(
                (name, texts.resolve(local, _value(row, columns, hash_id))) for name, hash_id in schema.text
            )
            if schema.kind == 'Schedules':
                short = texts.resolve(local, label=f'ShortName_RankEvent{row_id}')
                long = texts.resolve(local, label=f'LongName_RankEvent{row_id}')
                title = next((ref for ref in (short, long) if ref.us or ref.jp or ref.translated),
                             short if short.hash_id is not None else long if long.hash_id is not None else TextReference(None))
                references += (('Short name', short), ('Long name', long))
            else:
                title = references[0][1] if references else TextReference(None)
            parent_id = _value(row, columns, schema.parent)
            values = tuple((name, hash_id, _value(row, columns, hash_id)) for name, hash_id in schema.fields)
            result.append(EventRow(
                schema, package.name, path, path.relative_to(package), row.index, row_id,
                parent_id if isinstance(parent_id, int) else None, _read_window(schema, row), title, references, values,
            ))
    return result


def load_events(
    root: Path, extra_act: Path | None = None, act_json: Path | None = None,
    paratranz: Path | None = None, report=lambda *_: None,
) -> EventDataset:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError('Select an unpacked TSS folder or its parent directory.')
    packages = _package_dirs(root)
    siblings = _package_dirs(root.parent) if PACKAGE_NAME.fullmatch(root.name) else packages
    indexes = {}
    warnings: list[str] = []
    act_count = 0
    for package in dict.fromkeys([*packages, *siblings]):
        report(0, 0, f'Indexing ACT in {package.name}')
        paths = _paths(package, '.act')
        index = TextIndex()
        index.read(paths, warnings)
        indexes[package] = index
        if package in packages:
            act_count += len(paths)
    external = TextIndex()
    if extra_act is not None:
        if not extra_act.exists():
            raise FileNotFoundError(f'External ACT source does not exist: {extra_act}')
        external.read(_paths(extra_act, '.act') if extra_act.is_dir() else [extra_act], warnings)
    text = EventText(external, list(indexes.values()), act_json, paratranz)
    files = [(package, path) for package in packages for path in _paths(package, '.lvst')]
    if not files:
        raise ValueError('No LVST files were found in the selected folder.')
    rows: dict[str, list[EventRow]] = {kind: [] for kind in EVENT_KINDS}
    fingerprints = {}
    related: dict[tuple[str, str, int], list[EventRow]] = defaultdict(list)
    for number, (package, path) in enumerate(files, 1):
        if number % 8 == 1:
            report(number - 1, len(files), f'{package.name} · {path.name}')
        try:
            data = path.read_bytes()
            records = _read_events(package, path, data, indexes[package], text)
        except (OSError, ValueError) as error:
            warnings.append(f'{path}: {error}')
            continue
        if records:
            fingerprints[path] = sha256(data).hexdigest()
        for row in records:
            rows[row.schema.kind].append(row)
            key_id = row.parent_id if row.parent_id is not None else row.record_id
            related[(row.package, row.schema.kind, key_id)].append(row)
    return EventDataset(root, [package.name for package in packages], rows, fingerprints, warnings, act_count, len(files), related)
