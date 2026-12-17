from __future__ import annotations

from dataclasses import dataclass
from struct import pack, unpack_from


LUA_HEADER = bytes.fromhex('1b4c75615100010404040800')
MOVE, LOADK, GETGLOBAL, GETTABLE, SETTABLE, NEWTABLE, CONCAT, JMP, EQ, CALL, RETURN = (
    0, 1, 5, 6, 9, 10, 21, 22, 23, 28, 30,
)
THUMBNAIL_LINES = {1209: (1226, 54), 1249: (1274, 94)}


@dataclass
class Prototype:
    line: int
    stack: int
    stack_offset: int
    code_offset: int
    code: list[int]
    constant_offset: int
    constant_end: int
    constants: list[object]
    stripped: bool


def _thumbnails(data: bytes) -> dict[int, Prototype]:
    if not data.startswith(LUA_HEADER):
        raise ValueError('Unsupported Lua chunk format in DPL_UI_MENU/0/11/1.lua.')
    offset = len(LUA_HEADER)
    matches = {}

    def take(size: int) -> bytes:
        nonlocal offset
        end = offset + size
        if end > len(data):
            raise ValueError('Incomplete Lua chunk in DPL_UI_MENU.')
        result = data[offset:end]
        offset = end
        return result

    def u32() -> int:
        return int.from_bytes(take(4), 'little')

    def string() -> bytes:
        result = take(u32())
        if result and result[-1] != 0:
            raise ValueError('Invalid string in DPL_UI_MENU Lua.')
        return result[:-1]

    def prototype(depth: int) -> None:
        if depth > 64:
            raise ValueError('Unexpected Lua prototype nesting.')
        string()
        first, last = u32(), u32()
        stack_offset = offset + 3
        upvalues, parameters, _, stack = take(4)
        code_offset = offset
        count = u32()
        code = list(unpack_from(f'<{count}I', take(4 * count)))
        constant_offset = offset
        values = []
        for _ in range(u32()):
            kind = take(1)[0]
            if kind == 0:
                values.append(None)
            elif kind == 1:
                values.append(bool(take(1)[0]))
            elif kind == 3:
                values.append(unpack_from('<d', take(8))[0])
            elif kind == 4:
                values.append(string())
            else:
                raise ValueError('Unsupported Lua constant in DPL_UI_MENU.')
        constant_end = offset
        for _ in range(u32()):
            prototype(depth + 1)
        lines = u32()
        take(4 * lines)
        locals_count = u32()
        for _ in range(locals_count):
            string()
            take(8)
        for _ in range(u32()):
            string()
        if first in THUMBNAIL_LINES and last == THUMBNAIL_LINES[first][0] and parameters == 1 and not upvalues:
            if first in matches:
                raise ValueError('Ambiguous mission thumbnail functions in DPL_UI_MENU.')
            matches[first] = Prototype(
                first, stack, stack_offset, code_offset, code, constant_offset, constant_end, values,
                not (lines or locals_count),
            )

    prototype(0)
    if matches.keys() != THUMBNAIL_LINES.keys() or any(data[offset:]):
        raise ValueError('This menu does not contain the supported mission thumbnail functions.')
    return matches


def _abc(op: int, a: int, b: int = 0, c: int = 0) -> int:
    return op | (a << 6) | (b << 23) | (c << 14)


def _abx(op: int, a: int, bx: int) -> int:
    return op | (a << 6) | (bx << 14)


def _decode(word: int) -> tuple[int, int, int, int]:
    return word & 63, (word >> 6) & 255, word >> 23, (word >> 14) & 511


def _jump(old_pc: int, new_pc: int) -> int:
    return _abx(JMP, 0, new_pc - old_pc - 1 + 131071)


def _jump_target(pc: int, word: int) -> int:
    return pc + 1 + (word >> 14) - 131071


