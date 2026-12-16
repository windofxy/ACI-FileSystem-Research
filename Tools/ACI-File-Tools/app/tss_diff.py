from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Callable

from app.pack_dates import PackDates, iter_pack_reference_archives, pack_dates_from_archives
from app.pac_builder import PACContainerSource, PACPackSource, range_types_by_index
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
    if not archives:
        raise ValueError('Choose a reference folder containing original PAC or TSS archives for the compact diff.')

    references: dict[int, list[tuple[PACFile, FHMHeader]]] = defaultdict(list)
    for archive in archives:
        for header in archive.fhm_headers:
            references[header.hash_id].append((archive, header))

    archive_source = source.archive_source
    metadata = (archive_source.archive_metadata or {}).get('Archive')
    original_name = str(metadata.get('FileName', '')).casefold() if isinstance(metadata, dict) else ''
    roots = []
    for index, root in enumerate(archive_source.roots, 1):
        if report is not None:
            report(index - 1, len(archive_source.roots), f'Comparing {root.root_dir.name}')
        candidates = references.get(root.root_header_metadata['HashID'], [])
        if not candidates or not _matches_original(root, candidates, original_name):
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
    loader_metadata = (
        ('VersionRaw', header.version_raw), ('GroupID', header.group_id),
        ('CPUAlignment', header.cpu_alignment), ('GPUAlignment', header.gpu_alignment), ('SharedAlignment', header.shared_alignment),
        ('CPUMemorySize', header.cpu_memory_size), ('GPUMemorySize', header.gpu_memory_size), ('SharedMemorySize', header.shared_memory_size),
        ('TrailingByte', header.trailing_byte),
    )
    if any(metadata.get(key, 0) != value for key, value in loader_metadata):
        return False
    range_types = range_types_by_index(root)
    ranges = [(range_types[index], r['Size'], r['Alignment']) for index, r in enumerate(root.root_ranges_metadata)]
    if ranges != [(r.memory_type, r.size, r.alignment) for r in header.memory_ranges]:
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
