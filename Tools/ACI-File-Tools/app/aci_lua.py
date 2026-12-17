from __future__ import annotations

import os
from pathlib import Path
from shutil import which
import subprocess
from tempfile import TemporaryDirectory


LUA_BYTECODE_SIGNATURE = b'\x1bLua'
ACI_LUA_HEADER = bytes.fromhex('1b4c75615100010404040800')
TOOL_DIR = Path(__file__).resolve().parent / 'thirdparty' / 'aci-lua'
PORTABLE_JAVA = TOOL_DIR.parents[2] / 'config' / 'lua-java'


def _run(command: list[str | Path], folder: Path) -> bytes:
    try:
        result = subprocess.run(
            command, cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError('The Lua tool timed out after 60 seconds.') from error
    if result.returncode:
        details = (result.stderr or result.stdout).decode('utf-8', errors='replace').strip()
        raise ValueError(details[:4000] or f'The Lua tool exited with code {result.returncode}.')
    return result.stdout


def _java() -> str | Path:
    name = 'java.exe' if os.name == 'nt' else 'java'
    portable = PORTABLE_JAVA / 'bin' / name
    if portable.is_file():
        return portable
    if java_home := os.environ.get('JAVA_HOME'):
        executable = Path(java_home) / 'bin' / name
        if executable.is_file():
            return executable.resolve()
    if executable := which(name):
        return Path(executable).resolve()
    raise ValueError('Install Java 8 or newer, or extract a portable Java runtime to config/lua-java.')


def decompile_aci_lua(data: bytes, *, disassemble: bool = False) -> str:
    if not data.startswith(ACI_LUA_HEADER):
        raise ValueError('Expected an ACI Lua 5.1 bytecode file (32-bit sizes, little-endian).')
    jar = TOOL_DIR / 'unluac-1.3.0.jar'
    with TemporaryDirectory(prefix='aci-lua-') as temporary:
        folder = Path(temporary)
        (folder / 'input.lua').write_bytes(data)
        args = [_java(), '-Xmx256m', '-jar', jar]
        if disassemble:
            args.append('--disassemble')
        args.append('input.lua')
        output = _run(args, folder)
    return output.decode('utf-8').replace('\r\n', '\n')


def compile_aci_lua(source: str, *, assembly: bool = False) -> bytes:
    with TemporaryDirectory(prefix='aci-lua-') as temporary:
        folder = Path(temporary)
        (folder / 'source.lua').write_bytes(source.encode('utf-8'))
        if assembly:
            _run([_java(), '-Xmx256m', '-jar', TOOL_DIR / 'unluac-1.3.0.jar',
                  '--assemble', 'source.lua', '-o', 'compiled.lua'], folder)
        else:
            _run([TOOL_DIR / 'luac-aci.exe', '-s', '-o', 'compiled.lua', 'source.lua'], folder)
        data = (folder / 'compiled.lua').read_bytes()
        if not data.startswith(ACI_LUA_HEADER):
            raise ValueError('The tool produced bytecode outside the ACI Lua 5.1 format.')
        _run([TOOL_DIR / 'luac-aci.exe', '-p', 'compiled.lua'], folder)
    return data
