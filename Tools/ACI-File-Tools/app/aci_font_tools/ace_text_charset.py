from __future__ import annotations

import os
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.aci_text_tools.ace_text_parser import parse_ace_text
from .uifont_builder import _is_cjk_or_kana_codepoint
from .uifont_parser import UIFontContainer, parse_uifont


RADIO_FONT_BY_GROUP = {
    0x59870669: 'A_OTF_Shin_Go_Pr5_R20_radio',
    0x5988B5FA: 'A_OTF_Shin_Go_Pr5_R20_radio',
    0x59E5F2B4: 'A_OTF_Shin_Go_Pr5_R20_radio',
    0x5A22F8C2: 'A_OTF_Shin_Go_Pr5_R20_radio',
    0x5F8E00DB: 'A_OTF_Shin_Go_Pr5_R20_radio',
    0x53EF4DC5: 'A_OTF_Shin_Go_Pr5_R30_radio',
    0x540C21C6: 'A_OTF_Shin_Go_Pr5_R30_radio',
}
CREDITS_GROUP = 0x5F8C78FD
HUD_GROUP = 0x5F8E00D8


@dataclass(frozen=True)
class FontReference:
    path: Path
    names: frozenset[str]


@dataclass
class ACETextCharsets:
    file_count: int
    by_font: dict[str, set[int]]
    ambiguous_count: int
    unresolved: list[str]


def replaceable(codepoint: int) -> bool:
    return _is_cjk_or_kana_codepoint(codepoint) or any(
        start <= codepoint <= end for start, end in ((0x0400, 0x052F), (0x1C80, 0x1C8F), (0x2DE0, 0x2DFF), (0xA640, 0xA69F))
    )


def replace_ace_text_codepoints(current: list[int], imported: set[int]) -> list[int]:
    retained = [value for value in current if not replaceable(value)]
    return list(dict.fromkeys([*retained, *sorted(imported)]))


def _font_reference(font: UIFontContainer) -> FontReference:
    return FontReference(Path(font.source_file).resolve(), frozenset(block.name for block in font.blocks if block.name))


def _font_distance(act: Path, font: Path) -> tuple[int, int, bool]:
    # Compare the ACT and its sibling font FHM first. FHM children are exported
    # as numbered paths, including the alternating ACT/UIFont entries under 14/.
    common = 0
    for text_part, font_part in zip(act.parent.parts, font.parent.parts):
        if text_part != font_part:
            break
        common += 1
    font_item = font.parent if font.parent != act.parent else font
    text_siblings = act.parts[common:]
    font_siblings = font_item.parts[common:]
    if text_siblings and font_siblings:
        left, right = Path(text_siblings[0]).stem, Path(font_siblings[0]).stem
        if left.isdecimal() and right.isdecimal():
            difference = int(right) - int(left)
            return -common, abs(difference), difference < 0
    return -common, 0, False


def _font_names(act: Path, group: int, references: list[FontReference]) -> set[str]:
    if group in RADIO_FONT_BY_GROUP:
        return {RADIO_FONT_BY_GROUP[group]}
    if group == CREDITS_GROUP:
        return {'Futura_MdCn_BT20'}
    if not references:
        return set()
    ranked = [(_font_distance(act, reference.path), reference.names) for reference in references]
    best = min(distance for distance, _ in ranked)
    names = {name for distance, fonts in ranked if distance == best for name in fonts}
    if group == HUD_GROUP:
        # The SFX radio subset contains speaker initials. The sibling ACT
        # contains HUD messages, which also use the shared UI font blocks.
        names.discard('A_OTF_Shin_Go_Pr5_R20_radio')
    return names


def scan_ace_text_charsets(
    root: Path, template: UIFontContainer, report: Callable[[int, int, str], None],
) -> ACETextCharsets:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError(f'ACEText reference folder does not exist: {root}')
    template_reference = _font_reference(template)
    fonts_by_group: dict[int, list[FontReference]] = defaultdict(list)
    fonts_by_group[int.from_bytes(template.header_prefix[8:12], 'big')].append(template_reference)
    act_files = []

    def walk_error(error: OSError) -> None:
        raise error

    report(0, 0, f'Finding ACT and UIFONT files in {root}')
    for index, (folder, _, filenames) in enumerate(os.walk(root, onerror=walk_error)):
        if index % 128 == 0:
            report(0, 0, f'Finding ACT and UIFONT files · {Path(folder).relative_to(root)}')
        for filename in filenames:
            suffix = Path(filename).suffix.casefold()
            if suffix == '.act':
                act_files.append(Path(folder) / filename)
            elif suffix == '.uifont':
                path = Path(folder) / filename
                if path == template_reference.path:
                    continue
                try:
                    font = parse_uifont(path)
                except (OSError, ValueError, IndexError) as error:
                    raise ValueError(f'Could not read UIFONT {path.relative_to(root)} · {error}') from error
                group = int.from_bytes(font.header_prefix[8:12], 'big')
                fonts_by_group[group].append(_font_reference(font))
    if not act_files:
        raise ValueError(f'No ACEText (.act) files found in {root}.')

    by_font: dict[str, set[int]] = defaultdict(set)
    unresolved = []
    ambiguous_count = 0
    for index, path in enumerate(sorted(act_files), 1):
        relative = path.relative_to(root)
        report(index - 1, len(act_files), str(relative))
        try:
            act = parse_ace_text(path)
        except (OSError, ValueError) as error:
            raise ValueError(f'Could not read ACEText {relative} · {error}') from error
        group = act.header.data_version  # ACT header +0x08 equals the related ACF header +0x08.
        names = _font_names(path, group, fonts_by_group[group])
        if not names:
            unresolved.append(f'{relative} · group 0x{group:08X}')
            continue
        ambiguous_count += len(names) > 1
        codepoints = {
            value for entry in act.entries for units in entry.value_code_units.values() for value in units
        }
        # Preserve existing special glyphs. ACT private-use tokens and controls
        # are handled by the game or other font blocks, including button icons.
        codepoints = {
            value for value in codepoints
            if unicodedata.category(chr(value))[0] != 'C' and value not in {0x2028, 0x2029}
        }
        if codepoints:
            for name in names:
                by_font[name].update(codepoints)
    report(len(act_files), len(act_files), 'ACEText scan complete')
    return ACETextCharsets(len(act_files), dict(by_font), ambiguous_count, unresolved)
