"""Read only the header-defined public masterdata character CSV contract."""
from __future__ import annotations

import json


def masterdata_rows(rows: list[list[str]]) -> list[tuple[str, str, list[str]]] | None:
    """Return unified CSV rows, or None for a different legacy sheet format."""
    if not rows:
        return None
    header = [field.strip().lstrip("\ufeff") for field in rows[0]]
    required = ("id", "name", "aliases")
    if not {"id", "name"} <= set(header):
        return None
    if any(header.count(field) != 1 for field in required):
        raise ValueError("Public character CSV requires unique id, name and aliases headers")
    id_col, name_col, aliases_col = (header.index(field) for field in required)
    data = []
    for row in rows[1:]:
        if len(row) <= max(id_col, name_col):
            continue
        key, formal = row[id_col].strip(), row[name_col].strip()
        if not key or not formal:
            continue
        text = row[aliases_col].strip() if len(row) > aliases_col else ""
        if not text:
            values = []
        else:
            try:
                values = json.loads(text)
            except json.JSONDecodeError:
                values = [text]  # Legacy single plain-text aliases.
            if isinstance(values, str):
                values = [values]
            if not isinstance(values, list):
                raise ValueError("Public character CSV aliases must be a JSON array")
        aliases = [str(value).strip() for value in values if str(value).strip()]
        data.append((key, formal, aliases))
    return data
