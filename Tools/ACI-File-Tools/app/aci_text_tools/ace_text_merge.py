from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from errno import EEXIST, ENOTEMPTY
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import mkdtemp
from threading import Lock

from app.aci_text_tools.ace_text_builder import ACETextJsonImport, build_ace_text_binary
from app.aci_text_tools.ace_text_parser import ACETextContainer, ACETextEntry, ACETextTextRef, parse_ace_text_data
from app.localization import write_file


_write_lock = Lock()

SHARED_ACTS = (
    ('DPL_UI_MENU', Path('0x375ba2dc/0/160.act')),
    ('DPL_SFX', Path('0xe1a4891d/10/1.act')),
)


@dataclass(frozen=True)
class MergeSource:
    description: str
    original: Path
    translated: Path
    shared: bool = False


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
    delete: set[Path]
    expected: dict[Path, bytes | None]
    data: bytes


@dataclass
class FolderMergePlan:
    outputs: list[MergePlan]
    restore: dict[Path, Path]
    delete: set[Path]
    expected: dict[Path, bytes | None]
    output_folder: Path


def _language_names(container: ACETextContainer) -> tuple[str, ...]:
    names = tuple(language.name for language in container.languages)
    if (not container.header.is_big_endian
            or tuple(language.index for language in container.languages) != tuple(range(len(names)))
            or len(set(names)) != len(names) or not names):
        raise ValueError(f'{container.source_file} has an invalid ACT language table.')
    if any(left.hash_value > right.hash_value for left, right in zip(container.entries, container.entries[1:])):
        raise ValueError(f'{container.source_file} has an unsorted ACT hash table.')
    return names


def _row(entry: ACETextEntry, names: tuple[str, ...], indices: dict[str, int]) -> MergeRow:
    return MergeRow(
        entry.hash_label,
        tuple(tuple(entry.value_code_units[name]) if name in indices and entry.text_offsets[indices[name]] else None
              for name in names),
        entry.text_label,
    )


def _group_rows(container: ACETextContainer, names: tuple[str, ...]) -> dict[int, list[MergeRow]]:
    groups: dict[int, list[MergeRow]] = defaultdict(list)
    indices = {language.name: index for index, language in enumerate(container.languages)}
    for entry in container.entries:
        groups[entry.hash_value].append(_row(entry, names, indices))
    return dict(groups)


