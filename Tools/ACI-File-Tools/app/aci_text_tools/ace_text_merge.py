from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import mkdtemp
from threading import Lock

from app.aci_text_tools.ace_text_builder import ACETextJsonImport, build_ace_text_binary
from app.aci_text_tools.ace_text_parser import ACETextContainer, ACETextEntry, ACETextTextRef, parse_ace_text_data
from app.localization import write_file


_write_lock = Lock()


@dataclass(frozen=True)
class MergeSource:
    description: str
    original: Path
    translated: Path


@dataclass(frozen=True)
class MergeRow:
    label: str
    values: tuple[tuple[int, ...] | None, ...]
    text_label: str = field(compare=False)


@dataclass
class MergePlan:
    output: Path
    data_version: int
    merged_hashes: int
    added_rows: int
    repeated_rows: int
    conflicts: list[str]
    restore: dict[Path, Path]
    expected: dict[Path, bytes | None]
    data: bytes


def _language_names(container: ACETextContainer) -> tuple[str, ...]:
    names = tuple(language.name for language in container.languages)
    if (not container.header.is_big_endian
            or tuple(language.index for language in container.languages) != tuple(range(len(names)))
            or len(set(names)) != len(names) or not names):
        raise ValueError(f'{container.source_file} has an invalid ACT language table.')
    if any(left.hash_value > right.hash_value for left, right in zip(container.entries, container.entries[1:])):
        raise ValueError(f'{container.source_file} has an unsorted ACT hash table.')
    return names


def _row(entry: ACETextEntry, names: tuple[str, ...]) -> MergeRow:
    return MergeRow(
        entry.hash_label,
        tuple(tuple(entry.value_code_units[name]) if offset else None for name, offset in zip(names, entry.text_offsets)),
        entry.text_label,
    )


def _group_rows(container: ACETextContainer, names: tuple[str, ...]) -> dict[int, list[MergeRow]]:
    groups: dict[int, list[MergeRow]] = defaultdict(list)
    for entry in container.entries:
        groups[entry.hash_value].append(_row(entry, names))
    return dict(groups)


def _project(rows: list[MergeRow], slots: set[int]) -> tuple[MergeRow, ...]:
    return tuple(dict.fromkeys(
        replace(row, values=tuple(value if index in slots else None for index, value in enumerate(row.values)))
        for row in rows
    ))


def prepare_merge(base: Path, sources: list[MergeSource], output: Path, *, restore: bool, report) -> MergePlan:
    base, output = base.resolve(), output.resolve()
    sources = [MergeSource(item.description, item.original.resolve(), item.translated.resolve()) for item in sources]
    originals = {item.original for item in sources}
    translated = {item.translated for item in sources}
    if not sources:
        raise ValueError('Select at least one ACT source.')
    if len(translated) != len(sources) or translated & originals or base in translated or output in originals | translated:
        raise ValueError('The base, originals, translated sources, and merged output overlap.')

    base_data = base.read_bytes()
    template = parse_ace_text_data(base_data, base)
    names = _language_names(template)
    expected = {base: sha256(base_data).digest()}
    if output != base:
        expected[output] = sha256(output.read_bytes()).digest() if output.exists() else None

    restore_files = {}
    changed_slots: dict[int, set[int]] = defaultdict(set)
    removed_hashes = set()
    variants: dict[int, dict[MergeRow, list[str]]] = defaultdict(dict)
    processed: dict[tuple[bytes, bytes], list[list[str]]] = {}
    latest = 0
    for index, item in enumerate(sources):
        report(index, len(sources), item.description)
        stock_data = item.original.read_bytes()
        modified_data = item.translated.read_bytes()
        stock_digest, modified_digest = sha256(stock_data).digest(), sha256(modified_data).digest()
        if expected.get(item.original, stock_digest) != stock_digest:
            raise ValueError(f'{item.original} changed while reading the merge sources.')
        expected[item.original] = stock_digest
        expected[item.translated] = modified_digest
        if restore and stock_digest != modified_digest:
            restore_files[item.translated] = item.original
        pair = (stock_digest, modified_digest)
        if pair in processed:
            for descriptions in processed[pair]:
                descriptions.append(item.description)
            continue
        descriptions_for_pair: list[list[str]] = []
        processed[pair] = descriptions_for_pair

        stock = parse_ace_text_data(stock_data, item.original)
        modified = parse_ace_text_data(modified_data, item.translated)
        for container in (stock, modified):
            if _language_names(container) != names or container.header.version != template.header.version:
                raise ValueError(f'{container.source_file} has a different ACT format or language layout from the base.')
        latest = max(latest, stock.header.data_version, modified.header.data_version)
        stock_groups = _group_rows(stock, names)
        modified_groups = _group_rows(modified, names)
        if stock_groups.keys() != modified_groups.keys():
            raise ValueError(f'{item.description}: the translated ACT has different hashes from its original.')
        for key, rows in modified_groups.items():
            original = stock_groups[key]
            if [row.label for row in rows] != [row.label for row in original]:
                raise ValueError(f'{item.description}: the rows for 0x{key:08X} no longer match the original ACT.')
            for before, after in zip(original, rows):
                for slot, (left, right) in enumerate(zip(before.values, after.values)):
                    if left != right:
                        changed_slots[key].add(slot)
                        if right is None:
                            removed_hashes.add(key)
            for row in dict.fromkeys(rows):
                descriptions = variants[key].setdefault(row, [])
                descriptions.append(item.description)
                descriptions_for_pair.append(descriptions)

    report(len(sources), len(sources), 'Checking duplicate hashes')
    conflicts = []
    overlays = {}
    base_groups = _group_rows(template, names)
    for key, slots in sorted(changed_slots.items()):
        if not slots:
            continue
        if key in removed_hashes:
            # A missing overlay pointer falls through to the original. A deletion cannot be moved.
            conflicts.append(f'0x{key:08X}: removing a text offset would fall through to original text.')
            continue
        choices = variants[key]
        if len({row.values for row in choices}) > 1:
            labels = ', '.join(dict.fromkeys(row.label for row in choices if row.label))
            descriptions = ', '.join(dict.fromkeys(name for origins in choices.values() for name in origins))
            conflicts.append(f'0x{key:08X} · {labels or "Unlabeled"}: different texts in {descriptions}.')
            continue
        rows = _project(list(choices), slots)
        if key in base_groups:
            if _project(base_groups[key], slots) != rows:
                conflicts.append(f'0x{key:08X} · {rows[0].label}: differs from the base ACT.')
            continue
        overlays[key] = rows

    # A header date can already be higher than all source ACTs.
    merged_hashes = sum(bool(slots) for slots in changed_slots.values()) - len(conflicts)
    priority = max(template.header.data_version, latest + 1) if merged_hashes else template.header.data_version
    if priority > 0xFFFFFFFF:
        raise ValueError('The merged ACT cannot have a DataVersion higher than its source ACTs.')
    added = sum(map(len, overlays.values()))
    plan = MergePlan(output, priority, merged_hashes, added, added - len(overlays), conflicts, restore_files, expected, base_data)
    if not overlays and priority == template.header.data_version:
        return plan

    texts = list(template.texts)
    entries = list(template.entries)
    overrides = {}
    absent = {
        (text.text_index, name)
        for text in texts for name, offset in zip(names, text.text_offsets) if not offset
    }
    for key, rows in overlays.items():
        for row in rows:
            index = len(texts)
            texts.append(ACETextTextRef(index, row.text_label, 0, [0] * len(names)))
            overrides[index] = {name: list(value) for name, value in zip(names, row.values) if value is not None}
            absent.update((index, name) for name, value in zip(names, row.values) if value is None)
            entries.append(ACETextEntry(key, row.label, 0, index, row.text_label, 0, [], {}, {}))
    entries.sort(key=lambda entry: entry.hash_value)
    merged = replace(template, header=replace(template.header, data_version=priority), texts=texts, entries=entries)
    plan.data = build_ace_text_binary(
        merged, ACETextJsonImport(str(base), {}, overrides), absent_values=absent, template_data=base_data,
    )
    parsed = parse_ace_text_data(plan.data, output)
    parsed_groups = _group_rows(parsed, names)
    if (parsed.header.data_version != priority or parsed_groups.keys() != base_groups.keys() | overlays.keys()
            or any(parsed_groups[key] != rows for key, rows in base_groups.items())
            or any(tuple(parsed_groups[key]) != rows for key, rows in overlays.items())):
        raise ValueError('The rebuilt ACT does not match the merged entries.')
    return plan


