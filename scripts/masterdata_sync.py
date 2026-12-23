"""Import all runtime master files from one verified public master-data version.

The public repository publishes metadata.json, master_data.json and two CSVs.
Nothing is written unless all four describe the same version, and the three
sync scripts always update every output together.
"""
from __future__ import annotations

import contextlib
import csv
import hashlib
import io
import json
import os
import re
import sys
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from sync_boss_names import build_boss_names
from sync_character_aliases import build_aliases
from sync_character_master import build_master, render_outputs

DEFAULT_BASE_URL = "https://raw.githubusercontent.com/priconner51bk-prog/priconner_master_data/main/dist"
SCHEMA_VERSION = "1"
SOURCE = "github.com/esterTion/redive_master_db_diff"
METADATA_KEYS = ("schema_version", "source", "source_commit", "content_hash", "generated_at")
CSV_FILES = {"characters": "characters.csv", "clan_battle_bosses": "clan_battle_bosses.csv"}
LABELS = {"characters": "キャラ", "clan_battle_bosses": "ボス"}
BOSS_COUNT = 5
DEFAULT_PATHS = {
    "master_json": "data/character_master.json",
    "master_python": "scripts/character_master.py",
    "aliases_json": "data/character_aliases.json",
    "bosses_json": "data/boss_names.json",
    # Under priconner_tl/data so the sync workflow commits it, while the
    # Pages deployment (which lists its files) never publishes it.
    "source_record": "priconner_tl/data/master_source.json",
}


class SyncRejected(ValueError):
    """The published data must not be imported."""


class MixedOutputs(RuntimeError):
    """A replacement failed and the previous files could not all be restored."""


def resolve_base_url(source_url: str | None, csv_name: str) -> str:
    """Return the one directory that every sync script must read from."""
    given = [
        (source_url, csv_name),
        (os.getenv("CHARACTER_SOURCE_URL"), CSV_FILES["characters"]),
        (os.getenv("BOSS_SOURCE_URL"), CSV_FILES["clan_battle_bosses"]),
    ]
    bases = set()
    for url, expected in given:
        if not url:
            continue
        base, _, name = url.rpartition("/")
        if name != expected:
            raise SyncRejected(f"取得元は公開データの {expected} を指定してください（版を照合できません）: {url}")
        bases.add(base)
    if len(bases) > 1:
        raise SyncRejected("キャラとボスの取得元が違うため、1つの版にそろえられません: " + " / ".join(sorted(bases)))
    return bases.pop() if bases else DEFAULT_BASE_URL


def fetch_text(url: str, opener=urlopen) -> str:
    request = Request(url, headers={"User-Agent": "priconner-tl-formatter/1.0"})
    name = url.rpartition("/")[2]
    try:
        with opener(request, timeout=30) as response:
            return response.read().decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SyncRejected(f"{name} の文字コードが不正です（UTF-8ではありません）") from exc
    except HTTPError as exc:
        missing = "（ファイルが見つかりません）" if exc.code == 404 else ""
        raise SyncRejected(f"{name} を取得できません: HTTP {exc.code}{missing} {url}") from exc
    except (OSError, HTTPException) as exc:
        raise SyncRejected(f"{name} を取得できません（通信の失敗か、ファイルがありません）: {url}") from exc


def _load_object(text: str, name: str) -> dict:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SyncRejected(f"{name} がJSONとして読めません（途中で切れた可能性があります）") from exc
    if not isinstance(value, dict):
        raise SyncRejected(f"{name} の形式が想定と違います")
    return value


def _json_rows(payload: dict, kind: str) -> list[tuple[str, str, list[str]]]:
    label = LABELS[kind]
    rows = payload.get(kind)
    if not isinstance(rows, list) or not rows:
        raise SyncRejected(f"master_data.json に{label}がありません")
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise SyncRejected(f"{label}の行の形式が想定と違います")
        key, name, aliases = row.get("id"), row.get("name"), row.get("aliases")
        if type(key) is not int or key <= 0:
            raise SyncRejected(f"{label}のidが正の整数ではありません: {key!r}")
        if not isinstance(name, str) or not name.strip():
            raise SyncRejected(f"{label}の名前が空です: id={key}")
        if not isinstance(aliases, list) or not all(isinstance(value, str) for value in aliases):
            raise SyncRejected(f"{label}のaliasesが文字列の配列ではありません: id={key}")
        result.append((str(key), name, aliases))
    keys = [key for key, _, _ in result]
    if len(keys) != len(set(keys)):
        duplicated = sorted({key for key in keys if keys.count(key) > 1})
        raise SyncRejected(f"{label}のIDが重複しています: {', '.join(duplicated[:5])}")
    return result


