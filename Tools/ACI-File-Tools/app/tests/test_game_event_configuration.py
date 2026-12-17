import json
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.aci_game_event_tools.archive_events import ANNOUNCEMENT_ROOT, INFO_ROOT, load_archive_events
from app.aci_game_event_tools.event_edits import export_events, row_key
from app.aci_game_event_tools.event_parser import load_events
from app.aci_game_event_tools.event_time import parse_window
from app.aci_game_event_tools.tss_runtime import TSS_PROFILE_LABELS, suggest_tss_profile
from app.aci_text_tools.ace_table_builder import export_edited_ace_table
from app.aci_text_tools.ace_table_parser import LVSTColumnType, parse_ace_table
from app.aci_text_tools.ace_text_builder import ACETextJsonImport, build_ace_text_binary
from app.aci_text_tools.ace_text_parser import ACETextContainer, ACETextEntry, ACETextHeader, ACETextLanguage, ACETextTextRef
from app.tests.test_archive_precedence import write_archive


def lvst(columns):
    offset = 0x18 + 8 * len(columns)
    hashes, offsets, blocks = [], [], []
    for hash_id, column_type, values in columns:
        data = pack('>4BI', column_type, 4, 1, 0, len(values))
        data += b''.join(pack('>I', value) for value in values)
        hashes.append(pack('>I', hash_id))
        offsets.append(pack('>I', offset))
        blocks.append(data)
        offset += len(data)
    header = pack('>4s4I', b'LVST', 0, 0, 0, 4 * len(columns))
    return header + b''.join(hashes) + pack('>I', 4 * len(columns)) + b''.join(offsets + blocks)


def root_metadata(folder, hash_id, date, *, deleted=False):
    folder.mkdir(parents=True, exist_ok=True)
    sidecar = folder / f'0x{hash_id:08x}.metadata.json'
    sidecar.write_text(json.dumps({'FHMHeader': {'HashID': hash_id, 'DateRaw': date, 'IsDeleted': deleted}}), encoding='utf-8')


def fhm_files(*payloads):
    count = len(payloads)
    directory = pack('>i', count)
    headers = b''
    offset = 4 + 24 * count
    for index, data in enumerate(payloads):
        directory += pack('>Ii', 0, 4 + 8 * count + 16 * index)
        headers += pack('>HHiii', 0, 0, 4, offset, len(data))
        offset += len(data)
    return directory + headers + b''.join(payloads)


def act_bytes(*rows):
    header = ACETextHeader(b'ACT\0', 1, 1, True, 2, len(rows), len(rows), 0, 0, 0)
    languages = [ACETextLanguage('JP', 0), ACETextLanguage('US', 1)]
    entries, texts, values = [], [], {}
    for index, (hash_id, key, text) in enumerate(rows):
        entries.append(ACETextEntry(hash_id, key, 0, index, '', 0, [], {}, {}))
        texts.append(ACETextTextRef(index, '', 0, [0, 0]))
        values[index] = {language.name: list(map(ord, text)) for language in languages}
    template = ACETextContainer('test.act', header, languages, texts, [], entries)
    return build_ace_text_binary(template, ACETextJsonImport('test.act', {}, values), template_data=b'')


class GameEventConfigurationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.source = self.base / 'Unpack' / 'NPWR04428_00-1' / '0x761b5e0d' / '0.lvst'
        self.source.parent.mkdir(parents=True)
        self.data = lvst([
            (0xFAE44CAC, LVSTColumnType.INT, [12, 13]),
            (0x72B5C53E, LVSTColumnType.DATE, [20261214, 20261101]),
            (0xC3649538, LVSTColumnType.TIME, [80000, 75959]),
            (0xEC64C9A0, LVSTColumnType.DATE, [20261216, 20261103]),
            (0x5DB599A6, LVSTColumnType.TIME, [235959, 0]),
            (0x66A9F6E3, LVSTColumnType.HASH, [1, 2]),
            (0xED3F9249, LVSTColumnType.INT, [150, 151, 152, 153]),
            (0x597E3E2F, LVSTColumnType.INT, [12, 12, 13, 14]),
            (0xA11C8F88, LVSTColumnType.INT, [99, 100, 101, 102]),
        ])
        self.source.write_bytes(self.data)

    def test_physical_column_groups_and_links(self):
        dataset = load_events(self.base / 'Unpack')
        first, second = dataset.rows['Drop schedules']
        self.assertEqual(first.window.start, '2026-12-14 08:00:00')
        self.assertEqual(second.window.end, '2026-11-03 00:00:00')
        self.assertEqual(len(dataset.rows['Drop rewards']), 4)
        self.assertEqual([row.record_id for row in dataset.links(first, 'Drop rewards')], [150, 151])

    def test_runtime_chooses_a_whole_root_from_the_selected_slots(self):
        unpack = self.base / 'Unpack'
        drop, info = 0x761B5E0D, 0x3F20632F
        early = self.source.parents[1]
        late = unpack / 'NPWR04428_00-2'
        unselected = unpack / 'NPWR04428_00-13'
        for package, date in ((early, 20), (late, 19), (unselected, 21)):
            root_metadata(package, drop, date)
        root_metadata(early, info, 10)
        # A winning root can contain no recognized activity tables.
        (late / '0x761b5e0d').mkdir()
        (unselected / '0x761b5e0d').mkdir()
        raw = load_events(unpack)
        self.assertEqual(len(raw.rows['Drop schedules']), 2)
        branch = raw.runtime_view('regions_1_3_4')
        self.assertEqual(branch.slots, (0, 1, 2))
        self.assertEqual(branch.missing_slots, (0,))
        self.assertEqual(branch.roots[drop].package, early.name)
        self.assertEqual([row.record_id for row in branch.rows['Drop schedules']], [12, 13])
        self.assertEqual([row.record_id for row in branch.links(branch.rows['Drop schedules'][0], 'Drop rewards')], [150, 151])
        self.assertEqual(raw.runtime_view('region_0').rows['Drop schedules'], [])
        all_slots = raw.runtime_view('full_scan')
        self.assertEqual(all_slots.roots[drop].package, unselected.name)
        self.assertEqual(all_slots.roots[info].package, early.name)
        self.assertEqual(all_slots.rows['Drop schedules'], [])
        self.assertEqual(all_slots.rows['Drop rewards'], [])

        root_metadata(late, drop, 20)
        tied = load_events(unpack).runtime_view('regions_1_3_4')
        self.assertEqual(tied.roots[drop].package, late.name)
        self.assertEqual(tied.rows['Drop schedules'], [])

    def test_winning_tombstone_masks_earlier_rows_and_missing_metadata_is_reported(self):
        unpack = self.base / 'Unpack'
        drop = 0x761B5E0D
        late = unpack / 'NPWR04428_00-2'
        root_metadata(late, drop, 20, deleted=True)
        partial = load_events(unpack).runtime_view('regions_1_3_4')
        self.assertEqual(partial.unresolved, {drop})
        self.assertEqual(partial.rows['Drop schedules'], [])

        root_metadata(self.source.parents[1], drop, 20)
        resolved = load_events(unpack).runtime_view('regions_1_3_4')
        self.assertFalse(resolved.unresolved)
        self.assertTrue(resolved.roots[drop].deleted)
        self.assertEqual(resolved.roots[drop].package, late.name)
        self.assertEqual(resolved.rows['Drop schedules'], [])

    def test_full_scan_retains_the_original_registration_of_unchanged_region_roots(self):
        unpack = self.base / 'Unpack'
        drop = 0x761B5E0D
        slot_one = self.source.parents[1]
        slot_five = unpack / 'NPWR04428_00-5'
        root_metadata(slot_one, drop, 20)
        root_metadata(slot_five, drop, 20)
        dataset = load_events(unpack)

        cold = dataset.runtime_view('full_scan')
        self.assertEqual(cold.roots[drop].package, slot_five.name)
        self.assertEqual(cold.rows['Drop schedules'], [])

        warm = dataset.runtime_view('full_scan_after_region_0')
        self.assertEqual(warm.slots, (0, 5, 6, 1, 2, 3, 4, 7, 8, 9, 10, 11, 12, 13, 14, 15))
        self.assertEqual(warm.roots[drop].package, slot_one.name)
        self.assertEqual([row.record_id for row in warm.rows['Drop schedules']], [12, 13])

    def test_each_named_region_preserves_its_startup_order_during_a_full_scan(self):
        dataset = load_events(self.base / 'Unpack')
        regions = (
            ('North America', (0, 5, 6)),
            ('United Kingdom', (0, 1, 2)),
            ('Europe', (0, 9, 10)),
            ('Japan', (0, 1, 2)),
            ('Asia', (0, 1, 2)),
        )
        for index, (name, startup) in enumerate(regions):
            with self.subTest(region=name):
                profile = f'region_{index}'
                warm_profile = f'full_scan_after_{profile}'
                label = f'{name} (Region {index})'
                self.assertIn(label, TSS_PROFILE_LABELS[profile])
                self.assertIn(label, TSS_PROFILE_LABELS[warm_profile])
                self.assertEqual(dataset.runtime_view(profile).slots, startup)
                self.assertEqual(dataset.runtime_view(warm_profile).slots, startup + tuple(
                    slot for slot in range(16) if slot not in startup
                ))

        shared = suggest_tss_profile({0, 1, 2})
        self.assertEqual(shared, 'regions_1_3_4')
        self.assertIn(shared, TSS_PROFILE_LABELS)

    def test_runtime_text_follows_the_winning_act_root(self):
        unpack = self.base / 'Unpack'
        data_package = self.source.parents[1]
        act_package = unpack / 'NPWR04428_00-2'
        act_hash = 0x58CF00C0
        for package in (data_package, act_package):
            root_metadata(package, act_hash, 20)
            path = package / '0x58cf00c0' / 'test.act'
            path.parent.mkdir()
            path.touch()

        def read_act(path):
            label = path.parents[1].name
            return SimpleNamespace(entries=[ACETextEntry(1, 'DropTitle', 0, 0, '', 0, [], {'US': label}, {})])

        with patch('app.aci_game_event_tools.event_parser.parse_ace_text', side_effect=read_act):
            dataset = load_events(unpack)
        self.assertEqual(dataset.rows['Drop schedules'][0].title.us, data_package.name)
        runtime = dataset.runtime_view('regions_1_3_4')
        self.assertEqual(runtime.rows['Drop schedules'][0].package, data_package.name)
        self.assertEqual(runtime.rows['Drop schedules'][0].title.us, act_package.name)

    def test_event_edit_changes_only_the_target_cell(self):
        dataset = load_events(self.base / 'Unpack')
        row = dataset.rows['Drop schedules'][0]
        edit = parse_window(('2026-12-14', '09:12:03', '2026-12-16', '23:59:59'), row.window)
        exported, = export_events(dataset, {row_key(row): edit}, self.base / 'export', set(), lambda *_: None)
        output = exported.read_bytes()
        column = next(column for column in parse_ace_table(exported).columns if column.hash_id == 0xC3649538)
        offset = column.data_offset + 8
        self.assertEqual(output[:offset], self.data[:offset])
        self.assertEqual(output[offset:offset + 4], pack('>I', 91203))
        self.assertEqual(output[offset + 4:], self.data[offset + 4:])
        self.assertEqual(self.source.read_bytes(), self.data)
        self.source.write_bytes(self.data + b'\x00')
        with self.assertRaisesRegex(ValueError, 'changed after loading'):
            export_events(dataset, {row_key(row): edit}, self.base / 'stale', set(), lambda *_: None)

    def test_acetable_editor_uses_the_selected_time_encoding(self):
        generic = parse_ace_table(self.source)
        packed = parse_ace_table(self.source, packed_time=True)
        field = 0xC3649538
        self.assertEqual(generic.rows[0].values[field], '22:13:20')
        self.assertEqual(packed.rows[0].values[field], '08:00:00')
        exported = export_edited_ace_table(packed, {(0, field): '08:12:01'}, 'auto', self.base / 'edited.lvst')
        self.assertEqual(parse_ace_table(exported, packed_time=True).rows[0].values[field], '08:12:01')

    def test_binary_archives_apply_region_and_slot_15_to_tables_and_text(self):
        pac, tss = self.base / 'pac', self.base / 'tss'
        date = 2020010101
        common = 0xFCC2AC23
        list_hash = 0x489B0CAB
        notice_hash = 0xD8221BCF

        def schedules(event_id):
            return lvst([
                (0x59FEC50B, LVSTColumnType.INT, [event_id]),
                (0xC9593D6F, LVSTColumnType.DATE, [20200101]),
                (0xDF8C1FB7, LVSTColumnType.TIME, [80000]),
                (0x8CA04356, LVSTColumnType.DATE, [20200102]),
                (0x38A4B1DD, LVSTColumnType.TIME, [170000]),
                (0x67D3BFDF, LVSTColumnType.HASH, [notice_hash]),
            ])

        rule = lvst([
            (0x5CBA6059, LVSTColumnType.INT, [1001]),
            (0xC6B3F27B, LVSTColumnType.INT, [101]),
            (0x469A8F16, LVSTColumnType.HASH, [1]),
            (0x94D96AA2, LVSTColumnType.HASH, [2]),
            (0xD89CE092, LVSTColumnType.HASH, [list_hash]),
        ])
        write_archive(
            pac / 'DATA94.PAC', [(common, date, False), (INFO_ROOT, date, False)],
            payloads={
                common: fhm_files(act_bytes(
                    (list_hash, 'MissionId_RankEvent1500', '["micw29"]'),
                    (3, 'Mission_RankEvent1500', 'Original mission list'),
                )),
                INFO_ROOT: fhm_files(schedules(900)),
            },
        )
        write_archive(
            tss / 'NPWR04428_00-1.tss', [(INFO_ROOT, date, False), (ANNOUNCEMENT_ROOT, date, False)],
            payloads={
                INFO_ROOT: fhm_files(schedules(1001), rule),
                ANNOUNCEMENT_ROOT: fhm_files(act_bytes(
                    (notice_hash, 'InfoMsg_EventTitle_1000', 'Event title'),
                    (4, 'InfoMsg_EventDesc_1000', 'Announcement body'),
                )),
            },
        )
        write_archive(
            tss / 'NPWR04428_00-5.tss', [(INFO_ROOT, date, False)],
            payloads={INFO_ROOT: fhm_files(schedules(1005))},
        )
        write_archive(
            tss / 'NPWR04428_00-15.tss', [(INFO_ROOT, date, False), (common, date + 1, False)],
            payloads={
                INFO_ROOT: fhm_files(schedules(1015)),
                common: fhm_files(act_bytes(
                    (list_hash, 'MissionId_RankEvent1500', '[]'),
                    (3, 'Mission_RankEvent1500', 'Localized mission list'),
                )),
            },
        )

        self.assertEqual(load_archive_events(pac, None, 'region_3').rows['Schedules'][0].record_id, 900)
        self.assertEqual(load_archive_events(pac, tss, 'region_0').rows['Schedules'][0].record_id, 1005)
        original = load_archive_events(pac, tss, 'region_3')
        self.assertEqual(dict(original.rows['Ranking rules'][0].texts)['Mission'].jp, '["micw29"]')
        patched = load_archive_events(pac, tss, 'region_3', preload_slot_15=True)
        self.assertEqual(patched.slots, (15, 0, 1, 2))
        schedule, = patched.rows['Schedules']
        self.assertEqual(schedule.record_id, 1001)
        self.assertEqual(dict(schedule.texts)['Announcement body'].jp, 'Announcement body')
        ranking, = patched.links(schedule, 'Ranking rules')
        self.assertEqual(dict(ranking.texts)['Mission'].jp, '[]')
        self.assertIn('NPWR04428_00-15.tss', dict(ranking.texts)['Mission'].origin)
        self.assertEqual(dict(ranking.texts)['Mission description'].us, 'Localized mission list')

        destination = self.base / 'export'
        edited = parse_window(('2020-01-01', '09:12:03', '2020-01-02', '17:00:00'), schedule.window)
        exported, = export_events(patched, {row_key(schedule): edited}, destination, set(), lambda *_: None)
        self.assertEqual(exported.relative_to(destination), Path('NPWR04428_00-1/0x3f20632f/0.lvst'))
        self.assertEqual(parse_ace_table(exported, packed_time=True).rows[0].values[0xDF8C1FB7], '09:12:03')
        self.assertEqual(patched.read_source(schedule.source), schedules(1001))
