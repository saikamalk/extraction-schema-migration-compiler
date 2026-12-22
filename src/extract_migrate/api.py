"""FieldLock Python API: one function for the whole safe workflow.

Purpose: let a developer update AI-extracted records from inside their
own Python code, without running five separate commands. The safety
gates stay: the plan is built, shown for review, approved by a named
human, run, and verified. Approval is never silent — ``approved_by``
is required, and an optional ``review`` callback can stop the run.

What it does NOT do: it does not hide the plan. The approved plan file
is written to the output folder so anyone can audit what was approved.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from .core.errors import InputError, PlanError
from .engine.hooks import MigrationHooks
from .engine.runner import run_migration
from .extraction.fake import FakeExtractor
from .extraction.providers import AzureOpenAIExtractor, OpenAIExtractor
from .extraction.types import Extractor
from .planning.cross_checks import CrossCheck
from .planning.plan import (
    ListMigration,
    MigrationPlan,
    dump_plan,
    plan_from_diff,
    validate_plan,
)
from .schema.diff import diff_models
from .schema.snapshot import snapshot_model
from .verification.checks import verify_outputs

RECORD_EXAMPLE = (
    '{"record_id": "rec-001", "data": {"company": "Northstar Robotics"}, '
    '"evidence_ids": ["ev-001"]}'
)
EVIDENCE_EXAMPLE = (
    '{"evidence_id": "ev-001", "record_id": "rec-001", '
    '"document_id": "doc-1", "text": "Northstar was founded in Pune.", '
    '"source_hash": "sha256:..."}'
)


def plan_summary(plan: MigrationPlan) -> dict[str, Any]:
    """Plain-English summary of a plan, for humans to review."""
    groups: dict[str, list[str]] = {
        "locked": [], "copy_rule": [], "default": [],
        "ai_fill": [], "blank_if_no_proof": [], "needs_human": [],
        "removed": [], "unsupported": [],
        "cross_checks": [], "list_migrations": [],
    }
    lines: list[str] = []
    for op in plan.operations:
        targets = ", ".join(op.target_paths) or ", ".join(op.source_paths)
        if op.action == "locked_copy":
            groups["locked"].append(targets)
            lines.append(f"LOCKED (do not touch): {targets}")
        elif op.action == "transform":
            groups["copy_rule"].append(targets)
            lines.append(f"COPY RULE (no AI needed): {', '.join(op.source_paths)} -> {targets}")
        elif op.action == "default_backfill":
            groups["default"].append(targets)
            lines.append(f"DEFAULT VALUE: {targets} = {op.default_value!r}")
        elif op.action == "semantic_extract":
            groups["ai_fill"].append(targets)
            lines.append(f"AI FILLS FROM DOCUMENT: {targets}")
            if op.abstention_policy == "abstain_null":
                groups["blank_if_no_proof"].append(targets)
                lines.append(f"  -> blank if the document has no proof: {targets}")
        elif op.action == "drop":
            groups["removed"].append(targets)
            lines.append(f"REMOVED (needs your OK): {targets}")
        elif op.action == "unsupported":
            groups["unsupported"].append(targets)
            lines.append(f"NOT SUPPORTED YET: {targets}")
        else:  # ambiguous
            groups["needs_human"].append(targets)
            lines.append(f"NEEDS A HUMAN DECISION: {targets} — {op.rationale}")
    for check in plan.cross_checks:
        label = f"{check.name} ({check.rule}: {', '.join(check.fields)})"
        groups["cross_checks"].append(label)
        lines.append(
            f"CROSS-FIELD CHECK ({check.severity}): {label}"
            + (" — record fails if boxes disagree" if check.severity == "error"
               else " — record passes with a warning note"))
    for entry in plan.list_migrations:
        label = entry.path
        groups["list_migrations"].append(label)
        key_text = f"matched by {entry.key}" if entry.key else "NO KEY DECLARED YET"
        lines.append(
            f"LIST ITEMS: {entry.path} {key_text}; added items: "
            f"{entry.added_items}"
            + (f"; removed item keys: {entry.removed_item_keys!r}"
               if entry.removed_item_keys else ""))
    counts = {key: len(value) for key, value in groups.items()}
    return {"counts": counts, "fields": groups, "lines": lines}


def _check_jsonl(path: str | Path, *, kind: str, required: tuple[str, ...],
                 example: str, unique_key: str | None = None) -> int:
    p = Path(path)
    if not p.exists():
        raise InputError(
            f"{kind} file not found: {p}\n"
            f"Give a JSONL file (one JSON object per line), like:\n  {example}")
    count = 0
    seen: set[Any] = set()  # IDs only; file text is streamed, not held
    # Stream line by line: a big evidence file must not be read whole
    # into memory just to check it. The run itself indexes evidence
    # on disk (engine/io.py).
    with p.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise InputError(
                    f"{p} line {lineno} is not valid JSON ({exc.msg}).\n"
                    f"Each line must be one JSON object, like:\n  {example}") from exc
            if not isinstance(obj, dict):
                raise InputError(
                    f"{p} line {lineno} must be a JSON object, like:\n  {example}")
            missing = [key for key in required if key not in obj]
            if missing:
                raise InputError(
                    f"{p} line {lineno} is missing {', '.join(missing)}.\n"
                    f"A correct line looks like:\n  {example}")
            if unique_key is not None:
                value = obj.get(unique_key)
                if not isinstance(value, str):
                    raise InputError(
                        f"{p} line {lineno}: {unique_key} must be a "
                        f"string, like:\n  {example}")
                if value in seen:
                    raise InputError(
                        f"{p} line {lineno}: duplicate {unique_key} "
                        f"{value!r}; each {unique_key} must be unique")
                seen.add(value)
            count += 1
    if count == 0:
        raise InputError(f"{kind} file {p} is empty. Example line:\n  {example}")
    return count


def validate_inputs(records: str | Path, evidence: str | Path | None) -> dict[str, int]:
    """Check input files and explain problems in simple English.

    Files are checked line by line, never read whole into memory.
    Duplicate evidence IDs are refused here, before approval, and
    again when the run builds its disk index.
    """
    counts = {"records": _check_jsonl(
        records, kind="Records", required=("record_id", "data"),
        example=RECORD_EXAMPLE)}
    counts["evidence"] = 0
    if evidence is not None:
        counts["evidence"] = _check_jsonl(
            evidence, kind="Evidence (original document text)",
            required=("evidence_id", "text"), example=EVIDENCE_EXAMPLE,
            unique_key="evidence_id")
    return counts


def _make_extractor(provider: str, *, fixtures: str | Path | None,
                    model: str | None, deployment: str | None,
                    provider_max_calls: int | None) -> Extractor:
    if provider == "openai":
        return OpenAIExtractor.from_env(model=model, max_calls=provider_max_calls)
    if provider == "azure":
        return AzureOpenAIExtractor.from_env(
            deployment=deployment, max_calls=provider_max_calls)
    if provider == "fake":
        data = (json.loads(Path(fixtures).read_text(encoding="utf-8"))
                if fixtures else {})
        return FakeExtractor(data)
    raise InputError(
        f"Unknown provider {provider!r}. Use 'fake' (offline test), "
        "'openai', or 'azure'.")


def migrate(
    *,
    old: type[BaseModel],
    new: type[BaseModel],
    records: str | Path,
    evidence: str | Path | None,
    out_dir: str | Path,
    approved_by: str,
    provider: str = "fake",
    fixtures: str | Path | None = None,
    extractor: Extractor | None = None,
    model: str | None = None,
    deployment: str | None = None,
    provider_max_calls: int | None = None,
    dry_run: bool = False,
    force: bool = False,
    backup_dir: str | Path | None = None,
    concurrency: int = 1,
    review: Callable[[dict[str, Any]], bool] | None = None,
    hooks: MigrationHooks | dict[str, Callable[[dict[str, Any]], None]] | None = None,
    cross_checks: list[CrossCheck | dict[str, Any]] | None = None,
    list_migrations: list[ListMigration | dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Update records from the old form to the new form, safely.

    Example::

        from fieldlock import migrate
        from myapp.schemas import RecordV1, RecordV2

        result = migrate(
            old=RecordV1, new=RecordV2,
            records="records.jsonl",      # old filled records
            evidence="evidence.jsonl",    # original document text
            out_dir="fieldlock-out",
            approved_by="your-name",      # a human approved the plan
            provider="azure",             # or "openai", or "fake" offline
            provider_max_calls=200,       # hard spend guard
        )
        print(result["migrated_records"], result["locked_field_violations"])

    ``cross_checks`` declares do-two-boxes-agree rules for the plan
    (see docs/nested-and-cross-field.md). ``list_migrations`` overrides
    the generated list-item policies by path, e.g. to declare the item
    key or allow added items. Both are shown in the plan summary and
    covered by the approval fingerprint.

    ``approved_by`` is required: a named human must approve the plan.
    Pass ``review=`` a function that receives the plain-English plan
    summary and returns True to approve, False to stop. Without it,
    calling this function with ``approved_by`` is the approval.

    Pass ``hooks=`` an object (or dict of callables) with any of
    ``on_extraction`` / ``on_record`` / ``on_finish`` to observe the
    run for logging or tracing. Events carry ids and counts, never
    record values. See examples/observability/.

    Returns a simple report dict. Outputs land in ``out_dir``:
    migrated.jsonl, dead-letter.jsonl, provenance.jsonl, plan.yaml,
    and a manifest file written last (the "run complete" marker).
    """
    if not approved_by or not str(approved_by).strip():
        raise PlanError(
            "approved_by is required: a named human must approve the plan "
            "before anything runs.")
    counts = validate_inputs(records, evidence)
    plan = plan_from_diff(diff_models(old, new), plan_id="fieldlock-plan")
    if cross_checks:
        plan.cross_checks = [
            check if isinstance(check, CrossCheck) else CrossCheck.model_validate(check)
            for check in cross_checks]
    if list_migrations:
        overrides = {
            entry.path: entry
            for entry in (
                item if isinstance(item, ListMigration)
                else ListMigration.model_validate(item)
                for item in list_migrations)}
        plan.list_migrations = [
            overrides.pop(entry.path, entry) for entry in plan.list_migrations
        ] + list(overrides.values())
    summary = plan_summary(plan)
    if summary["counts"]["unsupported"]:
        raise PlanError(
            "Some form changes are not supported yet and block the run: "
            + ", ".join(summary["fields"]["unsupported"])
            + ". Nothing was changed.")
    if summary["counts"]["needs_human"]:
        raise PlanError(
            "Some changes need a human decision first: "
            + ", ".join(summary["fields"]["needs_human"])
            + ". Use the step-by-step commands (diff, plan, approve-plan) "
              "to record the decision. Nothing was changed.")
    if summary["counts"]["removed"]:
        raise PlanError(
            "The new form removes fields: "
            + ", ".join(summary["fields"]["removed"])
            + ". Removal needs explicit acknowledgement in the plan file. "
              "Use the step-by-step commands. Nothing was changed.")
    if review is not None and not review(summary):
        return {"approved": False, "stopped": True, "plan_summary": summary,
                "input_counts": counts,
                "message": "Plan not approved. Nothing was changed."}
    validate_plan(plan, require_approved=False,
                  target_field_paths={f.path for f in snapshot_model(new).fields})
    plan.approve(str(approved_by))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    plan_path = out / "plan.yaml"
    dump_plan(plan, plan_path)
    ext = extractor or _make_extractor(
        provider, fixtures=fixtures, model=model, deployment=deployment,
        provider_max_calls=provider_max_calls)
    manifest = run_migration(
        plan=plan, input_path=records, evidence_path=evidence,
        output_path=out / "migrated.jsonl",
        dead_letter_path=out / "dead-letter.jsonl",
        provenance_path=out / "provenance.jsonl",
        v1_model=old, v2_model=new, extractor=ext, dry_run=dry_run,
        force=force, backup_dir=backup_dir, concurrency=concurrency,
        hooks=hooks)
    report: dict[str, Any] = {
        "approved": True, "approved_by": approved_by,
        "plan_path": str(plan_path), "plan_summary": summary,
        "input_counts": counts, "out_dir": str(out),
        **manifest,
    }
    if not dry_run:
        verification = verify_outputs(
            plan=plan, input_path=records,
            output_path=out / "migrated.jsonl", v2_model=new)
        report["locked_field_violations"] = verification["locked_field_violations"]
        report["locked_checks"] = verification["locked_lineage_checks"]
        report["verification"] = verification
        usage = manifest.get("provider_usage") or {}
        report["tokens"] = usage.get("total_tokens")
    return report
