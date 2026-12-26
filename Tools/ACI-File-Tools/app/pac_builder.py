from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import struct
from typing import Callable
import zlib

from app.aci_font_tools.uifont_archive import plan_atlas_metadata
from app.pack_dates import PackDates, load_pack_dates
from app.pac_parser import (
    _DPL_COMPRESS_TYPE_DEFLATE,
    _DPL_COMPRESS_TYPE_NONE,
    _DPL_COMPRESSION_HEADER_STRUCT,
    _DPL_HEADER_STRUCT,
    _FHM_HEADER_STRUCT,
    _FHM_ITEM_DATA_HEADER_STRUCT,
    _FHM_ITEM_HEADER_STRUCT,
    _FHM_ITEM_TYPE_CHILD,
    _FHM_ITEM_TYPE_NORMAL,
    PAC_ARCHIVE_METADATA_FILE_NAME,
    PAC_DATA_ALIGNMENT,
    get_xor_key,
    parse_fhm_container,
    parse_pac_file,
    read_fhm_blob,
)


_PAC_MEMORY_RANGE_STRUCT = struct.Struct(">Iii")
_ROOT_HASH_DIR_RE = re.compile(r"^0x[0-9a-fA-F]{1,8}$")
_ROOT_METADATA_FILE_RE = re.compile(r"^(0x[0-9a-fA-F]{1,8})\.metadata\.json$")


@dataclass(frozen=True, slots=True)
class MemorySegmentKey:
    memory_index: int
    memory_type: int


@dataclass(slots=True)
class PACEntrySource:
    index: int
    display_name: str
    relative_path: str
    item_type: int
    file_path: Path | None = None
    child_container: PACContainerSource | None = None
    original_size: int | None = None
    current_size: int | None = None
    memory_index: int | None = None
    memory_type: int | None = None
    alignment: int | None = None
    item_offset_relative: int = 0
    data_header_offset_absolute: int | None = None
    payload_offset_absolute: int | None = None

    @property
    def is_normal(self) -> bool:
        return self.item_type == _FHM_ITEM_TYPE_NORMAL

    @property
    def is_child(self) -> bool:
        return self.item_type == _FHM_ITEM_TYPE_CHILD

    @property
    def segment_key(self) -> MemorySegmentKey | None:
        if not self.is_normal or self.memory_index is None or self.memory_type is None:
            return None
        return MemorySegmentKey(self.memory_index, self.memory_type)


@dataclass(frozen=True, slots=True)
class PACPackWarning:
    code: str
    root_name: str
    relative_path: str
    message: str


@dataclass(slots=True)
class PACContainerSource:
    path: Path
    display_name: str
    relative_path: str
    entries: list[PACEntrySource]
    metadata_size: int = 0
    absolute_offset: int = 0


@dataclass(slots=True)
class PACPackSource:
    root_dir: Path
    root_metadata_path: Path
    root_container: PACContainerSource | None
    root_header_metadata: dict[str, object]
    root_ranges_metadata: list[dict[str, object]]
    is_deleted: bool
    total_file_count: int
    total_container_count: int
    original_segment_order: list[MemorySegmentKey]
    original_segment_totals: dict[MemorySegmentKey, int]
    compression_headers_metadata: list[dict[str, object]]
    warnings: list[PACPackWarning]
    reference_root: Path | None = None


@dataclass(slots=True)
class PACArchiveSource:
    source_dir: Path
    mode: str
    roots: list[PACPackSource]
    total_file_count: int
    total_container_count: int
    warnings: list[PACPackWarning]
    archive_metadata: dict[str, object] | None = None
    compact_layout: bool = False
    reference_dir: Path | None = None


@dataclass(slots=True)
class BuiltPACRangeInfo:
    root_hash_id: int
    root_name: str
    index: int
    memory_index: int | None
    memory_type: int
    alignment: int
    original_size: int
    current_size: int


@dataclass(slots=True)
class BuiltPACRootInfo:
    source_root: Path
    root_metadata_path: Path
    root_hash_id: int
    date_raw: int
    group_id: int
    is_deleted: bool
    seed: int
    total_file_count: int
    total_container_count: int
    total_payload_size: int
    metadata_size: int
    memory_size: int
    disk_size: int
    data_offset: int
    cpu_memory_size: int
    gpu_memory_size: int
    shared_memory_size: int
    ranges: list[BuiltPACRangeInfo]


@dataclass(slots=True)
class BuiltPACInfo:
    source_root: Path
    mode: str
    root_count: int
    total_file_count: int
    total_container_count: int
    total_payload_size: int
    directory_size: int
    data_end: int
    tail_padding_size: int
    tail_padding_bytes: bytes | None
    output_size: int
    roots: list[BuiltPACRootInfo]
    output_path: Path | None = None


@dataclass(slots=True)
class _BuildLayout:
    metadata_size: int
    total_payload_size: int
    root_blob: bytes | None
    current_segment_order: list[MemorySegmentKey]
    current_segment_totals: dict[MemorySegmentKey, int]
    compressed_blocks: list["_BuiltPACCompressionBlock"]


@dataclass(slots=True)
class _BuiltPACCompressionBlock:
    block_index: int
    compress_type: int
    checksum: int
    memory_size: int
    disk_size: int
    payload: bytes


@dataclass(slots=True)
class _BuiltRoot:
    source: PACPackSource
    layout: _BuildLayout | None
    info: BuiltPACRootInfo


def load_pac_pack_source(
    path: str | Path,
    progress_callback: Callable[[int, int, str], None] | None = None,
    *,
    reference_dir: Path | None = None,
) -> PACArchiveSource:
    source_dir = Path(path)
    _validate_directory_path(source_dir)
    archive_metadata = _read_archive_metadata(source_dir)
    root_names = _pack_root_names(source_dir, allow_missing_metadata=reference_dir is not None)
    reference_roots = {}
    if reference_dir is not None:
        reference_dir = reference_dir.resolve()
        _validate_directory_path(reference_dir)
        source_roots = [source_dir / name for name in root_names]
        if not source_roots and _ROOT_HASH_DIR_RE.fullmatch(source_dir.name):
            source_roots = [source_dir]
        reference_roots = _index_unpacked_reference(reference_dir, source_roots)

    if root_names:
        roots = _load_root_sources(source_dir, root_names, progress_callback, reference_roots=reference_roots)
        mode = "root_directory"
    else:
        original = reference_roots.get(int(source_dir.name, 16)) if _ROOT_HASH_DIR_RE.fullmatch(source_dir.name) else None
        roots = [_load_root_source(source_dir, original)]
        mode = "single_root"
        if progress_callback is not None:
            progress_callback(1, 1, source_dir.name)
    return PACArchiveSource(
        source_dir=source_dir,
        mode=mode,
        roots=roots,
        total_file_count=sum(root.total_file_count for root in roots),
        total_container_count=sum(root.total_container_count for root in roots),
        warnings=[warning for root in roots for warning in root.warnings],
        archive_metadata=archive_metadata,
        compact_layout=reference_dir is not None and archive_metadata is None,
        reference_dir=reference_dir,
    )


def _pack_root_names(directory: Path, *, allow_missing_metadata: bool = False) -> list[str]:
    folders = {}
    sidecars = {}
    for child in directory.iterdir():
        if (child.is_dir() and _ROOT_HASH_DIR_RE.fullmatch(child.name)
                and (allow_missing_metadata or _root_metadata_path(child).is_file())):
            folders[child.name.casefold()] = child.name
        if child.is_file():
            match = _ROOT_METADATA_FILE_RE.fullmatch(child.name)
            if match is not None:
                sidecars[match.group(1).casefold()] = match.group(1)
    return sorted((sidecars | folders).values(), key=str.casefold)


