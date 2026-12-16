from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import freetype

from app.aci_font_tools.uifont_builder import (
    UIFontBuildConfig, append_font_block, build_uifont_package, find_unavailable_codepoints,
)
from app.aci_font_tools.uifont_parser import parse_uifont
from app.tests.test_uifont_atlas_pages import uifont_bytes


class UnavailableCodepointTests(unittest.TestCase):
    def test_reports_only_missing_source_glyphs_without_template_fallbacks(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / 'source.uifont'
            source.write_bytes(uifont_bytes(1, 0))
            template = parse_uifont(source)
            template = append_font_block(template, template.blocks[0])
            template = append_font_block(template, template.blocks[0])
            selected = list(map(ord, 'A\u0378BC'))
            configs = {
                0: UIFontBuildConfig(0, 'Test', 'first.ttf', 12, selected.copy()),
                1: UIFontBuildConfig(1, 'Test', 'second.ttf', 12, selected.copy()),
                2: UIFontBuildConfig(2, 'Test', '', 12, selected.copy(), allow_bitmap_source=True),
            }
            first, second = Mock(), Mock()
            first.get_char_index.side_effect = lambda value: int(chr(value) in 'BC')
            second.get_char_index.side_effect = lambda value: int(chr(value) == 'C')
            faces = {'first.ttf': first, 'second.ttf': second}
            with patch.object(freetype, 'Face', side_effect=faces.__getitem__):
                with self.assertRaisesRegex(ValueError, r'does not contain U\+0378, and the template has no fallback glyph'):
                    build_uifont_package(template, configs, folder, 32, 32, 1)
                removed = find_unavailable_codepoints(template, configs)

        self.assertEqual(removed, {0: {0x0378}, 1: {0x0378, ord('B')}})
        self.assertTrue(all(config.charset_codepoints == selected for config in configs.values()))
        first.load_char.assert_not_called()
        second.load_char.assert_not_called()
