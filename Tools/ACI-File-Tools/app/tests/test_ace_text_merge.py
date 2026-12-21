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

    def test_folder_merge_preserves_both_shared_translations_and_can_repeat(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, output = root / 'reference', root / 'output'
            menu, sfx = (path for _, path in SHARED_ACTS)
            mission = Path('0x00000001/13.act')
            excluded = Path('0x00000002/13.act')
            sources = [('Menu', menu), ('SFX', sfx), ('Mission', mission)]
            for path, key, jp in ((menu, 1, '标题'), (sfx, 2, '共享'), (mission, 3, '任务'), (excluded, 4, '排除')):
                order = ('US', 'JP') if path in (mission, excluded) else ('JP', 'US', 'FR')
                write_act(reference / path, [(key, '原版', 'Stock')], key, order)
                write_act(output / path, [(key, jp, 'Stock')], key, order)
            (output / mission.with_suffix('.metadata.json')).write_text('{}', encoding='utf-8')
            excluded_data = (output / excluded).read_bytes()

            plan = prepare_folder_merge(reference, output, sources, restore=True, report=report)
            self.assertEqual(plan.restore, {(output / mission): reference / mission})
            self.assertEqual(plan.delete, set())
            self.assertEqual([target.added_rows for target in plan.outputs], [2, 2])
            backup = apply_merge(plan, root / 'backup', report)
            self.assertTrue((backup / 'files.json').is_file())
            for path in (menu, sfx):
                act = parse_ace_text(output / path)
                self.assertEqual([row.values['JP'] for row in act.entries], ['标题', '共享', '任务'])
                self.assertEqual(act.entries[-1].text_offsets[1:], [0, 0])
            self.assertEqual((output / mission).read_bytes(), (reference / mission).read_bytes())
            self.assertEqual((output / excluded).read_bytes(), excluded_data)

            plan = prepare_folder_merge(reference, output, sources, restore=True, report=report)
            self.assertIsNone(apply_merge(plan, root / 'backup', report))

    def test_folder_merge_deletes_acts_without_metadata_and_prunes_empty_fhm_directories(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, output = root / 'reference', root / 'output'
            menu, sfx = (path for _, path in SHARED_ACTS)
            generated = Path('0x00000003/0/13.act')
            unchanged = Path('0x00000004/13.act')
            for path, key, text in (
                (menu, 1, '标题'), (sfx, 2, '共享'), (generated, 3, '生成'), (unchanged, 4, '原版'),
            ):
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
            self.assertEqual((backup / '002-13.act').read_bytes(), before)
            self.assertEqual((backup / '003-13.act').read_bytes(), unchanged_before)
            self.assertTrue((backup / 'files.json').is_file())

    def test_folder_merge_rejects_metadata_changed_after_preview(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, output = root / 'reference', root / 'output'
            menu, sfx = (path for _, path in SHARED_ACTS)
            generated = Path('0x00000003/13.act')
            for path, key, text in ((menu, 1, '标题'), (sfx, 2, '共享'), (generated, 3, '生成')):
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

    def test_failed_second_shared_write_rolls_back_first_shared_act(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reference, output = root / 'reference', root / 'output'
            sources = list(SHARED_ACTS)
            for key, (_, path) in enumerate(sources, 1):
                write_act(reference / path, [(key, '原版', 'Stock')], 1)
                write_act(output / path, [(key, '翻译', 'Stock')], 1)
            original_bytes = {output / path: (output / path).read_bytes() for _, path in sources}
            plan = prepare_folder_merge(reference, output, sources, restore=False, report=report)
            self.assertEqual([target.added_rows for target in plan.outputs], [1, 1])

            def fail_second(path, writer):
                if path == plan.outputs[1].output:
                    raise OSError('simulated second output failure')
                return write_file(path, writer)

            with patch('app.aci_text_tools.ace_text_merge.write_file', side_effect=fail_second):
                with self.assertRaisesRegex(OSError, 'simulated second output failure'):
                    apply_merge(plan, root / 'backup', report)
            self.assertEqual({path: path.read_bytes() for path in original_bytes}, original_bytes)
