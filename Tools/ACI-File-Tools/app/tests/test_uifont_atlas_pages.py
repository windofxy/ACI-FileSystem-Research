import json
from pathlib import Path
import shutil
from struct import pack_into
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

from app.aci_font_tools.nut_tools import DDSPayload, build_dds_bytes, build_nut_pair_from_dds_payload
from app.aci_font_tools.uifont_builder import BuiltAtlasPage, UIFontBuildResult
from app.aci_font_tools.uifont_parser import BLOCK_HEADER_SIZE, GLYPH_RECORD_SIZE
from app.font_create import output_names, save_font
from app.pac_builder import load_pac_pack_source, pack_directory_to_pac
from app.pac_parser import (
    get_child_container, get_item_payload, parse_fhm_container, parse_pac_file, parse_tss_file,
    read_fhm_blob, read_fhm_blob_from_buffer,
)
from app.packer import pack_archive


def uifont_bytes(page_count, glyph_page):
    block = 0x14
    glyph = block + BLOCK_HEADER_SIZE
    data = bytearray(glyph + GLYPH_RECORD_SIZE)
    data[:4] = b'ACF\0'
    data[0x0D:0x10] = bytes((page_count, 1, 1))
    pack_into('>I', data, 0x10, block)
    data[block:block + 4] = b'Test'
    pack_into('>H', data, block + 0x28, 1)
    pack_into('>I', data, block + 0x30, glyph)
    pack_into('>H', data, glyph, glyph_page)
    pack_into('>H', data, glyph + 0x0E, ord('A'))
    return bytes(data)


class UIFontAtlasPagesTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / '0x00000001'
        self.font_dir = self.root / '1'
        self.tex_root = self.font_dir / '1/1'
        self.first_page = self.tex_root / '0'
        self.first_page.mkdir(parents=True)
        self.root_metadata = self.root.with_suffix('.metadata.json')
        image = Image.new('RGBA', (4, 4))
        dds = DDSPayload(4, 4, 1, 2, bytes(16))
        dds_bytes = build_dds_bytes(dds.width, dds.height, dds.mipmap_count, dds.nut_pixel_format, dds.payload)
        texconv = patch('app.aci_font_tools.uifont_builder.build_game_dds_bytes', return_value=dds_bytes)
        texconv.start()
        self.addCleanup(texconv.stop)
        shell, payload = build_nut_pair_from_dds_payload(dds)
        uitx = b'UITX' + bytes(15) + b'\x14'
        self._write_item(self.root / '0.file', 0, b'prefix')
        for path, index in ((self.font_dir, 1), (self.font_dir / '1', 1), (self.tex_root, 1), (self.first_page, 0)):
            self._write_item(path, index)
        font_file = self.font_dir / '0.uifont'
        self._write_item(font_file, 0, uifont_bytes(1, 0))
        self._write_item(self.font_dir / '1/0.uitx', 0, uitx)
        self._write_item(self.first_page / '0.nut', 0, shell)
        self._write_item(self.first_page / '1.nut', 1, payload, memory_type=1)
        # Legacy range metadata omits MemoryType. The new explicit GPU range must still be written.
        self.root_metadata.write_text(json.dumps({
            'FHMHeader': {
                'Index': 0, 'VersionRaw': 20101010, 'DateRaw': 2016010101, 'IsDeleted': False,
                'HashID': 1, 'GroupID': 0, 'Seed': 0, 'MemoryRangeCount': 2,
                'CPUAlignment': 16, 'GPUAlignment': 4096, 'SharedAlignment': 0,
                'CPUMemorySize': 4096, 'GPUMemorySize': len(payload), 'SharedMemorySize': 0,
                'FHMTableSize': 256, 'MemorySize': 8192, 'DataOffset': 4096, 'DiskSize': 8192,
            },
            'FHMMemoryRange[]': [
                {'Size': 4096 + 16, 'Alignment': 16},
                {'Size': len(payload) + 4096, 'Alignment': 4096},
            ],
        }), encoding='utf-8')
        self.result = UIFontBuildResult(
            template_path=str(font_file), output_root=str(self.font_dir),
            atlas_width=4, atlas_height=4, used_width=4, used_height=4, atlas_image=image,
            atlas_pages=[BuiltAtlasPage(
                i, 4, 4, 4, 4, image, f'1/1/{i}/page.dds', f'1/1/{i}/0.nut',
                f'1/1/{i}/1.nut', str(self.first_page / '1.nut'), 'shelf', 1,
            ) for i in range(2)],
            uifont_bytes=uifont_bytes(2, 1), uitx_bytes=uitx, uifont_relative_path='0.uifont',
            uitx_relative_path='1/0.uitx', atlas_relative_path='1/1/0/page.dds',
            nut0_relative_path='1/1/0/0.nut', nut1_relative_path='1/1/0/1.nut', debug_metadata={},
        )

    def _write_item(self, path, index, payload=None, *, memory_type=0):
        metadata = {'FHMItemHeader': {'Index': index, 'ItemType': int(payload is None)}}
        if payload is not None:
            path.write_bytes(payload)
            metadata['FHMItemDataHeader'] = {
                'Size': len(payload), 'MemoryType': memory_type, 'MemoryIndex': memory_type,
                'Alignment': 4096 if memory_type else 16,
            }
        path.with_suffix('.metadata.json').write_text(json.dumps(metadata), encoding='utf-8')

    def _check_packed_page(self, header, blob):
        texture_dirs = parse_fhm_container(blob)
        for index in (1, 1, 1):
            texture_dirs = get_child_container(blob, texture_dirs, index)
        self.assertEqual(texture_dirs.count, 2)
        added = get_child_container(blob, texture_dirs, 1)
        data = added.items[1].data_header
        self.assertEqual((data.memory_index, data.memory_type), (2, 1))
        self.assertEqual(header.memory_ranges[2].memory_type, 1)
        self.assertEqual(header.memory_ranges[2].size, data.size)
        self.assertEqual(get_item_payload(blob, added.items[1]), (self.tex_root / '1/1.nut').read_bytes())

    def test_save_writes_sidecars_and_repeated_save_reuses_the_range(self):
        for _ in range(2):
            existing = {self.font_dir / name for name in output_names(self.result) if (self.font_dir / name).exists()}
            save_font(self.result, self.font_dir, existing)
        sidecar = self.tex_root / '1.metadata.json'
        self.assertEqual(json.loads(sidecar.read_text())['FHMItemHeader']['Index'], 1)
        metadata = json.loads(self.root_metadata.read_text())
        self.assertEqual(len(metadata['FHMMemoryRange[]']), 3)
        self.assertEqual(metadata['FHMHeader']['MemoryRangeCount'], 3)
        self.assertEqual(metadata['FHMHeader']['OriginalMemoryRangeCount'], 2)

        path = self.base / 'font.pac'
        pack_directory_to_pac(self.root, path)
        archive = parse_pac_file(path)
        header = archive.fhm_headers[0]
        self._check_packed_page(header, read_fhm_blob(archive, header))

    def test_compact_tss_packs_copied_font_files_without_writing_source_metadata(self):
        references = self.base / 'references'
        pack_directory_to_pac(self.root, references / 'original.pac')
        loose = self.base / 'loose'
        save_font(self.result, loose, set())
        for name in output_names(self.result):
            target = self.font_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(loose / name, target)

        output = self.base / 'font.tss'
        pack_archive('TSS', self.root, output, None, overwrite=False, reference_dirs=(references,), compact_diff=True)
        package = parse_tss_file(output)
        header = package.pac_file.fhm_headers[0]
        blob = read_fhm_blob_from_buffer(memoryview(output.read_bytes())[package.inner_offset:], header)
        self._check_packed_page(header, blob)
        self.assertFalse((self.tex_root / '1.metadata.json').exists())
        self.assertEqual(len(json.loads(self.root_metadata.read_text())['FHMMemoryRange[]']), 2)

    def test_sparse_atlas_can_inherit_metadata_and_append_pages(self):
        sparse = self.base / 'sparse'
        font_output = sparse / self.root.name / '1'
        font_output.mkdir(parents=True)
        save_font(self.result, font_output, set())
        for sidecar in sparse.rglob('*.metadata.json'):
            sidecar.unlink()

        output = self.base / 'sparse-font.tss'
        pack_archive('TSS', sparse, output, None, overwrite=False, compact_diff=True, unpacked_reference=self.base)
        archive = parse_tss_file(output).pac_file
        header = archive.fhm_headers[0]
        blob = read_fhm_blob(archive, header)
        containers = parse_fhm_container(blob)
        self.assertEqual(get_item_payload(blob, containers.items[0]), b'prefix')
        for index in (1, 1, 1):
            containers = get_child_container(blob, containers, index)
        appended = get_child_container(blob, containers, 1)
        texture = font_output / '1/1/1/1.nut'
        self.assertEqual(get_item_payload(blob, appended.items[1]), texture.read_bytes())
        self.assertEqual(header.memory_ranges[2].memory_type, 1)
        self.assertEqual(list(sparse.rglob('*.metadata.json')), [])

    def test_rejects_glyph_that_references_an_undeclared_page(self):
        (self.font_dir / '0.uifont').write_bytes(uifont_bytes(1, 1))
        with self.assertRaisesRegex(ValueError, 'uses atlas page 1, but the font declares 1 pages'):
            load_pac_pack_source(self.root)

    def test_copied_page_sidecars_reconstruct_range_in_original_root(self):
        original = self.root_metadata.read_bytes()
        existing = {self.font_dir / name for name in output_names(self.result) if (self.font_dir / name).exists()}
        save_font(self.result, self.font_dir, existing)
        self.root_metadata.write_bytes(original)

        pack_source = load_pac_pack_source(self.root)
        self.assertEqual(pack_source.roots[0].root_ranges_metadata[2], {'MemoryType': 1, 'Size': 0, 'Alignment': 4096})
        self.assertEqual(self.root_metadata.read_bytes(), original)

    def test_failed_sidecar_publish_restores_the_previous_font(self):
        original_metadata = self.root_metadata.read_bytes()
        font_path = self.font_dir / '0.uifont'
        original_font = font_path.read_bytes()
        existing = {self.font_dir / name for name in output_names(self.result) if (self.font_dir / name).exists()}
        replace = Path.replace

        def fail_on_root_sidecar(source, target):
            if target == self.root_metadata:
                raise PermissionError('Root sidecar is locked')
            return replace(source, target)

        with patch.object(Path, 'replace', fail_on_root_sidecar):
            with self.assertRaisesRegex(PermissionError, 'Root sidecar is locked'):
                save_font(self.result, self.font_dir, existing)
        self.assertEqual(font_path.read_bytes(), original_font)
        self.assertEqual(self.root_metadata.read_bytes(), original_metadata)
        self.assertFalse((self.tex_root / '1').exists())
        self.assertFalse((self.tex_root / '1.metadata.json').exists())
