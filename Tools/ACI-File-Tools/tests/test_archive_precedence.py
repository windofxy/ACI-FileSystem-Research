import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from app.archive_workspace import ArchiveWorkspace
from app.pac_parser import _DPL_COMPRESSION_HEADER_STRUCT, _DPL_HEADER_STRUCT, _FHM_HEADER_STRUCT, parse_pac_directory_merged


def write_archive(path, roots, *, wrapper=b''):
    path.parent.mkdir(parents=True, exist_ok=True)
    directory, payload = bytearray(), bytearray()
    directory_size = len(roots) * _FHM_HEADER_STRUCT.size
    for hash_id, date_raw, deleted in roots:
        if deleted:
            offset = disk_size = 0
        else:
            offset = _DPL_HEADER_STRUCT.size + directory_size + len(payload)
            payload.extend(_DPL_COMPRESSION_HEADER_STRUCT.pack(ord('C'), 2, 0, 0, 4, 4))
            payload.extend(bytes(4))
            disk_size = _DPL_COMPRESSION_HEADER_STRUCT.size + 4
        directory.extend(_FHM_HEADER_STRUCT.pack(
            b'FHM\x01', 20101010, date_raw, 0, 4, 4, 4, 0, 0, 16, 0, 0,
            offset, disk_size, 1, hash_id, 0, deleted, 0,
        ))
    header = _DPL_HEADER_STRUCT.pack(b'DPL\x01', 20101010, 0, len(roots), directory_size)
    path.write_bytes(wrapper + header + directory + payload)


class ArchivePrecedenceTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)

    def test_pac_uses_date_before_source_and_registration_order(self):
        write_archive(self.base / 'DATA00.PAC', [(1, 2020010101, False), (2, 2020010101, False), (3, 2020010101, True)])
        write_archive(self.base / 'DATA94.PAC', [(1, 2019010101, False), (2, 2020010101, False), (3, 2019010101, False),
                                                (4, 2020010101, False), (4, 2020010101, True)])
        write_archive(self.base / 'DATA011_00.PAC', [(2, 2020010101, False), (5, 2020010101, False)])
        write_archive(self.base / 'DATA010_01.PAC', [(5, 2020010101, False)])
        write_archive(self.base / 'DATA010_02.PAC', [(5, 2020010101, False)])
        merged = {root.header.hash_id: root for root in parse_pac_directory_merged(self.base, include_deleted=True)}
        self.assertEqual({hash_id: entry.relative_path for hash_id, entry in merged.items()}, {
            1: 'DATA00.PAC', 2: 'DATA94.PAC', 3: 'DATA00.PAC', 4: 'DATA94.PAC', 5: 'DATA010_02.PAC',
        })
        self.assertEqual([root.header.hash_id for root in parse_pac_directory_merged(self.base)], [1, 2, 5])

    def test_tss_uses_profile_order_and_preserves_physical_package_access(self):
        write_archive(self.base / 'NPWR04428_00-1.tss', [(1, 2020010101, False), (2, 2020010101, True)])
        write_archive(self.base / 'NPWR04428_00-5.tss', [(1, 2020010101, False), (2, 2019123101, False)])
        write_archive(self.base / 'NPWR04428_00-0.tss', [(3, 2020010101, False)], wrapper=b'GST444444\r\n')
        write_archive(self.base / 'NPWR04428_00-05.tss', [(1, 2025010101, False)])
        write_archive(self.base / 'copy' / 'NPWR04428_00-5.tss', [(1, 2024010101, False)])
        workspace = ArchiveWorkspace('TSS', self.base)
        cold = {entry.name: entry for entry in workspace.runtime_entries('full_scan')}
        warm = {entry.name: entry for entry in workspace.runtime_entries('full_scan_after_region_0')}
        self.assertEqual(workspace.root(cold['0x00000001'].location).relative_path, 'NPWR04428_00-5.tss')
        self.assertEqual(workspace.root(warm['0x00000001'].location).relative_path, 'NPWR04428_00-1.tss')
        self.assertTrue(workspace.root(warm['0x00000002'].location).header.is_deleted)
        self.assertEqual(len(workspace.listing(workspace.start, None)), 5)
        self.assertEqual(workspace.reader().container(cold['0x00000003'].location).container.count, 0)

    def test_overlay_obeys_cross_archive_priority_and_exports_winning_markers(self):
        pacs, packages = self.base / 'pacs', self.base / 'tss'
        write_archive(pacs / 'DATA94.PAC', [(1, 2020010101, False), (2, 2020010101, False), (3, 2021010101, False)])
        write_archive(packages / 'NPWR04428_00-0.tss', [(1, 2020010101, False), (2, 2020010101, True),
                                                      (3, 2020010101, False)], wrapper=b'GST444444\r\n')
        workspace = ArchiveWorkspace('PAC', pacs, packages)
        effective = workspace.runtime_entries('region_0')
        self.assertEqual([workspace.root(entry.location).relative_path for entry in effective],
                         ['NPWR04428_00-0.tss', 'NPWR04428_00-0.tss', 'DATA94.PAC'])
        reader = workspace.reader()
        output = self.base / 'export'
        workspace.write_archive_metadata(output, effective[0].location.package_index)
        reader.export_filtered(effective, output, lambda *_: None)
        marker = json.loads((output / 'NPWR04428_00-0' / '0x00000002.metadata.json').read_text())
        self.assertTrue(marker['FHMHeader']['IsDeleted'])
        self.assertFalse((output / '0x00000002.metadata.json').exists())
