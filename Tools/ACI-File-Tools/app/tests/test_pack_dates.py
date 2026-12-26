from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.pack_dates import PackDates, load_pack_dates
from app.pac_builder import pack_directory_to_pac, preview_pac_pack_info
from app.pac_parser import (
    PAC_ARCHIVE_METADATA_FILE_NAME, _DPL_HEADER_STRUCT, _FHM_HEADER_STRUCT, get_child_container,
    get_item_payload, parse_fhm_container, parse_pac_file, parse_tss_file,
    read_fhm_blob,
)
from app.packer import archive_output_path, pack_archive
from app.rpcs3_slot15 import SLOT_15_PATCH, SLOT_15_TSS
from app.tss_builder import load_tss_pack_source, pack_directory_to_tss_batch, preview_tss_batch_info


def write_reference(path, headers, *, wrapper=b''):
    directory = b''.join(
        _FHM_HEADER_STRUCT.pack(b'FHM\x01', 20101010, raw, *([0] * 12), hash_id, 0, deleted, 0)
        for hash_id, raw, deleted in headers
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(wrapper + _DPL_HEADER_STRUCT.pack(b'DPL\x01', 20101010, 0, len(headers), len(directory)) + directory)


def write_source(path):
    path.mkdir(parents=True)
    for index, (hash_id, deleted) in enumerate(((1, False), (2, False), (3, True))):
        root = path / f'0x{hash_id:08X}'
        if not deleted:
            root.mkdir()
        metadata = {'FHMHeader': {
            'Index': index, 'VersionRaw': 20101010, 'DateRaw': 2016010107, 'IsDeleted': deleted,
            'HashID': hash_id, 'GroupID': index, 'Seed': 0, 'FHMTableSize': 4, 'MemorySize': 4,
            'CPUMemorySize': 4, 'GPUMemorySize': 0, 'SharedMemorySize': 0,
            'CPUAlignment': 16, 'GPUAlignment': 0, 'SharedAlignment': 0,
            'DataOffset': 4096 * (index + 1), 'DiskSize': 20,
        }}
        root.with_suffix('.metadata.json').write_text(json.dumps(metadata), encoding='utf-8')


class PackDatesTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.reference = self.base / 'references'
        self.source = self.base / 'unpacked' / 'NPWR04428_00-0'
        write_source(self.source)

    def test_publish_current_date_without_a_reference(self):
        today = date.today()
        expected = today.year * 1_000_000 + today.month * 10_000 + today.day * 100 + 1
        target = self.base / 'out.pac'
        pack_directory_to_pac(self.source, target)
        archive = parse_pac_file(target)
        self.assertEqual(archive.header.date_raw, expected)
        self.assertEqual([header.date_raw for header in archive.fhm_headers], [expected] * 3)
        source = json.loads((self.source / '0x00000001.metadata.json').read_text())
        self.assertEqual(source['FHMHeader']['DateRaw'], 2016010107)

    def test_pac_and_tss_use_the_latest_date_per_hash_across_reference_archives(self):
        write_reference(self.reference / 'DATA00.PAC', [(1, 2023123107, False), (3, 2024123107, False)])
        write_reference(self.reference / 'nested' / 'NPWR04428_00-0.tss', [(1, 2024022899, True), (3, 2024010114, False)],
                        wrapper=b'GST444444\r\n')
        (self.reference / 'DATA99.PAC').write_bytes(b'region marker')
        (self.reference / 'nested' / 'DATA10.PAC').write_bytes(b'CPK ')
        dates = load_pack_dates(self.reference)
        expected = [2024022901, dates.current, 2025010101]

        pac = self.base / 'out.pac'
        self.assertEqual([root.date_raw for root in preview_pac_pack_info(self.source, dates=dates).roots], expected)
        pack_directory_to_pac(self.source, pac, dates=dates)
        self.assertEqual([header.date_raw for header in parse_pac_file(pac).fhm_headers], expected)

        write_source(self.source.with_name('NPWR04428_00-5'))
        self.assertEqual([[r.date_raw for r in info.pac_info.roots] for info in preview_tss_batch_info(self.source.parent, dates=dates)],
                         [expected, expected])
        outputs = pack_directory_to_tss_batch(self.source.parent, self.base / 'tss', dates=dates)
        self.assertEqual(len(outputs), 2)
        for index, output in enumerate(outputs):
            tss = parse_tss_file(output.output_path)
            self.assertEqual(tss.inner_offset, 11 if index == 0 else 0)
            self.assertEqual([header.date_raw for header in tss.pac_file.fhm_headers], expected)
            self.assertTrue(tss.pac_file.fhm_headers[2].is_deleted)

    def test_invalid_matching_reference_date_stops_the_build(self):
        write_reference(self.reference / 'bad-date.tss', [(1, 2024023101, False)])
        dates = load_pack_dates(self.reference)
        target = self.base / 'out.pac'
        with self.assertRaisesRegex(ValueError, r'Cannot advance DateRaw .* in .*bad-date\.tss'):
            pack_directory_to_pac(self.source, target, dates=dates)
        self.assertFalse(target.exists())

    def test_two_reference_folders_contribute_to_the_same_build(self):
        tss_reference = self.base / 'tss-reference'
        write_reference(self.reference / 'DATA00.PAC', [(1, 2023123107, False), (3, 2024123107, False)])
        write_reference(tss_reference / 'nested' / 'patch.tss', [(1, 2024022899, True), (3, 2024010114, False)])

        dates = load_pack_dates((self.reference, tss_reference))
        self.assertEqual([dates.for_root(hash_id) for hash_id in (1, 2, 3)], [2024022901, dates.current, 2025010101])

    def test_sparse_source_completes_roots_for_pac_and_compact_tss(self):
        original = self.source / '0x00000001'
        nested = original / '0'
        nested.mkdir()
        nested.with_suffix('.metadata.json').write_text(
            json.dumps({'FHMItemHeader': {'Index': 0, 'ItemType': 1}}), encoding='utf-8',
        )
        for folder, index, data in ((nested, 0, b'old'), (nested, 1, b'nested sibling'), (original, 1, b'root sibling')):
            (folder / f'{index}.bin').write_bytes(data)
            (folder / f'{index}.metadata.json').write_text(json.dumps({
                'FHMItemHeader': {'Index': index, 'ItemType': 0},
                'FHMItemDataHeader': {'Size': len(data), 'MemoryIndex': 0, 'MemoryType': 0, 'Alignment': 16},
            }), encoding='utf-8')
        sparse = self.base / 'sparse'
        changed = sparse / '0x00000001/0/0.bin'
        changed.parent.mkdir(parents=True)
        changed.write_bytes(b'new contents')
        (sparse / '0x00000002').mkdir()

        for kind in ('PAC', 'TSS'):
            with self.subTest(format=kind):
                target = self.base / f'sparse.{kind.lower()}'
                pack_archive(kind, sparse, target, None, overwrite=False, unpacked_reference=self.source,
                             compact_diff=(kind == 'TSS'))
                archive = parse_pac_file(target) if kind == 'PAC' else parse_tss_file(target).pac_file
                hashes = [header.hash_id for header in archive.fhm_headers]
                self.assertEqual(hashes, [1, 2] if kind == 'PAC' else [1])
                self.assertEqual(archive.fhm_headers[0].date_raw, load_pack_dates().current)
                blob = read_fhm_blob(archive, archive.fhm_headers[0])
                root = parse_fhm_container(blob)
                child = get_child_container(blob, root, 0)
                self.assertEqual([get_item_payload(blob, item) for item in child.items], [b'new contents', b'nested sibling'])
                self.assertEqual(get_item_payload(blob, root.items[1]), b'root sibling')

        self.assertEqual(list(sparse.rglob('*.json')), [])
        self.assertEqual((nested / '0.bin').read_bytes(), b'old')

    def test_packer_writes_one_tss_at_the_requested_file_path(self):
        write_reference(self.reference / 'DATA00.PAC', [(1, 2024123107, False)])
        output_path = self.base / 'output' / 'custom.pac'
        target = archive_output_path(str(output_path), 'TSS')
        output = pack_archive(
            'TSS', load_tss_pack_source(self.source), target, None, overwrite=False, reference_dirs=(self.reference,),
        )

        self.assertEqual(output, output_path.with_suffix('.tss'))
        self.assertEqual(list(output.parent.iterdir()), [output])
        tss = parse_tss_file(output)
        self.assertEqual(tss.inner_offset, 11)
        self.assertEqual(tss.pac_file.fhm_headers[0].date_raw, 2025010101)
        with self.assertRaisesRegex(ValueError, 'output file path'):
            archive_output_path(str(output.parent), 'TSS')

    def test_sparse_tss_uses_root_and_item_metadata_from_a_nested_reference_package(self):
        package_marker = {'Archive': {'FileName': 'NPWR04428_00-0.tss'}}
        (self.source / PAC_ARCHIVE_METADATA_FILE_NAME).write_text(json.dumps(package_marker), encoding='utf-8')
        root = self.source / '0x00000001'
        for index, data in enumerate((b'original', b'unchanged sibling')):
            (root / f'{index}.bin').write_bytes(data)
            (root / f'{index}.metadata.json').write_text(json.dumps({
                'FHMItemHeader': {'Index': index, 'ItemType': 0},
                'FHMItemDataHeader': {'Size': len(data), 'MemoryIndex': 0, 'MemoryType': 0, 'Alignment': 16},
            }), encoding='utf-8')
        sparse = self.base / 'NPWR04428_00-15'
        changed = sparse / '0x00000001' / '0.bin'
        changed.parent.mkdir(parents=True)
        changed.write_bytes(b'edited')
        target = self.base / 'nested-reference.tss'

        pack_archive('TSS', sparse, target, None, overwrite=False,
                     unpacked_reference=self.source.parent, compact_diff=True)

        archive = parse_tss_file(target).pac_file
        header, = archive.fhm_headers
        blob = read_fhm_blob(archive, header)
        self.assertEqual([get_item_payload(blob, item) for item in parse_fhm_container(blob).items],
                         [b'edited', b'unchanged sibling'])
        self.assertEqual(list(sparse.rglob('*.json')), [])

        other = self.source.with_name('NPWR04428_00-1')
        write_source(other)
        (other / PAC_ARCHIVE_METADATA_FILE_NAME).write_text(json.dumps({
            'Archive': {'FileName': 'NPWR04428_00-1.tss'},
        }), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, r'Multiple unpacked references for FHM 0x00000001'):
            load_tss_pack_source(sparse, reference_dir=self.source.parent)

    def test_slot_15_patch_uses_a_separate_file_and_requires_its_own_overwrite_approval(self):
        target = self.base / SLOT_15_TSS
        patch = target.with_suffix('.rpcs3.patch.yml')
        source = load_tss_pack_source(self.source)
        patch.write_text('existing patch', encoding='utf-8')

        with self.assertRaises(FileExistsError):
            pack_archive('TSS', source, target, None, overwrite=False, rpcs3_patch=True)
        self.assertFalse(target.exists())
        self.assertEqual(patch.read_text(encoding='utf-8'), 'existing patch')

        pack_archive('TSS', source, target, None, overwrite=False, rpcs3_patch=True, overwrite_patch=True)
        self.assertEqual(patch.read_text(encoding='utf-8'), SLOT_15_PATCH)
        self.assertIn('[ be32, 0x000B94C0, 0x60848001 ]', SLOT_15_PATCH)
        self.assertIn('[ alloc, 0x08400000, 0x1000 ]', SLOT_15_PATCH)
        self.assertIn('[ calloc, 0x001D9754, 46 ]', SLOT_15_PATCH)
        self.assertEqual(SLOT_15_PATCH.count('[ be32, 0x001D9758,'), 46)
        self.assertEqual(parse_tss_file(target).inner_offset, 0)
        self.assertEqual(source.wrapper_bytes, b'GST444444\r\n')

        invalid = self.base / 'NPWR04428_00-14.tss'
        with self.assertRaisesRegex(ValueError, SLOT_15_TSS):
            pack_archive('TSS', source, invalid, None, overwrite=False, rpcs3_patch=True)
        self.assertFalse(invalid.exists())

    def test_compact_diff_keeps_full_changed_roots_and_uses_all_reference_dates(self):
        root = self.source / '0x00000001'
        for index, payload in enumerate((b'old!', b'sibling')):
            item = root / f'{index}.bin'
            item.write_bytes(payload)
            item.with_suffix('.metadata.json').write_text(json.dumps({
                'FHMItemHeader': {'Index': index, 'ItemType': 0},
                'FHMItemDataHeader': {'Size': len(payload), 'MemoryIndex': 0, 'MemoryType': 0, 'Alignment': 16},
            }), encoding='utf-8')
        sidecar = root.with_suffix('.metadata.json')
        metadata = json.loads(sidecar.read_text(encoding='utf-8'))
        metadata['FHMHeader']['CPUMemorySize'] = len(b'old!sibling')
        sidecar.write_text(json.dumps(metadata), encoding='utf-8')

        original = self.reference / 'DATA94.PAC'
        pack_directory_to_pac(self.source, original, dates=PackDates(2016010107, {}))
        tss_reference = self.base / 'tss-reference'
        write_reference(tss_reference / 'original.tss', [(1, 2027123101, False)])
        target = self.base / 'compact.tss'
        references = (self.reference, tss_reference)
        with self.assertRaisesRegex(ValueError, 'No changed FHM roots'):
            pack_archive('TSS', self.source, target, None, overwrite=False, reference_dirs=references, compact_diff=True)
        self.assertFalse(target.exists())
        wrapped_folder = self.base / 'wrapped'
        wrapped_folder.mkdir()
        (wrapped_folder / 'NPWR04428_00-0.tss').write_bytes(b'GST444444\r\n' + original.read_bytes())
        with self.assertRaisesRegex(ValueError, 'No changed FHM roots'):
            pack_archive('TSS', self.source, target, None, overwrite=False, reference_dirs=(wrapped_folder,), compact_diff=True)

        (root / '0.bin').write_bytes(b'new!')
        new_root = self.source / '0x00000004'
        new_root.mkdir()
        metadata = json.loads((self.source / '0x00000002.metadata.json').read_text(encoding='utf-8'))
        metadata['FHMHeader'].update(HashID=4, Index=3)
        new_root.with_suffix('.metadata.json').write_text(json.dumps(metadata), encoding='utf-8')

        pack_archive('TSS', self.source, target, None, overwrite=False, reference_dirs=references, compact_diff=True)
        tss = parse_tss_file(target)
        pac = tss.pac_file
        changed, added = pac.fhm_headers
        self.assertEqual([changed.hash_id, added.hash_id], [1, 4])
        self.assertEqual([changed.date_raw, added.date_raw], [2028010101, load_pack_dates().current])
        self.assertEqual(changed.data_offset, _DPL_HEADER_STRUCT.size + pac.header.size)
        self.assertEqual(added.data_offset, changed.data_offset + changed.disk_size)
        self.assertEqual(target.stat().st_size, tss.inner_offset + added.data_offset + added.disk_size)
        blob = read_fhm_blob(pac, changed)
        self.assertEqual([get_item_payload(blob, item) for item in parse_fhm_container(blob).items], [b'new!', b'sibling'])
