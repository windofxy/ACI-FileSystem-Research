from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.aci_text_tools.ace_text_builder import ACETextJsonImport, build_ace_text_binary
from app.aci_text_tools.ace_text_merge import MergeSource, apply_merge, prepare_merge
from app.aci_text_tools.ace_text_parser import (
    ACETextContainer, ACETextEntry, ACETextHeader, ACETextLanguage, ACETextTextRef, parse_ace_text,
)


def write_act(path, rows, version):
    languages = [ACETextLanguage('JP', 0), ACETextLanguage('US', 1)]
    header = ACETextHeader(b'ACT\0', 1, version, True, 2, len(rows), len(rows), 0, 0, 0)
    texts = [ACETextTextRef(index, '', 0, [0, 0]) for index in range(len(rows))]
    entries = [
        ACETextEntry(key, f'radio_{key}', 0, index, '', 0, [], {}, {})
        for index, (key, _, _) in enumerate(rows)
    ]
    values = {
        index: {'JP': list(map(ord, jp)), 'US': list(map(ord, us))}
        for index, (_, jp, us) in enumerate(rows)
    }
    template = ACETextContainer(str(path), header, languages, texts, [], entries)
    path.write_bytes(build_ace_text_binary(template, ACETextJsonImport(str(path), {}, values), template_data=b''))


def report(*_):
    pass


class ACETextMergeTests(unittest.TestCase):
    def test_merge_skips_different_duplicate_texts_and_restores_originals(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            base, original, translated = (root / name for name in ('base.act', 'original.act', 'translated.act'))
            write_act(base, [(1, 'HUD', 'HUD')], 4)
            write_act(original, [(2, '原', 'Start'), (2, '原', 'Start'), (3, '原甲', 'One'), (3, '原乙', 'Two')], 7)
            write_act(translated, [(2, '开始', 'Start'), (2, '开始', 'Start'), (3, '甲', 'One'), (3, '乙', 'Two')], 7)
            before = translated.read_bytes()
            plan = prepare_merge(base, [MergeSource('Mission', original, translated)], base, restore=True, report=report)

            self.assertEqual(plan.data_version, 8)
            self.assertEqual(plan.merged_hashes, 1)
            self.assertEqual(plan.added_rows, 1)
            self.assertEqual(len(plan.conflicts), 1)
            self.assertIn('0x00000003', plan.conflicts[0])
            backup = apply_merge(plan, root / 'backup', report)

            merged = parse_ace_text(base)
            self.assertEqual([entry.hash_value for entry in merged.entries], [1, 2])
            self.assertEqual(merged.entries[0].values, {'JP': 'HUD', 'US': 'HUD'})
            self.assertEqual(merged.entries[1].values['JP'], '开始')
            self.assertEqual(merged.entries[1].text_offsets[1], 0)
            self.assertEqual(original.read_bytes(), translated.read_bytes())
            self.assertEqual((backup / '001-translated.act').read_bytes(), before)

    def test_merge_rejects_a_changed_path_after_preview(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            base, original, translated = (root / name for name in ('base.act', 'original.act', 'translated.act'))
            write_act(base, [(1, 'HUD', 'HUD')], 4)
            write_act(original, [(2, '原', 'Start')], 7)
            write_act(translated, [(2, '开始', 'Start')], 7)
            plan = prepare_merge(base, [MergeSource('Mission', original, translated)], base, restore=True, report=report)
            before = base.read_bytes()
            write_act(translated, [(2, '再开始', 'Start')], 7)

            with self.assertRaisesRegex(ValueError, 'changed since the preview'):
                apply_merge(plan, root / 'backup', report)
            self.assertEqual(base.read_bytes(), before)
            self.assertEqual(parse_ace_text(translated).entries[0].values['JP'], '再开始')
