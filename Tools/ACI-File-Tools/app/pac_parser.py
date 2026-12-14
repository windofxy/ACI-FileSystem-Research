from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from io import BufferedReader
import json
from pathlib import Path
import re
import struct
from typing import Callable
import zlib

from app.fhm_precedence import SOURCE_PRIORITIES, fhm_precedence


_DPL_HEADER_STRUCT = struct.Struct(">4sIIii")
_FHM_HEADER_STRUCT = struct.Struct(">4sII9iqiIIHBB")
_MEMORY_RANGE_STRUCT = struct.Struct(">Iii")
_DPL_COMPRESSION_HEADER_STRUCT = struct.Struct(">BBHIii")
_FHM_ITEM_HEADER_STRUCT = struct.Struct(">Ii")
_FHM_ITEM_DATA_HEADER_STRUCT = struct.Struct(">HHiii")

_FHM_ITEM_TYPE_NORMAL = 0
_FHM_ITEM_TYPE_CHILD = 1
_DPL_COMPRESS_TYPE_LZ77 = 0
_DPL_COMPRESS_TYPE_DEFLATE = 1
_DPL_COMPRESS_TYPE_NONE = 2
PAC_ARCHIVE_METADATA_FILE_NAME = "_pac_archive.metadata.json"
PAC_DATA_ALIGNMENT = 0x800

@dataclass(frozen=True, slots=True)
class ResourceTypeInfo:
    magic: bytes
    type_name: str
    extension: str

    @property
    def magic_display(self) -> str:
        return _format_resource_magic(self.magic)

    @property
    def combo_label(self) -> str:
        return f"{self.type_name} / {self.extension} / {self.magic_display}"


_RESOURCE_TYPE_INFOS = [
    ResourceTypeInfo(b"\x1bLua", "LuaBytecode", ".lua"),
    ResourceTypeInfo(b"@UTF", "CriWare", ".acb"),
    ResourceTypeInfo(b"#sys", "Script", ".txt"),
    ResourceTypeInfo(b"BCF ", "BinaryCollector", ".bcf"),
    ResourceTypeInfo(b"BFX ", "BinaryEffect", ".bfx"),
    ResourceTypeInfo(b"BDD ", "BinaryCloud", ".bdd"),
    ResourceTypeInfo(b"BSO ", "BinarySprite", ".bso"),
    ResourceTypeInfo(b"COLH", "Collision", ".coll"),
    ResourceTypeInfo(b"CPM\x00", "Credits", ".cpm"),
    ResourceTypeInfo(b"LAR ", "LAR", ".lar"),
    ResourceTypeInfo(b"MATE", "Material", ".mat"),
    ResourceTypeInfo(b"MNT\x00", "ModelNodeTree", ".mnt"),
    ResourceTypeInfo(b"MOP2", "MOP", ".mop"),
    ResourceTypeInfo(b"NFIC", "Scene", ".scene"),
    ResourceTypeInfo(b"NME ", "Effect", ".nme"),
    ResourceTypeInfo(b"PCP ", "CameraPass", ".pcp"),
    ResourceTypeInfo(b"SAVE", "Save", ".save"),
    ResourceTypeInfo(b"TWSA", "TWSA", ".tws"),
    ResourceTypeInfo(b"UI2D", "UIImage", ".ui"),
    ResourceTypeInfo(b"UITX", "UITexture", ".uitx"),
    ResourceTypeInfo(b"ACF\x00", "UIFont", ".uifont"),
    ResourceTypeInfo(b"wfdc", "WorldFileData", ".wfd"),
    ResourceTypeInfo(b"wpdc", "WorldPlaceData", ".wpd"),
    ResourceTypeInfo(b"TPS\x00", "Tips", ".tips"),
    ResourceTypeInfo(b"UIF\x00", "Objectives", ".objectives"),
    ResourceTypeInfo(b"ACH\x00", "HCA", ".hca"),
    ResourceTypeInfo(b"SKI\x00", "Skill", ".skill"),
    ResourceTypeInfo(b"SEF\x00", "Skill2", ".skill"),
    ResourceTypeInfo(b"PMM\x00", "Maneuver", ".maneuver"),
    ResourceTypeInfo(b"AFS\x00", "AFS", ".afs"),
    ResourceTypeInfo(b"FHM\x01", "FHM", ".fhm"),
    ResourceTypeInfo(b"DPL\x01", "DPL", ".pac"),
    ResourceTypeInfo(b"ACS\x00", "ACETextStyle", ".acs"),
    ResourceTypeInfo(b"ACT\x00", "ACEText", ".act"),
    ResourceTypeInfo(b"LVST", "ACETable", ".lvst"),
    ResourceTypeInfo(b"NDP3", "NuModelPS3", ".nud"),
    ResourceTypeInfo(b"NSP3", "NuShaderPS3", ".nus"),
    ResourceTypeInfo(b"NTP3", "NuTexturePS3", ".nut"),
    ResourceTypeInfo(b"GIDX", "GlobalIndex", ".gidx"),
]

_RESOURCE_TYPE_INFO_BY_MAGIC: dict[bytes, ResourceTypeInfo] = {
    info.magic: info for info in _RESOURCE_TYPE_INFOS
}


@dataclass(slots=True)
class DPLHeader:
    magic_raw: bytes
    version_raw: int
    date_raw: int
    count: int
    size: int

    @property
    def magic(self) -> str:
        return _decode_magic(self.magic_raw)

    @property
    def is_big_endian(self) -> bool:
        return bool(self.magic_raw[3])


@dataclass(slots=True)
class FHMMemoryRange:
    memory_type: int
    size: int
    alignment: int


@dataclass(slots=True)
class FHMHeader:
    index: int
    directory_offset: int
    magic_raw: bytes
    version_raw: int
    date_raw: int
    memory_range_count: int
    fhm_table_size: int
    memory_size: int
    cpu_memory_size: int
    gpu_memory_size: int
    shared_memory_size: int
    cpu_alignment: int
    gpu_alignment: int
    shared_alignment: int
    data_offset: int
    disk_size: int
    group_id: int
    hash_id: int
    seed: int
    is_deleted: bool
    trailing_byte: int
    memory_ranges: list[FHMMemoryRange]

    @property
    def magic(self) -> str:
        return _decode_magic(self.magic_raw)

    @property
    def is_big_endian(self) -> bool:
        return bool(self.magic_raw[3])


@dataclass(slots=True)
class PACFile:
    path: Path
    file_size: int
    header: DPLHeader
    fhm_headers: list[FHMHeader]
    base_offset: int = 0


@dataclass(slots=True)
class PACDirectoryEntry:
    pac_file: PACFile
    header: FHMHeader
    priority: int
    relative_path: str
    package_index: int | None = None


@dataclass(slots=True)
class TSSFile:
    path: Path
    file_size: int
    inner_offset: int
    wrapper_text: str | None
    pac_file: PACFile


