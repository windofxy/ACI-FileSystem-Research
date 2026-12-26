from __future__ import annotations

import os
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from struct import unpack_from
from typing import Callable

from app.aci_hash import aci_hash
from app.aci_text_tools.ace_text_merge import SHARED_ACTS
from app.aci_text_tools.ace_text_parser import ACT_HASH_META_SIZE, display_act_text_code_units, parse_ace_text
from .lmb_text import LMBMovie, parse_lmb_movie
from .lua_text_bindings import read_lua_text_bindings
from .uifont_builder import _is_cjk_or_kana_codepoint
from .uifont_parser import UIFontContainer


# These original ACT groups use dedicated renderers rather than Lumen controls.
FONT_BY_ORIGINAL_ACT_GROUP = {
    0x59870669: 'A_OTF_Shin_Go_Pr5_R20_radio',
    0x5988B5FA: 'A_OTF_Shin_Go_Pr5_R20_radio',
    0x59E5F2B4: 'A_OTF_Shin_Go_Pr5_R20_radio',
    0x5A22F8C2: 'A_OTF_Shin_Go_Pr5_R20_radio',
    0x5F8E00DB: 'A_OTF_Shin_Go_Pr5_R20_radio',
    0x53EF4DC5: 'A_OTF_Shin_Go_Pr5_R30_radio',
    0x540C21C6: 'A_OTF_Shin_Go_Pr5_R30_radio',
    0x5F8C78FD: 'Futura_MdCn_BT20',
}
HUD_ACT_GROUP = 0x5F8E00D8
SHARED_ACT_PATHS = {path.as_posix().casefold() for _, path in SHARED_ACTS}
COMMON_ROOT = '0xdec73b58'
DEFAULT_FONT_HASH = aci_hash('Default')


@dataclass
class ACETextCharsets:
    file_count: int
    by_font: dict[str, set[int]]
    matched_count: int
    unresolved_count: int
    unresolved: list[str]
    unresolved_codepoints: set[int]


def replaceable(codepoint: int) -> bool:
    return _is_cjk_or_kana_codepoint(codepoint) or any(
        start <= codepoint <= end for start, end in ((0x0400, 0x052F), (0x1C80, 0x1C8F), (0x2DE0, 0x2DFF), (0xA640, 0xA69F))
    )


def replace_ace_text_codepoints(
    current: list[int], imported: set[int], unresolved: frozenset[int] | set[int] = frozenset(),
) -> list[int]:
    retained = [value for value in current if not replaceable(value) or value in unresolved]
    return list(dict.fromkeys([*retained, *sorted(imported)]))


def includes_unresolved_ace_text_codepoints(font_name: str) -> bool:
    match = re.search(r'_R(\d+)(?:_radio)?$', font_name, re.IGNORECASE)
    return match is not None and int(match.group(1)) <= 40


def _scan_files(root: Path, suffixes: set[str], report: Callable, label: str) -> dict[str, list[Path]]:
    def walk_error(error: OSError) -> None:
        raise error

    result = defaultdict(list)
    for index, (folder, _, filenames) in enumerate(os.walk(root, onerror=walk_error)):
        if index % 128 == 0:
            report(0, 0, f'{label} · {Path(folder).relative_to(root)}')
        for filename in filenames:
            ext = Path(filename).suffix.casefold()
            if ext in suffixes:
                result[ext].append(Path(folder) / filename)
    return result


def _read_act(path: Path, folder: Path):
    try:
        return parse_ace_text(path)
    except (OSError, ValueError) as error:
        raise ValueError(f'Could not read ACEText {path.relative_to(folder)} · {error}') from error


def _read_afs(path: Path) -> dict[tuple[int, str], int]:
    data = path.read_bytes()
    if len(data) < 0x14 or data[:4] != b'AFS\x00':
        raise ValueError(f'Invalid AFS font table · {path}')
    count, start = unpack_from('>HI', data, 0x0E)
    if start < 0x14 or start + count * 12 > len(data):
        raise ValueError(f'Invalid AFS font table length · {path}')
    routes = {}
    for offset in range(start, start + count * 12, 12):
        key, language, face = unpack_from('>I4sI', data, offset)
        routes[key, language[:2].decode('ascii')] = face
    return routes