def _index_unpacked_reference(directory: Path, source_roots: list[Path]) -> dict[int, Path]:
    roots: dict[int, Path] = {}
    for name in _pack_root_names(directory):
        hash_id = int(name, 16)
        if hash_id in roots:
            raise ValueError(f"Duplicate FHM root 0x{hash_id:08X} in {directory}.")
        roots[hash_id] = directory / name

    missing = {hash_id: path for path in source_roots if (hash_id := int(path.name, 16)) not in roots}
    if roots and not missing:
        return roots

    candidates: dict[int, list[Path]] = {}
    for package in sorted(directory.iterdir()):
        if not package.is_dir() or not (package / PAC_ARCHIVE_METADATA_FILE_NAME).is_file():
            continue
        for name in _pack_root_names(package):
            hash_id = int(name, 16)
            candidates.setdefault(hash_id, []).append(package / name)
    if not roots and not candidates:
        raise ValueError(f"The unpacked reference folder has no FHM root metadata: {directory}")

    for hash_id, source in missing.items():
        matches = candidates.get(hash_id, [])
        if len(matches) == 1:
            roots[hash_id] = matches[0]
        elif len(matches) > 1 and not _root_metadata_path(source).is_file():
            packages = ", ".join(str(path.parent) for path in matches)
            raise ValueError(
                f"Multiple unpacked references for FHM 0x{hash_id:08X}: {packages}. "
                "Supply the matching root metadata in the source or use the original package folder as the reference."
            )
    return roots


def _load_root_sources(
    base_dir: Path,
    root_names: list[str],
    progress_callback: Callable[[int, int, str], None] | None,
    *,
    reference_roots: dict[int, Path] | None = None,
) -> list[PACPackSource]:
    roots: list[PACPackSource] = []
    references = reference_roots or {}
    total = len(root_names)
    for index, root_name in enumerate(root_names, start=1):
        roots.append(_load_root_source(base_dir / root_name, references.get(int(root_name, 16))))
        if progress_callback is not None:
            progress_callback(index, total, root_name)
    roots.sort(
        key=lambda root: (
            int(root.root_header_metadata.get("Index", 0)),
            int(root.root_header_metadata.get("GroupID", 0)),
            root.root_dir.name.casefold(),
        )
    )
    return roots


def preview_pac_pack_info(source: PACArchiveSource | str | Path, *, dates: PackDates | None = None) -> BuiltPACInfo:
    archive_source = load_pac_pack_source(source) if isinstance(source, (str, Path)) else source
    built_roots = _build_roots(archive_source, dates or load_pack_dates(), build_compression_blocks=False)
    return _build_archive_info(archive_source, built_roots, None)


def pack_directory_to_pac(
    source: PACArchiveSource | str | Path,
    output_path: str | Path,
    progress_callback: Callable[[int, int, str], None] | None = None,
    *,
    dates: PackDates | None = None,
) -> BuiltPACInfo:
    archive_source = load_pac_pack_source(source) if isinstance(source, (str, Path)) else source
    built_roots = _build_roots(archive_source, dates or load_pack_dates(), progress_callback=progress_callback)
    info = _build_archive_info(archive_source, built_roots, Path(output_path))
    pac_bytes = _build_archive_bytes(built_roots, info, archive_source)
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(pac_bytes)
    _validate_packed_pac(target, built_roots)
    info.output_path = target
    return info


def pack_directory_to_pac_bytes(
    source: PACArchiveSource | str | Path,
    output_path: str | Path | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    *,
    dates: PackDates | None = None,
) -> tuple[bytes, BuiltPACInfo]:
    archive_source = load_pac_pack_source(source) if isinstance(source, (str, Path)) else source
    built_roots = _build_roots(archive_source, dates or load_pack_dates(), progress_callback=progress_callback)
    info = _build_archive_info(archive_source, built_roots, Path(output_path) if output_path is not None else None)
    pac_bytes = _build_archive_bytes(built_roots, info, archive_source)
    return pac_bytes, info


def _load_root_source(root_dir: Path, reference_root: Path | None = None) -> PACPackSource:
    root_metadata_path = _root_metadata_path(root_dir)
    if not root_metadata_path.exists() and reference_root is not None:
        root_metadata_path = _root_metadata_path(reference_root)
    if not root_metadata_path.is_file():
        raise FileNotFoundError(
            f"Root metadata file is missing. Expected {root_metadata_path.name} next to {root_dir.name}."
        )

    root_metadata = _read_json(root_metadata_path)
    root_header_metadata = _require_mapping(root_metadata, "FHMHeader", root_metadata_path)
    root_ranges_raw = root_metadata.get("FHMMemoryRange[]", [])
    if not isinstance(root_ranges_raw, list):
        raise ValueError(f"FHMMemoryRange[] must be a JSON array in {root_metadata_path}.")
    root_header_metadata.setdefault("OriginalMemoryRangeCount", root_header_metadata.get("MemoryRangeCount", len(root_ranges_raw)))
    root_ranges = [_coerce_mapping(item, root_metadata_path) for item in root_ranges_raw]
    compression_headers_raw = root_metadata.get("DPLCompressionHeader[]", [])
    if not isinstance(compression_headers_raw, list):
        raise ValueError(f"DPLCompressionHeader[] must be a JSON array in {root_metadata_path}.")
    is_deleted = _require_bool(root_header_metadata, "IsDeleted", root_metadata_path)

    root_container: PACContainerSource | None = None
    total_file_count = 0
    total_container_count = 0
    original_segment_order: list[MemorySegmentKey] = []
    original_segment_totals: dict[MemorySegmentKey, int] = {}
    warnings: list[PACPackWarning] = []

    if is_deleted:
        if root_dir.exists() and not root_dir.is_dir():
            raise ValueError(f"Deleted root metadata points to a non-directory path: {root_dir}")
    else:
        if root_dir.exists() or reference_root is None or not reference_root.is_dir():
            _validate_directory_path(root_dir)
        root_container = _scan_container(root_dir, root_dir, root_ranges, {}, reference_root)
        total_file_count, total_container_count = _count_source_nodes(root_container)
        original_segment_order, original_segment_totals = _collect_segment_layout(root_container, use_current_sizes=False)
        warnings = _collect_pack_warnings(root_dir.name, root_container)
        warnings.extend(
            _collect_missing_range_warnings(
                root_dir.name,
                root_container,
                len(root_ranges),
            )
        )

    return PACPackSource(
        root_dir=root_dir,
        root_metadata_path=root_metadata_path,
        root_container=root_container,
        root_header_metadata=root_header_metadata,
        root_ranges_metadata=root_ranges,
        is_deleted=is_deleted,
        total_file_count=total_file_count,
        total_container_count=total_container_count,
        original_segment_order=original_segment_order,
        original_segment_totals=original_segment_totals,
        compression_headers_metadata=[_coerce_mapping(item, root_metadata_path) for item in compression_headers_raw],
        warnings=warnings,
        reference_root=reference_root,
    )


def _build_roots(
    source: PACArchiveSource,
    dates: PackDates,
    progress_callback: Callable[[int, int, str], None] | None = None,
    *,
    build_compression_blocks: bool = True,
) -> list[_BuiltRoot]:
    built_roots: list[_BuiltRoot] = []
    total = len(source.roots)
    for index, root_source in enumerate(source.roots, start=1):
        root_hash_id = _require_int(root_source.root_header_metadata, "HashID", root_source.root_metadata_path)
        date_raw = dates.for_root(root_hash_id)
        layout = None if root_source.is_deleted else _build_layout(
            root_source.root_container,
            include_payload_bytes=build_compression_blocks,
        )
        if layout is not None and build_compression_blocks:
            if layout.root_blob is None:
                raise ValueError(f"{root_source.root_dir.name}: build layout is missing serialized FHM data.")
            layout.compressed_blocks = _build_compression_blocks(root_source, layout.root_blob)
        info = _build_root_info(
            root_source,
            layout,
            root_hash_id,
            date_raw,
            use_original_disk_size=not build_compression_blocks,
        )
        built_roots.append(_BuiltRoot(source=root_source, layout=layout, info=info))
        if progress_callback is not None:
            progress_callback(index, total, root_source.root_dir.name)
    return built_roots