def _reserve_image_register(word: int) -> int:
    op, a, b, c = _decode(word)
    if op in (LOADK, GETGLOBAL):
        return _abx(op, a + bool(a), word >> 14)
    if op == JMP:
        return word
    if op == EQ:
        return _abc(op, a, b + (0 < b < 256), c + (0 < c < 256))
    if op == GETTABLE:
        c += 0 < c < 256
    elif op == CONCAT:
        c += bool(c)
    elif op not in (MOVE, CALL, RETURN):
        raise ValueError('Unsupported instruction in the mission thumbnail function.')
    if op in (GETTABLE, CONCAT, MOVE):
        b += bool(b)
    return _abc(op, a + bool(a), b, c)


class ThumbnailFunction:
    def __init__(self, prototype: Prototype) -> None:
        self.prototype = prototype
        self.constants = list(prototype.constants)

    def _constant(self, value: object) -> int:
        for index, constant in enumerate(self.constants):
            if type(value) is type(constant) and value == constant:
                return index
        if len(self.constants) >= 256:
            raise ValueError('The mission thumbnail alias table exceeds the Lua constant limit.')
        self.constants.append(value)
        return len(self.constants) - 1

    def _rk(self, value: object) -> int:
        index = self._constant(value)
        if index >= 256:
            raise ValueError('The mission thumbnail alias table exceeds the Lua operand limit.')
        return 256 + index

    def _entries(self, aliases: dict[str, int]) -> list[int]:
        return [_abc(SETTABLE, 3, self._rk(name.encode('ascii')), self._rk(float(mission_id)))
                for name, mission_id in aliases.items()]

    def _lookup(self, aliases: dict[str, int]) -> list[int]:
        # Register 1 is the image label, register 2 is the hash, register 3 is the original ID.
        block = [_abc(NEWTABLE, 3), *self._entries(aliases), _abc(GETTABLE, 3, 3, 1),
                 _abc(EQ, 1, 3, self._rk(None))]
        to_stock = len(block)
        block += [
            0,
            _abx(GETGLOBAL, 4, self._constant(b'string')),
            _abc(GETTABLE, 4, 4, self._rk(b'sub')),
            _abc(MOVE, 5, 1),
            _abx(LOADK, 6, self._constant(1.0)),
            _abx(LOADK, 7, self._constant(-5.0)),
            _abc(CALL, 4, 4, 2),
            _abc(MOVE, 1, 4),
            _abx(GETGLOBAL, 4, self._constant(b'UI')),
            _abc(GETTABLE, 4, 4, self._rk(b'GetMissionImgDplHashId')),
            _abc(MOVE, 5, 3),
            _abc(CALL, 4, 2, 2),
            _abc(MOVE, 2, 4),
        ]
        to_end = len(block)
        block += [
            0,
            _abx(GETGLOBAL, 4, self._constant(b'UI')),
            _abc(GETTABLE, 4, 4, self._rk(b'GetMissionImgDplHashIdByName')),
            _abc(MOVE, 5, 1),
            _abc(CALL, 4, 2, 2),
            _abc(MOVE, 2, 4),
        ]
        block[to_stock] = _jump(to_stock, to_end + 1)
        block[to_end] = _jump(to_end, len(block))
        return block

    @staticmethod
    def _splice(code: list[int], start: int, stop: int, middle: list[int], prefix: list[int]) -> list[int]:
        shift = len(middle) - (stop - start)
        positions = dict(enumerate(range(len(prefix), len(prefix) + start)))
        positions.update({pc: pc + len(prefix) + shift for pc in range(stop, len(code) + 1)})
        positions[start] = len(prefix) + start
        result = prefix + code[:start] + middle + code[stop:]
        for pc in (*range(start), *range(stop, len(code))):
            word = code[pc]
            if word & 63 != JMP:
                continue
            target = _jump_target(pc, word)
            if target not in positions or (word >> 6) & 255:
                raise ValueError('A Lua branch targets an unsupported thumbnail instruction.')
            result[positions[pc]] = _jump(positions[pc], positions[target])
        return result

    def patch(self, aliases: dict[str, int]) -> tuple[int, list[int]]:
        proto = self.prototype
        if not proto.stripped or b'GetMissionImgDplHashIdByName' not in proto.constants:
            raise ValueError('Unsupported mission thumbnail script revision.')
        simple = proto.line == 1209
        code = proto.code[:]
        if len(code) == THUMBNAIL_LINES[proto.line][1] and proto.stack == 9:
            if simple:
                if [_decode(code[i])[:3] for i in (5, 37, 48)] != [(MOVE, 3, 0), (MOVE, 7, 0), (MOVE, 6, 0)]:
                    raise ValueError('The thumbnail image operands do not match the supported script.')
                code = [_reserve_image_register(word) for word in code]
                code[37], code[48] = _abc(MOVE, 8, 1), _abc(MOVE, 7, 1)
                return 10, self._splice(code, 3, 8, self._lookup(aliases), [_abc(MOVE, 1, 0)])
            if _decode(code[80])[:3] != (GETTABLE, 4, 1) or _decode(code[88])[:3] != (GETTABLE, 7, 1):
                raise ValueError('The mission details operands do not match the supported script.')
            code[88] = _abc(MOVE, 7, 1)
            prefix = _abc(GETTABLE, 1, 1, self._rk(b'_misId'))
            return 9, self._splice(code, 77, 83, [prefix, *self._lookup(aliases)], [])

        # Extend aliases in the existing co-op thumbnail patch, retaining its other mappings.
        start = 4 if simple else 78
        if len(code) <= start or _decode(code[start])[:3] != (NEWTABLE, 3, 0):
            raise ValueError('The installed thumbnail script contains incompatible edits.')
        stop = start + 1
        existing = {}
        while stop < len(code) and _decode(code[stop])[:2] == (SETTABLE, 3):
            _, _, b, c = _decode(code[stop])
            if min(b, c) < 256 or max(b, c) - 256 >= len(self.constants):
                raise ValueError('Invalid mission thumbnail aliases in the source Lua.')
            label, mission_id = self.constants[b - 256], self.constants[c - 256]
            if not isinstance(label, bytes) or not isinstance(mission_id, float) or not mission_id.is_integer():
                raise ValueError('Invalid mission thumbnail aliases in the source Lua.')
            existing[label.decode('ascii')] = int(mission_id)
            stop += 1
        if (not existing or len(code) <= stop + 18 or code[stop] != _abc(GETTABLE, 3, 3, 1)
                or _decode(code[stop + 7])[:2] != (LOADK, 7)
                or b'GetMissionImgDplHashId' not in self.constants
                or self.constants[code[stop + 7] >> 14] not in (6.0, -5.0)):
            raise ValueError('The installed thumbnail alias lookup is incompatible.')
        for name, mission_id in aliases.items():
            if name in existing and existing[name] != mission_id:
                raise ValueError(f'{name} already points to a different original mission image.')
        existing.update(aliases)
        code[stop + 7] = _abx(LOADK, 7, self._constant(-5.0))
        middle = [_abc(NEWTABLE, 3), *self._entries(existing)]
        return proto.stack, self._splice(code, start, stop, middle, [])