@dataclass(slots=True)
class DPLCompressionHeader:
    stream_offset: int
    magic: int
    compress_type: int
    block_index: int
    checksum: int
    memory_size: int
    disk_size: int
    payload_offset: int


@dataclass(slots=True)
class FHMItemHeader:
    index: int
    item_type: int
    offset: int

    @property
    def is_normal(self) -> bool:
        return self.item_type == _FHM_ITEM_TYPE_NORMAL

    @property
    def is_child(self) -> bool:
        return self.item_type == _FHM_ITEM_TYPE_CHILD


@dataclass(slots=True)
class FHMItemDataHeader:
    memory_index: int
    memory_type: int
    alignment: int
    offset: int
    size: int


@dataclass(slots=True)
class FHMItem:
    index: int
    header: FHMItemHeader
    data_header: FHMItemDataHeader | None
    resource_type_name: str | None
    resource_extension: str
    resource_magic: str | None

    @property
    def display_name(self) -> str:
        return f"{self.index}{self.resource_extension}"


@dataclass(slots=True)
class ParsedFHMContainer:
    offset: int
    count: int
    items: list[FHMItem]


_DATA_PAC_RE = re.compile(r"DATA(\d{2,3})(?:_(\d+))?", re.IGNORECASE)


def parse_pac_file(path: str | Path) -> PACFile:
    pac_path = Path(path)
    file_size = pac_path.stat().st_size
    if file_size < _DPL_HEADER_STRUCT.size:
        raise ValueError("File is too small to contain a valid DPL header.")

    with pac_path.open("rb") as stream:
        return _parse_pac_stream(stream, pac_path, file_size)


def parse_tss_file(path: str | Path) -> TSSFile:
    tss_path = Path(path)
    raw = tss_path.read_bytes()
    if len(raw) < _DPL_HEADER_STRUCT.size:
        raise ValueError("File is too small to contain a valid TSS/DPL header.")

    inner_offset = _locate_tss_dpl_offset(raw)
    wrapper_text: str | None = None
    if inner_offset > 0:
        wrapper_bytes = raw[:inner_offset]
        wrapper_text = wrapper_bytes.decode("ascii", errors="replace")

    pac_file = _parse_pac_bytes(raw[inner_offset:], tss_path, inner_offset)
    return TSSFile(
        path=tss_path,
        file_size=len(raw),
        inner_offset=inner_offset,
        wrapper_text=wrapper_text,
        pac_file=pac_file,
    )


def parse_tss_directory(path: str | Path) -> list[TSSFile]:
    root_path = Path(path)
    if not root_path.is_dir():
        raise ValueError("TSS Explorer requires a directory path.")

    tss_files = [
        parse_tss_file(tss_path)
        for tss_path in sorted(file for file in root_path.rglob("*") if file.is_file() and file.suffix.lower() == ".tss")
    ]
    if not tss_files:
        raise ValueError("No `.tss` files were found in the selected directory.")
    return tss_files


def _pac_source(path: Path) -> tuple[int, tuple[int, int, int]] | None:
    match = _DATA_PAC_RE.fullmatch(path.stem)
    if match is None:
        return None
    number, suffix = match.groups()
    archive_id = int(number)
    part = int(suffix or 0)
    if suffix is not None and len(number) == 3:
        # DLC catalogs are visited in descending order and their PAC parts in ascending order.
        return SOURCE_PRIORITIES[4], (2, -archive_id, part)
    if 10 <= archive_id < 30 or (archive_id == 99 and part == 0):
        return None
    if 90 <= archive_id <= 94 and suffix is None:
        return SOURCE_PRIORITIES[6], (1, archive_id, part)
    return SOURCE_PRIORITIES[2], (0, archive_id, part)


def resolve_fhm_roots(registered: Iterable[PACDirectoryEntry]) -> list[PACDirectoryEntry]:
    winners: dict[int, PACDirectoryEntry] = {}
    for entry in registered:
        hash_id = entry.header.hash_id
        previous = winners.get(hash_id)
        if previous is None or fhm_precedence(entry.header.date_raw, entry.priority) >= fhm_precedence(
            previous.header.date_raw, previous.priority,
        ):
            winners[hash_id] = entry
    return sorted(winners.values(), key=lambda entry: (entry.header.group_id, entry.header.hash_id))


def parse_pac_directory_merged(path: str | Path, *, include_deleted: bool = False) -> list[PACDirectoryEntry]:
    root_path = Path(path)
    if not root_path.is_dir():
        raise ValueError("Merged PAC mode requires a directory path.")

    archives: list[tuple[tuple[int, int, int], int, Path]] = []
    for pac_path in root_path.rglob("*"):
        if pac_path.suffix.lower() != ".pac" or not pac_path.is_file():
            continue
        source = _pac_source(pac_path)
        if source is not None:
            priority, registration = source
            archives.append((registration, priority, pac_path))

    if not archives:
        raise ValueError("No mergeable DATA*.PAC files were found in the selected directory.")

    def registered():
        for _, priority, pac_path in sorted(archives, key=lambda item: (item[0], str(item[2]).casefold(), item[2])):
            pac_file = parse_pac_file(pac_path)
            relative_path = str(pac_path.relative_to(root_path))
            for header in pac_file.fhm_headers:
                yield PACDirectoryEntry(pac_file, header, priority, relative_path)

    return [entry for entry in resolve_fhm_roots(registered()) if include_deleted or not entry.header.is_deleted]


def read_fhm_blob(pac_file: PACFile, header: FHMHeader) -> bytes:
    output, _compression_headers = read_fhm_blob_with_compression_headers(pac_file, header)
    return output


