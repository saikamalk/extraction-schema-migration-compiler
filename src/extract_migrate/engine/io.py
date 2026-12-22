"""Read input files: records and evidence.

Purpose: read JSONL files (one JSON object per line) one line at a time, and load evidence pieces into memory. Note: evidence is held in memory, which is fine at demo scale, not yet for very large corpora.

What it does NOT do: it does not change records or write output files.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

from ..core.errors import GuardrailError, InputError
from ..extraction.types import EvidenceChunk


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    with Path(path).open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise InputError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
            if not isinstance(obj, dict):
                raise InputError(f"{path}:{lineno}: each line must be a JSON object")
            yield obj


def load_evidence(path: str | Path | None, max_chars: int) -> dict[str, EvidenceChunk]:
    evidence: dict[str, EvidenceChunk] = {}
    if path is None:
        return evidence
    total = 0
    for raw in iter_jsonl(path):
        chunk = EvidenceChunk.model_validate(raw)
        total += len(chunk.text)
        if total > max_chars * 100:  # demo-scale guard; documented in README
            raise GuardrailError("evidence corpus exceeds demo-scale in-memory limit")
        evidence[chunk.evidence_id] = chunk
    return evidence
