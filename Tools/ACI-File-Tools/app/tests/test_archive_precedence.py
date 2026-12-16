import json
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
import unittest

from app.aci_font_tools.uifont_parser import next_uifont_priority
from app.archive_workspace import ArchiveWorkspace
from app.pac_parser import _DPL_COMPRESSION_HEADER_STRUCT, _DPL_HEADER_STRUCT, _FHM_HEADER_STRUCT, parse_pac_directory_merged


def write_archive(path, roots, *, wrapper=b'', payloads=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    directory, payload = bytearray(), bytearray()
    directory_size = len(roots) * _FHM_HEADER_STRUCT.size
    for hash_id, date_raw, deleted in roots:
        data = (payloads or {}).get(hash_id, bytes(4))
        size = len(data)
        if deleted:
            offset = disk_size = 0
        else:
            offset = _DPL_HEADER_STRUCT.size + directory_size + len(payload)
            payload.extend(_DPL_COMPRESSION_HEADER_STRUCT.pack(ord('C'), 2, 0, 0, size, size))
            payload.extend(data)
            disk_size = _DPL_COMPRESSION_HEADER_STRUCT.size + size
        directory.extend(_FHM_HEADER_STRUCT.pack(
            b'FHM\x01', 20101010, date_raw, 0, size, size, size, 0, 0, 16, 0, 0,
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
        workspace = ArchiveWorkspace(pac_folder=self.base)
        self.assertEqual([workspace.root(entry.location) for entry in workspace.listing(workspace.start, None)],
                         list(merged.values()))

    def test_tss_only_merges_numbered_packages_in_profile_order(self):
        write_archive(self.base / 'NPWR04428_00-1.tss', [(1, 2020010101, False), (2, 2020010101, True)])
        write_archive(self.base / 'NPWR04428_00-5.tss', [(1, 2020010101, False), (2, 2019123101, False)])
        write_archive(self.base / 'NPWR04428_00-0.tss', [(3, 2020010101, False)], wrapper=b'GST444444\r\n')
        write_archive(self.base / 'NPWR04428_00-05.tss', [(1, 2025010101, False)])
        write_archive(self.base / 'copy' / 'NPWR04428_00-5.tss', [(1, 2024010101, False)])
        workspace = ArchiveWorkspace(tss_folder=self.base)
        cold = {entry.name: entry for entry in workspace.listing(workspace.start, None)}
        warm = {entry.name: entry for entry in workspace.effective_roots('full_scan_after_region_0')}
        self.assertEqual(workspace.root(cold['0x00000001'].location).relative_path, 'NPWR04428_00-5.tss')
        self.assertEqual(workspace.root(warm['0x00000001'].location).relative_path, 'NPWR04428_00-1.tss')
        self.assertTrue(workspace.root(warm['0x00000002'].location).header.is_deleted)
        self.assertEqual(set(workspace.slot_packages), {0, 1, 5})
        self.assertEqual(workspace.reader().container(cold['0x00000003'].location).container.count, 0)
        self.assertEqual(cold['0x00000003'].location.parent(), workspace.start)

    def test_uifont_priority_scans_only_effective_original_tss_roots(self):
        def header(priority):
            return pack('>4sIII', b'ACF\0', 0, priority, 0)

        def nested_font(priority):
            parent = pack('>iIi', 1, 1, 12)
            child = pack('>iIi', 1, 0, 12)
            item = pack('>HHiii', 0, 0, 4, 40, 16)
            return parent + child + item + header(priority)

        tss = self.base / 'tss'
        write_archive(tss / 'NPWR04428_00-3.tss', [(1, 2020010101, False), (2, 2020010101, False)],
                      payloads={1: nested_font(0xFFFFFFFF), 2: nested_font(0xFFFFFFFF)})
        write_archive(tss / 'NPWR04428_00-4.tss', [(1, 2020010101, False), (2, 2021010101, True)])
        write_archive(tss / 'NPWR04428_00-5.tss', [(3, 2020010101, False)],
                      wrapper=b'GST444444\r\n', payloads={3: nested_font(0x71AAFCB8)})
        write_archive(tss / 'NPWR04428_00-9.tss', [(3, 2021010101, False)],
                      payloads={3: nested_font(0x6B7C3188)})
        (tss / 'NPWR04428_00-15.tss').write_bytes(b'Ignored mod package')

        def report(*_):
            pass

        self.assertEqual(next_uifont_priority(None, report, tss_directory=tss), 0x71AAFCB9)
        loose = self.base / 'loose'
        loose.mkdir()
        output = loose / '0.uifont'
        output.write_bytes(header(0xFFFFFFFF))
        (loose / '1.uifont').write_bytes(header(0x72000000))
        self.assertEqual(next_uifont_priority(loose, report, output_file=output), 0x72000001)
        self.assertEqual(
            next_uifont_priority(loose, report, output_file=output, tss_directory=tss),
            0x72000001,
        )

    def test_overlay_obeys_cross_archive_priority_and_exports_winning_markers(self):
        pacs, packages = self.base / 'pacs', self.base / 'tss'
        write_archive(pacs / 'DATA94.PAC', [(1, 2020010101, False), (2, 2020010101, False), (3, 2021010101, False)])
        write_archive(packages / 'NPWR04428_00-0.tss', [(1, 2020010101, False), (2, 2020010101, True),
                                                      (3, 2020010101, False)], wrapper=b'GST444444\r\n')
        workspace = ArchiveWorkspace(pac_folder=pacs, tss_folder=packages)
        effective = workspace.listing(workspace.start, None)
        self.assertEqual([workspace.root(entry.location).relative_path for entry in effective],
                         ['NPWR04428_00-0.tss', 'NPWR04428_00-0.tss', 'DATA94.PAC'])
        reader = workspace.reader()
        output = self.base / 'export'
        workspace.write_archive_metadata(output, effective[0].location.package_index)
        reader.export_filtered(effective, output, lambda *_: None)
        marker = json.loads((output / 'NPWR04428_00-0' / '0x00000002.metadata.json').read_text())
        self.assertTrue(marker['FHMHeader']['IsDeleted'])
        self.assertFalse((output / '0x00000002.metadata.json').exists())