def read_fhm_blob_with_compression_headers(
    pac_file: PACFile,
    header: FHMHeader,
) -> tuple[bytes, list[DPLCompressionHeader]]:
    if header.is_deleted:
        raise ValueError("Deleted FHM entries cannot be opened.")

    if header.memory_size < 0 or header.disk_size < 0:
        raise ValueError("FHM header has invalid negative sizes.")

    output = bytearray(header.memory_size)
    xor_key = get_xor_key(header.seed)
    compression_headers: list[DPLCompressionHeader] = []

    with pac_file.path.open("rb") as stream:
        stream.seek(pac_file.base_offset + header.data_offset)
        data_end = stream.tell() + header.disk_size
        output_offset = 0

        while output_offset < header.memory_size:
            if stream.tell() + _DPL_COMPRESSION_HEADER_STRUCT.size > data_end:
                raise ValueError("Unexpected end of compressed DPL stream while reading block header.")

            block_stream_offset = stream.tell()
            magic, compress_type, block_index, checksum, memory_size, disk_size = _read_struct(
                stream,
                _DPL_COMPRESSION_HEADER_STRUCT,
                "Unexpected end of compressed DPL stream while reading block header.",
            )

            if magic != ord("C"):
                raise ValueError(f"Unexpected DPL block magic 0x{magic:02X} at block index {block_index}.")
            if memory_size < 0 or disk_size < 0:
                raise ValueError(f"DPL block {block_index} has invalid negative sizes.")
            if stream.tell() + disk_size > data_end:
                raise ValueError(f"DPL block {block_index} extends beyond the declared compressed stream.")

            compression_headers.append(
                DPLCompressionHeader(
                    stream_offset=block_stream_offset,
                    magic=magic,
                    compress_type=compress_type,
                    block_index=block_index,
                    checksum=checksum,
                    memory_size=memory_size,
                    disk_size=disk_size,
                    payload_offset=stream.tell(),
                )
            )

            payload = bytearray(stream.read(disk_size))
            if len(payload) != disk_size:
                raise ValueError(f"Unexpected end of compressed DPL stream while reading block {block_index}.")

            if xor_key:
                _xor_in_place(payload, xor_key)

            decoded = _decode_dpl_block(compress_type, payload, memory_size, block_index, checksum)
            next_output_offset = output_offset + memory_size
            if next_output_offset > header.memory_size:
                raise ValueError(f"DPL block {block_index} overflows the declared output size.")

            output[output_offset:next_output_offset] = decoded
            output_offset = next_output_offset

        if output_offset != header.memory_size:
            raise ValueError("Decoded FHM size does not match the header's declared memory size.")

    return bytes(output), compression_headers


def list_dpl_compression_headers(
    pac_file: PACFile,
    header: FHMHeader,
) -> list[DPLCompressionHeader]:
    if header.is_deleted:
        raise ValueError("Deleted FHM entries cannot be opened.")

    if header.disk_size < 0:
        raise ValueError("FHM header has an invalid negative disk size.")

    compression_headers: list[DPLCompressionHeader] = []
    with pac_file.path.open("rb") as stream:
        stream.seek(header.data_offset)
        data_end = header.data_offset + header.disk_size

        while stream.tell() < data_end:
            if stream.tell() + _DPL_COMPRESSION_HEADER_STRUCT.size > data_end:
                raise ValueError("Unexpected end of compressed DPL stream while reading block header.")

            block_stream_offset = stream.tell()
            magic, compress_type, block_index, checksum, memory_size, disk_size = _read_struct(
                stream,
                _DPL_COMPRESSION_HEADER_STRUCT,
                "Unexpected end of compressed DPL stream while reading block header.",
            )

            if magic != ord("C"):
                raise ValueError(f"Unexpected DPL block magic 0x{magic:02X} at block index {block_index}.")
            if memory_size < 0 or disk_size < 0:
                raise ValueError(f"DPL block {block_index} has invalid negative sizes.")
            if stream.tell() + disk_size > data_end:
                raise ValueError(f"DPL block {block_index} extends beyond the declared compressed stream.")

            compression_headers.append(
                DPLCompressionHeader(
                    stream_offset=block_stream_offset,
                    magic=magic,
                    compress_type=compress_type,
                    block_index=block_index,
                    checksum=checksum,
                    memory_size=memory_size,
                    disk_size=disk_size,
                    payload_offset=stream.tell(),
                )
            )
            stream.seek(disk_size, 1)

    return compression_headers


def read_fhm_blob_from_buffer(pac_bytes: bytes | memoryview, header: FHMHeader) -> bytes:
    output, _compression_headers = read_fhm_blob_with_compression_headers_from_buffer(pac_bytes, header)
    return output


def read_fhm_blob_with_compression_headers_from_buffer(
    pac_bytes: bytes | memoryview,
    header: FHMHeader,
) -> tuple[bytes, list[DPLCompressionHeader]]:
    if header.is_deleted:
        raise ValueError("Deleted FHM entries cannot be opened.")

    if header.memory_size < 0 or header.disk_size < 0:
        raise ValueError("FHM header has invalid negative sizes.")

    view = memoryview(pac_bytes)
    output = bytearray(header.memory_size)
    xor_key = get_xor_key(header.seed)
    compression_headers: list[DPLCompressionHeader] = []

    cursor = header.data_offset
    data_end = header.data_offset + header.disk_size
    output_offset = 0

    while output_offset < header.memory_size:
        if cursor + _DPL_COMPRESSION_HEADER_STRUCT.size > data_end:
            raise ValueError("Unexpected end of compressed DPL stream while reading block header.")

        block_stream_offset = cursor
        magic, compress_type, block_index, checksum, memory_size, disk_size = _read_struct_from_buffer(
            view,
            _DPL_COMPRESSION_HEADER_STRUCT,
            cursor,
            "Unexpected end of compressed DPL stream while reading block header.",
        )
        cursor += _DPL_COMPRESSION_HEADER_STRUCT.size

        if magic != ord("C"):
            raise ValueError(f"Unexpected DPL block magic 0x{magic:02X} at block index {block_index}.")
        if memory_size < 0 or disk_size < 0:
            raise ValueError(f"DPL block {block_index} has invalid negative sizes.")
        if cursor + disk_size > data_end:
            raise ValueError(f"DPL block {block_index} extends beyond the declared compressed stream.")

        compression_headers.append(
            DPLCompressionHeader(
                stream_offset=block_stream_offset,
                magic=magic,
                compress_type=compress_type,
                block_index=block_index,
                checksum=checksum,
                memory_size=memory_size,
                disk_size=disk_size,
                payload_offset=cursor,
            )
        )

        payload = bytearray(view[cursor:cursor + disk_size])
        cursor += disk_size

        if xor_key:
            _xor_in_place(payload, xor_key)

        decoded = _decode_dpl_block(compress_type, payload, memory_size, block_index, checksum)
        next_output_offset = output_offset + memory_size
        if next_output_offset > header.memory_size:
            raise ValueError(f"DPL block {block_index} overflows the declared output size.")

        output[output_offset:next_output_offset] = decoded
        output_offset = next_output_offset

    if output_offset != header.memory_size:
        raise ValueError("Decoded FHM size does not match the header's declared memory size.")

    return bytes(output), compression_headers


