#!/usr/bin/env python3
"""Fetch the character-name sheet and build the runtime alias JSON."""
from __future__ import annotations

import argparse
import csv
import io

from masterdata_character_csv import masterdata_rows


def build_aliases(csv_text: str) -> dict[str, dict[str, str]]:
    rows = list(csv.reader(io.StringIO(csv_text)))
    master_rows = masterdata_rows(rows)
    if master_rows is not None:
        aliases: dict[str, str] = {}
        for _, formal, values in master_rows:
            # Runtime convention is formal name -> display alias. The unified
            # sheet stores both in the aliases array, so choose the first
            # non-formal alias as the display form.
            for value in values:
                alias = str(value).strip()
                if alias and alias != formal:
                    aliases[formal] = alias
                    break
        return {
            "character_aliases": dict(sorted(aliases.items())),
            "learned_name_aliases": {"スミレ": "すみれ"},
        }
    if not rows or rows[0][:3] != ["キャラID", "名称", "略称"]:
        raise ValueError("キャラタブのヘッダーが想定と異なります")
    aliases: dict[str, str] = {}
    for row in rows[1:]:
        if len(row) < 3:
            continue
        formal, short = row[1].strip(), row[2].strip()
        if formal and short and formal != short:
            aliases[formal] = short
    # 旧TLで使われていた表記も、シートの正式な略称へ寄せる。
    return {
        "character_aliases": dict(sorted(aliases.items())),
        "learned_name_aliases": {"スミレ": "すみれ"},
    }


def main(argv: list[str] | None = None) -> int:
    from masterdata_sync import run

    parser = argparse.ArgumentParser()
    parser.add_argument("--source-url")
    parser.add_argument("--json", default="data/character_aliases.json")
    args = parser.parse_args(argv)
    result = run(args.source_url, "characters.csv", {"aliases_json": args.json})
    if result is None:
        return 1
    print(f"エイリアス同期完了: {result['aliases']}件")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
