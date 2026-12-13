from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.pac_parser import (
    FHMHeader,
    FHMMemoryRange,
    PACFile,
    DPLCompressionHeader,
    format_dpl_compress_type,
    format_memory_type,
    list_dpl_compression_headers,
    parse_pac_file,
)


_HIGH_RISK_FIELDS = {
    "DeletedFlag",
    "GroupID",
    "MemoryRangeCount",
    "FHMTableSize",
    "MemorySize",
    "CPUMemorySize",
    "GPUMemorySize",
    "SharedMemorySize",
    "MemoryRanges",
}
_MEDIUM_RISK_FIELDS = {
    "CPUAlignment",
    "GPUAlignment",
    "SharedAlignment",
    "Seed",
    "CompressionBlockCount",
    "CompressionTypes",
}


@dataclass(slots=True)
class RootFieldDifference:
    field_name: str
    risk_level: str
    original_value: str
    repacked_value: str
    note: str = ""


@dataclass(slots=True)
class RootComparison:
    hash_id: int
    group_id_original: int | None
    group_id_repacked: int | None
    status: str
    risk_level: str
    original_header: FHMHeader | None
    repacked_header: FHMHeader | None
    differences: list[RootFieldDifference]

    @property
    def summary(self) -> str:
        if self.status == "Missing In Repacked":
            return "Original PAC contains this root, but the repacked PAC does not."
        if self.status == "Missing In Original":
            return "Repacked PAC contains a new root that was not present in the original PAC."
        if not self.differences:
            return "No compared root-header or compression-layout differences were found."
        return ", ".join(diff.field_name for diff in self.differences[:4]) + (
            "" if len(self.differences) <= 4 else f", +{len(self.differences) - 4} more"
        )


@dataclass(slots=True)
class PACComparisonResult:
    original_pac: PACFile
    repacked_pac: PACFile
    roots: list[RootComparison]

    @property
    def original_root_count(self) -> int:
        return len(self.original_pac.fhm_headers)

    @property
    def repacked_root_count(self) -> int:
        return len(self.repacked_pac.fhm_headers)

    @property
    def match_count(self) -> int:
        return sum(1 for root in self.roots if root.status == "Match")

    @property
    def changed_count(self) -> int:
        return sum(1 for root in self.roots if root.status == "Changed")

    @property
    def missing_in_repacked_count(self) -> int:
        return sum(1 for root in self.roots if root.status == "Missing In Repacked")

    @property
    def missing_in_original_count(self) -> int:
        return sum(1 for root in self.roots if root.status == "Missing In Original")

    @property
    def high_risk_count(self) -> int:
        return sum(1 for root in self.roots if root.risk_level == "High")


