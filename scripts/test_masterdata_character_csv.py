import csv
import io
import unittest

from sync_character_aliases import build_aliases
from sync_character_master import build_master


def public_csv(header, first_aliases='["Formal", "Display", "Display"]'):
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=header, extrasaction="ignore")
    writer.writeheader()
    writer.writerow({"id": "123401", "name": "Formal", "name_en": "Ignored",
                     "aliases": first_aliases, "extra": "untouched"})
    writer.writerow({"id": "123501", "name": "Other", "aliases": ""})
    return stream.getvalue()


class PublicMasterdataCSVTests(unittest.TestCase):
    def test_legacy_new_and_reordered_headers_are_equivalent(self):
        for header in (["id", "name", "name_en", "aliases"], ["id", "name", "aliases"],
                       ["aliases", "extra", "name", "id"]):
            with self.subTest(header=header):
                data = public_csv(header)
                self.assertEqual(build_master(data), {
                    "123401": {"formal_name": "Formal", "aliases": ["Formal", "Display"], "image_url": ""},
                    "123501": {"formal_name": "Other", "aliases": ["Other"], "image_url": ""},
                })
                self.assertEqual(build_aliases(data)["character_aliases"], {"Formal": "Display"})

    def test_plain_alias_and_utf8_bom_are_supported(self):
        data = "\ufeff"+public_csv(["id", "name", "aliases"], first_aliases=" Display ")
        self.assertEqual(build_aliases(data)["character_aliases"], {"Formal": "Display"})

    def test_missing_or_duplicate_required_headers_fail_closed(self):
        for text in ("id,name\n1,Example\n", "id,name,aliases,aliases\n1,Example,x,y\n"):
            for parse in (build_master, build_aliases):
                with self.subTest(text=text,parse=parse), self.assertRaises(ValueError):
                    parse(text)
