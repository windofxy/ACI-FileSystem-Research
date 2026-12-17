from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.aci_lua import ACI_LUA_HEADER, _java, compile_aci_lua, decompile_aci_lua
from app.lua_editor import decode_lua_source, encode_lua_source, load_lua, write_lua_source


class LuaEditorSourceTests(unittest.TestCase):
    def test_decode_and_encode_preserve_utf8_bom_and_crlf(self):
        original = b'\xef\xbb\xbflocal name = "Ace Combat"\r\nprint(name)\r\n'

        text, has_bom, newline = decode_lua_source(original)
        rebuilt = encode_lua_source(text, has_bom=has_bom, newline=newline)

        self.assertEqual(text, 'local name = "Ace Combat"\nprint(name)\n')
        self.assertEqual(rebuilt, original)

    def test_decode_preserves_utf8_without_bom(self):
        text, has_bom, newline = decode_lua_source('local label = "始"\n'.encode('utf-8'))

        self.assertEqual(text, 'local label = "始"\n')
        self.assertFalse(has_bom)
        self.assertEqual(newline, '\n')

    def test_compiled_lua_bytecode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'compiled Lua bytecode'):
            decode_lua_source(b'\x1bLuaQ\x00\x01\x04\x04\x04\x08\x00')

    def test_non_utf8_source_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'UTF-8'):
            decode_lua_source(b'local name = "\xff"')

    def test_saving_source_cannot_replace_bytecode(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / '1.lua'
            path.write_bytes(ACI_LUA_HEADER)
            with self.assertRaisesRegex(ValueError, 'replace bytecode'):
                write_lua_source(path, b'return true')
            self.assertEqual(path.read_bytes(), ACI_LUA_HEADER)

    def test_unsupported_bytecode_is_rejected_before_running_decompiler(self):
        with self.assertRaisesRegex(ValueError, 'ACI Lua 5.1'):
            decompile_aci_lua(b'\x1bLuaR')

    def test_compiler_accepts_decompiler_labels_and_emits_aci_header(self):
        data = compile_aci_lua('local x = 1\ngoto done\nx = 0\n::done::\nreturn x')
        self.assertEqual(data[:12], ACI_LUA_HEADER)

    def test_compiler_rejects_jumps_into_local_scope(self):
        with self.assertRaisesRegex(ValueError, 'enters the scope of a local'):
            compile_aci_lua('goto done\nlocal x = 1\n::done::\nreturn x')

    def test_bytecode_opens_and_can_round_trip_through_source_and_assembly(self):
        try:
            _java()
        except ValueError as error:
            self.skipTest(str(error))
        data = compile_aci_lua('return "test"')
        with TemporaryDirectory() as folder:
            path = Path(folder) / '1.lua'
            path.write_bytes(data)
            source = load_lua(path)
            listing = load_lua(path, disassemble=True)
        self.assertTrue(source.bytecode)
        self.assertIn('"test"', source.text)
        self.assertTrue(compile_aci_lua(source.text).startswith(ACI_LUA_HEADER))
        self.assertTrue(listing.assembly)
        self.assertEqual(compile_aci_lua(listing.text, assembly=True), data)


if __name__ == '__main__':
    unittest.main()