def _build_archive_info(
    source: PACArchiveSource,
    built_roots: list[_BuiltRoot],
    output_path: Path | None,
) -> BuiltPACInfo:
    directory_size = sum(
        _FHM_HEADER_STRUCT.size + len(built_root.info.ranges) * _PAC_MEMORY_RANGE_STRUCT.size
        for built_root in built_roots
    )

    data_section_start = _DPL_HEADER_STRUCT.size + directory_size
    original_directory_size = sum(
        _FHM_HEADER_STRUCT.size
        + _optional_int(
            root.root_header_metadata.get("OriginalMemoryRangeCount", len(root.root_ranges_metadata)),
            "OriginalMemoryRangeCount", root.root_metadata_path,
        )
        * _PAC_MEMORY_RANGE_STRUCT.size
        for root in source.roots
    )
    original_data_section_start = _DPL_HEADER_STRUCT.size + original_directory_size

    root_infos: list[BuiltPACRootInfo] = []
    data_end = data_section_start
    previous_original_end: int | None = None

    for built_root in built_roots:
        root_info = built_root.info
        source_root = built_root.source
        if root_info.is_deleted:
            root_info.data_offset = 0
            root_infos.append(root_info)
            continue
        if source.compact_layout:
            root_info.data_offset = data_end
            data_end += root_info.disk_size
            root_infos.append(root_info)
            continue

        original_data_offset = _require_int(
            source_root.root_header_metadata,
            "DataOffset",
            source_root.root_metadata_path,
        )
        original_disk_size = _require_int(
            source_root.root_header_metadata,
            "DiskSize",
            source_root.root_metadata_path,
        )
        if previous_original_end is None:
            gap_before_root = max(0, original_data_offset - original_data_section_start)
            root_info.data_offset = data_section_start + gap_before_root
        else:
            inter_root_gap = max(0, original_data_offset - previous_original_end)
            root_info.data_offset = data_end + inter_root_gap

        data_end = root_info.data_offset + root_info.disk_size
        previous_original_end = original_data_offset + original_disk_size
        root_infos.append(root_info)

    output_size, tail_padding_size, tail_padding_bytes = (
        (data_end, 0, None) if source.compact_layout else _compute_output_size_with_tail_padding(source, data_end)
    )
    return BuiltPACInfo(
        source_root=source.source_dir,
        mode=source.mode,
        root_count=len(root_infos),
        total_file_count=source.total_file_count,
        total_container_count=source.total_container_count,
        total_payload_size=sum(root.total_payload_size for root in root_infos),
        directory_size=directory_size,
        data_end=data_end,
        tail_padding_size=tail_padding_size,
        tail_padding_bytes=tail_padding_bytes,
        output_size=output_size,
        roots=root_infos,
        output_path=output_path,
    )


def _build_root_info(
    source: PACPackSource,
    layout: _BuildLayout | None,
    root_hash_id: int,
    date_raw: int,
    *,
    use_original_disk_size: bool = False,
) -> BuiltPACRootInfo:
    if source.is_deleted:
        header_meta = source.root_header_metadata
        return BuiltPACRootInfo(
            source_root=source.root_dir,
            root_metadata_path=source.root_metadata_path,
            root_hash_id=root_hash_id,
            date_raw=date_raw,
            group_id=_require_int(header_meta, "GroupID", source.root_metadata_path),
            is_deleted=True,
            seed=_require_int(header_meta, "Seed", source.root_metadata_path),
            total_file_count=0,
            total_container_count=0,
            total_payload_size=0,
            metadata_size=_require_int(header_meta, "FHMTableSize", source.root_metadata_path),
            memory_size=_require_int(header_meta, "MemorySize", source.root_metadata_path),
            disk_size=0,
            data_offset=0,
            cpu_memory_size=_optional_int(header_meta.get("CPUMemorySize"), "CPUMemorySize", source.root_metadata_path),
            gpu_memory_size=_optional_int(header_meta.get("GPUMemorySize"), "GPUMemorySize", source.root_metadata_path),
            shared_memory_size=_optional_int(header_meta.get("SharedMemorySize"), "SharedMemorySize", source.root_metadata_path),
            ranges=_build_deleted_range_infos(source, root_hash_id),
        )

    if layout is None:
        raise ValueError(f"{source.root_dir.name}: non-deleted root is missing build layout.")
    if layout.current_segment_order != source.original_segment_order:
        raise ValueError(
            f"{source.root_dir.name}: the memory segment layout changed. "
            "PAC Packer currently requires the original memory-index/type/alignment layout to remain unchanged."
        )

    header_meta = source.root_header_metadata
    original_header_sizes = {
        0: _optional_int(header_meta.get("CPUMemorySize"), "CPUMemorySize", source.root_metadata_path),
        1: _optional_int(header_meta.get("GPUMemorySize"), "GPUMemorySize", source.root_metadata_path),
        2: _optional_int(header_meta.get("SharedMemorySize"), "SharedMemorySize", source.root_metadata_path),
    }

    if source.root_container is None:
        raise ValueError(f"{source.root_dir.name}: non-deleted root is missing a source container.")
    original_payload_by_type = _aggregate_by_memory_type(source.original_segment_totals)
    current_payload_by_type = _aggregate_by_memory_type(layout.current_segment_totals)
    current_header_sizes: dict[int, int] = {}
    for memory_type in (0, 1, 2):
        base_payload = current_payload_by_type.get(memory_type, 0)
        delta = original_header_sizes[memory_type] - original_payload_by_type.get(memory_type, 0)
        current_header_sizes[memory_type] = max(
            original_header_sizes[memory_type],
            base_payload,
            base_payload + delta,
            0,
        )

    memory_size = (
        len(layout.root_blob)
        if layout.root_blob is not None
        else layout.metadata_size + layout.total_payload_size
    )
    disk_size = (
        _require_int(header_meta, "DiskSize", source.root_metadata_path)
        if use_original_disk_size
        else sum(_DPL_COMPRESSION_HEADER_STRUCT.size + block.disk_size for block in layout.compressed_blocks)
    )
    ranges = _build_range_infos(source, layout, root_hash_id)
    return BuiltPACRootInfo(
        source_root=source.root_dir,
        root_metadata_path=source.root_metadata_path,
        root_hash_id=root_hash_id,
        date_raw=date_raw,
        group_id=_require_int(header_meta, "GroupID", source.root_metadata_path),
        is_deleted=False,
        seed=_require_int(header_meta, "Seed", source.root_metadata_path),
        total_file_count=source.total_file_count,
        total_container_count=source.total_container_count,
        total_payload_size=layout.total_payload_size,
        metadata_size=layout.metadata_size,
        memory_size=memory_size,
        disk_size=disk_size,
        data_offset=0,
        cpu_memory_size=current_header_sizes[0],
        gpu_memory_size=current_header_sizes[1],
        shared_memory_size=current_header_sizes[2],
        ranges=ranges,
    )


