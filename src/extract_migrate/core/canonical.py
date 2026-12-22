"""Canonical values: one stable text form for any value.

Purpose: turn values into stable JSON text, hash them, and compare two values fairly. Other modules use this for fingerprints and locked-value checks.

What it does NOT do: it does not read files, change records, or decide if a value is correct.
"""
from __future__ import annotations

import hashlib, json, math
from typing import Any

def _check(v: Any) -> Any:
    if isinstance(v, float) and not math.isfinite(v):
        raise ValueError("non-finite floats are not canonicalizable")
    if isinstance(v, dict):
        return {str(k): _check(v[k]) for k in sorted(v, key=lambda x: str(x))}
    if isinstance(v, (list, tuple)):
        return [_check(x) for x in v]
    return v

def canonical_json(value: Any) -> str:
    return json.dumps(_check(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

def canonical_bytes(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")

def sha256_hex(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)):
        data = bytes(value)
    elif isinstance(value, str):
        data = value.encode("utf-8")
    else:
        data = canonical_bytes(value)
    return "sha256:" + hashlib.sha256(data).hexdigest()

def values_equal(a: Any, b: Any) -> bool:
    return canonical_bytes(a) == canonical_bytes(b)