def prepare_merge(
    base: Path, sources: list[MergeSource], output: Path, *, restore: bool, report,
) -> MergePlan:
    base, output = base.resolve(), output.resolve()
    sources = [replace(item, original=item.original.resolve(), translated=item.translated.resolve()) for item in sources]
    originals = {item.original for item in sources}
    translated = {item.translated for item in sources}
    if len(translated) != len(sources) or translated & originals or base in translated or output in originals | translated:
        raise ValueError('The base, originals, translated sources, and merged output overlap.')

    base_data = base.read_bytes()
    template = parse_ace_text_data(base_data, base)
    names = _language_names(template)
    expected = {base: sha256(base_data).digest()}
    if output != base:
        expected[output] = sha256(output.read_bytes()).digest() if output.exists() else None

    restore_files = {}
    delete_files = set()
    changed_slots: dict[int, set[int]] = defaultdict(set)
    removed_hashes = set()
    variants: dict[int, dict[tuple[MergeRow, tuple[int, ...]], list[str]]] = defaultdict(dict)
    processed: dict[tuple[bytes, bytes, bool], list[list[str]]] = {}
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
        if restore and not item.shared:
            metadata = item.translated.with_suffix('.metadata.json')
            expected[metadata] = sha256(metadata.read_bytes()).digest() if metadata.is_file() else None
            if metadata.is_file():
                if stock_digest != modified_digest:
                    restore_files[item.translated] = item.original
            else:
                delete_files.add(item.translated)
        pair = (stock_digest, modified_digest, item.shared)
        if pair in processed:
            for descriptions in processed[pair]:
                descriptions.append(item.description)
            continue
        descriptions_for_pair: list[list[str]] = []
        processed[pair] = descriptions_for_pair

        stock = parse_ace_text_data(stock_data, item.original)
        modified = parse_ace_text_data(modified_data, item.translated)
        stock_names = set(_language_names(stock))
        if (stock_names != set(_language_names(modified)) or not stock_names.issubset(names)
                or stock.header.version != modified.header.version or stock.header.version != template.header.version):
            raise ValueError(f'{item.description} has an incompatible ACT version or language layout.')
        latest = max(latest, stock.header.data_version)
        # Shared outputs can already have priorities assigned by earlier merges.
        if not item.shared:
            latest = max(latest, modified.header.data_version)
        stock_groups = _group_rows(stock, names)
        modified_groups = _group_rows(modified, names)
        added_hashes = modified_groups.keys() - stock_groups.keys()
        if stock_groups.keys() - modified_groups.keys() or (added_hashes and not item.shared):
            raise ValueError(f'{item.description}: the translated ACT has different hashes from its original.')
        source_slots = tuple(index for index, name in enumerate(names) if name in stock_names)
        for key, rows in modified_groups.items():
            if key in added_hashes:
                changed_slots[key].update(slot for row in rows for slot in source_slots if row.values[slot] is not None)
            else:
                original = stock_groups[key]
                if [row.label for row in rows] != [row.label for row in original]:
                    raise ValueError(f'{item.description}: the rows for 0x{key:08X} no longer match the original ACT.')
                for before, after in zip(original, rows):
                    for slot in source_slots:
                        if before.values[slot] != after.values[slot]:
                            changed_slots[key].add(slot)
                            if after.values[slot] is None:
                                removed_hashes.add(key)
            for row in dict.fromkeys(rows):
                known_slots = source_slots
                if key in added_hashes:
                    known_slots = tuple(slot for slot in source_slots if row.values[slot] is not None)
                descriptions = variants[key].setdefault((row, known_slots), [])
                descriptions.append(item.description)
                descriptions_for_pair.append(descriptions)

    report(len(sources), len(sources), 'Checking duplicate hashes')
    conflicts = []
    overlays = {}
    base_groups = _group_rows(template, names)
    merged_hashes = 0
    for key, slots in sorted(changed_slots.items()):
        if not slots:
            continue
        if key in removed_hashes:
            # A missing overlay pointer falls through to the original. A deletion cannot be moved.
            conflicts.append(f'0x{key:08X}: removing a text offset would fall through to original text.')
            continue
        choices = variants[key]
        by_slot = [set() for _ in names]
        for row, known_slots in choices:
            for slot in known_slots:
                by_slot[slot].add(row.values[slot])
        if any(len(values) > 1 for values in by_slot):
            labels = ', '.join(dict.fromkeys(row.label for row, _ in choices if row.label))
            descriptions = ', '.join(dict.fromkeys(name for origins in choices.values() for name in origins))
            conflicts.append(f'0x{key:08X} · {labels or "Unlabeled"}: different texts in {descriptions}.')
            continue
        representative, _ = next(iter(choices))
        values = tuple(next(iter(options)) if slot in slots and options else None
                       for slot, options in enumerate(by_slot))
        row = replace(representative, values=values)
        if key in base_groups:
            if any(existing.values[slot] != values[slot] for existing in base_groups[key] for slot in slots):
                conflicts.append(f'0x{key:08X} · {row.label}: differs from the base ACT.')
            else:
                merged_hashes += 1
            continue
        overlays[key] = (row,)
        merged_hashes += 1

    # A header date can already be higher than all source ACTs.
    priority = max(template.header.data_version, latest + 1) if merged_hashes else template.header.data_version
    if priority > 0xFFFFFFFF:
        raise ValueError('The merged ACT cannot have a DataVersion higher than its source ACTs.')
    added = sum(map(len, overlays.values()))
    plan = MergePlan(
        output, priority, merged_hashes, added, added - len(overlays), conflicts,
        restore_files, delete_files, expected, base_data,
    )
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