def _build_archive_bytes(built_roots: list[_BuiltRoot], info: BuiltPACInfo, archive_source: PACArchiveSource) -> bytes:
    pac_bytes = bytearray(info.output_size)
    first_version, first_date = _archive_version_date(built_roots)
    _DPL_HEADER_STRUCT.pack_into(
        pac_bytes,
        0,
        b"DPL\x01",
        first_version,
        first_date,
        len(built_roots),
        info.directory_size,
    )

    directory_cursor = _DPL_HEADER_STRUCT.size
    data_cursor = _DPL_HEADER_STRUCT.size + info.directory_size
    for built_root in built_roots:
        root_info = built_root.info
        root_source = built_root.source
        layout = built_root.layout
        header_meta = root_source.root_header_metadata

        _FHM_HEADER_STRUCT.pack_into(
            pac_bytes,
            directory_cursor,
            b"FHM\x01",
            _require_int(header_meta, "VersionRaw", root_source.root_metadata_path),
            root_info.date_raw,
            len(root_info.ranges),
            root_info.metadata_size,
            root_info.memory_size,
            root_info.cpu_memory_size,
            root_info.gpu_memory_size,
            root_info.shared_memory_size,
            _require_int(header_meta, "CPUAlignment", root_source.root_metadata_path),
            _require_int(header_meta, "GPUAlignment", root_source.root_metadata_path),
            _require_int(header_meta, "SharedAlignment", root_source.root_metadata_path),
            0 if root_info.is_deleted else root_info.data_offset,
            root_info.disk_size,
            root_info.group_id,
            root_info.root_hash_id,
            root_info.seed,
            1 if root_info.is_deleted else 0,
            _optional_int(header_meta.get("TrailingByte", 0), "TrailingByte", root_source.root_metadata_path),
        )
        directory_cursor += _FHM_HEADER_STRUCT.size

        for range_info in root_info.ranges:
            _PAC_MEMORY_RANGE_STRUCT.pack_into(
                pac_bytes,
                directory_cursor,
                range_info.memory_type,
                range_info.current_size,
                range_info.alignment,
            )
            directory_cursor += _PAC_MEMORY_RANGE_STRUCT.size

        if root_info.is_deleted:
            continue

        if layout is None:
            raise ValueError(f"{root_source.root_dir.name}: non-deleted root is missing layout bytes.")
        if data_cursor < root_info.data_offset:
            data_cursor = root_info.data_offset
        for block in layout.compressed_blocks:
            _DPL_COMPRESSION_HEADER_STRUCT.pack_into(
                pac_bytes,
                data_cursor,
                ord("C"),
                block.compress_type,
                block.block_index,
                block.checksum,
                block.memory_size,
                block.disk_size,
            )
            payload_offset = data_cursor + _DPL_COMPRESSION_HEADER_STRUCT.size
            pac_bytes[payload_offset:payload_offset + block.disk_size] = block.payload
            data_cursor = payload_offset + block.disk_size

    _apply_tail_padding_bytes(pac_bytes, info)
    if not archive_source.compact_layout:
        _apply_padding_regions(pac_bytes, archive_source, built_roots)
    return bytes(pac_bytes)


def _archive_version_date(built_roots: list[_BuiltRoot]) -> tuple[int, int]:
    if not built_roots:
        raise ValueError("PAC Packer has no root FHM entries to write.")
    source = built_roots[0].source
    return (
        _require_int(source.root_header_metadata, "VersionRaw", source.root_metadata_path),
        built_roots[0].info.date_raw,
    )


def _build_range_infos(
    source: PACPackSource,
    layout: _BuildLayout,
    root_hash_id: int,
) -> list[BuiltPACRangeInfo]:
    original_ranges = source.root_ranges_metadata
    range_types = range_types_by_index(source)
    if source.root_container is None:
        raise ValueError(f"{source.root_dir.name}: non-deleted root is missing a source container.")
    range_totals = _collect_range_payload_totals(
        source.root_container,
        range_types,
        use_current_sizes=True,
    )
    original_range_totals = _collect_range_payload_totals(
        source.root_container,
        range_types,
        use_current_sizes=False,
    )
    range_infos: list[BuiltPACRangeInfo] = []
    for index, range_meta in enumerate(original_ranges):
        original_size = _require_int(range_meta, "Size", source.root_metadata_path)
        alignment = _require_int(range_meta, "Alignment", source.root_metadata_path)
        memory_type = range_types[index]
        payload_delta = range_totals.get(index, 0) - original_range_totals.get(index, 0)
        computed_size = original_size + max(0, payload_delta)
        current_size = max(original_size, computed_size)

        range_infos.append(
            BuiltPACRangeInfo(
                root_hash_id=root_hash_id,
                root_name=source.root_dir.name,
                index=index,
                memory_index=index,
                memory_type=memory_type,
                alignment=alignment,
                original_size=original_size,
                current_size=current_size,
            )
        )

    return range_infos


def _build_compression_blocks(source: PACPackSource, root_blob: bytes) -> list[_BuiltPACCompressionBlock]:
    compression_headers = source.compression_headers_metadata
    if not compression_headers:
        return [
            _build_compression_block(
                block_index=0,
                compress_type=_DPL_COMPRESS_TYPE_NONE,
                checksum=0,
                payload=root_blob,
                xor_key=b"",
            )
        ]

    preferred_block_size = max(
        1,
        max(
            (
                _require_int(header, "MemorySize", source.root_metadata_path)
                for header in compression_headers
                if _require_int(header, "MemorySize", source.root_metadata_path) > 0
            ),
            default=len(root_blob) or 1,
        ),
    )

    xor_key = get_xor_key(_require_int(source.root_header_metadata, "Seed", source.root_metadata_path))
    blocks: list[_BuiltPACCompressionBlock] = []
    offset = 0
    block_index = 0
    while offset < len(root_blob):
        template = compression_headers[min(block_index, len(compression_headers) - 1)]
        template_memory_size = _require_int(template, "MemorySize", source.root_metadata_path)
        if template_memory_size <= 0:
            template_memory_size = preferred_block_size
        chunk_size = min(template_memory_size, len(root_blob) - offset)
        chunk = root_blob[offset:offset + chunk_size]
        blocks.append(
            _build_compression_block(
                block_index=block_index,
                compress_type=_require_int(template, "CompressType", source.root_metadata_path),
                checksum=_require_int(template, "Checksum", source.root_metadata_path),
                payload=chunk,
                xor_key=xor_key,
            )
        )
        offset += chunk_size
        block_index += 1

    return blocks


def _build_compression_block(
    *,
    block_index: int,
    compress_type: int,
    checksum: int,
    payload: bytes,
    xor_key: bytes,
) -> _BuiltPACCompressionBlock:
    if compress_type == _DPL_COMPRESS_TYPE_NONE:
        encoded = payload
    elif compress_type == _DPL_COMPRESS_TYPE_DEFLATE:
        compressor = zlib.compressobj(level=9, wbits=-zlib.MAX_WBITS)
        encoded = compressor.compress(payload) + compressor.flush()
    else:
        raise ValueError(f"Unsupported DPL compression type {compress_type} while packing block {block_index}.")

    stored = bytearray(encoded)
    if xor_key:
        _xor_bytes_in_place(stored, xor_key)

    return _BuiltPACCompressionBlock(
        block_index=block_index,
        compress_type=compress_type,
        checksum=checksum,
        memory_size=len(payload),
        disk_size=len(stored),
        payload=bytes(stored),
    )


def _build_deleted_range_infos(source: PACPackSource, root_hash_id: int) -> list[BuiltPACRangeInfo]:
    range_types = range_types_by_index(source)
    range_infos: list[BuiltPACRangeInfo] = []
    for index, range_meta in enumerate(source.root_ranges_metadata):
        original_size = _require_int(range_meta, "Size", source.root_metadata_path)
        alignment = _require_int(range_meta, "Alignment", source.root_metadata_path)
        range_infos.append(
            BuiltPACRangeInfo(
                root_hash_id=root_hash_id,
                root_name=source.root_dir.name,
                index=index,
                memory_index=index,
                memory_type=range_types[index],
                alignment=alignment,
                original_size=original_size,
                current_size=original_size,
            )
        )
    return range_infos