def list_dpl_compression_headers_from_buffer(
    pac_bytes: bytes | memoryview,
    header: FHMHeader,
) -> list[DPLCompressionHeader]:
    if header.is_deleted:
        raise ValueError("Deleted FHM entries cannot be opened.")

    if header.disk_size < 0:
        raise ValueError("FHM header has an invalid negative disk size.")

    view = memoryview(pac_bytes)
    compression_headers: list[DPLCompressionHeader] = []
    cursor = header.data_offset
    data_end = header.data_offset + header.disk_size

    while cursor < data_end:
        if cursor + _DPL_COMPRESSION_HEADER_STRUCT.size > data_end:
            raise ValueError("Unexpected end of compressed DPL stream while reading block header.")

        block_stream_offset = cursor
        magic, compress_type, block_index, checksum, memory_size, disk_size = _read_struct_from_buffer(
            view,
            _DPL_COMPRESSION_HEADER_STRUCT,
            cursor,
            "Unexpected end of compressed DPL stream while reading block header.",
        )
        cursor += _DPL_COMPRESSION_HEADER_STRUCT.size

        if magic != ord("C"):
            raise ValueError(f"Unexpected DPL block magic 0x{magic:02X} at block index {block_index}.")
        if memory_size < 0 or disk_size < 0:
            raise ValueError(f"DPL block {block_index} has invalid negative sizes.")
        if cursor + disk_size > data_end:
            raise ValueError(f"DPL block {block_index} extends beyond the declared compressed stream.")

        compression_headers.append(
            DPLCompressionHeader(
                stream_offset=block_stream_offset,
                magic=magic,
                compress_type=compress_type,
                block_index=block_index,
                checksum=checksum,
                memory_size=memory_size,
                disk_size=disk_size,
                payload_offset=cursor,
            )
        )
        cursor += disk_size

    return compression_headers


def _parse_pac_stream(stream: BufferedReader, pac_path: Path, file_size: int) -> PACFile:
    magic_raw, version_raw, date_raw, count, size = _read_struct(
        stream,
        _DPL_HEADER_STRUCT,
        "Unexpected end of file while reading DPL header.",
    )
    if magic_raw[:3] != b"DPL":
        raise ValueError("File does not begin with DPL magic.")
    if count < 0:
        raise ValueError("DPL count field is negative.")

    remaining_after_header = file_size - stream.tell()
    max_possible_entries = remaining_after_header // _FHM_HEADER_STRUCT.size
    if count > max_possible_entries:
        raise ValueError(
            f"DPL count field is implausibly large for this file: {count} entries cannot fit in {file_size} bytes."
        )

    header = DPLHeader(magic_raw, version_raw, date_raw, count, size)
    fhm_headers: list[FHMHeader] = []

    for index in range(count):
        entry_offset = stream.tell()
        (
            fhm_magic_raw,
            fhm_version_raw,
            fhm_date_raw,
            memory_range_count,
            fhm_table_size,
            memory_size,
            cpu_memory_size,
            gpu_memory_size,
            shared_memory_size,
            cpu_alignment,
            gpu_alignment,
            shared_alignment,
            data_offset,
            disk_size,
            group_id,
            hash_id,
            seed,
            is_deleted,
            trailing_byte,
        ) = _read_struct(
            stream,
            _FHM_HEADER_STRUCT,
            f"Unexpected end of file while reading FHM header {index}.",
        )

        if memory_range_count < 0:
            raise ValueError(f"FHM header {index} has a negative memory range count.")

        remaining_before_ranges = file_size - stream.tell()
        max_possible_ranges = remaining_before_ranges // _MEMORY_RANGE_STRUCT.size
        if memory_range_count > max_possible_ranges:
            raise ValueError(
                f"FHM header {index} requests {memory_range_count} memory ranges, which cannot fit in the file."
            )

        memory_ranges: list[FHMMemoryRange] = []
        for range_index in range(memory_range_count):
            memory_type, range_size, alignment = _read_struct(
                stream,
                _MEMORY_RANGE_STRUCT,
                f"Unexpected end of file while reading memory range {range_index} of FHM header {index}.",
            )
            memory_ranges.append(FHMMemoryRange(memory_type, range_size, alignment))

        fhm_headers.append(
            FHMHeader(
                index=index,
                directory_offset=entry_offset,
                magic_raw=fhm_magic_raw,
                version_raw=fhm_version_raw,
                date_raw=fhm_date_raw,
                memory_range_count=memory_range_count,
                fhm_table_size=fhm_table_size,
                memory_size=memory_size,
                cpu_memory_size=cpu_memory_size,
                gpu_memory_size=gpu_memory_size,
                shared_memory_size=shared_memory_size,
                cpu_alignment=cpu_alignment,
                gpu_alignment=gpu_alignment,
                shared_alignment=shared_alignment,
                data_offset=data_offset,
                disk_size=disk_size,
                group_id=group_id,
                hash_id=hash_id,
                seed=seed,
                is_deleted=bool(is_deleted),
                trailing_byte=trailing_byte,
                memory_ranges=memory_ranges,
            )
        )

    return PACFile(pac_path, file_size, header, fhm_headers)


def _parse_pac_bytes(raw: bytes, pac_path: Path, base_offset: int = 0) -> PACFile:
    file_size = len(raw)
    view = memoryview(raw)
    if file_size < _DPL_HEADER_STRUCT.size:
        raise ValueError("File is too small to contain a valid DPL header.")

    magic_raw, version_raw, date_raw, count, size = _read_struct_from_buffer(
        view,
        _DPL_HEADER_STRUCT,
        0,
        "Unexpected end of buffer while reading DPL header.",
    )
    if magic_raw[:3] != b"DPL":
        raise ValueError("File does not begin with DPL magic.")
    if count < 0:
        raise ValueError("DPL count field is negative.")

    remaining_after_header = file_size - _DPL_HEADER_STRUCT.size
    max_possible_entries = remaining_after_header // _FHM_HEADER_STRUCT.size
    if count > max_possible_entries:
        raise ValueError(
            f"DPL count field is implausibly large for this file: {count} entries cannot fit in {file_size} bytes."
        )

    header = DPLHeader(magic_raw, version_raw, date_raw, count, size)
    cursor = _DPL_HEADER_STRUCT.size
    fhm_headers: list[FHMHeader] = []

    for index in range(count):
        entry_offset = cursor
        (
            fhm_magic_raw,
            fhm_version_raw,
            fhm_date_raw,
            memory_range_count,
            fhm_table_size,
            memory_size,
            cpu_memory_size,
            gpu_memory_size,
            shared_memory_size,
            cpu_alignment,
            gpu_alignment,
            shared_alignment,
            data_offset,
            disk_size,
            group_id,
            hash_id,
            seed,
            is_deleted,
            trailing_byte,
        ) = _read_struct_from_buffer(
            view,
            _FHM_HEADER_STRUCT,
            cursor,
            f"Unexpected end of buffer while reading FHM header {index}.",
        )
        cursor += _FHM_HEADER_STRUCT.size

        if memory_range_count < 0:
            raise ValueError(f"FHM header {index} has a negative memory range count.")

        remaining_before_ranges = file_size - cursor
        max_possible_ranges = remaining_before_ranges // _MEMORY_RANGE_STRUCT.size
        if memory_range_count > max_possible_ranges:
            raise ValueError(
                f"FHM header {index} requests {memory_range_count} memory ranges, which cannot fit in the file."
            )

        memory_ranges: list[FHMMemoryRange] = []
        for range_index in range(memory_range_count):
            memory_type, range_size, alignment = _read_struct_from_buffer(
                view,
                _MEMORY_RANGE_STRUCT,
                cursor,
                f"Unexpected end of buffer while reading memory range {range_index} of FHM header {index}.",
            )
            cursor += _MEMORY_RANGE_STRUCT.size
            memory_ranges.append(FHMMemoryRange(memory_type, range_size, alignment))

        fhm_headers.append(
            FHMHeader(
                index=index,
                directory_offset=base_offset + entry_offset,
                magic_raw=fhm_magic_raw,
                version_raw=fhm_version_raw,
                date_raw=fhm_date_raw,
                memory_range_count=memory_range_count,
                fhm_table_size=fhm_table_size,
                memory_size=memory_size,
                cpu_memory_size=cpu_memory_size,
                gpu_memory_size=gpu_memory_size,
                shared_memory_size=shared_memory_size,
                cpu_alignment=cpu_alignment,
                gpu_alignment=gpu_alignment,
                shared_alignment=shared_alignment,
                data_offset=data_offset,
                disk_size=disk_size,
                group_id=group_id,
                hash_id=hash_id,
                seed=seed,
                is_deleted=bool(is_deleted),
                trailing_byte=trailing_byte,
                memory_ranges=memory_ranges,
            )
        )

    return PACFile(pac_path, file_size, header, fhm_headers, base_offset)


