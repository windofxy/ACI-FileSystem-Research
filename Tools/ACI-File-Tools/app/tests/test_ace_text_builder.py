import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from app.aci_text_tools.ace_text_builder import (
    build_ace_text_from_paratranz_json,
    build_applied_paratranz_translation_charset_code_units,
)
from app.aci_text_tools.ace_text_parser import build_ace_text_export_entries, parse_ace_text


class ACETextBuilderTests(unittest.TestCase):
    def test_paratranz_preserves_distinct_texts_with_the_same_hash(self):
        label = b"radio_0001\x00"
        first_text = "First".encode("utf-16-be") + b"\x00\x00"
        second_text = "Second".encode("utf-16-be") + b"\x00\x00"
        label_offset = 88
        first_offset = label_offset + len(label)
        second_offset = first_offset + len(first_text)
        template_data = b"".join((
            struct.pack(">4sIIBB2x5I", b"ACT\x00", 1, 1, 1, 1, 2, 2, 36, 40, 64),
            b"JP\x00\x00",
            struct.pack(">6I", 48, 56, label_offset, first_offset, label_offset, second_offset),
            struct.pack(">6I", 0x12345678, label_offset, 0, 0x12345678, label_offset, 1),
            label,
            first_text,
            second_text,
        ))

        with TemporaryDirectory() as folder:
            template = Path(folder) / "source.act"
            translation = Path(folder) / "translation.json"
            output = Path(folder) / "translated.act"
            template.write_bytes(template_data)
            translation.write_text(json.dumps([
                {"key": "radio_0001", "translation": "甲"},
                {"key": "radio_0001#2", "translation": "乙"},
            ]), encoding="utf-8")

            build_ace_text_from_paratranz_json(template, translation, output, target_language="JP")

            entries = build_ace_text_export_entries(parse_ace_text(output))
            self.assertEqual(
                [(key, entry.hash_value, entry.text_index, entry.values["JP"]) for key, entry in entries],
                [("radio_0001", 0x12345678, 0, "甲"), ("radio_0001#2", 0x12345678, 1, "乙")],
            )
            self.assertEqual(
                build_applied_paratranz_translation_charset_code_units(template, translation, target_language="JP"),
                [ord("甲"), ord("乙")],
            )
