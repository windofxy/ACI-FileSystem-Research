import json
from pathlib import Path
from struct import pack
from tempfile import TemporaryDirectory
import unittest

from app.aci_text_tools.ace_table_parser import LVSTColumnType, parse_ace_table_bytes
from app.aci_text_tools.ace_text_parser import parse_ace_text_data
from app.mission_data import (
    MAP_ID, MASTER_MAP_ID, MASTER_MAP_NAME, MISSION_ID, MISSION_NAME, MISSION_ROOT, MISSION_UNIQUE_NAME, MODE, ORDER,
    RAID, RELEASE, RULE, STAGE, SUB_STAGE,
    load_missions,
)
from app.mission_edits import COOP_WHITELIST, MISSION_COLUMNS_END, aci_hash, build_mission_table, coop_copies, patch_mission_text, update_mission
from app.tests.test_archive_precedence import write_archive
from app.tests.test_game_event_configuration import act_bytes


def mission_table(mission_id: int, code: str, variant: str, mode: int, *, raid: bool = False) -> bytes:
    fields = {
        MASTER_MAP_ID: [0, 1, 2], MASTER_MAP_NAME: ['none', 'ms00', 'ms01'],
        MISSION_NAME: [code], MISSION_UNIQUE_NAME: [variant], MISSION_ID: [mission_id],
        MODE: [mode], MAP_ID: [2], RULE: [5], STAGE: [51], SUB_STAGE: [0],
        ORDER: [2000], RELEASE: [1], RAID: [int(raid)], MISSION_COLUMNS_END: [834], 0xABCD0001: [777],
    }
    offset = 0x18 + 8 * len(fields)
    offsets, blocks = [], []
    for values in fields.values():
        if isinstance(values[0], str):
            block = pack('>4BI', LVSTColumnType.STRING, 1, 17, 0, len(values))
            block += b''.join(value.encode().ljust(17, b'\0') for value in values)
        else:
            block = pack('>4BI', LVSTColumnType.INT, 4, 1, 0, len(values))
            block += b''.join(pack('>i', value) for value in values)
        block += bytes((-len(block)) % 4)
        offsets.append(pack('>I', offset))
        blocks.append(block)
        offset += len(block)
    size = 4 * len(fields)
    return (
        pack('>4s4I', b'LVST', 0, 0, 0, size)
        + b''.join(pack('>I', key) for key in fields)
        + pack('>I', size) + b''.join(offsets + blocks)
    )


def config_root(*payloads: bytes) -> bytes:
    directory = pack('>i', len(payloads))
    headers = b''
    offset = 4 + 24 * len(payloads)
    for index, payload in enumerate(payloads):
        directory += pack('>Ii', 0, 4 + 8 * len(payloads) + 16 * index)
        headers += pack('>HHiii', 0, 0, 4, offset, len(payload))
        offset += len(payload)
    return directory + headers + b''.join(payloads)