def apply_merge(plan: MergePlan, backup_root: Path, report) -> Path | None:
    with _write_lock:
        for path, digest in plan.expected.items():
            current = sha256(path.read_bytes()).digest() if path.exists() else None
            if current != digest:
                raise ValueError(f'{path} changed since the preview. Preview the merge again.')

        restore = plan.restore
        write_output = sha256(plan.data).digest() != plan.expected[plan.output]
        paths = ([plan.output] if write_output else []) + list(restore)
        if not paths:
            return None
        backup_root.mkdir(parents=True, exist_ok=True)
        backup = Path(mkdtemp(prefix='ACEText-Merge-', dir=backup_root))
        originals: dict[Path, Path | None] = {}
        for index, path in enumerate(paths):
            saved = None
            if plan.expected[path] is not None:
                saved = backup / f'{index:03d}-{path.name}'
                original_data = path.read_bytes()
                if sha256(original_data).digest() != plan.expected[path]:
                    raise ValueError(f'{path} changed while backing up the merge. Preview the merge again.')
                saved.write_bytes(original_data)
            originals[path] = saved
        (backup / 'files.json').write_text(json.dumps(
            {str(path): saved.name if saved else None for path, saved in originals.items()}, indent=2,
        ) + '\n', encoding='utf-8')

        written = []
        try:
            for index, path in enumerate(paths):
                report(index, len(paths), str(path))
                data = plan.data if path == plan.output else restore[path].read_bytes()
                wanted = sha256(plan.data).digest() if path == plan.output else plan.expected[restore[path]]
                if sha256(data).digest() != wanted:
                    raise ValueError(f'{restore[path]} changed since the preview.')
                current = sha256(path.read_bytes()).digest() if path.exists() else None
                if current != plan.expected[path]:
                    raise ValueError(f'{path} changed since the preview.')
                write_file(path, lambda staged: staged.write_bytes(data))
                written.append(path)
                if sha256(path.read_bytes()).digest() != wanted:
                    raise OSError(f'Could not verify {path} after writing.')
        except Exception as error:
            for path in reversed(written):
                try:
                    saved = originals[path]
                    if saved is None:
                        path.unlink()
                    else:
                        write_file(path, lambda staged: staged.write_bytes(saved.read_bytes()))
                except OSError as rollback_error:
                    error.add_note(f'Could not restore {path}: {rollback_error}. Backup: {backup}')
            raise
    return backup