def _check_csv(text: str, expected: list[tuple[str, str, list[str]]], name: str) -> None:
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise SyncRejected(f"{name} がCSVとして読めません（途中で切れた可能性があります）") from exc
    if rows and rows[-1] == []:
        rows.pop()  # One blank line at the end loses no data.
    header = [field.strip() for field in rows[0]] if rows else []
    if any(header.count(field) != 1 for field in ("id", "name", "aliases")):
        raise SyncRejected(f"{name} に必須の列 id, name, aliases がそろっていません")
    if any(len(row) != len(header) for row in rows[1:]):
        raise SyncRejected(f"{name} に列が足りない（または多い）行があります（途中で切れた可能性があります）")
    id_col, name_col, aliases_col = (header.index(field) for field in ("id", "name", "aliases"))
    try:
        actual = [(row[id_col], row[name_col], json.loads(row[aliases_col])) for row in rows[1:]]
    except json.JSONDecodeError as exc:
        raise SyncRejected(f"{name} のaliasesがJSONの配列ではありません（途中で切れた可能性があります）") from exc
    if len(actual) != len(expected):
        raise SyncRejected(
            f"{name} の件数が master_data.json と違います（CSV {len(actual)}件 / JSON {len(expected)}件）。"
            "途中で切れたか、版が混ざっています")
    if actual != expected:
        raise SyncRejected(f"{name} の内容が master_data.json と違います。版が混ざっている可能性があります")