class MissionTests(unittest.TestCase):
    def test_reads_whole_winning_table_with_physical_mission_rows(self):
        with TemporaryDirectory() as directory:
            pac, tss = Path(directory) / 'pac', Path(directory) / 'tss'
            write_archive(
                pac / 'DATA94.PAC', [(MISSION_ROOT, 2020010101, False)],
                payloads={MISSION_ROOT: config_root(*([b''] * 8), mission_table(103, 'micp03', 'micp03', 1))},
            )
            write_archive(
                tss / 'NPWR04428_00-0.tss', [(MISSION_ROOT, 2021010101, False)], wrapper=b'GST444444\r\n',
                payloads={MISSION_ROOT: config_root(*([b''] * 8), mission_table(320, 'micw05', 'micw05a', 2))},
            )
            write_archive(tss / 'NPWR04428_00-5.tss', [(MISSION_ROOT, 2022010101, True)])

            stock = load_missions(pac, None)
            self.assertEqual([(m.mission_id, m.mode, m.map_name) for m in stock.missions], [(103, 'Campaign', 'ms01')])
            regional = load_missions(pac, tss, 'region_1')
            self.assertEqual([(m.mission_id, m.code, m.variant) for m in regional.missions], [(320, 'micw05', 'micw05a')])
            self.assertIn('NPWR04428_00-0.tss', regional.source)
            self.assertEqual(load_missions(None, tss, 'region_1').missions, regional.missions)
            full_scan = load_missions(pac, tss)
            self.assertEqual(full_scan.missions, [])
            self.assertIn('NPWR04428_00-5.tss', full_scan.source)
            self.assertIn('marked deleted', full_scan.notices[0])

    def test_preload_slot_15_uses_the_same_root_order_as_game_events(self):
        with TemporaryDirectory() as directory:
            tss = Path(directory)
            for slot, date, name in ((1, 2020010101, 'regular'), (15, 2020010201, 'preload')):
                write_archive(tss / f'NPWR04428_00-{slot}.tss', [(MISSION_ROOT, date, False)],
                              payloads={MISSION_ROOT: config_root(*([b''] * 8), mission_table(slot, name, name, 2))})
            base = load_missions(None, tss, 'region_3')
            preload = load_missions(None, tss, 'region_3', preload_slot_15=True)
            self.assertEqual(base.missions[0].code, 'regular')
            self.assertEqual(preload.missions[0].code, 'preload')
            self.assertEqual(preload.slots, (15, 0, 1, 2))

    def test_coop_clone_preserves_the_raid_and_independent_columns(self):
        with TemporaryDirectory() as directory:
            pac = Path(directory)
            data = mission_table(500, 'micr01', 'micr01', 2, raid=True)
            write_archive(pac / 'DATA94.PAC', [(MISSION_ROOT, 2020010101, False)],
                          payloads={MISSION_ROOT: config_root(*([b''] * 8), data)})
            dataset = load_missions(pac, None)
            original, = dataset.missions
            copies = coop_copies(dataset, [original.row], dataset.missions)
            original = update_mission(original, {ORDER: 2005}, dataset.maps)
            modified = parse_ace_table_bytes(build_mission_table(dataset, {0: original}, copies), 'test.lvst')
            first, added = modified.rows[:2]
            self.assertEqual((first.values[RAID], first.values[STAGE], first.values[ORDER]), (1, 51, 2005))
            self.assertEqual((added.values[MISSION_NAME], added.values[MISSION_UNIQUE_NAME], added.values[MISSION_ID]),
                             ('micr01coop', 'micr01', 520))
            self.assertEqual((added.values[RAID], added.values[STAGE], added.values[MISSION_COLUMNS_END]), (0, 32, 834))
            self.assertEqual(next(c.row_count for c in modified.columns if c.hash_id == 0xABCD0001), 1)

    def test_coop_text_links_aliases_and_room_whitelist(self):
        data = act_bytes(
            (aci_hash('MsnName_micr02'), 'MsnName_micr02', 'Raid II'),
            (COOP_WHITELIST, 'MissionId_RankEvent1500', '["micr02", "micr01coop"]'),
        )
        aliases = {'micr02coop': 'micr02'}
        rebuilt, titles, allowed = patch_mission_text(data, 'test.act', aliases)
        self.assertEqual(titles, allowed)
        self.assertEqual(allowed, set(aliases))
        entries = {e.hash_label: e for e in parse_ace_text_data(rebuilt, 'test.act').entries}
        self.assertEqual(entries['MsnName_micr02coop'].text_index, entries['MsnName_micr02'].text_index)
        for value in entries['MissionId_RankEvent1500'].values.values():
            self.assertEqual(json.loads(value), ['micr02', 'micr01coop', 'micr02coop'])
        self.assertEqual(patch_mission_text(rebuilt, 'test.act', aliases)[0], rebuilt)

    def test_missing_table_in_winning_root_does_not_read_the_pac_copy(self):
        with TemporaryDirectory() as directory:
            pac, tss = Path(directory) / 'pac', Path(directory) / 'tss'
            write_archive(
                pac / 'DATA94.PAC', [(MISSION_ROOT, 2020010101, False)],
                payloads={MISSION_ROOT: config_root(*([b''] * 8), mission_table(103, 'micp03', 'micp03', 1))},
            )
            write_archive(
                tss / 'NPWR04428_00-1.tss', [(MISSION_ROOT, 2021010101, False)],
                payloads={MISSION_ROOT: config_root()},
            )
            with self.assertRaisesRegex(ValueError, 'Resource item 8 is missing'):
                load_missions(pac, tss)
