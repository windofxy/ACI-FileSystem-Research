import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.aci_text_tools.ace_text_builder import ACETextJsonImport, build_ace_text_binary
from app.aci_text_tools.ace_text_merge import SHARED_ACTS, MergeSource, apply_merge, prepare_folder_merge, prepare_merge
from app.aci_text_tools.ace_text_parser import (
    ACETextContainer, ACETextEntry, ACETextHeader, ACETextLanguage, ACETextTextRef, parse_ace_text,
)
from app.localization import write_file


def write_act(path, rows, version, language_order=('JP', 'US')):
    languages = [ACETextLanguage(name, index) for index, name in enumerate(language_order)]
    header = ACETextHeader(b'ACT\0', 1, version, True, len(languages), len(rows), len(rows), 0, 0, 0)
    texts = [ACETextTextRef(index, '', 0, [0] * len(languages)) for index in range(len(rows))]
    entries = [
        ACETextEntry(key, f'radio_{key}', 0, index, '', 0, [], {}, {})
        for index, (key, _, _) in enumerate(rows)
    ]
    values = {
        index: {name: list(map(ord, {'JP': jp, 'US': us, 'FR': 'Français'}[name])) for name in language_order}
        for index, (_, jp, us) in enumerate(rows)
    }
    template = ACETextContainer(str(path), header, languages, texts, [], entries)
    path.parent.mkdir(parents=True, exist_ok=True)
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
            translated.with_suffix('.metadata.json').write_text('{}', encoding='utf-8')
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

    def test_folder_merge_preserves_shared_translations_and_can_repeat(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, output = root / 'reference', root / 'output'
            mission = Path('0x00000001/13.act')
            excluded = Path('0x00000002/13.act')
            sources = [*SHARED_ACTS, ('Mission', mission)]
            for key, (_, path) in enumerate([*sources, ('Excluded', excluded)], 1):
                order = ('JP', 'US', 'FR') if key <= 3 else ('US', 'JP')
                write_act(reference / path, [(key, '原版', 'Stock')], key, order)
                write_act(output / path, [(key, f'译文{key}', 'Stock')], key, order)
            (output / mission.with_suffix('.metadata.json')).write_text('{}', encoding='utf-8')
            excluded_data = (output / excluded).read_bytes()

            plan = prepare_folder_merge(reference, output, sources, restore=True, report=report)
            self.assertEqual(plan.restore, {(output / mission): reference / mission})
            self.assertEqual(plan.delete, set())
            self.assertEqual([target.added_rows for target in plan.outputs], [4, 4, 4, 4])
            backup = apply_merge(plan, root / 'backup', report)
            self.assertTrue((backup / 'files.json').is_file())
            for _, path in SHARED_ACTS:
                act = parse_ace_text(output / path)
                self.assertEqual([row.values['JP'] for row in act.entries], [f'译文{key}' for key in range(1, 6)])
                self.assertTrue(all(not act.entries[-1].text_offsets[language.index]
                                    for language in act.languages if language.name != 'JP'))
            self.assertEqual((output / mission).read_bytes(), (reference / mission).read_bytes())
            self.assertEqual((output / excluded).read_bytes(), excluded_data)

            plan = prepare_folder_merge(reference, output, sources, restore=True, report=report)
            self.assertIsNone(apply_merge(plan, root / 'backup', report))

    def test_common_text_targets_update_stock_slots_and_use_their_own_languages(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, output = root / 'reference', root / 'output'
            menu, sfx, common, common_jp = (path for _, path in SHARED_ACTS)
            stock_rows = [(1, '原名', 'Name'), (2, '原文', 'Other')]
            translated_rows = [(1, '远东战线', 'Name'), (2, '另一译文', 'Other')]
            for path in (menu, sfx, common, common_jp):
                langs = ('US', 'JP') if path == common_jp else ('JP', 'US', 'FR')
                write_act(reference / path, stock_rows, 10, langs)
            write_act(output / menu, translated_rows, 20, ('JP', 'US', 'FR'))
            write_act(output / common, [stock_rows[0], (2, '已有译文', 'Other')], 10, ('JP', 'US', 'FR'))

            plan = prepare_folder_merge(reference, output, [SHARED_ACTS[0], SHARED_ACTS[-1]],
                                        restore=True, report=report)
            self.assertEqual(plan.restore, {})
            self.assertEqual(plan.delete, set())
            self.assertFalse((output / common_jp).exists())
            self.assertEqual(plan.outputs[2].updated_rows, 1)
            self.assertIn('differs from the base ACT', plan.outputs[2].conflicts[0])
            self.assertEqual(plan.outputs[3].updated_rows, 2)
            apply_merge(plan, root / 'backup', report)

            for path, translated in ((common, '已有译文'), (common_jp, '另一译文')):
                act = parse_ace_text(output / path)
                self.assertEqual(act.header.data_version, 10)
                self.assertEqual([entry.values['JP'] for entry in act.entries], ['远东战线', translated])
                self.assertEqual([entry.values['US'] for entry in act.entries], ['Name', 'Other'])
            self.assertEqual([language.name for language in parse_ace_text(output / common_jp).languages], ['US', 'JP'])

    def test_folder_merge_deletes_acts_without_metadata_and_prunes_empty_fhm_directories(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, output = root / 'reference', root / 'output'
            generated = Path('0x00000003/0/13.act')
            unchanged = Path('0x00000004/13.act')
            rows = [(path, '译文') for _, path in SHARED_ACTS] + [(generated, '生成'), (unchanged, '原版')]
            for key, (path, text) in enumerate(rows, 1):
                write_act(reference / path, [(key, '原版', 'Stock')], key)
                write_act(output / path, [(key, text, 'Stock')], key)
            generated_act = output / generated
            unchanged_act = output / unchanged
            before = generated_act.read_bytes()
            unchanged_before = unchanged_act.read_bytes()
            retained_file = unchanged_act.with_name('12.file')
            retained_file.write_bytes(b'payload')
            unrelated_root = output / '0x00000005'
            unrelated_root.mkdir()

            plan = prepare_folder_merge(
                reference, output, list(SHARED_ACTS) + [('Generated', generated), ('Unchanged', unchanged)],
                restore=True, report=report,
            )

            self.assertEqual(plan.restore, {})
            self.assertEqual(plan.delete, {generated_act, unchanged_act})
            backup = apply_merge(plan, root / 'backup', report)

            self.assertFalse(generated_act.exists())
            self.assertFalse(unchanged_act.exists())
            self.assertFalse((output / generated.parts[0]).exists())
            self.assertEqual(retained_file.read_bytes(), b'payload')
            self.assertTrue(unrelated_root.is_dir())
            self.assertTrue((reference / generated).is_file())
            saved = json.loads((backup / 'files.json').read_text(encoding='utf-8'))
            self.assertEqual((backup / saved[str(generated_act)]).read_bytes(), before)
            self.assertEqual((backup / saved[str(unchanged_act)]).read_bytes(), unchanged_before)

    def test_folder_merge_rejects_metadata_changed_after_preview(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, output = root / 'reference', root / 'output'
            generated = Path('0x00000003/13.act')
            rows = [(path, '译文') for _, path in SHARED_ACTS] + [(generated, '生成')]
            for key, (path, text) in enumerate(rows, 1):
                write_act(reference / path, [(key, '原版', 'Stock')], key)
                write_act(output / path, [(key, text, 'Stock')], key)
            metadata = output / generated.with_suffix('.metadata.json')
            metadata.write_text('{}', encoding='utf-8')
            plan = prepare_folder_merge(reference, output, list(SHARED_ACTS) + [('Generated', generated)],
                                        restore=True, report=report)
            metadata.write_text('{"changed": true}', encoding='utf-8')

            with self.assertRaisesRegex(ValueError, 'changed since the preview'):
                apply_merge(plan, root / 'backup', report)
            self.assertTrue((output / generated).is_file())

    def test_failed_shared_write_rolls_back_previous_shared_acts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, output = root / 'reference', root / 'output'
            sources = list(SHARED_ACTS)
            for key, (_, path) in enumerate(sources, 1):
                write_act(reference / path, [(key, '原版', 'Stock')], 1)
                write_act(output / path, [(key, '翻译', 'Stock')], 1)
            original_bytes = {output / path: (output / path).read_bytes() for _, path in sources}
            plan = prepare_folder_merge(reference, output, sources, restore=False, report=report)
            self.assertEqual([target.added_rows for target in plan.outputs], [3, 3, 3, 3])

            def fail_last(path, writer):
                if path == plan.outputs[-1].output:
                    raise OSError('simulated final output failure')
                return write_file(path, writer)

            with patch('app.aci_text_tools.ace_text_merge.write_file', side_effect=fail_last):
                with self.assertRaisesRegex(OSError, 'simulated final output failure'):
                    apply_merge(plan, root / 'backup', report)
            self.assertEqual({path: path.read_bytes() for path in original_bytes}, original_bytes)