def _locate_tss_dpl_offset(raw: bytes) -> int:
    if raw[:3] == b"DPL":
        return 0

    marker = b"DPL"
    offset = raw.find(marker)
    if offset < 0:
        raise ValueError("TSS file does not contain an embedded DPL header.")
    return offset


def parse_fhm_container(buffer: bytes | memoryview, offset: int = 0) -> ParsedFHMContainer:
    view = memoryview(buffer)
    count = _read_be_i32_from_buffer(view, offset, "Unexpected end of buffer while reading FHM item count.")
    if count < 0:
        raise ValueError("FHM container has a negative item count.")

    items: list[FHMItem] = []
    header_base = offset + 4
    required_headers_end = header_base + count * _FHM_ITEM_HEADER_STRUCT.size
    if required_headers_end > len(view):
        raise ValueError("FHM container item header table extends beyond the available buffer.")

    for index in range(count):
        item_header_offset = header_base + index * _FHM_ITEM_HEADER_STRUCT.size
        item_type, item_offset = _read_struct_from_buffer(
            view,
            _FHM_ITEM_HEADER_STRUCT,
            item_header_offset,
            f"Unexpected end of buffer while reading FHM item header {index}.",
        )

        header = FHMItemHeader(index=index, item_type=item_type, offset=item_offset)
        data_header: FHMItemDataHeader | None = None
        resource_type_name: str | None = None
        resource_extension = ".fhm" if header.is_child else ".file"
        resource_magic: str | None = None

        if header.is_normal:
            data_header_offset = offset + header.offset
            memory_index, memory_type, alignment, data_offset, size = _read_struct_from_buffer(
                view,
                _FHM_ITEM_DATA_HEADER_STRUCT,
                data_header_offset,
                f"Unexpected end of buffer while reading data header for FHM item {index}.",
            )
            data_header = FHMItemDataHeader(
                memory_index=memory_index,
                memory_type=memory_type,
                alignment=alignment,
                offset=data_offset,
                size=size,
            )
            resource_type_name, resource_extension, resource_magic = detect_resource_type(view, data_header)
        elif not header.is_child:
            raise ValueError(f"FHM item {index} has unsupported type value {item_type}.")

        items.append(
            FHMItem(
                index=index,
                header=header,
                data_header=data_header,
                resource_type_name=resource_type_name,
                resource_extension=resource_extension,
                resource_magic=resource_magic,
            )
        )

    return ParsedFHMContainer(offset=offset, count=count, items=items)


def get_child_container(buffer: bytes | memoryview, container: ParsedFHMContainer, item_index: int) -> ParsedFHMContainer:
    if item_index < 0 or item_index >= len(container.items):
        raise ValueError("Requested child item index is out of range.")

    item = container.items[item_index]
    if not item.header.is_child:
        raise ValueError("Requested item is not a child FHM container.")

    child_offset = container.offset + item.header.offset
    return parse_fhm_container(buffer, child_offset)


def get_item_payload(buffer: bytes | memoryview, item: FHMItem) -> bytes:
    if item.data_header is None:
        raise ValueError("Requested item does not have a normal payload.")

    view = memoryview(buffer)
    start = item.data_header.offset
    end = start + item.data_header.size
    if start < 0 or end > len(view):
        raise ValueError("Requested item payload extends beyond the available buffer.")
    return bytes(view[start:end])


def get_container_blob(buffer: bytes | memoryview, container: ParsedFHMContainer) -> bytes:
    view = memoryview(buffer)
    end_offset = _get_container_end_offset(view, container)
    if container.offset < 0 or end_offset > len(view):
        raise ValueError("Requested container extends beyond the available buffer.")
    return bytes(view[container.offset:end_offset])


def export_container_as_standalone_fhm(buffer: bytes | memoryview, container: ParsedFHMContainer) -> bytes:
    entries: list[tuple[str, object]] = []
    for item in container.items:
        if item.data_header is not None:
            entries.append(("normal", (item, get_item_payload(buffer, item))))
            continue

        if item.header.is_child:
            child_container = get_child_container(buffer, container, item.index)
            entries.append(("child", export_container_as_standalone_fhm(buffer, child_container)))
            continue

        raise ValueError(f"Unsupported FHM item type value {item.header.item_type}.")

    item_count = len(entries)
    item_headers_base = 4
    cursor = item_headers_base + item_count * _FHM_ITEM_HEADER_STRUCT.size
    entry_layouts: list[tuple[int, int | None, int | None, int, int, int | None, int | None, bytes | None]] = []

    for entry_type, entry_value in entries:
        if entry_type == "normal":
            item, payload = entry_value
            if not isinstance(item, FHMItem) or not isinstance(payload, bytes):
                raise ValueError("Unexpected normal item export payload.")

            data_header_offset = _align_up(cursor, 4)
            data_header_padding = data_header_offset - cursor
            alignment = item.data_header.alignment if item.data_header is not None and item.data_header.alignment > 0 else 1
            payload_offset = _align_up(data_header_offset + _FHM_ITEM_DATA_HEADER_STRUCT.size, alignment)
            payload_padding = payload_offset - (data_header_offset + _FHM_ITEM_DATA_HEADER_STRUCT.size)
            cursor = payload_offset + len(payload)
            entry_layouts.append(
                (
                    _FHM_ITEM_TYPE_NORMAL,
                    data_header_offset,
                    payload_offset,
                    len(payload),
                    data_header_padding + payload_padding,
                    item.data_header.memory_index if item.data_header is not None else 0,
                    item.data_header.memory_type if item.data_header is not None else 0,
                    payload,
                )
            )
            continue

        if not isinstance(entry_value, bytes):
            raise ValueError("Unexpected child container export payload.")

        child_offset = _align_up(cursor, 4)
        child_padding = child_offset - cursor
        cursor = child_offset + len(entry_value)
        entry_layouts.append(
            (
                _FHM_ITEM_TYPE_CHILD,
                child_offset,
                None,
                len(entry_value),
                child_padding,
                None,
                None,
                entry_value,
            )
        )

    output = bytearray(cursor)
    struct.pack_into(">i", output, 0, item_count)

    for index, (entry_type, item_offset, payload_offset, size, _padding, memory_index, memory_type, payload) in enumerate(entry_layouts):
        item_header_offset = item_headers_base + index * _FHM_ITEM_HEADER_STRUCT.size
        _FHM_ITEM_HEADER_STRUCT.pack_into(output, item_header_offset, entry_type, item_offset)

        if entry_type == _FHM_ITEM_TYPE_NORMAL:
            if payload_offset is None or payload is None:
                raise ValueError("Normal export item is missing payload metadata.")
            alignment = container.items[index].data_header.alignment if container.items[index].data_header is not None else 1
            if alignment <= 0:
                alignment = 1
            _FHM_ITEM_DATA_HEADER_STRUCT.pack_into(
                output,
                item_offset,
                memory_index if memory_index is not None else 0,
                memory_type if memory_type is not None else 0,
                alignment,
                payload_offset,
                size,
            )
            output[payload_offset:payload_offset + size] = payload
            continue

        if payload is None:
            raise ValueError("Child export item is missing container payload.")
        output[item_offset:item_offset + size] = payload

    return bytes(output)


