import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.aci_game_event_tools.event_parser import EventText, TextIndex
from app.aci_text_tools.ace_text_builder import (
    build_ace_text_from_json,
    build_ace_text_from_paratranz_json,
    build_applied_paratranz_translation_charset_code_units,
    build_applied_paratranz_translation_charset_code_units_partitioned,
)
from app.aci_text_tools.ace_text_parser import (
    build_ulysses_ace_text_json_text, decode_encoded_act_text, display_act_text_code_units, is_encoded_act_text,
    parse_ace_text,
)
from app.tests.test_ace_text_merge import write_act


ENCODED_MARKER = 0xE020
DECODED_MARKER = 0xE021


def encode_act_text(text: str, seed: int = 1) -> str:
    payload = list(map(ord, text))
    total = len(payload) + seed
    key = ((total >> 19) ^ total ^ 0x5670) & 0xFFFF
    return chr(ENCODED_MARKER) + chr(seed) + ''.join(chr(unit ^ key) for unit in payload)


def code_units(text: str) -> list[int]:
    return list(map(ord, text))


class EncodedACETextTests(unittest.TestCase):
    def test_matches_the_game_decoder_key(self):
        # 0x5607 XOR 0x5672 ('u'), where 0x5672 = (1 + 1) ^ 0x5670 for the one-unit payload.
        self.assertEqual(
            decode_encoded_act_text([ENCODED_MARKER, 0x0001, 0x5607]),
            [ord('u')],
        )
        self.assertEqual(display_act_text_code_units([ENCODED_MARKER, 0x0001, 0x5607]), [ord('u')])
        self.assertIsNone(decode_encoded_act_text([ord('A')]))

    def test_uses_the_second_code_unit_as_the_seed(self):
        text = 'Seeded text'
        encoded = encode_act_text(text, seed=7)
        units = code_units(encoded)
        self.assertTrue(is_encoded_act_text(units))
        self.assertEqual(display_act_text_code_units(units), code_units(text))

    def test_decoded_runtime_marker_keeps_the_plain_payload(self):
        units = [DECODED_MARKER, 0x0001, *code_units('Already decoded')]
        self.assertFalse(is_encoded_act_text(units))
        self.assertEqual(decode_encoded_act_text(units), code_units('Already decoded'))
        self.assertEqual(display_act_text_code_units(units), code_units('Already decoded'))

    def test_parser_exposes_decoded_values_and_keeps_raw_code_units(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'encoded.act'
            encoded = encode_act_text('Protected line')
            write_act(path, [(7, encoded, 'Plain')], 1)

            entry = parse_ace_text(path).entries[0]
            self.assertEqual(entry.values, {'JP': 'Protected line', 'US': 'Plain'})
            self.assertEqual(entry.value_code_units['JP'], code_units(encoded))
            self.assertEqual(entry.value_code_units['US'], code_units('Plain'))

    def test_json_exports_use_decoded_text(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'encoded.act'
            encoded = encode_act_text('Protected line')
            write_act(path, [(7, encoded, encoded)], 1)
            container = parse_ace_text(path)

            payload = json.loads(build_ulysses_ace_text_json_text(container))
            self.assertEqual(payload['radio_7']['Values'], {'JP': 'Protected line', 'US': 'Protected line'})

            output = Path(directory) / 'rebuilt.act'
            exported = Path(directory) / 'exported.json'
            exported.write_text(build_ulysses_ace_text_json_text(container), encoding='utf-8')
            build_ace_text_from_json(container, exported, output)
            rebuilt = parse_ace_text(output).entries[0]
            self.assertEqual(rebuilt.values, {'JP': 'Protected line', 'US': 'Protected line'})
            self.assertEqual(rebuilt.value_code_units['US'], code_units('Protected line'))

    def test_paratranz_fallback_uses_decoded_source_text(self):
        with TemporaryDirectory() as directory:
            template_path = Path(directory) / 'template.act'
            translation_path = Path(directory) / 'translation.json'
            output = Path(directory) / 'translated.act'
            write_act(template_path, [(7, encode_act_text('Fallback'), '')], 1, ('US', 'JP'))
            translation_path.write_text(json.dumps([{'key': 'radio_7', 'translation': ''}]), encoding='utf-8')
            template = parse_ace_text(template_path)

            build_ace_text_from_paratranz_json(
                template, translation_path, output, target_language='US', fallback_language='JP',
            )
            rebuilt = parse_ace_text(output).entries[0]
            self.assertEqual(rebuilt.values['US'], 'Fallback')
            self.assertEqual(rebuilt.value_code_units['US'], code_units('Fallback'))

            options = dict(target_language='US', fallback_language='JP')
            expected_charset = list(dict.fromkeys(code_units('Fallback')))
            self.assertEqual(
                build_applied_paratranz_translation_charset_code_units(template, translation_path, **options),
                expected_charset,
            )
            self.assertEqual(
                build_applied_paratranz_translation_charset_code_units_partitioned(
                    template, translation_path, ['radio_*'], **options,
                ),
                (expected_charset, []),
            )

    def test_event_text_uses_decoded_act_values(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'announcement.act'
            encoded = encode_act_text('Notice body')
            write_act(path, [(7, encoded, encoded)], 1)
            index = TextIndex()
            warnings = []
            index.read([path], warnings)

            self.assertEqual(warnings, [])
            reference = EventText(TextIndex(), [], None, None).resolve(index, label='radio_7')
            self.assertEqual((reference.us, reference.jp), ('Notice body', 'Notice body'))

    def test_event_text_ignores_legacy_encoded_placeholders(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'placeholder.json'
            path.write_text(json.dumps([
                {'key': 'radio_7', 'translation': '', 'original': '[Encoded ACT text]'},
                {'key': 'radio_8', 'translation': '', 'original': '[[U+E020]][[U+0001]]x'},
            ]), encoding='utf-8')
            text = EventText(TextIndex(), [], None, path)
            self.assertEqual(text.translations, {})
