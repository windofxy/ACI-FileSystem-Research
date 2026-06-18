from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import struct

from app.pac_parser import FHMItemDataHeader, detect_resource_type, get_child_container, parse_fhm_container


_FHM_ITEM_HEADER_STRUCT = struct.Struct(">Ii")
_FHM_ITEM_DATA_HEADER_STRUCT = struct.Struct(">HHiii")

_FHM_ITEM_TYPE_NORMAL = 0
_FHM_ITEM_TYPE_CHILD = 1
_FHM_MEMORY_TYPE_CPU = 0
_CHILD_CONTAINER_ALIGNMENT = 4


@dataclass(slots=True)
class SourceFileInfo:
    path: Path
    display_name: str
    relative_path: str
    input_size: int
    resource_type_name: str | None
    resource_extension: str
    resource_magic: str | None


@dataclass(slots=True)
class SourceEntry:
    display_name: str
    relative_path: str
    is_child: bool
    file_info: SourceFileInfo | None = None
    child_container: SourceContainerInfo | None = None


@dataclass(slots=True)
class SourceContainerInfo:
    path: Path
    display_name: str
    relative_path: str
    entries: list[SourceEntry]


@dataclass(slots=True)
class BuiltFHMItemInfo:
    index: int
    container_path: str
    display_name: str
    item_kind: str
    item_header_offset: int
    item_offset: int
    payload_offset: int | None
    child_container_offset: int | None
    child_container_size: int | None
    input_size: int
    padding_size: int
    alignment: int
    memory_index: int
    memory_type: int
    resource_type_name: str | None
    resource_extension: str
    resource_magic: str | None


@dataclass(slots=True)
class BuiltFHMContainerInfo:
    display_name: str
    container_path: str
    start_offset: int
    item_count: int
    output_size: int
    items: list[BuiltFHMItemInfo]
    child_containers: list[BuiltFHMContainerInfo]


@dataclass(slots=True)
class BuiltFHMInfo:
    root_container: BuiltFHMContainerInfo
    total_file_count: int
    total_container_count: int
    total_input_size: int
    output_size: int
    total_padding_size: int
    alignment: int
    memory_index: int
    memory_type: int


def scan_directory_as_fhm_source(path: str | Path) -> SourceContainerInfo:
    root = Path(path)
    if not root.exists():
        raise FileNotFoundError(f"Directory does not exist: {root}")
    if not root.is_dir():
        raise ValueError(f"Input path is not a directory: {root}")
    if root.is_symlink():
        raise ValueError(f"Symbolic links are not supported as FHM roots: {root}")

    return _scan_container(root, root)


def preview_directory_fhm_info(
    root: SourceContainerInfo,
    *,
    alignment: int = 16,
    memory_index: int = 0,
    memory_type: int = _FHM_MEMORY_TYPE_CPU,
) -> BuiltFHMInfo:
    _validate_preview_arguments(alignment, memory_index, memory_type)

    total_file_count, total_container_count = _count_source_nodes(root)
    root_container, total_input_size, total_padding_size = _preview_container(
        root,
        alignment=alignment,
        memory_index=memory_index,
        memory_type=memory_type,
    )
    return BuiltFHMInfo(
        root_container=root_container,
        total_file_count=total_file_count,
        total_container_count=total_container_count,
        total_input_size=total_input_size,
        output_size=root_container.output_size,
        total_padding_size=total_padding_size,
        alignment=alignment,
        memory_index=memory_index,
        memory_type=memory_type,
    )


def pack_directory_to_fhm(
    root: SourceContainerInfo | str | Path,
    output_path: str | Path,
    *,
    alignment: int = 16,
    memory_index: int = 0,
    memory_type: int = _FHM_MEMORY_TYPE_CPU,
) -> BuiltFHMInfo:
    source_root = scan_directory_as_fhm_source(root) if isinstance(root, (str, Path)) else root
    preview = preview_directory_fhm_info(
        source_root,
        alignment=alignment,
        memory_index=memory_index,
        memory_type=memory_type,
    )
    built = _write_container(source_root, preview.root_container, alignment, memory_index, memory_type, 0)
    _validate_built_directory_fhm(built, source_root)

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(built)
    return preview


def flatten_built_items(info: BuiltFHMInfo) -> list[BuiltFHMItemInfo]:
    items: list[BuiltFHMItemInfo] = []
    _collect_built_items(info.root_container, items)
    return items


def flatten_built_containers(info: BuiltFHMInfo) -> list[BuiltFHMContainerInfo]:
    containers: list[BuiltFHMContainerInfo] = []
    _collect_built_containers(info.root_container, containers)
    return containers


def inspect_payload_file(path: str | Path) -> SourceFileInfo:
    source = Path(path)
    file_size = source.stat().st_size
    with source.open("rb") as stream:
        prefix = stream.read(4)

    detected_type_name, detected_extension, detected_magic = detect_resource_type(
        prefix,
        FHMItemDataHeader(
            memory_index=0,
            memory_type=_FHM_MEMORY_TYPE_CPU,
            alignment=1,
            offset=0,
            size=file_size,
        ),
    )
    return SourceFileInfo(
        path=source,
        display_name=source.name,
        relative_path=source.name,
        input_size=file_size,
        resource_type_name=detected_type_name,
        resource_extension=detected_extension,
        resource_magic=detected_magic,
    )