def add_thumbnail_aliases(data: bytes, aliases: dict[str, int]) -> bytes:
    if any(not name.endswith('coop') or not name.isascii() for name in aliases):
        raise ValueError('The thumbnail alias must be an ASCII mission name ending in coop.')

    def encode(value: object) -> bytes:
        if value is None:
            return b'\x00'
        if isinstance(value, float):
            return b'\x03' + pack('<d', value)
        assert isinstance(value, bytes)
        return b'\x04' + pack('<I', len(value) + 1) + value + b'\0'

    patches = []
    for prototype in _thumbnails(data).values():
        function = ThumbnailFunction(prototype)
        stack, code = function.patch(aliases)
        existing = data[prototype.constant_offset + 4:prototype.constant_end]
        constants = existing + b''.join(map(encode, function.constants[len(prototype.constants):]))
        patches.extend((
            (prototype.stack_offset, prototype.stack_offset + 1, bytes([stack])),
            (prototype.code_offset, prototype.constant_offset, pack(f'<{len(code) + 1}I', len(code), *code)),
            (prototype.constant_offset, prototype.constant_end, pack('<I', len(function.constants)) + constants),
        ))
    result = bytearray(data)
    for start, end, payload in sorted(patches, reverse=True):
        result[start:end] = payload
    _thumbnails(bytes(result))
    return bytes(result)