def _compute_output_size_with_tail_padding(source: PACArchiveSource, data_end: int) -> tuple[int, int, bytes | None]:
    tail_padding = _tail_padding_bytes_from_metadata(source, data_end)
    if tail_padding is not None:
        return data_end + len(tail_padding), len(tail_padding), tail_padding

    output_size = _align_up(data_end, PAC_DATA_ALIGNMENT)
    return output_size, output_size - data_end, None


def _apply_tail_padding_bytes(pac_bytes: bytearray, info: BuiltPACInfo) -> None:
    if info.tail_padding_size <= 0:
        return

    if info.tail_padding_bytes is None:
        return
    if len(info.tail_padding_bytes) != info.tail_padding_size:
        raise ValueError("Archive tail padding size changed while packing.")
    pac_bytes[info.data_end:info.output_size] = info.tail_padding_bytes


def _apply_padding_regions(pac_bytes: bytearray, source: PACArchiveSource, built_roots: list[_BuiltRoot]) -> None:
    regions = _padding_regions_from_metadata(source)
    if not regions:
        return

    current_gaps = _current_padding_regions(source, built_roots, len(pac_bytes))
    for original_start, size, kind, padding in regions:
        current_start = current_gaps.get((original_start, kind))
        if current_start is None:
            continue
        current_end = current_start + size
        if current_start < 0 or current_end > len(pac_bytes):
            continue
        pac_bytes[current_start:current_end] = padding


def _padding_regions_from_metadata(source: PACArchiveSource) -> list[tuple[int, int, str, bytes]]:
    if source.archive_metadata is None:
        return []

    archive = source.archive_metadata.get("Archive")
    if not isinstance(archive, dict):
        return []

    raw_regions = archive.get("PaddingRegions")
    if not isinstance(raw_regions, list):
        return []

    regions: list[tuple[int, int, str, bytes]] = []
    metadata_path = source.source_dir / PAC_ARCHIVE_METADATA_FILE_NAME
    for raw_region in raw_regions:
        if not isinstance(raw_region, dict):
            continue
        start = raw_region.get("Start")
        size = raw_region.get("Size")
        kind = raw_region.get("Kind")
        hex_text = raw_region.get("Hex")
        if not isinstance(start, int) or not isinstance(size, int) or size <= 0:
            continue
        if not isinstance(kind, str):
            kind = "DataGap"
        if not isinstance(hex_text, str):
            continue
        try:
            padding = bytes.fromhex(hex_text)
        except ValueError as exc:
            raise ValueError(f"{metadata_path}: padding region at {start} is not valid hexadecimal.") from exc
        if len(padding) != size:
            raise ValueError(f"{metadata_path}: padding region at {start} has Size {size}, but Hex is {len(padding)} bytes.")
        regions.append((start, size, kind, padding))
    return regions


def _current_padding_regions(
    source: PACArchiveSource,
    built_roots: list[_BuiltRoot],
    output_size: int,
) -> dict[tuple[int, str], int]:
    current_regions: dict[tuple[int, str], int] = {}
    original_cursor = _source_data_section_start(source)
    current_cursor = _DPL_HEADER_STRUCT.size + sum(
        _FHM_HEADER_STRUCT.size + len(built_root.info.ranges) * _PAC_MEMORY_RANGE_STRUCT.size
        for built_root in built_roots
    )

    for built_root in built_roots:
        source_root = built_root.source
        root_info = built_root.info
        if root_info.is_deleted:
            continue

        original_offset = _require_int(
            source_root.root_header_metadata,
            "DataOffset",
            source_root.root_metadata_path,
        )
        original_disk_size = _require_int(
            source_root.root_header_metadata,
            "DiskSize",
            source_root.root_metadata_path,
        )

        original_gap_size = max(0, original_offset - original_cursor)
        current_gap_size = max(0, root_info.data_offset - current_cursor)
        if original_gap_size > 0 and current_gap_size >= original_gap_size:
            current_regions[(original_cursor, "DataGap")] = current_cursor

        original_cursor = max(original_cursor, original_offset + original_disk_size)
        current_cursor = max(current_cursor, root_info.data_offset + root_info.disk_size)

    original_tail_size = _original_tail_size(source, original_cursor)
    current_tail_size = max(0, output_size - current_cursor)
    if original_tail_size > 0 and current_tail_size >= original_tail_size and original_cursor == current_cursor:
        current_regions[(original_cursor, "Tail")] = current_cursor

    return current_regions


def _source_data_section_start(source: PACArchiveSource) -> int:
    directory_size = sum(
        _FHM_HEADER_STRUCT.size + len(root.root_ranges_metadata) * _PAC_MEMORY_RANGE_STRUCT.size
        for root in source.roots
    )
    return _DPL_HEADER_STRUCT.size + directory_size


def _original_tail_size(source: PACArchiveSource, original_data_end: int) -> int:
    if source.archive_metadata is None:
        return 0
    archive = source.archive_metadata.get("Archive")
    if not isinstance(archive, dict):
        return 0
    file_size = archive.get("FileSize")
    if not isinstance(file_size, int):
        return 0
    return max(0, file_size - original_data_end)


def _infer_orphan_range_memory_types(source: PACPackSource) -> list[int]:
    header_meta = source.root_header_metadata
    header_sizes = {
        0: _optional_int(header_meta.get("CPUMemorySize"), "CPUMemorySize", source.root_metadata_path),
        1: _optional_int(header_meta.get("GPUMemorySize"), "GPUMemorySize", source.root_metadata_path),
        2: _optional_int(header_meta.get("SharedMemorySize"), "SharedMemorySize", source.root_metadata_path),
    }

    types: list[int] = []
    used_counts = {0: 0, 1: 0, 2: 0}
    for range_meta in source.root_ranges_metadata:
        size = _require_int(range_meta, "Size", source.root_metadata_path)
        alignment = _require_int(range_meta, "Alignment", source.root_metadata_path)
        target_value = max(size - alignment, 0)
        matched_type: int | None = None
        for memory_type in (0, 1, 2):
            if used_counts[memory_type] > 0:
                continue
            if header_sizes[memory_type] == target_value:
                matched_type = memory_type
                break
        if matched_type is None:
            for memory_type in (0, 1, 2):
                if header_sizes[memory_type] > 0 and used_counts[memory_type] == 0:
                    matched_type = memory_type
                    break
        if matched_type is None:
            matched_type = 0
        used_counts[matched_type] += 1
        types.append(matched_type)
    return types


def range_types_by_index(source: PACPackSource) -> dict[int, int]:
    explicit_types: dict[int, int] = {}
    for index, range_meta in enumerate(source.root_ranges_metadata):
        memory_type = range_meta.get("MemoryType")
        if isinstance(memory_type, int):
            explicit_types[index] = memory_type

    if len(explicit_types) == len(source.root_ranges_metadata):
        return explicit_types

    inferred_types = _infer_orphan_range_memory_types(source)
    return dict(enumerate(inferred_types)) | explicit_types