def _scan_container(path: Path, root: Path) -> SourceContainerInfo:
    relative_path = path.relative_to(root).as_posix() if path != root else ""
    entries: list[SourceEntry] = []

    for child in sorted(path.iterdir(), key=lambda item: (item.name.casefold(), item.name)):
        if child.is_symlink():
            raise ValueError(f"Symbolic links are not supported inside FHM source trees: {child}")

        child_relative = child.relative_to(root).as_posix()
        if child.is_file():
            file_info = inspect_payload_file(child)
            file_info.relative_path = child_relative
            entries.append(
                SourceEntry(
                    display_name=child.name,
                    relative_path=child_relative,
                    is_child=False,
                    file_info=file_info,
                )
            )
            continue

        if child.is_dir():
            child_container = _scan_container(child, root)
            entries.append(
                SourceEntry(
                    display_name=child.name,
                    relative_path=child_relative,
                    is_child=True,
                    child_container=child_container,
                )
            )
            continue

        raise ValueError(f"Unsupported filesystem entry in FHM source tree: {child}")

    return SourceContainerInfo(
        path=path,
        display_name=path.name,
        relative_path=relative_path,
        entries=entries,
    )


def _preview_container(
    container: SourceContainerInfo,
    *,
    alignment: int,
    memory_index: int,
    memory_type: int,
) -> tuple[BuiltFHMContainerInfo, int, int]:
    item_count = len(container.entries)
    cursor = 4 + item_count * _FHM_ITEM_HEADER_STRUCT.size
    items: list[BuiltFHMItemInfo] = []
    child_containers: list[BuiltFHMContainerInfo] = []
    total_input_size = 0
    total_padding_size = 0
    container_path = container.relative_path or "/"

    for index, entry in enumerate(container.entries):
        item_header_offset = 4 + index * _FHM_ITEM_HEADER_STRUCT.size

        if entry.is_child:
            child_container = entry.child_container
            if child_container is None:
                raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")

            child_preview, child_input_size, child_padding_size = _preview_container(
                child_container,
                alignment=alignment,
                memory_index=memory_index,
                memory_type=memory_type,
            )
            child_offset = _align_up(cursor, _CHILD_CONTAINER_ALIGNMENT)
            child_padding = child_offset - cursor
            child_preview.start_offset = child_offset

            items.append(
                BuiltFHMItemInfo(
                    index=index,
                    container_path=container_path,
                    display_name=entry.display_name,
                    item_kind="Child",
                    item_header_offset=item_header_offset,
                    item_offset=child_offset,
                    payload_offset=None,
                    child_container_offset=child_offset,
                    child_container_size=child_preview.output_size,
                    input_size=child_preview.output_size,
                    padding_size=child_padding,
                    alignment=_CHILD_CONTAINER_ALIGNMENT,
                    memory_index=memory_index,
                    memory_type=memory_type,
                    resource_type_name="FHM",
                    resource_extension=".fhm",
                    resource_magic="FHM\\x01",
                )
            )

            child_containers.append(child_preview)
            cursor = child_offset + child_preview.output_size
            total_input_size += child_input_size
            total_padding_size += child_padding + child_padding_size
            continue

        file_info = entry.file_info
        if file_info is None:
            raise ValueError(f"File metadata is missing for {entry.relative_path}.")

        data_header_offset = _align_up(cursor, _CHILD_CONTAINER_ALIGNMENT)
        header_padding = data_header_offset - cursor
        payload_offset = _align_up(data_header_offset + _FHM_ITEM_DATA_HEADER_STRUCT.size, alignment)
        payload_padding = payload_offset - (data_header_offset + _FHM_ITEM_DATA_HEADER_STRUCT.size)
        total_item_padding = header_padding + payload_padding

        items.append(
            BuiltFHMItemInfo(
                index=index,
                container_path=container_path,
                display_name=entry.display_name,
                item_kind="Normal",
                item_header_offset=item_header_offset,
                item_offset=data_header_offset,
                payload_offset=payload_offset,
                child_container_offset=None,
                child_container_size=None,
                input_size=file_info.input_size,
                padding_size=total_item_padding,
                alignment=alignment,
                memory_index=memory_index,
                memory_type=memory_type,
                resource_type_name=file_info.resource_type_name,
                resource_extension=file_info.resource_extension,
                resource_magic=file_info.resource_magic,
            )
        )

        cursor = payload_offset + file_info.input_size
        total_input_size += file_info.input_size
        total_padding_size += total_item_padding

    return (
        BuiltFHMContainerInfo(
            display_name=container.display_name,
            container_path=container_path,
            start_offset=0,
            item_count=item_count,
            output_size=cursor,
            items=items,
            child_containers=child_containers,
        ),
        total_input_size,
        total_padding_size,
    )


