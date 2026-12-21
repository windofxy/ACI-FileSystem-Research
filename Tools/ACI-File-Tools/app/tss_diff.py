from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Callable

from app.pack_dates import PackDates, iter_pack_reference_archives, pack_dates_from_archives
from app.pac_builder import PACContainerSource, PACPackSource, _load_root_source, range_types_by_index
from app.pac_parser import (
    FHMHeader, PACFile, ParsedFHMContainer, get_child_container, get_item_payload, parse_fhm_container, read_fhm_blob,
)
from app.tss_builder import TSSPackSource


def prepare_compact_tss(
    source: TSSPackSource,
    reference_dirs: tuple[Path, ...],
    report: Callable[[int, int, str], None] | None = None,
) -> tuple[TSSPackSource, PackDates]:
    archives = list(iter_pack_reference_archives(reference_dirs, report))
    archive_source = source.archive_source
    if not archives and archive_source.reference_dir is None:
        raise ValueError('Choose an original PAC/TSS archive or an unpacked reference for the compact diff.')

    references: dict[int, list[tuple[PACFile, FHMHeader]]] = defaultdict(list)
    for archive in archives:
        for header in archive.fhm_headers:
            references[header.hash_id].append((archive, header))

    metadata = (archive_source.archive_metadata or {}).get('Archive')
    original_name = str(metadata.get('FileName', '')).casefold() if isinstance(metadata, dict) else ''
    roots = []
    for index, root in enumerate(archive_source.roots, 1):
        if report is not None:
            report(index - 1, len(archive_source.roots), f'Comparing {root.root_dir.name}')
        candidates = references.get(root.root_header_metadata['HashID'], [])
        unchanged = (_matches_original(root, candidates, original_name) if candidates else _matches_unpacked_root(root))
        if not unchanged:
            roots.append(root)
    if not roots:
        raise ValueError('No changed FHM roots were found in the source.')

    compact = replace(
        archive_source,
        roots=roots,
        total_file_count=sum(root.total_file_count for root in roots),
        total_container_count=sum(root.total_container_count for root in roots),
        warnings=[warning for root in roots for warning in root.warnings],
        compact_layout=True,
    )
    return replace(source, archive_source=compact), pack_dates_from_archives(archives)


_LOADER_FIELDS = (
    ('VersionRaw', 'version_raw'), ('GroupID', 'group_id'),
    ('CPUAlignment', 'cpu_alignment'), ('GPUAlignment', 'gpu_alignment'), ('SharedAlignment', 'shared_alignment'),
    ('CPUMemorySize', 'cpu_memory_size'), ('GPUMemorySize', 'gpu_memory_size'), ('SharedMemorySize', 'shared_memory_size'),
    ('TrailingByte', 'trailing_byte'),
)


def _ranges(root: PACPackSource) -> list[tuple]:
    types = range_types_by_index(root)
    return [(types[index], entry['Size'], entry['Alignment'])
            for index, entry in enumerate(root.root_ranges_metadata)]


def _matches_unpacked_root(root: PACPackSource) -> bool:
    if root.reference_root is None:
        return False
    original = _load_root_source(root.reference_root)
    if (root.is_deleted != original.is_deleted or any(
        root.root_header_metadata.get(key, 0) != original.root_header_metadata.get(key, 0)
        for key, _ in _LOADER_FIELDS
    ) or _ranges(root) != _ranges(original)):
        return False
    if root.is_deleted:
        return True
    assert root.root_container is not None and original.root_container is not None
    return _same_unpacked_container(root.root_container, original.root_container)


def _same_unpacked_container(source: PACContainerSource, original: PACContainerSource) -> bool:
    if len(source.entries) != len(original.entries):
        return False
    for entry, stock in zip(source.entries, original.entries):
        if entry.item_type != stock.item_type:
            return False
        if entry.child_container is not None:
            assert stock.child_container is not None
            if not _same_unpacked_container(entry.child_container, stock.child_container):
                return False
        else:
            assert entry.file_path is not None and stock.file_path is not None
            if (entry.memory_index, entry.memory_type, entry.alignment, entry.current_size) != (
                stock.memory_index, stock.memory_type, stock.alignment, stock.current_size,
            ):
                return False
            if entry.file_path != stock.file_path and entry.file_path.read_bytes() != stock.file_path.read_bytes():
                return False
    return True


def _matches_original(
    root: PACPackSource, candidates: list[tuple[PACFile, FHMHeader]], original_name: str,
) -> bool:
    metadata = root.root_header_metadata

    def provenance(candidate: tuple[PACFile, FHMHeader]) -> tuple[bool, bool, bool, bool]:
        archive, header = candidate
        same_group = header.group_id == metadata['GroupID']
        same_date = header.date_raw == metadata.get('DateRaw')
        return (same_group and same_date, archive.path.name.casefold() == original_name, same_group, same_date)

    best = max(map(provenance, candidates))
    # Keep the root if equally plausible originals disagree about its contents.
    return all(_same_root(root, archive, header) for archive, header in candidates if provenance((archive, header)) == best)


def _same_root(root: PACPackSource, archive: PACFile, header: FHMHeader) -> bool:
    if root.is_deleted != header.is_deleted:
        return False

    metadata = root.root_header_metadata
    if any(metadata.get(key, 0) != getattr(header, attr) for key, attr in _LOADER_FIELDS):
        return False
    if _ranges(root) != [(r.memory_type, r.size, r.alignment) for r in header.memory_ranges]:
        return False
    if root.is_deleted:
        return True

    assert root.root_container is not None
    try:
        blob = read_fhm_blob(archive, header)
        return _same_container(root.root_container, blob, parse_fhm_container(blob))
    except (OSError, ValueError) as error:
        raise ValueError(f'Could not compare {root.root_dir.name} with {archive.path}\n{error}') from error


def _same_container(source: PACContainerSource, blob: bytes, original: ParsedFHMContainer) -> bool:
    if len(source.entries) != original.count:
        return False
    for entry, item in zip(source.entries, original.items):
        if entry.item_type != item.header.item_type:
            return False
        if entry.child_container is not None:
            child = get_child_container(blob, original, item.index)
            if not _same_container(entry.child_container, blob, child):
                return False
        else:
            assert item.data_header is not None and entry.file_path is not None
            data = item.data_header
            if (entry.memory_index, entry.memory_type, entry.alignment, entry.current_size) != (
                data.memory_index, data.memory_type, data.alignment, data.size,
            ):
                return False
            if entry.file_path.read_bytes() != get_item_payload(blob, item):
                return False
    return True