def _build_layout(
    root_container: PACContainerSource,
    *,
    include_payload_bytes: bool = True,
) -> _BuildLayout:
    metadata_size = _compute_metadata_size(root_container)
    _assign_metadata_offsets(root_container, 0)
    current_segment_order, current_segment_totals = _collect_segment_layout(root_container, use_current_sizes=True)
    _assign_payload_offsets(root_container, metadata_size)
    total_payload_size = sum(current_segment_totals.values())
    root_blob = None
    if include_payload_bytes:
        root_blob = _serialize_root_blob(root_container, metadata_size + total_payload_size)
    return _BuildLayout(
        metadata_size=metadata_size,
        total_payload_size=total_payload_size,
        root_blob=root_blob,
        current_segment_order=current_segment_order,
        current_segment_totals=current_segment_totals,
        compressed_blocks=[],
    )


def _compute_metadata_size(container: PACContainerSource) -> int:
    size = 4 + len(container.entries) * _FHM_ITEM_HEADER_STRUCT.size
    for entry in container.entries:
        if entry.is_normal:
            size += _FHM_ITEM_DATA_HEADER_STRUCT.size
            continue
        child_container = entry.child_container
        if child_container is None:
            raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
        size += _compute_metadata_size(child_container)
    container.metadata_size = size
    return size


def _assign_metadata_offsets(container: PACContainerSource, absolute_offset: int) -> None:
    container.absolute_offset = absolute_offset
    cursor = absolute_offset + 4 + len(container.entries) * _FHM_ITEM_HEADER_STRUCT.size
    for entry in container.entries:
        entry.item_offset_relative = cursor - absolute_offset
        if entry.is_normal:
            entry.data_header_offset_absolute = cursor
            cursor += _FHM_ITEM_DATA_HEADER_STRUCT.size
            continue

        child_container = entry.child_container
        if child_container is None:
            raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
        _assign_metadata_offsets(child_container, cursor)
        cursor += child_container.metadata_size


def _assign_payload_offsets(container: PACContainerSource, start_offset: int) -> int:
    cursor = start_offset
    for entry in container.entries:
        if entry.is_normal:
            entry.payload_offset_absolute = cursor
            if entry.current_size is None:
                raise ValueError(f"File size metadata is missing for {entry.relative_path}.")
            cursor += entry.current_size
            continue

        child_container = entry.child_container
        if child_container is None:
            raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
        cursor = _assign_payload_offsets(child_container, cursor)
    return cursor


def _serialize_root_blob(root_container: PACContainerSource, total_size: int) -> bytes:
    buffer = bytearray(total_size)
    _serialize_container(buffer, root_container)
    _write_payloads(buffer, root_container)
    return bytes(buffer)


def _serialize_container(buffer: bytearray, container: PACContainerSource) -> None:
    struct.pack_into(">i", buffer, container.absolute_offset, len(container.entries))

    for entry in container.entries:
        item_header_offset = container.absolute_offset + 4 + entry.index * _FHM_ITEM_HEADER_STRUCT.size
        _FHM_ITEM_HEADER_STRUCT.pack_into(buffer, item_header_offset, entry.item_type, entry.item_offset_relative)

        if entry.is_normal:
            if entry.data_header_offset_absolute is None or entry.payload_offset_absolute is None:
                raise ValueError(f"Normal item offsets are incomplete for {entry.relative_path}.")
            if entry.current_size is None or entry.memory_index is None or entry.memory_type is None or entry.alignment is None:
                raise ValueError(f"Normal item metadata is incomplete for {entry.relative_path}.")
            _FHM_ITEM_DATA_HEADER_STRUCT.pack_into(
                buffer,
                entry.data_header_offset_absolute,
                entry.memory_index,
                entry.memory_type,
                entry.alignment,
                entry.payload_offset_absolute,
                entry.current_size,
            )
            continue

        child_container = entry.child_container
        if child_container is None:
            raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
        _serialize_container(buffer, child_container)


def _write_payloads(buffer: bytearray, container: PACContainerSource) -> None:
    for entry in container.entries:
        if entry.is_normal:
            if entry.file_path is None or entry.payload_offset_absolute is None or entry.current_size is None:
                raise ValueError(f"Normal item payload is incomplete for {entry.relative_path}.")
            payload = entry.file_path.read_bytes()
            if len(payload) != entry.current_size:
                raise ValueError(
                    f"File size changed while packing {entry.relative_path}. Expected {entry.current_size}, found {len(payload)}."
                )
            buffer[entry.payload_offset_absolute:entry.payload_offset_absolute + len(payload)] = payload
            continue

        child_container = entry.child_container
        if child_container is None:
            raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
        _write_payloads(buffer, child_container)


def _container_entries(path: Path | None) -> dict[str, Path]:
    if path is None or not path.is_dir():
        return {}
    entries = {}
    for child in path.iterdir():
        if child.name.endswith(".metadata.json"):
            continue
        if child.is_symlink():
            raise ValueError(f"Symbolic links are not supported inside PAC packer source trees: {child}")
        key = _entry_metadata_path(child).name.casefold()
        if key in entries:
            raise ValueError(f"Multiple FHM items in {path} use the sidecar {key}.")
        entries[key] = child
    return entries


def _scan_container(
    path: Path, root: Path, ranges: list[dict[str, object]], atlas_metadata: dict[Path, dict[str, object]],
    reference: Path | None = None,
) -> PACContainerSource:
    relative_path = path.relative_to(root).as_posix() if path != root else ""
    entries: list[PACEntrySource] = []
    originals = _container_entries(reference)
    local_directory_exists = path.is_dir()
    children = originals | _container_entries(path if local_directory_exists else None)

    def locate(file: Path) -> Path:
        if reference is not None and (not local_directory_exists or not file.exists()):
            return reference / file.relative_to(path)
        return file

    font = path / "0.uifont"
    if any(child.name == font.name and child.is_file() for child in children.values()):
        atlas_metadata.update(plan_atlas_metadata(font, path, ranges, locate=locate))

    for key, child in sorted(children.items()):
        logical_path = path / child.name
        metadata_path = path / _entry_metadata_path(child).name
        metadata = atlas_metadata.get(metadata_path)
        if metadata is None:
            metadata_path = locate(metadata_path)
            if not metadata_path.is_file():
                raise FileNotFoundError(f"Metadata sidecar is missing for {logical_path}. Expected {metadata_path}.")
            metadata = _read_json(metadata_path)
        header_meta = _require_mapping(metadata, "FHMItemHeader", metadata_path)
        item_index = _require_int(header_meta, "Index", metadata_path)
        item_type = _require_int(header_meta, "ItemType", metadata_path)
        child_relative = logical_path.relative_to(root).as_posix()

        if child.is_file():
            if item_type != _FHM_ITEM_TYPE_NORMAL:
                raise ValueError(f"{metadata_path.name} describes item type {item_type}, but {child.name} is a file.")
            data_meta = _require_mapping(metadata, "FHMItemDataHeader", metadata_path)
            entries.append(
                PACEntrySource(
                    index=item_index,
                    display_name=child.name,
                    relative_path=child_relative,
                    item_type=item_type,
                    file_path=child,
                    original_size=_require_int(data_meta, "Size", metadata_path),
                    current_size=child.stat().st_size,
                    memory_index=_require_int(data_meta, "MemoryIndex", metadata_path),
                    memory_type=_require_int(data_meta, "MemoryType", metadata_path),
                    alignment=_require_int(data_meta, "Alignment", metadata_path),
                )
            )
            continue

        if child.is_dir():
            if item_type != _FHM_ITEM_TYPE_CHILD:
                raise ValueError(f"{metadata_path.name} describes item type {item_type}, but {child.name} is a directory.")
            original = originals.get(key)
            entries.append(
                PACEntrySource(
                    index=item_index,
                    display_name=child.name,
                    relative_path=child_relative,
                    item_type=item_type,
                    child_container=_scan_container(
                        logical_path, root, ranges, atlas_metadata, original if original and original.is_dir() else None,
                    ),
                )
            )
            continue

        raise ValueError(f"Unsupported filesystem entry in PAC packer source tree: {child}")

    entries.sort(key=lambda entry: entry.index)
    for expected_index, entry in enumerate(entries):
        if entry.index != expected_index:
            raise ValueError(
                f"Container {relative_path or '/'} has non-contiguous item indices. Expected {expected_index}, found {entry.index}."
            )

    return PACContainerSource(
        path=path,
        display_name=path.name,
        relative_path=relative_path,
        entries=entries,
    )


