from __future__ import annotations

from collections import Counter, defaultdict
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

COMMON_TEXT_ACTS = (
    ('DPL_UI_COMMON_TEXT', Path('0xfcc2ac23/0/0.act')),
    ('DPL_UI_COMMON_TEXT_JP', Path('0x0ac159b1/0/0.act')),
)
SHARED_ACTS = (
    ('DPL_UI_MENU', Path('0x375ba2dc/0/160.act')),
    ('DPL_SFX', Path('0xe1a4891d/10/1.act')),
    *COMMON_TEXT_ACTS,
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
    updated_rows: int = 0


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
    original_base: Path | None = None, preserve_version: bool = False, allow_partial_languages: bool = False,
) -> MergePlan:
    base, output = base.resolve(), output.resolve()
    sources = [replace(item, original=item.original.resolve(), translated=item.translated.resolve()) for item in sources]
    originals = {item.original for item in sources}
    translated = {item.translated for item in sources}
    if len(translated) != len(sources) or translated & originals or base in translated or output in originals | translated:
        raise ValueError('The base, originals, translated sources, and merged output overlap.')

    base_data = base.read_bytes()
    template = parse_ace_text_data(base_data, base, decode_values=False)
    names = _language_names(template)
    expected = {base: sha256(base_data).digest()}
    if output != base:
        expected[output] = sha256(output.read_bytes()).digest() if output.exists() else None
    original_base_groups = {}
    if original_base is not None:
        original_base = original_base.resolve()
        original_data = base_data if original_base == base else original_base.read_bytes()
        original_template = template if original_base == base else parse_ace_text_data(
            original_data, original_base, decode_values=False,
        )
        if _language_names(original_template) != names or original_template.header.version != template.header.version:
            raise ValueError(f'{base} does not match its original ACT version or language layout.')
        expected[original_base] = sha256(original_data).digest()
        original_base_groups = _group_rows(original_template, names)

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

        stock = parse_ace_text_data(stock_data, item.original, decode_values=False)
        modified = parse_ace_text_data(modified_data, item.translated, decode_values=False)
        stock_names = set(_language_names(stock))
        if (stock_names != set(_language_names(modified))
                or (not allow_partial_languages and not stock_names.issubset(names))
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
            original = stock_groups.get(key)
            if original is not None and [row.label for row in rows] != [row.label for row in original]:
                raise ValueError(f'{item.description}: the rows for 0x{key:08X} no longer match the original ACT.')
            if original is None:
                changed = {slot for row in rows for slot in source_slots if row.values[slot] is not None}
            else:
                changed = set()
                for before, after in zip(original, rows, strict=True):
                    for slot in source_slots:
                        if before.values[slot] != after.values[slot]:
                            changed.add(slot)
                            if after.values[slot] is None:
                                removed_hashes.add(key)
            if changed:
                changed_slots[key].update(changed)
            # Shared ACTs contribute their translations, including rows from earlier merges.
            for row in dict.fromkeys(rows):
                if original is None:
                    known_slots = tuple(slot for slot in source_slots if row.values[slot] is not None)
                elif item.shared:
                    known_slots = tuple(slot for slot in source_slots if slot in changed)
                else:
                    known_slots = source_slots
                if not known_slots:
                    continue
                descriptions = variants[key].setdefault((row, known_slots), [])
                descriptions.append(item.description)
                descriptions_for_pair.append(descriptions)

    report(len(sources), len(sources), 'Checking duplicate hashes')
    conflicts = []
    overlays = {}
    updates: dict[int, dict[int, tuple[int, ...]]] = {}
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
            existing_rows = base_groups[key]
            if all(existing.values[slot] == values[slot] for existing in existing_rows for slot in slots):
                merged_hashes += 1
                continue
            stock_rows = original_base_groups.get(key, ())
            if ([existing.label for existing in existing_rows] != [original.label for original in stock_rows]
                    or any(existing.values[slot] not in (original.values[slot], values[slot])
                           for existing, original in zip(existing_rows, stock_rows, strict=True) for slot in slots)):
                conflicts.append(f'0x{key:08X} · {row.label}: differs from the base ACT.')
                continue
            updates[key] = {slot: value for slot, value in enumerate(values) if value is not None}
            base_groups[key] = [replace(existing, values=tuple(
                updates[key].get(slot, value) for slot, value in enumerate(existing.values)
            )) for existing in existing_rows]
            merged_hashes += 1
            continue
        overlays[key] = (row,)
        merged_hashes += 1

    # A header date can already be higher than all source ACTs.
    priority = template.header.data_version
    if merged_hashes and not preserve_version:
        priority = max(priority, latest + 1)
    if priority > 0xFFFFFFFF:
        raise ValueError('The merged ACT cannot have a DataVersion higher than its source ACTs.')
    added = sum(map(len, overlays.values()))
    plan = MergePlan(
        output, priority, merged_hashes, added, added - len(overlays), conflicts,
        restore_files, delete_files, expected, base_data,
    )
    if not overlays and not updates and priority == template.header.data_version:
        return plan

    texts = list(template.texts)
    entries = list(template.entries)
    overrides = {}
    absent = {
        (text.text_index, name)
        for text in texts for name, offset in zip(names, text.text_offsets) if not offset
    }
    references = Counter(entry.text_index for entry in template.entries)
    for entry_index, entry in enumerate(template.entries):
        changes = updates.get(entry.hash_value)
        if not changes:
            continue
        index = entry.text_index
        if references[index] > 1:
            # A different hash can point at the same text row. Keep its values intact.
            new_index = len(texts)
            texts.append(replace(texts[index], text_index=new_index))
            entries[entry_index] = replace(entry, text_index=new_index)
            absent.update((new_index, name) for name in names if (index, name) in absent)
            index = new_index
        overrides[index] = {names[slot]: list(value) for slot, value in changes.items()}
        absent.difference_update((index, names[slot]) for slot in changes)
        plan.updated_rows += 1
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
    parsed = parse_ace_text_data(plan.data, output, decode_values=False)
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

    def act_path(folder: Path, relative: Path, *, required: bool = True) -> Path:
        path = (folder / relative).resolve()
        if not path.is_relative_to(folder) or path.suffix.lower() != '.act':
            raise ValueError(f'Invalid ACT path in {folder}: {relative}')
        if (required or path.exists()) and not path.is_file():
            raise FileNotFoundError(f'ACT file not found: {path}')
        return path

    common_paths = {path for _, path in COMMON_TEXT_ACTS}
    outputs = {act_path(output, path, required=False): (name, act_path(reference, path), path in common_paths)
               for name, path in SHARED_ACTS}
    if len(outputs) != len(SHARED_ACTS):
        raise ValueError('The shared ACT targets must be separate files.')
    missing = {target for target in outputs if not target.is_file()}
    pairs = []
    seen = set()
    expected = dict.fromkeys(missing)
    for name, relative in sources:
        original = act_path(reference, relative)
        translated = act_path(output, relative, required=False)
        if translated in seen:
            raise ValueError(f'Duplicate configured ACT path: {relative}')
        seen.add(translated)
        if translated in missing:
            continue
        if not translated.is_file():
            raise FileNotFoundError(f'ACT file not found: {translated}')
        pairs.append(MergeSource(name, original, translated, translated in outputs))

    plans = []
    restore_files = {}
    delete_files = set()
    for target, (name, original, common_text) in outputs.items():
        def progress(current, total, message):
            report(current, total, f'{name} · {message}')

        plan = prepare_merge(
            original if target in missing else target, [source for source in pairs if source.translated != target],
            target, restore=restore, report=progress, original_base=original,
            preserve_version=common_text, allow_partial_languages=common_text,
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
