from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from struct import error as StructError, unpack_from

from app.aci_hash import aci_hash
from app.aci_lua import ACI_LUA_HEADER


@dataclass(frozen=True)
class TextBinding:
    movie: int
    slot: str
    key: int
    frame: str | None = None


@dataclass(frozen=True)
class MovieHandle:
    movie: int


@dataclass
class Prototype:
    code: tuple[int, ...]
    constants: list
    children: list[Prototype]
    upvalues: int


class LuaChunk:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.offset = len(ACI_LUA_HEADER)

    def unpack(self, fmt: str, size: int):
        result = unpack_from('<' + fmt, self.data, self.offset)
        self.offset += size
        return result

    def uint(self) -> int:
        return self.unpack('I', 4)[0]

    def string(self) -> str:
        size = self.uint()
        if size > len(self.data) - self.offset:
            raise ValueError('Truncated ACI Lua string.')
        start = self.offset
        self.offset += size
        return self.data[start:self.offset - 1].decode('utf-8', errors='replace') if size else ''

    def prototype(self) -> Prototype:
        self.string()
        self.offset += 8  # Source line information.
        upvalues, _, _, _ = self.unpack('BBBB', 4)
        length = self.uint()
        code = self.unpack(f'{length}I', 4 * length)
        constants = []
        for _ in range(self.uint()):
            kind, = self.unpack('B', 1)
            if kind == 0:
                constants.append(None)
            elif kind == 1:
                constants.append(bool(self.unpack('B', 1)[0]))
            elif kind == 3:
                constants.append(self.unpack('d', 8)[0])
            elif kind == 4:
                constants.append(self.string())
            else:
                raise ValueError(f'Unsupported ACI Lua constant type {kind}.')
        children = [self.prototype() for _ in range(self.uint())]
        lines = self.uint()
        self.offset += lines * 4
        for _ in range(self.uint()):
            self.string()
            self.offset += 8
        for _ in range(self.uint()):
            self.string()
        return Prototype(code, constants, children, upvalues)


_OPCODE_NAMES = (
    'MOVE LOADK LOADBOOL LOADNIL GETUPVAL GETGLOBAL GETTABLE SETGLOBAL SETUPVAL '
    'SETTABLE NEWTABLE SELF ADD SUB MUL DIV MOD POW UNM NOT LEN CONCAT JMP EQ '
    'LT LE TEST TESTSET CALL TAILCALL RETURN FORLOOP FORPREP TFORLOOP SETLIST '
    'CLOSE CLOSURE VARARG'
).split()
_UNKNOWN = object()
_TEXT_BINDINGS = {
    'RegistTextId': 2, 'RegistTextIdHash': 2,
    'RegistChainTextId': 3, 'RegistChainTextIdHash': 3,
}


def _resource_hash(value) -> int | None:
    if isinstance(value, str) and value and value.isascii():
        return aci_hash(value)
    if type(value) is float and value.is_integer():
        return int(value) & 0xFFFFFFFF
    if type(value) is int:
        return value & 0xFFFFFFFF
    return None


def _instructions(proto: Prototype):
    pc = 0
    while pc < len(proto.code):
        word = proto.code[pc]
        opcode, a, b, c = word & 63, (word >> 6) & 255, word >> 23, (word >> 14) & 511
        if opcode >= len(_OPCODE_NAMES):
            raise ValueError(f'Unsupported ACI Lua opcode {opcode}.')
        op = _OPCODE_NAMES[opcode]
        bx = word >> 14
        yield pc, op, a, b, c, bx
        pc += 1
        if op == 'CLOSURE':
            pc += proto.children[bx].upvalues
        elif op == 'SETLIST' and c == 0:
            pc += 1


