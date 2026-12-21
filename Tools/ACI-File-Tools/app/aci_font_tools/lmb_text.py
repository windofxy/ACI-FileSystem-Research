from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import isfinite
from struct import unpack_from


@dataclass(frozen=True)
class LMBMovie:
    fonts: dict[str, frozenset[str]]
    frames: dict[str, dict[str, frozenset[str]]]

    def requested_fonts(self, slot: str, frame: str | None) -> frozenset[str]:
        lookup = self.fonts if frame is None else self.frames.get(frame, {})
        return lookup.get(slot, frozenset())


def parse_lmb_movie(data: bytes) -> LMBMovie:
    if data[:4] != b'LMB\x00':
        raise ValueError('Expected an LMB movie.')

    def word(offset: int) -> int:
        return unpack_from('>I', data, offset)[0]

    def tag_stream():
        offset = 0x40
        while offset + 8 <= len(data):
            tag, words = unpack_from('>II', data, offset)
            end = offset + 8 + words * 4
            if end > len(data):
                raise ValueError(f'LMB tag 0x{tag:X} extends beyond the movie.')
            if tag == 0xFF00:
                return
            yield tag, offset, end
            offset = end
        raise ValueError('Missing LMB end tag.')

    strings: dict[int, str] = {}
    families: dict[int, str] = {}
    text_faces: dict[int, str] = {}
    placements: dict[int | None, set[tuple[int, str]]] = defaultdict(set)
    frame_labels: dict[int | None, dict[int, str]] = defaultdict(dict)
    frame_placements: dict[tuple[int | None, int], set[tuple[int, str]]] = defaultdict(set)
    sprite = None
    frame = None
    previous_tag = None
    for tag, offset, end in tag_stream():
        if tag == 0xF001:
            pos = offset + 0x24
            while pos + 4 <= end:
                size = word(pos)
                if pos + 4 + size > end:
                    raise ValueError('LMB string exceeds the string table.')
                value = data[pos + 4:pos + 4 + size].split(b'\x00', 1)[0]
                if value:
                    strings[len(strings) + 3] = value.decode('utf-8', errors='replace')
                pos += 4 + ((size + 3) & ~3)
        elif tag == 0x0A and previous_tag == 0xF00A and end >= offset + 12:
            # F00A is followed by a font table with five words per record.
            for pos in range(offset + 12, end - 19, 20):
                family = strings.get(word(pos + 8))
                if family:
                    families[word(pos)] = family.replace(' ', '_').replace('-', '_')
        elif tag == 0x27 and end >= offset + 12:
            sprite, frame = word(offset + 8), None
        elif tag in (0x01, 0xF105) and end >= offset + 12:
            frame = word(offset + 8)
        elif tag == 0x2B and end >= offset + 16:
            label = strings.get(word(offset + 8))
            if label:
                frame_labels[sprite][word(offset + 12)] = label
        elif tag == 0x04 and end >= offset + 24:
            item = word(offset + 8), strings.get(word(offset + 0x14), '')
            placements[sprite].add(item)
            if frame is not None:
                frame_placements[sprite, frame].add(item)
        elif tag == 0x25 and end >= offset + 0x38:
            family = families.get(word(offset + 0x14))
            size, = unpack_from('>f', data, offset + 0x34)
            if family and isfinite(size) and 0 < (int(size) & 0xFF):
                text_faces[word(offset + 8)] = f'{family}{int(size) & 0xFF}'
        previous_tag = tag

    def bound_faces(items, prefix: str, parents: frozenset[int], result: dict[str, set[str]]) -> None:
        for symbol, name in items:
            path = f'{prefix}.{name}' if prefix and name else name or prefix
            if symbol in text_faces and name:
                result[name].add(text_faces[symbol])
                result[path].add(text_faces[symbol])
            elif symbol not in parents and symbol in placements:
                bound_faces(placements[symbol], path, parents | {symbol}, result)

    # Bare slot names can occur in several layouts. Keep the candidates so the
    # caller can accept a unique effective face or use a known frame label.
    fonts: dict[str, set[str]] = defaultdict(set)
    for sprite_id, items in placements.items():
        bound_faces(items, '', frozenset({sprite_id}), fonts)
    frames: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for sprite_id, labels in frame_labels.items():
        for frame_id, label in labels.items():
            bound_faces(frame_placements.get((sprite_id, frame_id), ()), '', frozenset({sprite_id}), frames[label])
    return LMBMovie(
        {slot: frozenset(names) for slot, names in fonts.items()},
        {label: {slot: frozenset(names) for slot, names in slots.items()} for label, slots in frames.items()},
    )