def _write_container(
    source: SourceContainerInfo,
    preview: BuiltFHMContainerInfo,
    alignment: int,
    memory_index: int,
    memory_type: int,
    container_base_offset: int,
) -> bytes:
    buffer = bytearray(preview.output_size)
    struct.pack_into(">i", buffer, 0, preview.item_count)

    child_preview_index = 0
    for entry, item_info in zip(source.entries, preview.items):
        if entry.is_child:
            child_source = entry.child_container
            if child_source is None:
                raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")

            child_preview = preview.child_containers[child_preview_index]
            child_preview_index += 1
            child_start = item_info.child_container_offset
            if child_start is None:
                raise ValueError("Child container offset is missing from preview metadata.")
            child_bytes = _write_container(
                child_source,
                child_preview,
                alignment,
                memory_index,
                memory_type,
                container_base_offset + child_start,
            )

            _FHM_ITEM_HEADER_STRUCT.pack_into(
                buffer,
                item_info.item_header_offset,
                _FHM_ITEM_TYPE_CHILD,
                item_info.item_offset,
            )
            buffer[child_start:child_start + len(child_bytes)] = child_bytes
            continue

        file_info = entry.file_info
        if file_info is None:
            raise ValueError(f"File metadata is missing for {entry.relative_path}.")

        payload = file_info.path.read_bytes()
        _FHM_ITEM_HEADER_STRUCT.pack_into(
            buffer,
            item_info.item_header_offset,
            _FHM_ITEM_TYPE_NORMAL,
            item_info.item_offset,
        )
        payload_offset = item_info.payload_offset
        if payload_offset is None:
            raise ValueError("Payload offset is missing from preview metadata.")

        _FHM_ITEM_DATA_HEADER_STRUCT.pack_into(
            buffer,
            item_info.item_offset,
            memory_index,
            memory_type,
            alignment,
            container_base_offset + payload_offset,
            len(payload),
        )
        buffer[payload_offset:payload_offset + len(payload)] = payload

    return bytes(buffer)


def _validate_built_directory_fhm(buffer: bytes, source_root: SourceContainerInfo) -> None:
    root_container = parse_fhm_container(buffer, 0)
    _validate_container(buffer, root_container, source_root)


def _validate_container(buffer: bytes, parsed_container, source_container: SourceContainerInfo) -> None:
    if parsed_container.count != len(source_container.entries):
        raise ValueError(
            f"Generated FHM failed validation for {source_container.relative_path or '/'}: "
            f"expected {len(source_container.entries)} items, found {parsed_container.count}."
        )

    for index, (parsed_item, source_entry) in enumerate(zip(parsed_container.items, source_container.entries)):
        if source_entry.is_child:
            if not parsed_item.header.is_child:
                raise ValueError(
                    f"Generated FHM failed validation for {source_entry.relative_path}: expected Child item."
                )
            child_source = source_entry.child_container
            if child_source is None:
                raise ValueError(f"Child container metadata is missing for {source_entry.relative_path}.")
            child_container = get_child_container(buffer, parsed_container, index)
            _validate_container(buffer, child_container, child_source)
            continue

        if not parsed_item.header.is_normal:
            raise ValueError(
                f"Generated FHM failed validation for {source_entry.relative_path}: expected Normal item."
            )
        file_info = source_entry.file_info
        if file_info is None:
            raise ValueError(f"File metadata is missing for {source_entry.relative_path}.")
        if parsed_item.data_header is None or parsed_item.data_header.size != file_info.input_size:
            raise ValueError(
                f"Generated FHM failed validation for {source_entry.relative_path}: "
                f"expected payload size {file_info.input_size}."
            )


def _collect_built_items(container: BuiltFHMContainerInfo, output: list[BuiltFHMItemInfo]) -> None:
    output.extend(container.items)
    for child in container.child_containers:
        _collect_built_items(child, output)


def _collect_built_containers(container: BuiltFHMContainerInfo, output: list[BuiltFHMContainerInfo]) -> None:
    output.append(container)
    for child in container.child_containers:
        _collect_built_containers(child, output)


def _count_source_nodes(container: SourceContainerInfo) -> tuple[int, int]:
    file_count = 0
    container_count = 1
    for entry in container.entries:
        if entry.is_child:
            child_container = entry.child_container
            if child_container is None:
                raise ValueError(f"Child container metadata is missing for {entry.relative_path}.")
            child_files, child_containers = _count_source_nodes(child_container)
            file_count += child_files
            container_count += child_containers
        else:
            file_count += 1
    return file_count, container_count


def _validate_preview_arguments(alignment: int, memory_index: int, memory_type: int) -> None:
    if alignment <= 0:
        raise ValueError("Alignment must be greater than zero.")
    if memory_index < 0:
        raise ValueError("Memory index cannot be negative.")
    if memory_type < 0:
        raise ValueError("Memory type cannot be negative.")


def _align_up(value: int, alignment: int) -> int:
    remainder = value % alignment
    if remainder == 0:
        return value
    return value + alignment - remainder
