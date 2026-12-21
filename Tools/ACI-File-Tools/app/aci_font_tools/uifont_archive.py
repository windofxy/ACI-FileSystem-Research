from collections.abc import Callable
import json
from pathlib import Path

from app.pac_parser import FHMItem, FHMItemDataHeader, FHMItemHeader, build_fhm_item_metadata

from .nut_tools import parse_single_surface_template
from .uifont_parser import parse_uifont


def plan_atlas_metadata(
    font_path: Path, destination: Path, ranges: list[dict[str, object]],
    *, locate: Callable[[Path], Path] = Path,
) -> dict[Path, dict[str, object]]:
    """Plan sidecars for newly appended pages in an exported UITX/FHM font."""
    source = font_path.parent
    uitx = locate(source / '1/0.uitx')
    if font_path.name != '0.uifont' or not uitx.is_file():
        return {}
    _check_links(locate(source / '1'), locate(source / '1/1'), uitx)
    with uitx.open('rb') as stream:
        if stream.read(4) != b'UITX':
            return {}

    font = parse_uifont(locate(font_path))
    page_count = font.header_prefix[0x0D]
    for block in font.blocks:
        for glyph in block.glyphs:
            if glyph.atlas_page_index >= page_count:
                raise ValueError(
                    f'{font_path}: {block.name} U+{glyph.codepoint:04X} uses atlas page '
                    f'{glyph.atlas_page_index}, but the font declares {page_count} pages.'
                )

    atlas = destination / '1/1'
    updates: dict[Path, dict[str, object]] = {}
    for index in range(page_count):
        source_page = source / '1/1' / str(index)
        page = atlas / str(index)
        _validate_nut_pair(source_page, locate)
        directory_metadata = page.with_suffix('.metadata.json')
        if locate(directory_metadata).is_file():
            _check_item(locate(directory_metadata), index, 1)
        else:
            updates[directory_metadata] = _item_metadata(index, 1)

        for item_index in range(2):
            item_metadata = page / f'{item_index}.metadata.json'
            existing_metadata = locate(item_metadata)
            if existing_metadata.is_file():
                data = _check_item(existing_metadata, item_index, 0)['FHMItemDataHeader']
                memory_index = data['MemoryIndex']
                if data['MemoryType'] != item_index or memory_index < 0:
                    raise ValueError(f'{item_metadata}: atlas item has an invalid memory type or range.')
                if memory_index >= len(ranges):
                    # A copied page can include its new item sidecar without the updated root sidecar.
                    if item_index != 1 or data['Size'] != 0 or memory_index != len(ranges):
                        raise ValueError(f'{item_metadata}: atlas item references missing memory range {memory_index}.')
                    ranges.append({'MemoryType': 1, 'Size': 0, 'Alignment': data['Alignment']})
                continue
            reference = locate(atlas / '0' / item_metadata.name)
            if not reference.is_file():
                raise FileNotFoundError(f'{reference}: original atlas item metadata is required to add a page.')
            data = _check_item(reference, item_index, 0)['FHMItemDataHeader']
            memory_index = data['MemoryIndex']
            memory_type = data['MemoryType']
            if memory_type != item_index or not 0 <= memory_index < len(ranges):
                raise ValueError(f'{reference}: atlas item has an invalid memory type or range.')
            if memory_type == 1:
                alignment = ranges[memory_index]['Alignment']
                memory_index = len(ranges)
                ranges.append({'MemoryType': 1, 'Size': 0, 'Alignment': alignment})
            updates[item_metadata] = _item_metadata(
                item_index, 0, FHMItemDataHeader(memory_index, memory_type, data['Alignment'], 0, 0),
            )
    return updates


def _validate_nut_pair(page: Path, locate: Callable[[Path], Path]) -> None:
    shell_path, texture_path = (locate(page / name) for name in ('0.nut', '1.nut'))
    _check_links(locate(page), shell_path, texture_path)
    shell = parse_single_surface_template(shell_path)
    texture = parse_single_surface_template(texture_path)
    fields = ('width', 'height', 'pixel_format', 'mipmap_count', 'pixel_size', 'global_index')
    if not texture.has_full_payload or any(getattr(shell, field) != getattr(texture, field) for field in fields):
        raise ValueError(f'{page}: atlas NUT files have inconsistent headers or a missing pixel payload.')


def _check_links(*paths: Path) -> None:
    for path in paths:
        if path.is_symlink():
            raise ValueError(f'Symbolic links are not supported in exported font atlases: {path}')


def _check_item(path: Path, index: int, item_type: int) -> dict:
    metadata = json.loads(path.read_text(encoding='utf-8-sig'))
    header = metadata['FHMItemHeader']
    if header['Index'] != index or header['ItemType'] != item_type:
        raise ValueError(f'{path}: expected FHM item index {index} and type {item_type}.')
    return metadata


def _item_metadata(index: int, item_type: int, data: FHMItemDataHeader | None = None) -> dict[str, object]:
    return build_fhm_item_metadata(FHMItem(index, FHMItemHeader(index, item_type, 0), data, None, '', None))
