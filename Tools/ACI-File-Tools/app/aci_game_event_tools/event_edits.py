from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from app.aci_text_tools.ace_table_parser import LVST_COLUMN_INFO_SIZE, parse_ace_table_bytes
from .archive_events import ArchiveEvents
from .event_parser import EventDataset, EventRow
from .event_time import EventWindow


EventRowKey = tuple[Path, int, str, str]


def row_key(row: EventRow) -> EventRowKey:
    return row.source, row.index, row.schema.kind, row.schema.group


def export_targets(
    dataset: EventDataset | ArchiveEvents, edits: dict[EventRowKey, EventWindow], destination: Path,
) -> dict[Path, Path]:
    base = destination.resolve()
    if any(base.is_relative_to(folder.resolve()) for folder in dataset.input_folders):
        raise ValueError('Select an export folder outside the input folders.')
    targets = {}
    for source, *_ in edits:
        target = base / dataset.export_relative(source)
        if not target.resolve().is_relative_to(base):
            raise ValueError(f'Output path leaves the export folder: {target}')
        if target.is_dir():
            raise IsADirectoryError(f'An output file path is a directory: {target}')
        targets[source] = target
    return targets


def _patch_file(data: bytes, source: Path, edits: list[tuple[EventRow, EventWindow]]) -> bytes:
    table = parse_ace_table_bytes(data, source)
    columns = {column.hash_id: column for column in table.columns}
    output = bytearray(data)
    offsets: set[int] = set()
    for record, window in edits:
        count = record.schema.physical_count(columns)
        if record.window is None or not 0 <= record.index < count:
            raise ValueError(f'Source window signature changed: {record.source_label}')
        for column_hash, previous, value in zip(record.schema.window, record.window.raw, window.raw):
            if previous == value:
                continue
            column = columns[column_hash]
            offset = column.data_offset + LVST_COLUMN_INFO_SIZE + 4 * record.index
            if offset in offsets or not 0 <= offset <= len(output) - 4:
                raise ValueError(f'Conflicting LVST cell offset in {record.source_label}.')
            for other in table.columns:
                if other is column:
                    continue
                end = other.data_offset + LVST_COLUMN_INFO_SIZE + other.row_count * other.element_size * other.element_count
                if offset < end and other.data_offset < offset + 4:
                    raise ValueError(f'Overlapping LVST columns in {record.source_label}.')
            if int.from_bytes(data[offset:offset + 4], 'big') != previous:
                raise ValueError(f'Source window value changed: {record.source_label}')
            output[offset:offset + 4] = value.to_bytes(4, 'big')
            offsets.add(offset)
    built = bytes(output)
    verified = parse_ace_table_bytes(built, source)
    for record, window in edits:
        row = verified.rows[record.index]
        actual = tuple(int.from_bytes(row.raw_values[hash_id], 'big') for hash_id in record.schema.window)
        if actual != window.raw:
            raise ValueError(f'Reparsed window differs: {record.source_label}')
    return built


def export_events(
    dataset: EventDataset | ArchiveEvents, edits: dict[EventRowKey, EventWindow], destination: Path, replace: set[Path], report,
) -> list[Path]:
    targets = export_targets(dataset, edits, destination)
    records = {row_key(row): row for group in dataset.rows.values() for row in group if row.window is not None}
    grouped = defaultdict(list)
    for key, window in edits.items():
        record = records.get(key)
        if record is None:
            raise ValueError(f'Edited record is absent from the loaded dataset: {key[0]} #{key[1]}')
        grouped[record.source].append((record, window))
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.aci-event-', dir=destination) as temporary:
        work = Path(temporary)
        for index, (source, target) in enumerate(targets.items()):
            report(index, len(targets), source.name)
            data = dataset.read_source(source)
            if sha256(data).hexdigest() != dataset.file_hashes[source]:
                raise ValueError(f'Source LVST changed after loading. Reload it before exporting: {source}')
            staged = work / target.relative_to(destination)
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_bytes(_patch_file(data, source, grouped[source]))
        for target in targets.values():
            if target.exists() and target not in replace:
                raise FileExistsError(f'An output path already exists: {target}')
        for target in targets.values():
            target.parent.mkdir(parents=True, exist_ok=True)
            (work / target.relative_to(destination)).replace(target)
    return list(targets.values())
