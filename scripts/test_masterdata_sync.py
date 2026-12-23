"""Synthetic-data tests for importing one verified master-data version (no network)."""
import contextlib
import csv
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

import sync_boss_names
import sync_character_aliases
import sync_character_master

SCRIPTS = (sync_character_master, sync_character_aliases, sync_boss_names)
OUTPUTS = ("data/character_master.json", "scripts/character_master.py",
           "data/character_aliases.json", "data/boss_names.json")
RECORD = "priconner_tl/data/master_source.json"


def characters(count=20):
    return [{"id": 100001 + n * 100, "name": f"キャラ{n}", "name_en": f"C{n}",
             "aliases": [f"略{n}"]} for n in range(count)]


def bosses(count=5):
    return [{"id": 401900001 + n, "name": f"ボス{n}", "name_en": f"B{n}", "hp": 1000,
             "release": 202612, "aliases": ["ボス"]} for n in range(count)]


def to_csv(rows, fields):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({**row, "aliases": json.dumps(row["aliases"], ensure_ascii=False, separators=(",", ":"))})
    return stream.getvalue()


def release(chars=None, boss_rows=None, commit="a" * 40):
    data = {"characters": characters() if chars is None else chars,
            "clan_battle_bosses": bosses() if boss_rows is None else boss_rows}
    base = {"schema_version": "1", "source": "github.com/esterTion/redive_master_db_diff",
            "source_commit": commit}
    digest = hashlib.sha256(json.dumps(
        {**base, **data}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    metadata = {**base, "content_hash": digest, "generated_at": "2026-12-01T00:00:00+00:00"}
    return {
        "metadata.json": json.dumps(metadata),
        "master_data.json": json.dumps({**metadata, **data}, ensure_ascii=False, indent=2),
        "characters.csv": to_csv(data["characters"], ["id", "name", "aliases"]),
        "clan_battle_bosses.csv": to_csv(data["clan_battle_bosses"], ["id", "name", "hp", "release", "aliases"]),
    }


class SyncTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.root)
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CHARACTER_SOURCE_URL", None)
        os.environ.pop("BOSS_SOURCE_URL", None)

    def publish(self, files):
        remote = self.root / "remote"
        remote.mkdir(exist_ok=True)
        for name, text in files.items():
            (remote / name).write_bytes(text.encode("utf-8"))

    def run_script(self, script, *arguments):
        name = "clan_battle_bosses.csv" if script is sync_boss_names else "characters.csv"
        url = (self.root / "remote").as_uri() + "/" + name
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            try:
                code = script.main(["--source-url", url, *arguments])
            except Exception as exc:  # The old scripts raise instead of returning 1.
                code, _ = 1, errors.write(repr(exc))
        return code, errors.getvalue()

    def snapshot(self):
        return {name: Path(name).read_bytes() for name in (*OUTPUTS, RECORD) if Path(name).exists()}

    def import_good(self):
        self.publish(release())
        for script in SCRIPTS:
            self.assertEqual(self.run_script(script)[0], 0)
        return self.snapshot()

    def assert_rejected(self, files, reason):
        before = self.import_good()
        self.publish(files)
        for script in SCRIPTS:
            with self.subTest(script=script.__name__):
                code, message = self.run_script(script)
                self.assertNotEqual(code, 0)
                self.assertIn("同期を中止しました", message)
                self.assertIn(reason, message)
                self.assertEqual(self.snapshot(), before)
        self.assertEqual(list(self.root.rglob("*.tmp")), [])

    def test_truncated_character_csv(self):
        files = release()
        text = files["characters.csv"]
        files["characters.csv"] = text[: len(text) // 2]
        self.assert_rejected(files, "characters.csv")

    def test_csv_cut_at_a_line_boundary(self):
        files = release()
        files["characters.csv"] = "".join(files["characters.csv"].splitlines(keepends=True)[:11])
        self.assert_rejected(files, "件数")

    def test_truncated_boss_csv(self):
        files = release()
        files["clan_battle_bosses.csv"] = "".join(files["clan_battle_bosses.csv"].splitlines(keepends=True)[:5])
        self.assert_rejected(files, "件数")

    def test_truncated_json(self):
        files = release()
        files["master_data.json"] = files["master_data.json"][:100]
        self.assert_rejected(files, "master_data.json")

    def test_four_bosses(self):
        self.assert_rejected(release(boss_rows=bosses(4)), "5件ちょうど")

    def test_duplicate_boss_name(self):
        rows = bosses()
        rows[1]["name"] = rows[0]["name"]
        self.assert_rejected(release(boss_rows=rows), "5件ちょうど")

    def test_duplicate_character_id(self):
        rows = characters()
        rows[1]["id"] = rows[0]["id"]
        self.assert_rejected(release(chars=rows), "重複")

    def test_missing_column(self):
        files = release()
        files["characters.csv"] = files["characters.csv"].replace("id,name,aliases", "id,name,other")
        self.assert_rejected(files, "必須の列")

    def test_consistently_published_loss_of_characters(self):
        self.assert_rejected(release(chars=characters(19)), "なくなっています")

    def test_content_hash_mismatch(self):
        files = release()
        for name in ("master_data.json", "characters.csv"):
            files[name] = files[name].replace("キャラ3", "別名3")
        self.assert_rejected(files, "content_hash")

    def test_mixed_versions(self):
        files = release()
        files["metadata.json"] = release(commit="b" * 40)["metadata.json"]
        self.assert_rejected(files, "版が混ざっています")

    def test_one_script_updates_every_output_from_one_version(self):
        for script in SCRIPTS:
            with self.subTest(script=script.__name__):
                for name in (*OUTPUTS, RECORD):
                    Path(name).unlink(missing_ok=True)
                self.publish(release())
                self.assertEqual(self.run_script(script)[0], 0)
                self.assertEqual(len(self.snapshot()), 5)

    def test_outputs_match_the_builders_and_version_is_recorded(self):
        written = self.import_good()
        files = release()
        master = sync_character_master.build_master(files["characters.csv"])
        expected = {
            "data/character_master.json": json.dumps(master, ensure_ascii=False, indent=2) + "\n",
            "scripts/character_master.py":
                '"""Generated from the public character sheet; do not edit manually."""\n'
                "CHARACTER_MASTER = " + repr(master) + "\n",
            "data/character_aliases.json": json.dumps(
                sync_character_aliases.build_aliases(files["characters.csv"]), ensure_ascii=False, indent=2) + "\n",
            "data/boss_names.json": json.dumps(
                {"boss_names": [f"ボス{n}" for n in range(5)]}, ensure_ascii=False, indent=2) + "\n",
        }
        for name, text in expected.items():
            self.assertEqual(written[name], text.replace("\n", os.linesep).encode("utf-8"), name)
        metadata = json.loads(files["metadata.json"])
        record = json.loads(written[RECORD])
        self.assertEqual((record["source_commit"], record["content_hash"]),
                         (metadata["source_commit"], metadata["content_hash"]))

    def test_failed_replacement_restores_every_output(self):
        before = self.import_good()
        self.publish(release(chars=characters(21), commit="b" * 40))
        replace = os.replace
        calls = []

        def failing(source, target):
            calls.append(target)
            if len(calls) == 3:
                raise OSError("disk full")
            replace(source, target)

        with mock.patch("os.replace", failing):
            self.assertNotEqual(self.run_script(sync_character_master)[0], 0)
        self.assertEqual(self.snapshot(), before)

    def test_different_character_and_boss_sources_are_rejected(self):
        before = self.import_good()
        os.environ["BOSS_SOURCE_URL"] = "file:///elsewhere/clan_battle_bosses.csv"
        code, message = self.run_script(sync_character_master)
        self.assertNotEqual(code, 0)
        self.assertIn("取得元が違う", message)
        self.assertEqual(self.snapshot(), before)

    def test_lost_character_message_explains_the_manual_fix(self):
        self.import_good()
        self.publish(release(chars=characters(13)))
        code, message = self.run_script(sync_character_master)
        self.assertNotEqual(code, 0)
        for text in ("data/character_master.json", "priconner_tl/data/character_master.json", "commit", "手動"):
            self.assertIn(text, message)
        for row in characters()[13:]:
            self.assertIn(str(row["id"]), message)

    def test_custom_json_path_still_detects_lost_characters(self):
        before = self.import_good()
        self.publish(release(chars=characters(19)))
        code, message = self.run_script(sync_character_master, "--json", "export.json")
        self.assertNotEqual(code, 0)
        self.assertIn("なくなっています", message)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(Path("export.json").exists())

    def test_custom_paths_write_only_the_named_files(self):
        before = self.import_good()
        self.publish(release(chars=characters(21), commit="b" * 40))
        for script, flag in ((sync_character_master, "--json"), (sync_character_master, "--python"),
                             (sync_character_aliases, "--json"), (sync_boss_names, "--json")):
            with self.subTest(script=script.__name__, flag=flag):
                self.assertEqual(self.run_script(script, flag, "export.out")[0], 0)
                self.assertTrue(Path("export.out").exists())
                self.assertEqual(self.snapshot(), before)
                Path("export.out").unlink()

    def test_runtime_file_cannot_be_named_as_a_single_output(self):
        before = self.import_good()
        self.publish(release(chars=characters(21), commit="b" * 40))
        code, message = self.run_script(sync_boss_names, "--json", "data/boss_names.json")
        self.assertNotEqual(code, 0)
        self.assertIn("版がそろわなく", message)
        self.assertEqual(self.snapshot(), before)

    def test_failed_restore_reports_possibly_mixed_outputs_and_rerun_repairs(self):
        self.import_good()
        self.publish(release(chars=characters(21), commit="b" * 40))
        replace = os.replace
        calls = []

        def failing(source, target):
            calls.append(target)
            if len(calls) >= 3:
                raise OSError("disk full")
            replace(source, target)

        write_bytes = Path.write_bytes

        def no_space(path, data):
            if len(calls) >= 3:
                raise OSError("disk full")
            return write_bytes(path, data)

        with mock.patch("os.replace", failing), mock.patch.object(Path, "write_bytes", no_space):
            code, message = self.run_script(sync_character_master)
        self.assertNotEqual(code, 0)
        self.assertIn("混ざっている可能性", message)
        self.assertIn("再実行", message)
        self.assertNotIn("変更していません", message)
        self.assertEqual(list(self.root.rglob("*.tmp")), [])
        self.assertEqual(self.run_script(sync_character_master)[0], 0)
        self.assertEqual(len(json.loads(Path("data/character_master.json").read_text(encoding="utf-8"))), 21)

    def test_invalid_encoding_is_explained_in_japanese(self):
        before = self.import_good()
        (self.root / "remote" / "characters.csv").write_bytes("id,name,aliases\n1,名前,[]\n".encode("cp932"))
        code, message = self.run_script(sync_character_master)
        self.assertNotEqual(code, 0)
        self.assertIn("characters.csv の文字コードが不正", message)
        self.assertEqual(self.snapshot(), before)

    def test_http_404_is_explained_in_japanese(self):
        before = self.import_good()

        def not_found(opener, request, *args, **kwargs):
            raise HTTPError(getattr(request, "full_url", request), 404, "Not Found", None, None)

        with mock.patch("urllib.request.OpenerDirector.open", not_found):
            code, message = self.run_script(sync_character_master)
        self.assertNotEqual(code, 0)
        self.assertIn("metadata.json を取得できません", message)
        self.assertIn("ファイルが見つかりません", message)
        self.assertEqual(self.snapshot(), before)

    def test_one_trailing_blank_line_is_accepted_but_not_two(self):
        files = release()
        files["characters.csv"] += "\r\n"
        self.publish(files)
        self.assertEqual(self.run_script(sync_character_master)[0], 0)
        files["characters.csv"] += "\r\n"
        self.publish(files)
        self.assertNotEqual(self.run_script(sync_character_master)[0], 0)


if __name__ == "__main__":
    unittest.main()