def _register_fonts(paths: list[Path], template: UIFontContainer) -> dict[int, set[str]]:
    names: dict[int, set[str]] = defaultdict(set)
    for block in template.blocks:
        if block.name and block.name.isascii():
            names[aci_hash(block.name)].add(block.name)
    for path in paths:
        data = path.read_bytes()
        if len(data) < 0x10 or not data.startswith(b'ACF\x00') or 0x10 + 4 * data[0x0F] > len(data):
            raise ValueError(f'Invalid reference UIFONT · {path}')
        for offset in range(0x10, 0x10 + 4 * data[0x0F], 4):
            pos, = unpack_from('>I', data, offset)
            if pos + 32 > len(data):
                raise ValueError(f'Invalid reference UIFONT font block · {path}')
            name = data[pos:pos + 32].split(b'\x00', 1)[0].decode('ascii', errors='replace')
            if name and name.isascii():
                names[aci_hash(name)].add(name)
    return names


def _movie_index(paths: list[Path], reference: Path) -> dict[int, list[tuple[str, LMBMovie]]]:
    movies = defaultdict(list)
    for lar in sorted(paths):
        movie_path = lar.with_name('1.file')
        if not movie_path.is_file():
            continue
        with lar.open('rb') as stream:
            header = stream.read(8)
        if len(header) != 8 or not header.startswith(b'LAR '):
            continue
        data = movie_path.read_bytes()
        if data.startswith(b'LMB\x00'):
            try:
                movie = parse_lmb_movie(data)
            except ValueError as error:
                raise ValueError(f'Could not read LMB {movie_path.relative_to(reference)} · {error}') from error
            movies[int.from_bytes(header[4:8], 'big')].append((lar.relative_to(reference).parts[0].casefold(), movie))
    return movies


def _resolved_font(
    requested: frozenset[str], language: str, afs: dict[tuple[int, str], int], names: dict[int, set[str]],
) -> str | None:
    if not afs:
        return None
    font_ids = set()
    for name in requested:
        key = aci_hash(name)
        # The engine uses the AFS Default face when the selector has no row.
        font_ids.add(afs.get((key, language), DEFAULT_FONT_HASH))
    if len(font_ids) != 1:
        return None
    registered = names.get(next(iter(font_ids)), set())
    return next(iter(registered)) if len(registered) == 1 else None


def _index_non_lumen(
    files: list[Path], reference: Path, report: Callable,
) -> tuple[dict[str, str], dict[int, set[str]], set[int]]:
    by_path = {}
    by_key = defaultdict(set)
    hud_keys = set()
    for index, path in enumerate(files, 1):
        report(index, len(files), f'Indexing dedicated text routes · {path.relative_to(reference)}')
        with path.open('rb') as stream:
            header = stream.read(0x24)
            group = int.from_bytes(header[8:12], 'big')
            font = FONT_BY_ORIGINAL_ACT_GROUP.get(group)
            if font is None and group != HUD_ACT_GROUP:
                continue
            if len(header) != 0x24 or header[:4] != b'ACT\x00':
                raise ValueError(f'Invalid reference ACT · {path.relative_to(reference)}')
            count, = unpack_from('>I', header, 0x14)
            offset, = unpack_from('>I', header, 0x20)
            stream.seek(offset)
            table = stream.read(count * ACT_HASH_META_SIZE)
        if len(table) != count * ACT_HASH_META_SIZE:
            raise ValueError(f'Invalid reference ACT hash table · {path.relative_to(reference)}')
        keys = (unpack_from('>I', table, offset)[0] for offset in range(0, len(table), ACT_HASH_META_SIZE))
        if font is None:
            # Shared ACTs can mix HUD and unrelated text after a merge.
            hud_keys.update(keys)
            continue
        by_path[path.relative_to(reference).as_posix().casefold()] = font
        for key in keys:
            by_key[key].add(font)
    return by_path, by_key, hud_keys


