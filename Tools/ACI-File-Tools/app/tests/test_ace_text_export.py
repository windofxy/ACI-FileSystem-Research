import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.aci_text_tools.ace_text_parser import _json_string_from_code_units, _read_utf16be_code_units
from app.tests.test_ace_text_merge import report, write_act
from app.text_pages import export_text_batch, is_act_file


class ACETextExportTests(unittest.TestCase):
    def test_batch_probes_loose_files_but_skips_other_unpacked_resources(self):
        with TemporaryDirectory() as directory:
            source, target = (Path(directory) / name for name in ('source', 'target'))
            root = source / '0x00000001'
            write_act(root / '13.act', [(7, '', 'Typed ACT')], 1)
            write_act(root / 'loose.file', [(8, '', 'Loose ACT')], 1)
            (root / '12.nut').write_bytes(b'NTP3')
            (root / '12.metadata.json').write_text('{}', encoding='utf-8')

            with patch('app.text_pages.is_act_file', wraps=is_act_file) as probe:
                self.assertEqual(export_text_batch(source, target, True, report), (2, []))
            self.assertEqual({call.args[0].name for call in probe.call_args_list}, {'13.act', 'loose.file'})

    def test_export_preserves_code_units_at_unaligned_zero_bytes(self):
        # U+3000 followed by ASCII contains a pair of zero bytes across characters.
        data = bytes.fromhex('FF 30 00 00 22 00 5C E0 00 D8 00 00 0A 00 00')
        units = _read_utf16be_code_units(data, 1)
        self.assertEqual(units, [0x3000, 0x22, 0x5C, 0xE000, 0xD800, 0x0A])
        self.assertEqual(json.loads(_json_string_from_code_units(units)), '\u3000"\\[[U+E000]][[U+D800]][[U+000A]]')

    def test_batch_paratranz_export_labels_encoded_text_and_preserves_translation_progress(self):
        with TemporaryDirectory() as directory:
            source, target = (Path(directory) / name for name in ('source', 'target'))
            marked = '\ue020\x01\u5607'
            write_act(source / 'events.act', [(7, marked, marked), (8, '日本語', marked), (9, '通常', 'Plain')], 1)
            target.mkdir()
            (target / 'Total.paratranz.json').write_text(json.dumps([
                {'key': 'radio_7', 'translation': '译文', 'stage': 3},
            ]), encoding='utf-8')

            self.assertEqual(export_text_batch(source, target, True, report), (1, []))
            for name in ('events.act.paratranz.json', 'Total.paratranz.json'):
                marked_row, mixed_row, plain_row = json.loads((target / name).read_text(encoding='utf-8'))
                self.assertEqual(marked_row, {
                    'key': 'radio_7', 'original': '[Encoded ACT text]', 'context': '[Encoded ACT text]',
                    'translation': '译文', 'stage': 3,
                })
                self.assertEqual((mixed_row['original'], mixed_row['context']), ('[Encoded ACT text]', '日本語'))
                self.assertEqual((plain_row['original'], plain_row['context']), ('Plain', '通常'))

    def test_batch_paratranz_export_takes_translations_and_stages_from_total(self):
        with TemporaryDirectory() as directory:
            source, target = (Path(directory) / name for name in ('source', 'target'))
            write_act(source / 'folder' / 'sample.act', [
                (7, '新上下文', 'New original'),
                (7, '重复项', 'Different line'),
                (8, '新增', 'New entry'),
                (11, '未翻译', 'Untranslated'),
            ], 1)
            write_act(source / 'another.act', [(10, '另一文件', 'Another file')], 1)
            target.mkdir()
            (target / 'folder_sample.act.paratranz.json').write_text(json.dumps([
                {'key': 'radio_7', 'translation': '单文件译文', 'stage': 1},
                {'key': 'radio_8', 'translation': '仅在单文件中', 'stage': 2},
            ]), encoding='utf-8')
            (target / 'Total.paratranz.json').write_text(json.dumps([
                {'key': 'radio_7#2', 'translation': '第二条'},
                {'key': 'radio_9', 'translation': '旧条目'},
                {'key': 'radio_7', 'original': 'Old original', 'translation': '汇总译文', 'context': 'Old context', 'stage': 3},
                {'key': 'radio_10', 'translation': '另一条汇总译文', 'stage': 2},
                {'key': 'radio_11', 'translation': '', 'stage': 0},
            ]), encoding='utf-8-sig')

            self.assertEqual(export_text_batch(source, target, True, report), (2, []))
            for name in ('folder_sample.act.paratranz.json', 'Total.paratranz.json'):
                rows = {row['key']: row for row in json.loads((target / name).read_text(encoding='utf-8'))}
                self.assertNotIn('radio_9', rows)
                self.assertEqual(rows['radio_7'], {
                    'key': 'radio_7', 'original': 'New original', 'translation': '汇总译文', 'context': '新上下文', 'stage': 3,
                })
                self.assertEqual(rows['radio_7#2']['translation'], '第二条')
                self.assertEqual(rows['radio_8']['translation'], '')
                self.assertNotIn('stage', rows['radio_8'])
                self.assertEqual(rows['radio_11']['translation'], '')
                self.assertEqual(rows['radio_11']['stage'], 0)
            other, = json.loads((target / 'another.act.paratranz.json').read_text(encoding='utf-8'))
            self.assertEqual(other['translation'], '另一条汇总译文')
            self.assertEqual(other['stage'], 2)

    def test_batch_paratranz_export_rejects_invalid_total_before_overwriting_files(self):
        with TemporaryDirectory() as directory:
            source, target = (Path(directory) / name for name in ('source', 'target'))
            write_act(source / 'first.act', [(7, '原文', 'Original')], 1)
            write_act(source / 'second.act', [(8, '原文', 'Original')], 1)
            target.mkdir()
            prior_file = target / 'first.act.paratranz.json'
            prior_data = b'[{"key":"radio_7","translation":"Old translation"}]'
            prior_file.write_bytes(prior_data)
            total = target / 'Total.paratranz.json'
            total_data = b'[{"key":"radio_7","translation":42}]'
            total.write_bytes(total_data)

            with self.assertRaisesRegex(ValueError, r'Total\.paratranz\.json.*non-string translation'):
                export_text_batch(source, target, True, report)
            self.assertEqual(prior_file.read_bytes(), prior_data)
            self.assertEqual(total.read_bytes(), total_data)
            self.assertFalse((target / 'second.act.paratranz.json').exists())