def count_container_tree(
    buffer: bytes | memoryview,
    container: ParsedFHMContainer,
) -> tuple[int, int]:
    file_count = 0
    container_count = 1

    for item in container.items:
        if item.data_header is not None:
            file_count += 1
            continue

        if item.header.is_child:
            child_container = get_child_container(buffer, container, item.index)
            child_file_count, child_container_count = count_container_tree(buffer, child_container)
            file_count += child_file_count
            container_count += child_container_count
            continue

        raise ValueError(f"Unsupported FHM item type value {item.header.item_type}.")

    return file_count, container_count


def export_container_tree_to_directory(
    buffer: bytes | memoryview,
    container: ParsedFHMContainer,
    output_dir: str | Path,
    root_metadata: dict[str, object] | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    progress_state: list[int] | None = None,
    progress_total: int | None = None,
) -> tuple[int, int]:
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    if root_metadata is not None:
        write_export_metadata_json(target_dir, root_metadata)

    if progress_callback is not None:
        if progress_state is None:
            progress_state = [0]
        if progress_total is None:
            total_files, total_containers = count_container_tree(buffer, container)
            progress_total = total_files + total_containers
        _advance_export_progress(progress_callback, progress_state, progress_total, target_dir.name)

    file_count = 0
    container_count = 1

    for item in container.items:
        if item.data_header is not None:
            output_path = target_dir / item.display_name
            output_path.write_bytes(get_item_payload(buffer, item))
            write_export_metadata_json(output_path, build_fhm_item_metadata(item))
            if progress_callback is not None and progress_state is not None and progress_total is not None:
                _advance_export_progress(progress_callback, progress_state, progress_total, output_path.name)
            file_count += 1
            continue

        if item.header.is_child:
            child_container = get_child_container(buffer, container, item.index)
            child_dir = target_dir / str(item.index)
            child_file_count, child_container_count = export_container_tree_to_directory(
                buffer,
                child_container,
                child_dir,
                root_metadata=build_fhm_item_metadata(item),
                progress_callback=progress_callback,
                progress_state=progress_state,
                progress_total=progress_total,
            )
            file_count += child_file_count
            container_count += child_container_count
            continue

        raise ValueError(f"Unsupported FHM item type value {item.header.item_type}.")

    return file_count, container_count