def scan_ace_text_charsets(
    reference: Path, content: Path, template: UIFontContainer, report: Callable[[int, int, str], None],
) -> ACETextCharsets:
    reference, content = reference.resolve(), content.resolve()
    for label, folder in (('reference', reference), ('content', content)):
        if not folder.is_dir():
            raise ValueError(f'ACEText {label} folder does not exist · {folder}')
    files = _scan_files(reference, {'.act', '.afs', '.lar', '.lua', '.uifont'}, report, 'Finding reference assets')
    content_files = files if content == reference else _scan_files(content, {'.act'}, report, 'Finding content ACT files')
    acts = sorted(content_files['.act'])
    if not acts:
        raise ValueError(f'No ACEText (.act) files found in {content}.')

    afs = {}
    for path in files['.afs']:
        if path.relative_to(reference).parts[0].casefold() == COMMON_ROOT:
            afs.update(_read_afs(path))
    names = _register_fonts(files['.uifont'], template)
    hud_fonts = {
        name for registered in names.values() for name in registered if re.fullmatch(r'HUD_\d+', name, re.IGNORECASE)
    }
    movies = _movie_index(files['.lar'], reference)
    dedicated_by_path, dedicated_by_key, hud_keys = _index_non_lumen(files['.act'], reference, report)
    report(0, len(files['.lua']), 'Reading reference Lua bindings')
    ui_routes = defaultdict(set)
    for index, path in enumerate(sorted(files['.lua']), 1):
        relative = path.relative_to(reference)
        report(index, len(files['.lua']), str(relative))
        try:
            bindings = read_lua_text_bindings(path.read_bytes())
        except (OSError, ValueError) as error:
            raise ValueError(f'Could not read Lua bindings {relative} · {error}') from error
        scope = relative.parts[0].casefold()
        for binding in bindings:
            candidates = movies[binding.movie]
            local = [movie for root, movie in candidates if root == scope]
            common = [movie for root, movie in candidates if root == COMMON_ROOT]
            eligible = local or common or [movie for _, movie in candidates]
            definitions = [movie.requested_fonts(binding.slot, binding.frame) for movie in eligible]
            ui_routes[binding.key].add(frozenset().union(*definitions) if all(definitions) else frozenset())

    output: dict[str, set[int]] = defaultdict(set)
    resolved = {}
    unresolved = []
    unresolved_codepoints = set()
    unresolved_count = matched_count = 0
    for index, path in enumerate(acts, 1):
        relative = path.relative_to(content)
        report(index, len(acts), str(relative))
        act = _read_act(path, content)
        source_key = relative.as_posix().casefold()
        explicit_font = dedicated_by_path.get(source_key)
        misses = 0
        examples = []
        for entry in act.entries:
            matched = False
            missing = False
            is_hud = entry.hash_value in hud_keys
            for language, units in entry.value_code_units.items():
                units = display_act_text_code_units(units)
                codepoints = {
                    value for value in units
                    if unicodedata.category(chr(value))[0] != 'C' and value not in {0x2028, 0x2029}
                }
                if not codepoints:
                    continue
                fonts = {explicit_font} if explicit_font else set()
                if is_hud:
                    fonts.update(hud_fonts)
                language_missing = False
                if source_key in SHARED_ACT_PATHS:
                    fonts.update(dedicated_by_key.get(entry.hash_value, ()))
                if not explicit_font:
                    for requested in ui_routes.get(entry.hash_value, ()):
                        route = requested, language
                        if route not in resolved:
                            resolved[route] = _resolved_font(requested, language, afs, names)
                        font = resolved[route]
                        if font:
                            fonts.add(font)
                        else:
                            language_missing = True
                for font in fonts:
                    output[font].update(codepoints)
                if not fonts or language_missing:
                    unresolved_codepoints.update(codepoints)
                matched |= bool(fonts)
                missing |= not fonts or language_missing
            matched_count += matched
            if missing:
                misses += 1
                if len(examples) < 5:
                    examples.append(entry.best_label)
        if misses:
            unresolved_count += misses
            unresolved.append(f'{relative} · {misses:,} entries · {", ".join(examples)}')
    report(len(acts), len(acts), 'ACEText scan complete')
    return ACETextCharsets(len(acts), dict(output), matched_count, unresolved_count, unresolved, unresolved_codepoints)