def verify_release(files: dict[str, str]) -> dict[str, str]:
    """Check the four published files and return the version they describe."""
    metadata = _load_object(files["metadata.json"], "metadata.json")
    payload = _load_object(files["master_data.json"], "master_data.json")
    for key in METADATA_KEYS:
        if not isinstance(metadata.get(key), str) or not metadata[key]:
            raise SyncRejected(f"metadata.json に {key} がありません")
        if payload.get(key) != metadata[key]:
            raise SyncRejected(f"metadata.json と master_data.json の {key} が違います（版が混ざっています）")
    if metadata["schema_version"] != SCHEMA_VERSION:
        raise SyncRejected(f"未対応の schema_version です: {metadata['schema_version']}")
    if metadata["source"] != SOURCE:
        raise SyncRejected(f"source が想定と違います: {metadata['source']}")
    if not re.fullmatch(r"[0-9a-f]{40}", metadata["source_commit"]):
        raise SyncRejected("source_commit が40桁のSHAではありません")
    rows = {kind: _json_rows(payload, kind) for kind in CSV_FILES}
    bosses = rows["clan_battle_bosses"]
    if len(bosses) != BOSS_COUNT or len({name.strip() for _, name, _ in bosses}) != BOSS_COUNT:
        raise SyncRejected(f"ボスは名前の違う{BOSS_COUNT}件ちょうどが必要です（取得 {len(bosses)}件）")
    content = {key: metadata[key] for key in ("schema_version", "source", "source_commit")}
    content.update({kind: payload[kind] for kind in CSV_FILES})
    digest = hashlib.sha256(json.dumps(
        content, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    if metadata["content_hash"] != digest:
        raise SyncRejected("content_hash が master_data.json の中身と一致しません")
    for kind, name in CSV_FILES.items():
        _check_csv(files[name], rows[kind], name)
    return {key: metadata[key] for key in ("schema_version", "source", "source_commit", "content_hash")}


def check_no_character_lost(master: dict, previous_path: Path) -> None:
    """The contract forbids characters disappearing between versions."""
    if not previous_path.exists():
        return
    previous = _load_object(previous_path.read_text(encoding="utf-8"), str(previous_path))
    lost = sorted(set(previous) - set(master))
    if lost:
        raise SyncRejected(
            f"前回取り込んだキャラが{len(lost)}件なくなっています"
            f"（前回 {len(previous)}件 → 今回 {len(master)}件）。ID: {', '.join(lost)}\n"
            "正しい削除だと確認できた場合の直し方: "
            "data/character_master.json と priconner_tl/data/character_master.json の両方から"
            "上のIDを消して commit し、同期（Sync character master）を手動で実行してください。")


def _write_all(outputs: dict[Path, str]) -> None:
    """Replace every output, or restore all of them if any replacement fails."""
    originals = {path: path.read_bytes() if path.exists() else None for path in outputs}
    staged = {path: path.with_name(f".{path.name}.sync.tmp") for path in outputs}
    restoring = {path: path.with_name(f".{path.name}.restore.tmp") for path in outputs}
    replaced: list[Path] = []
    try:
        for path, text in outputs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            staged[path].write_text(text, encoding="utf-8")
        for path, temporary in staged.items():
            os.replace(temporary, path)
            replaced.append(path)
    except BaseException as cause:
        unrestored = []
        for path in replaced:
            try:
                if originals[path] is None:
                    path.unlink(missing_ok=True)
                else:
                    # Never truncate in place: a failed restore must leave a whole file.
                    restoring[path].write_bytes(originals[path])
                    os.replace(restoring[path], path)
            except OSError:
                unrestored.append(str(path))
        if unrestored:
            raise MixedOutputs(f"{cause}（戻せなかったファイル: {', '.join(unrestored)}）") from cause
        raise
    finally:
        for temporary in (*staged.values(), *restoring.values()):
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)


def sync_all(base_url: str, paths: dict[str, str] | None = None) -> dict[str, object]:
    """Fetch one version, verify it, then write the runtime files.

    Without ``paths`` every runtime file is updated together. With ``paths``
    only those files are written, as a side export that leaves the runtime
    set untouched.
    """
    runtime = {Path(path).resolve() for path in DEFAULT_PATHS.values()}
    if any(Path(path).resolve() in runtime for path in (paths or {}).values()):
        raise SyncRejected(
            "通常の生成物を出力先に指定すると版がそろわなくなります。引数の --json / --python なしで実行してください")
    previous = Path(DEFAULT_PATHS["master_json"])
    if paths and not previous.exists():
        raise SyncRejected(f"比較する前回の生成物 {previous} がありません。リポジトリの直下で実行してください")
    files = {name: fetch_text(f"{base_url}/{name}")
             for name in ("metadata.json", "master_data.json", *CSV_FILES.values())}
    version = verify_release(files)
    master = build_master(files[CSV_FILES["characters"]])
    check_no_character_lost(master, previous)
    aliases = build_aliases(files[CSV_FILES["characters"]])
    bosses = build_boss_names(files[CSV_FILES["clan_battle_bosses"]])

    def dump(value: object) -> str:
        return json.dumps(value, ensure_ascii=False, indent=2) + "\n"

    master_json, master_python = render_outputs(master)
    texts = {
        "master_json": master_json,
        "master_python": master_python,
        "aliases_json": dump(aliases),
        "bosses_json": dump({"boss_names": bosses}),
        "source_record": dump(version),
    }
    _write_all({Path(path): texts[key] for key, path in (paths or DEFAULT_PATHS).items()})
    return {"version": version, "characters": len(master),
            "aliases": len(aliases["character_aliases"]), "bosses": len(bosses)}


def run(source_url: str | None, csv_name: str, paths: dict[str, str | None]) -> dict[str, object] | None:
    """CLI wrapper: return None after explaining why the import failed."""
    given = {key: path for key, path in paths.items() if path is not None}
    try:
        result = sync_all(resolve_base_url(source_url, csv_name), given or None)
    except MixedOutputs as exc:
        print("同期に失敗し、元に戻すこともできませんでした。生成物に新旧の版が混ざっている可能性があります。"
              f"原因を直して同期を再実行すれば直ります。理由: {exc}", file=sys.stderr)
        return None
    except Exception as exc:  # Any failure must leave the files and exit non-zero.
        print(f"同期を中止しました。生成物は変更していません。理由: {exc}", file=sys.stderr)
        return None
    version = result["version"]
    print(f"取り込んだ版: source_commit={version['source_commit']} content_hash={version['content_hash']}")
    return result
