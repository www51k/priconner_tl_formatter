#!/usr/bin/env python3
"""Fetch the current full boss list and build the runtime boss-name JSON."""
from __future__ import annotations

import argparse
import csv
import io


def build_boss_names(csv_text: str) -> list[str]:
    rows = list(csv.reader(io.StringIO(csv_text)))
    if rows and rows[0] == ["ボス名"]:
        names = [row[0].strip() for row in rows[1:] if row and row[0].strip()]
        if not names:
            raise ValueError("ボス名を1件も取得できませんでした")
        return list(dict.fromkeys(names))

    # 上流CSVは列の追加・並べ替えがあるため、名前列の位置はヘッダーから判定する。
    if rows:
        header = [column.strip().lower() for column in rows[0]]
        if "name" in header:
            name_index = header.index("name")
            names = [row[name_index].strip() for row in rows[1:] if len(row) > name_index and row[name_index].strip()]
            if not names:
                raise ValueError("ボス名を1件も取得できませんでした")
            return list(dict.fromkeys(names))

    if len(rows) < 2 or not rows[0] or rows[0][0].strip() != "boss1":
        header = ",".join(rows[0]) if rows else "(空)"
        raise ValueError(f"ボス名CSVのヘッダーが想定外です: {header}")
    names = [cell.strip() for cell in rows[1] if cell.strip()]
    if not names:
        raise ValueError("ボス名を1件も取得できませんでした")
    return list(dict.fromkeys(names))


def main(argv: list[str] | None = None) -> int:
    from masterdata_sync import run

    parser = argparse.ArgumentParser()
    parser.add_argument("--source-url")
    parser.add_argument("--json", default="data/boss_names.json")
    args = parser.parse_args(argv)
    result = run(args.source_url, "clan_battle_bosses.csv", {"bosses_json": args.json})
    if result is None:
        return 1
    print(f"ボス名同期完了: {result['bosses']}件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