def _validate_packed_pac(path: Path, built_roots: list[_BuiltRoot]) -> None:
    parsed = parse_pac_file(path)
    if len(parsed.fhm_headers) != len(built_roots):
        raise ValueError(
            f"Packed PAC validation failed: expected {len(built_roots)} root FHM entries, found {len(parsed.fhm_headers)}."
        )

    for index, built_root in enumerate(built_roots):
        parsed_header = parsed.fhm_headers[index]
        if parsed_header.date_raw != built_root.info.date_raw:
            raise ValueError(
                f"Packed PAC validation failed for root 0x{built_root.info.root_hash_id:08X} "
                f"(expected DateRaw {built_root.info.date_raw}, found {parsed_header.date_raw})."
            )
        if built_root.info.is_deleted:
            if not parsed_header.is_deleted:
                raise ValueError(
                    f"Packed PAC validation failed for root 0x{built_root.info.root_hash_id:08x}: deleted flag was not preserved."
                )
            continue

        if built_root.layout is None:
            raise ValueError(f"Packed PAC validation failed for root 0x{built_root.info.root_hash_id:08x}: missing layout.")

        decoded_blob = read_fhm_blob(parsed, parsed_header)
        if decoded_blob != built_root.layout.root_blob:
            raise ValueError(
                f"Packed PAC validation failed for root 0x{built_root.info.root_hash_id:08x}: "
                "decoded FHM does not match the packed source."
            )
        parse_fhm_container(decoded_blob, 0)


def _collect_segment_layout(
    container: PACContainerSource,
    *,
    use_current_sizes: bool,
) -> tuple[list[MemorySegmentKey], dict[MemorySegmentKey, int]]:
    order: list[MemorySegmentKey] = []
    totals: dict[MemorySegmentKey, int] = {}
    seen: set[MemorySegmentKey] = set()
    _collect_segment_layout_into(container, use_current_sizes, order, totals, seen)
    return order, totals


def _collect_segment_layout_into(
    container: PACContainerSource,
    use_current_sizes: bool,
    order: list[MemorySegmentKey],
    totals: dict[MemorySegmentKey, int],
    seen: set[MemorySegmentKey],
) -> None:
    for entry in container.entries:
        if entry.is_normal:
            key = entry.segment_key
            if key is None:
                raise ValueError(f"Normal item metadata is incomplete for {entry.relative_path}.")
            if key not in seen:
                seen.add(key)
                order.append(key)
            size = entry.current_size if use_current_sizes else entry.original_size
            if size is None:
                raise ValueError(f"File size metadata is incomplete for {entry.relative_path}.")
            totals[key] = totals.get(key, 0) + size
            continue

        child_container = entry.child_container
        if child_container is None:
            raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
        _collect_segment_layout_into(child_container, use_current_sizes, order, totals, seen)


def _aggregate_by_memory_type(segment_totals: dict[MemorySegmentKey, int]) -> dict[int, int]:
    totals: dict[int, int] = {}
    for key, size in segment_totals.items():
        totals[key.memory_type] = totals.get(key.memory_type, 0) + size
    return totals


def _count_segment_items(container: PACContainerSource) -> dict[MemorySegmentKey, int]:
    counts: dict[MemorySegmentKey, int] = {}
    _count_segment_items_into(container, counts)
    return counts


def _count_segment_items_into(container: PACContainerSource, counts: dict[MemorySegmentKey, int]) -> None:
    for entry in container.entries:
        if entry.is_normal:
            key = entry.segment_key
            if key is None:
                raise ValueError(f"Normal item metadata is incomplete for {entry.relative_path}.")
            counts[key] = counts.get(key, 0) + 1
            continue

        child_container = entry.child_container
        if child_container is None:
            raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
        _count_segment_items_into(child_container, counts)


def _collect_range_payload_totals(
    container: PACContainerSource,
    range_types: dict[int, int],
    *,
    use_current_sizes: bool,
) -> dict[int, int]:
    totals: dict[int, int] = {}
    _collect_range_payload_totals_into(container, range_types, use_current_sizes, totals)
    return totals


def _collect_range_payload_totals_into(
    container: PACContainerSource,
    range_types: dict[int, int],
    use_current_sizes: bool,
    totals: dict[int, int],
) -> None:
    for entry in container.entries:
        if entry.is_normal:
            if entry.memory_index is None or entry.memory_type is None:
                raise ValueError(f"Normal item metadata is incomplete for {entry.relative_path}.")
            size = entry.current_size if use_current_sizes else entry.original_size
            if size is None:
                raise ValueError(f"File size metadata is incomplete for {entry.relative_path}.")
            if size <= 0:
                continue
            expected_type = range_types.get(entry.memory_index)
            if expected_type is None or entry.memory_type != expected_type:
                continue
            totals[entry.memory_index] = totals.get(entry.memory_index, 0) + size
            continue

        child_container = entry.child_container
        if child_container is None:
            raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
        _collect_range_payload_totals_into(child_container, range_types, use_current_sizes, totals)


def _count_range_items(
    container: PACContainerSource,
    range_types: dict[int, int],
    *,
    use_current_sizes: bool,
) -> dict[int, int]:
    counts: dict[int, int] = {}
    _count_range_items_into(container, range_types, use_current_sizes, counts)
    return counts


def _count_range_items_into(
    container: PACContainerSource,
    range_types: dict[int, int],
    use_current_sizes: bool,
    counts: dict[int, int],
) -> None:
    for entry in container.entries:
        if entry.is_normal:
            if entry.memory_index is None or entry.memory_type is None:
                raise ValueError(f"Normal item metadata is incomplete for {entry.relative_path}.")
            size = entry.current_size if use_current_sizes else entry.original_size
            if size is None:
                raise ValueError(f"File size metadata is incomplete for {entry.relative_path}.")
            if size <= 0:
                continue
            expected_type = range_types.get(entry.memory_index)
            if expected_type is None or entry.memory_type != expected_type:
                continue
            counts[entry.memory_index] = counts.get(entry.memory_index, 0) + 1
            continue

        child_container = entry.child_container
        if child_container is None:
            raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
        _count_range_items_into(child_container, range_types, use_current_sizes, counts)


def _count_source_nodes(container: PACContainerSource) -> tuple[int, int]:
    file_count = 0
    container_count = 1
    for entry in container.entries:
        if entry.is_normal:
            file_count += 1
            continue

        child_container = entry.child_container
        if child_container is None:
            raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
        child_files, child_containers = _count_source_nodes(child_container)
        file_count += child_files
        container_count += child_containers
    return file_count, container_count


def _collect_pack_warnings(root_name: str, container: PACContainerSource) -> list[PACPackWarning]:
    warnings: list[PACPackWarning] = []
    _collect_pack_warnings_into(root_name, container, warnings)
    return warnings


