from __future__ import annotations
from typing import Any
MISSING = object()

def get_path(data: Any, path: str, default=MISSING):
    cur = data
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur

def set_path(data: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    cur = data
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value

def delete_path(data: dict, path: str) -> Any:
    parts = path.split(".")
    cur = data
    for part in parts[:-1]:
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    if isinstance(cur, dict):
        return cur.pop(parts[-1], MISSING)
    return MISSING