def format_ace_date(value: int) -> str:
    if value == 0:
        return "-"

    year = value // 10000
    month = (value // 100) % 100
    day = value % 100
    if _is_valid_date_parts(year, month, day):
        return f"{year:04d}-{month:02d}-{day:02d}"

    return f"0x{value:08X}"


def format_ace_date_rev(value: int) -> str:
    if value == 0:
        return "-"

    revision = value % 100
    date_value = value // 100
    year = date_value // 10000
    month = (date_value // 100) % 100
    day = date_value % 100
    if _is_valid_date_parts(year, month, day):
        return f"{year:04d}-{month:02d}-{day:02d} v{revision}"

    return f"0x{value:08X}"


def format_memory_type(value: int) -> str:
    return {
        0: "CPU",
        1: "GPU",
        2: "Shared",
    }.get(value, f"Unknown({value})")


def format_dpl_compress_type(value: int) -> str:
    return {
        _DPL_COMPRESS_TYPE_LZ77: "LZ77",
        _DPL_COMPRESS_TYPE_DEFLATE: "Deflate",
        _DPL_COMPRESS_TYPE_NONE: "None",
    }.get(value, f"Unknown({value})")


def format_fhm_item_type(value: int) -> str:
    return {
        _FHM_ITEM_TYPE_NORMAL: "Normal",
        _FHM_ITEM_TYPE_CHILD: "Child",
    }.get(value, f"Unknown({value})")


def build_fhm_item_metadata(item: FHMItem) -> dict[str, object]:
    metadata: dict[str, object] = {
        "FHMItemHeader": _serialize_fhm_item_header(item.header),
    }
    if item.data_header is not None:
        metadata["FHMItemDataHeader"] = _serialize_fhm_item_data_header(item.data_header)
    return metadata


def build_root_fhm_metadata(
    header: FHMHeader,
    compression_headers: list[DPLCompressionHeader],
) -> dict[str, object]:
    return {
        "FHMHeader": _serialize_fhm_header(header),
        "FHMMemoryRange[]": [_serialize_fhm_memory_range(memory_range) for memory_range in header.memory_ranges],
        "DPLCompressionHeader[]": [
            _serialize_dpl_compression_header(compression_header)
            for compression_header in compression_headers
        ],
    }


def write_export_metadata_json(
    export_path: str | Path,
    metadata: dict[str, object],
) -> Path:
    path = Path(export_path)
    metadata_path = path.parent / f"{path.stem}.metadata.json"
    metadata_path.write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
    return metadata_path


def build_pac_archive_metadata(
    pac_file: PACFile,
    *,
    include_tail_padding_bytes: bool = True,
    tss_offset: int | None = None,
) -> dict[str, object]:
    data_end = _get_pac_data_end(pac_file)
    tail_padding_size = max(0, pac_file.file_size - data_end)
    padding_regions = _get_pac_padding_regions(pac_file)
    metadata: dict[str, object] = {
        "Archive": {
            "Format": "DPL/PAC",
            "Path": str(pac_file.path),
            "FileName": pac_file.path.name,
            "FileSize": pac_file.file_size,
            "DataEnd": data_end,
            "TailPaddingSize": tail_padding_size,
            "DataAlignment": PAC_DATA_ALIGNMENT,
            "IsAlignedToDataAlignment": pac_file.file_size == _align_up(data_end, PAC_DATA_ALIGNMENT),
            "PaddingRegions": [
                _serialize_pac_padding_region(pac_file.path, region, include_tail_padding_bytes, tss_offset or 0)
                for region in padding_regions
            ],
        }
    }
    if include_tail_padding_bytes and tail_padding_size > 0:
        metadata["Archive"]["TailPaddingHex"] = _read_padding_hex(
            pac_file.path, data_end + (tss_offset or 0), tail_padding_size,
        )
    if tss_offset is not None:
        metadata["TSS"] = {"WrapperHex": _read_padding_hex(pac_file.path, 0, tss_offset)}
    return metadata


def write_pac_archive_metadata_json(
    output_dir: str | Path,
    pac_file: PACFile,
    *,
    include_tail_padding_bytes: bool = True,
    tss_offset: int | None = None,
) -> Path:
    metadata_path = Path(output_dir) / PAC_ARCHIVE_METADATA_FILE_NAME
    metadata = build_pac_archive_metadata(
        pac_file,
        include_tail_padding_bytes=include_tail_padding_bytes,
        tss_offset=tss_offset,
    )
    metadata_path.write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
    return metadata_path


def _advance_export_progress(
    progress_callback: Callable[[int, int, str], None],
    progress_state: list[int],
    progress_total: int,
    label: str,
) -> None:
    progress_state[0] += 1
    progress_callback(progress_state[0], progress_total, label)


def detect_resource_type(buffer: bytes | memoryview, data_header: FHMItemDataHeader) -> tuple[str | None, str, str | None]:
    if data_header.size < 4:
        return None, ".file", None

    view = memoryview(buffer)
    start = data_header.offset
    end = start + 4
    if start < 0 or end > len(view):
        return None, ".file", None

    magic = bytes(view[start:end])
    info = _RESOURCE_TYPE_INFO_BY_MAGIC.get(magic)
    if info is None:
        return None, ".file", _format_resource_magic(magic)
    return info.type_name, info.extension, info.magic_display


def list_resource_type_infos() -> list[ResourceTypeInfo]:
    return list(_RESOURCE_TYPE_INFOS)


def _serialize_fhm_header(header: FHMHeader) -> dict[str, object]:
    return {
        "Index": header.index,
        "DirectoryOffset": header.directory_offset,
        "Magic": header.magic,
        "MagicRaw": _format_resource_magic(header.magic_raw),
        "IsBigEndian": header.is_big_endian,
        "VersionRaw": header.version_raw,
        "Version": format_ace_date(header.version_raw),
        "DateRaw": header.date_raw,
        "Date": format_ace_date_rev(header.date_raw),
        "MemoryRangeCount": header.memory_range_count,
        "FHMTableSize": header.fhm_table_size,
        "MemorySize": header.memory_size,
        "CPUMemorySize": header.cpu_memory_size,
        "GPUMemorySize": header.gpu_memory_size,
        "SharedMemorySize": header.shared_memory_size,
        "CPUAlignment": header.cpu_alignment,
        "GPUAlignment": header.gpu_alignment,
        "SharedAlignment": header.shared_alignment,
        "DataOffset": header.data_offset,
        "DiskSize": header.disk_size,
        "GroupID": header.group_id,
        "HashID": header.hash_id,
        "Seed": header.seed,
        "IsDeleted": header.is_deleted,
        "TrailingByte": header.trailing_byte,
    }


def _serialize_fhm_memory_range(memory_range: FHMMemoryRange) -> dict[str, object]:
    return {
        "MemoryType": memory_range.memory_type,
        "MemoryTypeName": format_memory_type(memory_range.memory_type),
        "Size": memory_range.size,
        "Alignment": memory_range.alignment,
    }


def _serialize_fhm_item_header(header: FHMItemHeader) -> dict[str, object]:
    return {
        "Index": header.index,
        "ItemType": header.item_type,
        "ItemTypeName": format_fhm_item_type(header.item_type),
        "Offset": header.offset,
        "IsNormal": header.is_normal,
        "IsChild": header.is_child,
    }


def _serialize_fhm_item_data_header(header: FHMItemDataHeader) -> dict[str, object]:
    return {
        "MemoryIndex": header.memory_index,
        "MemoryType": header.memory_type,
        "MemoryTypeName": format_memory_type(header.memory_type),
        "Alignment": header.alignment,
        "Offset": header.offset,
        "Size": header.size,
    }


def _serialize_dpl_compression_header(header: DPLCompressionHeader) -> dict[str, object]:
    return {
        "StreamOffset": header.stream_offset,
        "Magic": chr(header.magic),
        "MagicRaw": header.magic,
        "CompressType": header.compress_type,
        "CompressTypeName": format_dpl_compress_type(header.compress_type),
        "BlockIndex": header.block_index,
        "Checksum": header.checksum,
        "MemorySize": header.memory_size,
        "DiskSize": header.disk_size,
        "PayloadOffset": header.payload_offset,
    }


def _decode_magic(raw: bytes) -> str:
    prefix = raw[:3].decode("ascii", errors="replace")
    return f"{prefix}\\x{raw[3]:02X}"


def _format_resource_magic(raw: bytes) -> str:
    chars: list[str] = []
    for value in raw:
        if value == 0:
            chars.append("\\0")
        elif value == 0x1B:
            chars.append("\\e")
        elif 32 <= value <= 126:
            chars.append(chr(value))
        else:
            chars.append(f"\\x{value:02X}")
    return "".join(chars)


def _get_pac_data_end(pac_file: PACFile) -> int:
    ends = [
        header.data_offset + header.disk_size
        for header in pac_file.fhm_headers
        if not header.is_deleted and header.data_offset >= 0 and header.disk_size >= 0
    ]
    return max(ends, default=_DPL_HEADER_STRUCT.size)


def _get_pac_data_section_start(pac_file: PACFile) -> int:
    directory_size = sum(
        _FHM_HEADER_STRUCT.size + len(header.memory_ranges) * _MEMORY_RANGE_STRUCT.size
        for header in pac_file.fhm_headers
    )
    return _DPL_HEADER_STRUCT.size + directory_size


def _get_pac_padding_regions(pac_file: PACFile) -> list[tuple[int, int, str]]:
    regions: list[tuple[int, int, str]] = []
    cursor = _get_pac_data_section_start(pac_file)
    data_headers = sorted(
        (
            header for header in pac_file.fhm_headers
            if not header.is_deleted and header.data_offset >= 0 and header.disk_size >= 0
        ),
        key=lambda header: header.data_offset,
    )
    for header in data_headers:
        if header.data_offset > cursor:
            regions.append((cursor, header.data_offset - cursor, "DataGap"))
        cursor = max(cursor, header.data_offset + header.disk_size)

    if pac_file.file_size > cursor:
        regions.append((cursor, pac_file.file_size - cursor, "Tail"))
    return regions


def _serialize_pac_padding_region(
    path: Path,
    region: tuple[int, int, str],
    include_padding_bytes: bool,
    base_offset: int,
) -> dict[str, object]:
    start, size, kind = region
    metadata: dict[str, object] = {
        "Kind": kind,
        "Start": start,
        "Size": size,
    }
    if include_padding_bytes and size > 0:
        metadata["Hex"] = _read_padding_hex(path, start + base_offset, size)
    return metadata


def _read_padding_hex(path: Path, start: int, size: int) -> str:
    if size <= 0:
        return ""
    with path.open("rb") as stream:
        stream.seek(start)
        padding = stream.read(size)
    return padding.hex()


def _is_valid_date_parts(year: int, month: int, day: int) -> bool:
    return 1 <= year <= 9999 and 1 <= month <= 12 and 1 <= day <= 31


def _read_struct(stream: BufferedReader, fmt: struct.Struct, eof_message: str) -> tuple:
    data = stream.read(fmt.size)
    if len(data) != fmt.size:
        raise ValueError(eof_message)

    return fmt.unpack(data)


def _read_struct_from_buffer(buffer: memoryview, fmt: struct.Struct, offset: int, eof_message: str) -> tuple:
    end = offset + fmt.size
    if offset < 0 or end > len(buffer):
        raise ValueError(eof_message)
    return fmt.unpack(buffer[offset:end])


def _read_be_i32_from_buffer(buffer: memoryview, offset: int, eof_message: str) -> int:
    end = offset + 4
    if offset < 0 or end > len(buffer):
        raise ValueError(eof_message)
    return struct.unpack(">i", buffer[offset:end])[0]


def _get_container_end_offset(buffer: memoryview, container: ParsedFHMContainer) -> int:
    end_offset = container.offset + 4 + container.count * _FHM_ITEM_HEADER_STRUCT.size
    for item in container.items:
        if item.data_header is not None:
            data_header_end = container.offset + item.header.offset + _FHM_ITEM_DATA_HEADER_STRUCT.size
            payload_end = item.data_header.offset + item.data_header.size
            end_offset = max(end_offset, data_header_end, payload_end)
            continue

        if item.header.is_child:
            child_container = get_child_container(buffer, container, item.index)
            end_offset = max(end_offset, _get_container_end_offset(buffer, child_container))
    return end_offset


def _align_up(value: int, alignment: int) -> int:
    remainder = value % alignment
    if remainder == 0:
        return value
    return value + alignment - remainder


def _decode_dpl_block(
    compress_type: int,
    payload: bytes | bytearray,
    expected_size: int,
    block_index: int,
    checksum: int,
) -> bytes:
    del checksum

    if compress_type == _DPL_COMPRESS_TYPE_NONE:
        if len(payload) != expected_size:
            raise ValueError(f"DPL block {block_index} expected {expected_size} bytes but stored {len(payload)} bytes.")
        return bytes(payload)

    if compress_type == _DPL_COMPRESS_TYPE_LZ77:
        raise NotImplementedError("Lz77-compressed PAC blocks are not supported yet.")

    if compress_type != _DPL_COMPRESS_TYPE_DEFLATE:
        raise ValueError(f"Unsupported DPL compression type {compress_type} in block {block_index}.")

    errors: list[Exception] = []
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
        try:
            decoded = zlib.decompress(payload, wbits)
            if len(decoded) != expected_size:
                raise ValueError(
                    f"DPL block {block_index} decompressed to {len(decoded)} bytes instead of {expected_size}."
                )
            return decoded
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    error_text = "; ".join(str(error) for error in errors)
    raise ValueError(f"Failed to decompress DPL block {block_index}: {error_text}")


def _xor_in_place(buffer: bytearray, xor_key: bytes) -> None:
    key_length = len(xor_key)
    for index in range(len(buffer)):
        buffer[index] ^= xor_key[index % key_length]


def get_xor_key(seed: int) -> bytes:
    if seed == 0:
        return b""

    table = _build_xor_table()
    start = (seed & 0xFF) * 8
    return bytes(table[start:start + 8])


@lru_cache(maxsize=1)
def _build_xor_table() -> bytes:
    xor_const = bytearray(0x800)

    x = [0] * 0x209
    y = [0] * 0x20D

    digits = 0x203
    _arctan(x, 5, 4, digits)
    _arctan(y, 239, 1, digits)
    _sub(x, y, digits)
    _mul(x, 4, digits)

    for index in range(0x100):
        pi_index = (((index & 0xFF) << 4) + 0x10) >> 3
        xor_const[index * 8:index * 8 + 4] = x[pi_index].to_bytes(4, "big")
        xor_const[index * 8 + 4:index * 8 + 8] = x[pi_index + 1].to_bytes(4, "big")

    return bytes(xor_const)


def _mul(x: list[int], multiplier: int, digits: int) -> None:
    carry = 0
    for index in range(digits - 1, -1, -1):
        result = x[index] * multiplier + carry
        x[index] = result & 0xFFFFFFFF
        carry = (result >> 32) & 0xFFFFFFFF


def _div(x: list[int], divisor: int, digits: int) -> None:
    remainder = 0
    for index in range(digits):
        current = (remainder << 32) + x[index]
        x[index] = current // divisor
        remainder = current % divisor


def _add(x: list[int], y: list[int], digits: int) -> None:
    carry = 0
    for index in range(digits - 1, -1, -1):
        total = x[index] + y[index] + carry
        x[index] = total & 0xFFFFFFFF
        carry = (total >> 32) & 0xFFFFFFFF


def _sub(x: list[int], y: list[int], digits: int) -> None:
    borrow = 0
    for index in range(digits - 1, -1, -1):
        diff = x[index] - y[index] - borrow
        if diff < 0:
            diff += 0x100000000
            borrow = 1
        else:
            borrow = 0
        x[index] = diff & 0xFFFFFFFF


def _arctan(target: list[int], r: int, m: int, digits: int) -> None:
    y = [0] * 0x20D
    y[0] = m

    _div(y, r, digits)
    target[:digits] = y[:digits]

    r_squared = r * r
    divisor = 3
    sign = 1

    while True:
        _div(y, r_squared, digits)

        temp = y[:digits]
        _div(temp, divisor, digits)

        if all(value == 0 for value in temp[:digits]):
            break

        if sign & 1:
            _sub(target, temp, digits)
        else:
            _add(target, temp, digits)

        divisor += 2
        sign += 1