def _scan_prototype(proto, globals_, assignments, bindings, title_menu: bool) -> None:
    instructions = list(_instructions(proto))
    joins = set()
    for pc, op, _, _, c, bx in instructions:
        if op in ('JMP', 'FORLOOP', 'FORPREP'):
            joins.add(pc + 1 + bx - 131071)
            joins.add(pc + 1)
        elif op in ('EQ', 'LT', 'LE', 'TEST', 'TESTSET', 'TFORLOOP') or op == 'LOADBOOL' and c:
            joins.add(pc + 2)
    registers = {}

    def operand(index):
        return proto.constants[index - 256] if index >= 256 else registers.get(index, _UNKNOWN)

    for pc, op, a, b, c, bx in instructions:
        if pc in joins:
            registers.clear()
        if op == 'MOVE':
            registers[a] = registers.get(b, _UNKNOWN)
        elif op == 'LOADK':
            registers[a] = proto.constants[bx]
        elif op == 'LOADNIL':
            for index in range(a, b + 1):
                registers[index] = None
        elif op == 'GETGLOBAL':
            name = proto.constants[bx]
            registers[a] = (name,) if name in ('Lumen', 'AALumen', 'UI') else globals_.get(name, _UNKNOWN)
        elif op == 'SETGLOBAL':
            name = proto.constants[bx]
            value = registers.get(a, _UNKNOWN)
            if value is not None:
                movie = value if isinstance(value, MovieHandle) else _UNKNOWN
                if assignments is not None:
                    assignments[name].add(movie)
                if isinstance(movie, MovieHandle):
                    globals_[name] = movie
                else:
                    globals_.pop(name, None)
        elif op == 'NEWTABLE':
            registers[a] = {}
        elif op == 'SETTABLE':
            table = registers.get(a)
            key, value = operand(b), operand(c)
            if isinstance(table, dict) and isinstance(key, str):
                table[key] = value
                # The title script passes these item records to aacomp_menu_select.
                # Its title variant selects the type_title frame in the shared movie.
                if title_menu and table.get('_type') == 'title':
                    text = table.get('_textId')
                    if isinstance(text, str) and text.startswith('MenuItem_Title_'):
                        bindings.add(TextBinding(aci_hash('menu_select_item'), 'dt_001', aci_hash(text), 'type_title'))
        elif op == 'GETTABLE':
            table, field = registers.get(b), operand(c)
            if isinstance(table, tuple) and isinstance(field, str):
                registers[a] = (*table, field)
            elif isinstance(table, dict) and isinstance(field, str):
                registers[a] = table.get(field, _UNKNOWN)
            else:
                registers.pop(a, None)
        elif op in ('CALL', 'TAILCALL'):
            function = registers.get(a)
            args = [registers.get(i, _UNKNOWN) for i in range(a + 1, a + b)]
            result = _UNKNOWN
            if function in (('Lumen', 'CreateMovie'), ('Lumen', 'CreateMovieByHash'), ('AALumen', 'Create')) and args:
                movie = _resource_hash(args[0])
                if movie is not None:
                    result = MovieHandle(movie)
            elif function == ('UI', 'GetHashId') and args:
                result = _resource_hash(args[0])
            elif isinstance(function, tuple) and function[0] in ('Lumen', 'AALumen'):
                key_index = _TEXT_BINDINGS.get(function[-1])
                if key_index is not None and len(args) > key_index and isinstance(args[0], MovieHandle):
                    key = _resource_hash(args[key_index])
                    if isinstance(args[1], str) and key is not None:
                        bindings.add(TextBinding(args[0].movie, args[1], key))
            # A Lua call may clobber the register window above its arguments.
            registers = {index: value for index, value in registers.items() if index < a}
            if c == 2:
                registers[a] = result
        elif op == 'CONCAT':
            parts = [registers.get(i) for i in range(b, c + 1)]
            registers[a] = ''.join(parts) if all(isinstance(part, str) for part in parts) else _UNKNOWN
        elif op not in ('SETUPVAL', 'JMP', 'EQ', 'LT', 'LE', 'TEST', 'RETURN', 'SETLIST', 'CLOSE'):
            registers.pop(a, None)
            if op == 'SELF':
                registers.pop(a + 1, None)

    for child in proto.children:
        _scan_prototype(child, globals_.copy(), assignments, bindings, title_menu)


def read_lua_text_bindings(data: bytes) -> set[TextBinding]:
    """Resolve literal movie creations and text registrations without executing Lua."""
    if not data.startswith(ACI_LUA_HEADER):
        return set()
    title_menu = b'aacomp_menu_select\x00' in data and b'ctrl_SetItem\x00' in data
    if not title_menu and not any(name.encode() + b'\x00' in data for name in _TEXT_BINDINGS):
        return set()
    try:
        proto = LuaChunk(data).prototype()
        assignments = defaultdict(set)
        _scan_prototype(proto, {}, assignments, set(), title_menu)
        globals_ = {name: next(iter(values)) for name, values in assignments.items() if len(values) == 1 and _UNKNOWN not in values}
        bindings: set[TextBinding] = set()
        _scan_prototype(proto, globals_, None, bindings, title_menu)
    except (IndexError, StructError, RecursionError) as error:
        raise ValueError('Invalid ACI Lua chunk.') from error
    return bindings