def compare_pac_files(
    original_path: str | Path,
    repacked_path: str | Path,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> PACComparisonResult:
    original_pac = parse_pac_file(original_path)
    repacked_pac = parse_pac_file(repacked_path)

    original_by_hash = {header.hash_id: header for header in original_pac.fhm_headers}
    repacked_by_hash = {header.hash_id: header for header in repacked_pac.fhm_headers}
    all_hashes = sorted(set(original_by_hash) | set(repacked_by_hash))

    roots: list[RootComparison] = []
    total = len(all_hashes)
    for current, hash_id in enumerate(all_hashes, start=1):
        if progress_callback is not None:
            progress_callback(current, total, f"0x{hash_id:08X}")

        original_header = original_by_hash.get(hash_id)
        repacked_header = repacked_by_hash.get(hash_id)
        if original_header is None:
            roots.append(
                RootComparison(
                    hash_id=hash_id,
                    group_id_original=None,
                    group_id_repacked=repacked_header.group_id if repacked_header is not None else None,
                    status="Missing In Original",
                    risk_level="High",
                    original_header=None,
                    repacked_header=repacked_header,
                    differences=[],
                )
            )
            continue

        if repacked_header is None:
            roots.append(
                RootComparison(
                    hash_id=hash_id,
                    group_id_original=original_header.group_id,
                    group_id_repacked=None,
                    status="Missing In Repacked",
                    risk_level="High",
                    original_header=original_header,
                    repacked_header=None,
                    differences=[],
                )
            )
            continue

        differences = _compare_matching_root(original_pac, original_header, repacked_pac, repacked_header)
        roots.append(
            RootComparison(
                hash_id=hash_id,
                group_id_original=original_header.group_id,
                group_id_repacked=repacked_header.group_id,
                status="Match" if not differences else "Changed",
                risk_level=_max_risk_level(differences),
                original_header=original_header,
                repacked_header=repacked_header,
                differences=differences,
            )
        )

    roots.sort(key=_root_sort_key)
    return PACComparisonResult(original_pac=original_pac, repacked_pac=repacked_pac, roots=roots)


def _compare_matching_root(
    original_pac: PACFile,
    original_header: FHMHeader,
    repacked_pac: PACFile,
    repacked_header: FHMHeader,
) -> list[RootFieldDifference]:
    differences: list[RootFieldDifference] = []

    _compare_scalar(differences, "GroupID", original_header.group_id, repacked_header.group_id)
    _compare_scalar(differences, "DeletedFlag", original_header.is_deleted, repacked_header.is_deleted)
    _compare_scalar(differences, "MemoryRangeCount", original_header.memory_range_count, repacked_header.memory_range_count)
    _compare_scalar(differences, "FHMTableSize", original_header.fhm_table_size, repacked_header.fhm_table_size)
    _compare_scalar(differences, "MemorySize", original_header.memory_size, repacked_header.memory_size)
    _compare_scalar(differences, "CPUMemorySize", original_header.cpu_memory_size, repacked_header.cpu_memory_size)
    _compare_scalar(differences, "GPUMemorySize", original_header.gpu_memory_size, repacked_header.gpu_memory_size)
    _compare_scalar(differences, "SharedMemorySize", original_header.shared_memory_size, repacked_header.shared_memory_size)
    _compare_scalar(differences, "CPUAlignment", original_header.cpu_alignment, repacked_header.cpu_alignment)
    _compare_scalar(differences, "GPUAlignment", original_header.gpu_alignment, repacked_header.gpu_alignment)
    _compare_scalar(differences, "SharedAlignment", original_header.shared_alignment, repacked_header.shared_alignment)
    _compare_scalar(differences, "Seed", original_header.seed, repacked_header.seed)
    _compare_scalar(differences, "TrailingByte", original_header.trailing_byte, repacked_header.trailing_byte)
    _compare_scalar(differences, "DiskSize", original_header.disk_size, repacked_header.disk_size, risk_level="Info")

    original_ranges = _format_memory_ranges(original_header.memory_ranges)
    repacked_ranges = _format_memory_ranges(repacked_header.memory_ranges)
    if original_ranges != repacked_ranges:
        differences.append(
            RootFieldDifference(
                field_name="MemoryRanges",
                risk_level="High",
                original_value=original_ranges,
                repacked_value=repacked_ranges,
            )
        )

    if not original_header.is_deleted and not repacked_header.is_deleted:
        try:
            original_blocks = list_dpl_compression_headers(original_pac, original_header)
            repacked_blocks = list_dpl_compression_headers(repacked_pac, repacked_header)
            differences.extend(_compare_compression_blocks(original_blocks, repacked_blocks))
        except Exception as exc:  # noqa: BLE001
            differences.append(
                RootFieldDifference(
                    field_name="CompressionHeaders",
                    risk_level="High",
                    original_value="Readable",
                    repacked_value=f"Compare failed: {exc}",
                )
            )

    return differences


def _compare_scalar(
    differences: list[RootFieldDifference],
    field_name: str,
    original_value: object,
    repacked_value: object,
    *,
    risk_level: str | None = None,
) -> None:
    if original_value == repacked_value:
        return
    differences.append(
        RootFieldDifference(
            field_name=field_name,
            risk_level=risk_level or _risk_for_field(field_name),
            original_value=str(original_value),
            repacked_value=str(repacked_value),
        )
    )


def _compare_compression_blocks(
    original_blocks: list[DPLCompressionHeader],
    repacked_blocks: list[DPLCompressionHeader],
) -> list[RootFieldDifference]:
    differences: list[RootFieldDifference] = []

    if len(original_blocks) != len(repacked_blocks):
        differences.append(
            RootFieldDifference(
                field_name="CompressionBlockCount",
                risk_level="Medium",
                original_value=str(len(original_blocks)),
                repacked_value=str(len(repacked_blocks)),
            )
        )

    original_types = _format_compression_types(original_blocks)
    repacked_types = _format_compression_types(repacked_blocks)
    if original_types != repacked_types:
        differences.append(
            RootFieldDifference(
                field_name="CompressionTypes",
                risk_level="Medium",
                original_value=original_types,
                repacked_value=repacked_types,
            )
        )

    original_output = sum(block.memory_size for block in original_blocks)
    repacked_output = sum(block.memory_size for block in repacked_blocks)
    if original_output != repacked_output:
        differences.append(
            RootFieldDifference(
                field_name="CompressionOutputTotal",
                risk_level="Medium",
                original_value=str(original_output),
                repacked_value=str(repacked_output),
            )
        )

    return differences


def _format_memory_ranges(memory_ranges: list[FHMMemoryRange]) -> str:
    return " | ".join(
        f"{format_memory_type(memory_range.memory_type)} size={memory_range.size} align={memory_range.alignment}"
        for memory_range in memory_ranges
    ) or "(none)"


def _format_compression_types(blocks: list[DPLCompressionHeader]) -> str:
    if not blocks:
        return "(none)"
    return ", ".join(format_dpl_compress_type(block.compress_type) for block in blocks)


def _risk_for_field(field_name: str) -> str:
    if field_name in _HIGH_RISK_FIELDS:
        return "High"
    if field_name in _MEDIUM_RISK_FIELDS:
        return "Medium"
    return "Info"


def _max_risk_level(differences: list[RootFieldDifference]) -> str:
    if any(difference.risk_level == "High" for difference in differences):
        return "High"
    if any(difference.risk_level == "Medium" for difference in differences):
        return "Medium"
    return "None"


def _root_sort_key(root: RootComparison) -> tuple[int, int, int]:
    return (
        {"High": 0, "Medium": 1, "None": 2}.get(root.risk_level, 3),
        {"Changed": 0, "Missing In Repacked": 0, "Missing In Original": 0, "Match": 1}.get(root.status, 2),
        root.hash_id,
    )