def _collect_missing_range_warnings(
    root_name: str,
    container: PACContainerSource,
    defined_range_count: int,
) -> list[PACPackWarning]:
    missing_entries = _collect_missing_range_entries(container, defined_range_count)
    if not missing_entries:
        return []

    missing_indices = sorted({entry.memory_index for entry in missing_entries if entry.memory_index is not None})
    warnings = [
        PACPackWarning(
            code="missing_memory_range_root",
            root_name=root_name,
            relative_path="/",
            message=(
                f"{root_name}: root metadata only defines {defined_range_count} FHMMemoryRange record(s), "
                f"but the source tree references out-of-range MemoryIndex value(s): "
                f"{', '.join(str(index) for index in missing_indices)}. "
                "No extra root FHMMemoryRange[] records will be written for them."
            ),
        )
    ]
    for entry in missing_entries:
        if entry.memory_index is None or entry.memory_type is None:
            continue
        warnings.append(
            PACPackWarning(
                code="missing_memory_range_file",
                root_name=root_name,
                relative_path=entry.relative_path,
                message=(
                    f"{root_name}/{entry.relative_path} uses MemoryIndex {entry.memory_index} / "
                    f"MemoryType {entry.memory_type}, but the root metadata only defines "
                    f"{defined_range_count} FHMMemoryRange record(s)."
                ),
            )
        )
    return warnings


def _collect_missing_range_entries(
    container: PACContainerSource,
    defined_range_count: int,
) -> list[PACEntrySource]:
    missing: list[PACEntrySource] = []
    for entry in container.entries:
        if entry.is_normal:
            if entry.memory_index is None:
                raise ValueError(f"Normal item metadata is incomplete for {entry.relative_path}.")
            if entry.current_size is None:
                raise ValueError(f"File size metadata is incomplete for {entry.relative_path}.")
            if entry.current_size > 0 and entry.memory_index >= defined_range_count:
                missing.append(entry)
            continue

        child_container = entry.child_container
        if child_container is None:
            continue
        missing.extend(_collect_missing_range_entries(child_container, defined_range_count))
    return missing


def _collect_pack_warnings_into(
    root_name: str,
    container: PACContainerSource,
    warnings: list[PACPackWarning],
) -> None:
    fastload_children: list[tuple[PACContainerSource, tuple[int, int, int, int]]] = []

    for entry in container.entries:
        if not entry.is_child:
            continue

        child_container = entry.child_container
        if child_container is None:
            continue

        signature = _get_fastload_nut_signature(child_container)
        if signature is not None:
            fastload_children.append((child_container, signature))

        _collect_pack_warnings_into(root_name, child_container, warnings)

    for child_container, signature in fastload_children:
        header_original, payload_original, header_current, payload_current = signature
        if header_original == header_current and payload_original == payload_current:
            continue

        warnings.append(
            PACPackWarning(
                code="fastload_nut_changed",
                root_name=root_name,
                relative_path=child_container.relative_path or "/",
                message=(
                    f"{root_name}/{child_container.relative_path or '/'} looks like a fast-load NuTexture wrapper "
                    f"and changed from {header_original}+{payload_original} bytes to "
                    f"{header_current}+{payload_current} bytes."
                ),
            )
        )

    if len(fastload_children) < 2:
        return

    original_payloads = [signature[1] for _child, signature in fastload_children]
    current_payloads = [signature[3] for _child, signature in fastload_children]
    if len(set(original_payloads)) <= 1 or len(set(current_payloads)) >= len(set(original_payloads)):
        return

    warnings.append(
        PACPackWarning(
            code="fastload_nut_collapsed",
            root_name=root_name,
            relative_path=container.relative_path or "/",
            message=(
                f"{root_name}/{container.relative_path or '/'} contains fast-load NuTexture slots whose original "
                f"payload sizes were {', '.join(str(size) for size in original_payloads)}, but now become "
                f"{', '.join(str(size) for size in current_payloads)}. This often means distinct texture pages "
                "were collapsed into one replacement and may crash the game."
            ),
        )
    )


def _get_fastload_nut_signature(container: PACContainerSource) -> tuple[int, int, int, int] | None:
    if len(container.entries) != 2:
        return None

    first, second = container.entries
    if not first.is_normal or not second.is_normal:
        return None
    if not first.display_name.lower().endswith(".nut") or not second.display_name.lower().endswith(".nut"):
        return None
    if first.original_size is None or second.original_size is None:
        return None
    if first.current_size is None or second.current_size is None:
        return None
    if first.original_size > 256:
        return None

    return (
        first.original_size,
        second.original_size,
        first.current_size,
        second.current_size,
    )


def _validate_directory_path(path: Path) -> None:
    if not path.exists():
        raise FileNotFoundError(f"Directory does not exist: {path}")
    if not path.is_dir():
        raise ValueError(f"Input path is not a directory: {path}")
    if path.is_symlink():
        raise ValueError(f"Symbolic links are not supported as PAC packer roots: {path}")


def _xor_bytes_in_place(buffer: bytearray, xor_key: bytes) -> None:
    for index in range(len(buffer)):
        buffer[index] ^= xor_key[index % len(xor_key)]


def _align_up(value: int, alignment: int) -> int:
    if alignment <= 0:
        return value
    remainder = value % alignment
    if remainder == 0:
        return value
    return value + alignment - remainder


def _root_metadata_path(root_dir: Path) -> Path:
    return root_dir.parent / f"{root_dir.name}.metadata.json"


def _entry_metadata_path(entry_path: Path) -> Path:
    if entry_path.is_dir():
        return entry_path.parent / f"{entry_path.name}.metadata.json"
    return entry_path.parent / f"{entry_path.stem}.metadata.json"


def _read_json(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Failed to parse JSON from {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object in {path}.")
    return data


def _read_archive_metadata(source_dir: Path) -> dict[str, object] | None:
    metadata_path = source_dir / PAC_ARCHIVE_METADATA_FILE_NAME
    if not metadata_path.is_file():
        return None
    return _read_json(metadata_path)


def _tail_padding_bytes_from_metadata(source: PACArchiveSource, data_end: int) -> bytes | None:
    if source.archive_metadata is None:
        return None

    archive = source.archive_metadata.get("Archive")
    if not isinstance(archive, dict):
        return None

    original_data_end = archive.get("DataEnd")
    if isinstance(original_data_end, int) and data_end != original_data_end:
        return None

    tail_hex = archive.get("TailPaddingHex")
    if isinstance(tail_hex, str):
        try:
            tail_padding = bytes.fromhex(tail_hex)
        except ValueError as exc:
            raise ValueError(
                f"{source.source_dir / PAC_ARCHIVE_METADATA_FILE_NAME}: TailPaddingHex is not valid hexadecimal."
            ) from exc

        tail_size = archive.get("TailPaddingSize")
        if isinstance(tail_size, int) and tail_size != len(tail_padding):
            raise ValueError(
                f"{source.source_dir / PAC_ARCHIVE_METADATA_FILE_NAME}: TailPaddingSize does not match TailPaddingHex length."
            )
        return tail_padding

    tail_size = archive.get("TailPaddingSize")
    if isinstance(tail_size, int) and tail_size >= 0:
        return bytes(tail_size)

    return None


def _require_mapping(data: dict[str, object], key: str, path: Path) -> dict[str, object]:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"Expected {key} to be a JSON object in {path}.")
    return value


def _coerce_mapping(data: object, path: Path) -> dict[str, object]:
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object inside FHMMemoryRange[] in {path}.")
    return data


def _require_int(data: dict[str, object], key: str, path: Path) -> int:
    value = data.get(key)
    if not isinstance(value, int):
        raise ValueError(f"Expected integer field {key} in {path}.")
    return value


def _require_bool(data: dict[str, object], key: str, path: Path) -> bool:
    value = data.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"Expected boolean field {key} in {path}.")
    return value


def _optional_int(value: object, key: str, path: Path) -> int:
    if not isinstance(value, int):
        raise ValueError(f"Expected integer field {key} in {path}.")
    return value
