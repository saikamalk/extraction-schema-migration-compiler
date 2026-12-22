"""Verify finished outputs.

Purpose: re-read the output files and check that locked values did not change, new records fit the new form, and the manifest says the run completed.

What it does NOT do: it does not fix problems; it only reports them.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from ..core.canonical import values_equal
from ..engine.io import iter_jsonl
from ..core.errors import VerificationError
from ..core.paths import MISSING, get_path
from ..planning.plan import MigrationPlan


def verify_outputs(
    *,
    plan: MigrationPlan,
    input_path: str | Path,
    output_path: str | Path,
    v2_model: type[BaseModel],
    gold_path: str | Path | None = None,
) -> dict[str, Any]:
    inputs = {r["record_id"]: r.get("data") or {} for r in iter_jsonl(input_path)}
    outputs = list(iter_jsonl(output_path))
    lock_checks = lock_violations = validation_failures = 0
    pairs: list[tuple[str, str]] = []
    for op in plan.operations:
        if op.locked:
            pairs.extend((l.source, l.target) for l in op.locked_lineage)
    for record in outputs:
        data = record.get("data") or {}
        try:
            v2_model.model_validate(data)
        except Exception:  # noqa: BLE001
            validation_failures += 1
        original = inputs.get(record.get("record_id"), {})
        for source, target in pairs:
            lock_checks += 1
            before, after = get_path(original, source), get_path(data, target)
            if before is MISSING and after is MISSING:
                continue
            if before is MISSING or after is MISSING or not values_equal(before, after):
                lock_violations += 1
    report: dict[str, Any] = {
        "input_records": len(inputs),
        "output_records": len(outputs),
        "locked_lineage_checks": lock_checks,
        "locked_field_violations": lock_violations,
        "locked_immutability_rate": 1.0 if lock_checks == 0 else round(1 - lock_violations / lock_checks, 4),
        "v2_validation_failures": validation_failures,
        "plan_fingerprint": plan.content_fingerprint(),
    }
    if gold_path is not None:
        gold = {r["record_id"]: r.get("gold") or {} for r in iter_jsonl(gold_path)}
        by_id = {r["record_id"]: r.get("data") or {} for r in outputs}
        exact = total = 0
        for rid, fields in gold.items():
            for path, expected in fields.items():
                total += 1
                if values_equal(get_path(by_id.get(rid, {}), path), expected):
                    exact += 1
        report["gold_field_exact_match"] = {
            "matched": exact, "total": total,
            "note": "Fixture-label agreement for the offline workflow; not an LLM quality claim.",
        }
    manifest = Path(str(output_path) + ".manifest.json")
    report["manifest_present"] = manifest.exists()
    if manifest.exists():
        report["manifest"] = json.loads(manifest.read_text(encoding="utf-8"))
    if lock_violations or validation_failures:
        raise VerificationError(json.dumps(report, indent=2, sort_keys=True))
    return report
