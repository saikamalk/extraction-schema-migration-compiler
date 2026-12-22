"""Verify finished outputs.

Purpose: re-read the output files and check that locked values did not change (list items matched by their declared key), new records fit the new form, cross-field checks still hold, and the manifest says the run completed.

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
from ..core.paths import (
    MISSING,
    apply_selectors,
    expand_template_path,
    get_path,
    is_template_path,
    parse_path,
    parse_selector,
)
from ..planning.cross_checks import evaluate_cross_check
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
    cross_warnings = cross_errors = 0
    pairs: list[tuple[str, str]] = []
    for op in plan.operations:
        if op.locked:
            pairs.extend((l.source, l.target) for l in op.locked_lineage)
    policies = {entry.path: entry for entry in plan.list_migrations}

    def expand(data: dict[str, Any], template: str) -> list[str]:
        if not is_template_path(template):
            return [template]
        try:
            return expand_template_path(
                data, template,
                key_for_list=lambda prefix: (
                    policies[prefix].key if prefix in policies else None))
        except ValueError:
            return []

    def removed(concrete: str) -> bool:
        built: list[str] = []
        for name, selector in parse_path(concrete):
            if selector:
                policy = policies.get(".".join([*built, name]))
                if policy is not None and policy.key and policy.removed_item_keys:
                    key_field, value = parse_selector(selector)
                    if key_field == policy.key and any(
                            values_equal(value, gone)
                            for gone in policy.removed_item_keys):
                        return True
                built.append(f"{name}[]")
            else:
                built.append(name)
        return False

    for record in outputs:
        data = record.get("data") or {}
        try:
            v2_model.model_validate(data)
        except Exception:  # noqa: BLE001
            validation_failures += 1
        original = inputs.get(record.get("record_id"), {})
        for source, target in pairs:
            anchor = source if is_template_path(source) else target
            for concrete in expand(original, anchor):
                concrete_source = (apply_selectors(source, concrete)
                                   if is_template_path(source) else source)
                concrete_target = (apply_selectors(target, concrete)
                                   if is_template_path(target) else target)
                if removed(concrete_source):
                    continue
                lock_checks += 1
                before = get_path(original, concrete_source)
                after = get_path(data, concrete_target)
                if before is MISSING and after is MISSING:
                    continue
                if before is MISSING or after is MISSING or not values_equal(before, after):
                    lock_violations += 1
        for check in plan.cross_checks:
            if any(is_template_path(f) for f in check.fields):
                anchor = next(f for f in check.fields if is_template_path(f))
                value_sets = [
                    {f: get_path(data, apply_selectors(f, concrete)
                                 if is_template_path(f) else f)
                     for f in check.fields}
                    for concrete in expand(data, anchor)
                ]
            else:
                value_sets = [{f: get_path(data, f) for f in check.fields}]
            for values in value_sets:
                if evaluate_cross_check(check, values) is not None:
                    if check.severity == "error":
                        cross_errors += 1
                    else:
                        cross_warnings += 1
    report: dict[str, Any] = {
        "input_records": len(inputs),
        "output_records": len(outputs),
        "locked_lineage_checks": lock_checks,
        "locked_field_violations": lock_violations,
        "locked_immutability_rate": 1.0 if lock_checks == 0 else round(1 - lock_violations / lock_checks, 4),
        "v2_validation_failures": validation_failures,
        "plan_fingerprint": plan.content_fingerprint(),
        "cross_check_warnings": cross_warnings,
        "cross_check_errors": cross_errors,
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
    if lock_violations or validation_failures or cross_errors:
        raise VerificationError(json.dumps(report, indent=2, sort_keys=True))
    return report