def prepare_folder_merge(
    reference: Path, output: Path, sources: list[tuple[str, Path]], *, restore: bool, report,
) -> FolderMergePlan:
    reference, output = reference.resolve(), output.resolve()
    if not reference.is_dir() or not output.is_dir():
        raise ValueError('Choose existing original ACT reference and output folders.')
    if output.is_relative_to(reference) or reference.is_relative_to(output):
        raise ValueError('Choose separate reference and output folders.')

    def act_path(folder: Path, relative: Path) -> Path:
        path = (folder / relative).resolve()
        if not path.is_relative_to(folder) or path.suffix.lower() != '.act':
            raise ValueError(f'Invalid ACT path in {folder}: {relative}')
        if not path.is_file():
            raise FileNotFoundError(f'ACT file not found: {path}')
        return path

    outputs = {act_path(output, path): name for name, path in SHARED_ACTS}
    if len(outputs) != len(SHARED_ACTS):
        raise ValueError('The two shared ACTs must be separate files.')
    pairs = []
    seen = set()
    expected = {}
    for _, path in SHARED_ACTS:
        original = act_path(reference, path)
        expected[original] = sha256(original.read_bytes()).digest()
    for name, relative in sources:
        original = act_path(reference, relative)
        translated = act_path(output, relative)
        if translated in seen:
            raise ValueError(f'Duplicate configured ACT path: {relative}')
        seen.add(translated)
        pairs.append(MergeSource(name, original, translated, translated in outputs))

    plans = []
    restore_files = {}
    delete_files = set()
    for target, name in outputs.items():
        def progress(current, total, message):
            report(current, total, f'{name} · {message}')

        plan = prepare_merge(
            target, [source for source in pairs if source.translated != target],
            target, restore=restore, report=progress,
        )
        for path, digest in plan.expected.items():
            if path in expected and expected[path] != digest:
                raise ValueError(f'{path} changed while previewing the merge.')
            expected[path] = digest
        restore_files.update(plan.restore)
        delete_files.update(plan.delete)
        plans.append(plan)
    return FolderMergePlan(plans, restore_files, delete_files, expected, output)


def _prune_empty_fhm_directories(output: Path, deleted: set[Path]) -> None:
    directories: set[Path] = set()
    for path in deleted:
        relative = path.relative_to(output)
        if len(relative.parts) > 1 and re.fullmatch(r'0x[0-9a-f]{1,8}', relative.parts[0], re.IGNORECASE):
            directories.update(output / parent for parent in relative.parents if parent.parts)
    for directory in sorted(directories, key=lambda path: (-len(path.parts), path)):
        if directory.resolve() != directory:
            continue
        try:
            directory.rmdir()
        except FileNotFoundError:
            pass
        except OSError as error:
            if error.errno not in (ENOTEMPTY, EEXIST):
                raise


def apply_merge(plan: MergePlan | FolderMergePlan, backup_root: Path, report) -> Path | None:
    with _write_lock:
        for path, digest in plan.expected.items():
            current = sha256(path.read_bytes()).digest() if path.exists() else None
            if current != digest:
                raise ValueError(f'{path} changed since the preview. Preview the merge again.')

        restore = plan.restore
        delete = plan.delete
        targets = plan.outputs if isinstance(plan, FolderMergePlan) else [plan]
        outputs = {target.output: target.data for target in targets
                   if sha256(target.data).digest() != plan.expected[target.output]}
        paths = list(outputs) + list(restore) + sorted(delete)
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
                current = sha256(path.read_bytes()).digest() if path.exists() else None
                if current != plan.expected[path]:
                    raise ValueError(f'{path} changed since the preview.')
                if path in outputs:
                    data = outputs[path]
                    wanted = sha256(data).digest()
                else:
                    if path in delete:
                        path.unlink()
                        written.append(path)
                        if path.exists():
                            raise OSError(f'Could not delete {path}.')
                        continue
                    data = restore[path].read_bytes()
                    wanted = plan.expected[restore[path]]
                    if sha256(data).digest() != wanted:
                        raise ValueError(f'{restore[path]} changed since the preview.')
                write_file(path, lambda staged: staged.write_bytes(data))
                written.append(path)
                if sha256(path.read_bytes()).digest() != wanted:
                    raise OSError(f'Could not verify {path} after writing.')
            if isinstance(plan, FolderMergePlan):
                _prune_empty_fhm_directories(plan.output_folder, delete)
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
