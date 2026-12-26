from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory
import unittest

from app.aci_font_tools.ace_text_charset import (
    includes_unresolved_ace_text_codepoints, replace_ace_text_codepoints, scan_ace_text_charsets,
)
from app.aci_font_tools.lmb_text import parse_lmb_movie
from app.aci_font_tools.uifont_parser import BLOCK_HEADER_SIZE, parse_uifont
from app.aci_hash import aci_hash
from app.aci_lua import compile_aci_lua
from app.font_create import read_presets
from app.tests.test_ace_text_merge import report, write_act


def tag(kind, *words):
    return pack(f'>II{len(words)}I', kind, len(words), *words)


def edit_text(symbol, font_size):
    words = [symbol, 0, 3, 0] + [0] * 12
    words[11] = int.from_bytes(pack('>f', font_size), 'big')
    return tag(0x25, *words)


def movie():
    names = [b'dt_001', b'type_title', b'type_other', b'Futura MdCn BT']
    strings = b''.join(pack('>I', len(name)) + name + bytes(-len(name) % 4) for name in names)
    return b''.join((
        b'LMB\x00' + bytes(60), pack('>II', 0xF001, 7 + len(strings) // 4), bytes(28), strings,
        tag(0xF00A, 0), tag(0x0A, 1, 0, 0, 6, 0, 0),
        tag(0x27, 1), tag(0x2B, 4, 61), tag(0x2B, 5, 64),
        tag(0xF105, 61, 1), tag(0x04, 2, 0, 0, 3),
        tag(0xF105, 64, 1), tag(0x04, 3, 0, 0, 3),
        edit_text(2, 28), edit_text(3, 20), tag(0xFF00),
    ))


def write_fonts(path, names):
    start = 0x10 + 4 * len(names)
    data = bytearray(start + BLOCK_HEADER_SIZE * len(names))
    data[:4] = b'ACF\x00'
    data[0x0F] = len(names)
    for index, name in enumerate(names):
        offset = start + index * BLOCK_HEADER_SIZE
        pack_into('>I', data, 0x10 + index * 4, offset)
        data[offset:offset + len(name)] = name.encode('ascii')
    path.write_bytes(data)


class ACETextCharsetTests(unittest.TestCase):
    def test_unresolved_codepoints_target_r40_and_smaller_r_font_blocks(self):
        for name in (
            'A_OTF_Shin_Go_Pr5_R16', 'A_OTF_Shin_Go_Pr5_R20', 'A_OTF_Shin_Go_Pr5_R20_radio',
            'A_OTF_Shin_Go_Pr5_R30_radio', 'A_OTF_Shin_Go_Pr5_R40',
        ):
            with self.subTest(name=name):
                self.assertTrue(includes_unresolved_ace_text_codepoints(name))
        for name in ('A_OTF_Shin_Go_Pr5_R41', 'Futura_MdCn_BT20', 'HUD_40'):
            with self.subTest(name=name):
                self.assertFalse(includes_unresolved_ace_text_codepoints(name))

        unresolved = {ord('未'), ord('确')}
        self.assertEqual(
            replace_ace_text_codepoints([ord('A'), ord('旧')], {ord('译')} | unresolved, unresolved),
            [ord('A'), ord('未'), ord('确'), ord('译')],
        )

    def test_existing_preset_copies_the_old_folder_to_content(self):
        presets, _ = read_presets({'presets': [
            {'ace_text_reference_dir': 'old/path'},
            {'ace_text_reference_dir': 'ref/path', 'ace_text_content_dir': 'text/path'},
        ]})
        self.assertEqual(presets[0]['ace_text_content_dir'], 'old/path')
        self.assertEqual(presets[1]['ace_text_content_dir'], 'text/path')

    def test_lmb_frame_uses_the_named_placement_and_font_size(self):
        lmb = parse_lmb_movie(movie())
        self.assertEqual(lmb.requested_fonts('dt_001', 'type_title'), {'Futura_MdCn_BT28'})
        self.assertEqual(lmb.requested_fonts('dt_001', None), {'Futura_MdCn_BT20', 'Futura_MdCn_BT28'})

    def test_hud_fallback_uses_original_keys_in_both_merged_acts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, content = root / 'original', root / 'translation'
            reference.mkdir()
            template = reference / 'common.uifont'
            hud_fonts = ('HUD_12', 'HUD_14', 'HUD_18', 'HUD_22')
            write_fonts(template, (*hud_fonts, 'A_OTF_Shin_Go_Pr5_R20'))
            score = aci_hash('HUD_MISSION_SCORE')
            other = aci_hash('UnresolvedMenuText')
            sfx = Path('0xe1a4891d/10/1.act')
            menu = Path('0x375ba2dc/0/160.act')
            write_act(reference / sfx, [(score, 'SCORE', '')], 0x5F8E00D8)
            write_act(content / sfx, [(score, '分数', ''), (other, '未', '')], 0x5F8E0174)
            write_act(content / menu, [(score, '得分', '')], 0x5F8E0173)

            result = scan_ace_text_charsets(reference, content, parse_uifont(template), report)

            self.assertEqual(result.by_font, {name: set(map(ord, '分数得')) for name in hud_fonts})
            self.assertEqual(result.matched_count, 2)
            self.assertEqual(result.unresolved_count, 1)
            self.assertEqual(result.unresolved_codepoints, {ord('未')})

    def test_sparse_content_uses_original_bindings_and_per_language_afs(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, content = root / 'original', root / 'translation'
            common = reference / '0xdec73b58' / '0'
            menu = reference / '0x375ba2dc' / '0'
            (common / '11').mkdir(parents=True)
            menu.mkdir(parents=True)
            template = common / 'common.uifont'
            bt20, bt26, bt28 = ('Futura_MdCn_BT20', 'Futura_MdCn_BT26', 'Futura_MdCn_BT28')
            radio = 'A_OTF_Shin_Go_Pr5_R20_radio'
            write_fonts(template, (bt20, bt26, bt28, radio))
            (common / '11/0.lar').write_bytes(b'LAR ' + pack('>I', aci_hash('menu_select_item')))
            (common / '11/1.file').write_bytes(movie())
            routes = [(bt28, b'JP', bt26), (bt28, b'US', bt20), (bt20, b'JP', bt20), (bt20, b'US', bt20)]
            (common / '1.afs').write_bytes(pack('>4sIIHHI', b'AFS\0', 1, 1, 1, len(routes), 20) + b''.join(
                pack('>I4sI', aci_hash(source), lang, aci_hash(target)) for source, lang, target in routes
            ))
            (menu / '1.lua').write_bytes(compile_aci_lua(
                'local id = AACmn.CreateScript("aacomp_menu_select")\n'
                'AACmn.CallScriptFunction(id, "ctrl_SetItem", {_type="title", _textId="MenuItem_Title_001"})\n'
                'local movie = Lumen.CreateMovie("menu_select_item")\n'
                'Lumen.RegistTextId(movie, "dt_001", "OtherText", 0)\n'
            ))
            title, other, radio_key = map(aci_hash, ('MenuItem_Title_001', 'OtherText', 'Radio_test'))
            write_act(menu / '160.act', [(title, '旧', 'Before')], 10)
            write_act(reference / '0xb0000000/13.act', [(radio_key, '旧', 'Before')], 0x59870669)
            write_act(content / '0x375ba2dc/0/160.act', [(title, '始', 'Start'), (other, '未', 'Other')], 0x70000000)
            write_act(content / '0xe1a4891d/10/1.act', [(radio_key, '呼', 'Talk')], 0x70000001)
            result = scan_ace_text_charsets(reference, content, parse_uifont(template), report)
            self.assertEqual(result.by_font, {
                bt26: {ord('始')}, bt20: set(map(ord, 'StartOther')), radio: set(map(ord, '呼Talk')),
            })
            self.assertEqual(result.unresolved_count, 1)
            self.assertEqual(result.unresolved_codepoints, {ord('未')})
            self.assertEqual(
                replace_ace_text_codepoints(list(map(ord, 'A旧未')), result.by_font[bt26], result.unresolved_codepoints),
                list(map(ord, 'A未始')),
            )
