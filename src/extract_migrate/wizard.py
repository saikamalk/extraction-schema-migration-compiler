"""FieldLock wizard: one command instead of five.

Purpose: `fieldlock run` asks simple questions (or takes flags),
checks the input files, shows the plan in plain English, asks a human
to approve, runs the migration, verifies locked fields, and prints a
simple report. The safety gates are the same as the step-by-step
commands — compare, plan, approve, run, verify — just in one flow.

What it does NOT do: it never approves silently. Interactive mode
asks "Approve?"; flag mode needs an explicit --yes plus --approved-by.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

from .api import migrate, plan_summary, validate_inputs
from .core.errors import ExtractMigrateError, InputError
from .planning.plan import plan_from_diff
from .schema.diff import diff_models
from .schema.loading import load_model

InputFn = Callable[[str], str]
OutputFn = Callable[[str], None]


def _ask(input_fn: InputFn, output_fn: OutputFn, question: str,
         default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    answer = input_fn(f"{question}{suffix}: ").strip()
    return answer or default


def format_summary(summary: dict[str, Any]) -> str:
    counts = summary["counts"]
    lines = [
        "Here is the plan, in simple words:",
        f"  Locked fields (do not touch): {counts['locked']}",
        f"  Copy rules (no AI needed):    {counts['copy_rule']}",
        f"  Default values:               {counts['default']}",
        f"  AI fills from document:       {counts['ai_fill']}",
        f"  Blank if no proof:            {counts['blank_if_no_proof']}",
        f"  Removed fields:               {counts['removed']}",
        f"  Needs a human decision:       {counts['needs_human']}",
        f"  Cross-field checks:           {counts.get('cross_checks', 0)}",
        f"  Lists of items:               {counts.get('list_migrations', 0)}",
        "",
        *summary["lines"],
    ]
    return "\n".join(lines)


def format_report(report: dict[str, Any]) -> str:
    if report.get("stopped"):
        return "Stopped. Plan not approved. Nothing was changed."
    if report.get("dry_run"):
        return (
            "Dry run only — nothing was written and no AI was called.\n"
            f"  Records: {report.get('records')}\n"
            f"  Fields AI would fill: {', '.join(report.get('dirty_fields') or []) or 'none'}\n"
            f"  Estimated AI calls: {report.get('estimated_extraction_calls')}")
    tokens = report.get("tokens")
    extra = []
    if report.get("cross_check_warnings"):
        extra.append(
            f"  Cross-field warnings:    {report['cross_check_warnings']} "
            "(records passed; see provenance.jsonl)")
    if report.get("cross_check_errors"):
        extra.append(
            f"  Cross-field failures:    {report['cross_check_errors']} "
            "(in dead-letter.jsonl)")
    if report.get("added_items"):
        extra.append(f"  New list items added:    {report['added_items']}")
    if report.get("removed_items"):
        extra.append(f"  List items removed:      {report['removed_items']}")
    return "\n".join([
        "Done. Simple report:",
        f"  Records updated OK:      {report.get('migrated_records')}",
        f"  Records failed safely:   {report.get('dead_letter_records')} "
        "(see dead-letter.jsonl for reasons)",
        f"  Locked fields changed:   {report.get('locked_field_violations')}",
        f"  AI calls:                {report.get('extraction_calls')}",
        f"  Tokens used:             {tokens if tokens is not None else 'offline test, no tokens'}",
        *extra,
        f"  Output folder:           {report.get('out_dir')}",
        "  Files: migrated.jsonl (new records), provenance.jsonl "
        "(proof notes), plan.yaml (approved plan)",
    ])


def run_wizard(args: Any, *, input_fn: InputFn = input,
               output_fn: OutputFn = print) -> int:
    """Run the one-command flow. Returns a CLI exit code."""
    interactive = not getattr(args, "yes", False)
    try:
        v1_spec = getattr(args, "v1", None)
        v2_spec = getattr(args, "v2", None)
        records = getattr(args, "records", None)
        evidence = getattr(args, "evidence", None)
        out_dir = getattr(args, "out_dir", None) or "fieldlock-out"
        provider = getattr(args, "provider", None) or "fake"
        fixtures = getattr(args, "fixtures", None)
        approved_by = getattr(args, "approved_by", None)

        if interactive:
            output_fn("FieldLock — Lock correct fields. Fill only what's new.")
            output_fn("Answer a few questions. Nothing changes until you approve the plan.")
            if not v1_spec:
                v1_spec = _ask(input_fn, output_fn,
                               "Old form design (module:Model, e.g. schemas:RecordV1)")
            if not v2_spec:
                v2_spec = _ask(input_fn, output_fn,
                               "New form design (module:Model, e.g. schemas:RecordV2)")
            if not records:
                records = _ask(input_fn, output_fn,
                               "Old filled records file (records.jsonl)")
            if evidence is None:
                evidence = _ask(input_fn, output_fn,
                                "Original document text file (evidence.jsonl, blank if none)") or None
            if out_dir == "fieldlock-out":
                out_dir = _ask(input_fn, output_fn, "Output folder", out_dir)
            if provider == "fake" and not fixtures:
                fixtures = _ask(input_fn, output_fn,
                                "Offline test answers file (fixtures.json, blank for none)") or None
        else:
            missing = [name for name, value in
                       (("--v1", v1_spec), ("--v2", v2_spec),
                        ("--records", records), ("--approved-by", approved_by))
                       if not value]
            if missing:
                raise InputError(
                    "Missing required flags: " + ", ".join(missing) + ".\n"
                    "Example:\n  fieldlock run --v1 schemas:RecordV1 "
                    "--v2 schemas:RecordV2 --records records.jsonl "
                    "--evidence evidence.jsonl --out-dir fieldlock-out "
                    "--approved-by your-name --yes")

        output_fn("Checking your files...")
        counts = validate_inputs(records, evidence)
        output_fn(f"  Records file OK: {counts['records']} records. "
                  f"Evidence file OK: {counts['evidence']} document pieces.")
        # Form designs usually live in the user's current folder;
        # console scripts do not add it to sys.path by themselves.
        if "" not in sys.path and "." not in sys.path:
            sys.path.insert(0, str(Path.cwd()))
        try:
            old = load_model(v1_spec)
            new = load_model(v2_spec)
        except ExtractMigrateError as exc:
            raise InputError(
                f"Could not load a form design: {exc}\n"
                "Use module:Model, for example schemas:RecordV1, and run "
                "from the folder where that Python file lives.") from exc

        plan = plan_from_diff(diff_models(old, new), plan_id="fieldlock-plan")
        summary = plan_summary(plan)
        output_fn(format_summary(summary))

        if interactive:
            answer = _ask(input_fn, output_fn,
                          "Approve this plan and run? (yes/no)", "no")
            if answer.lower() not in ("yes", "y"):
                output_fn("Stopped. Plan not approved. Nothing was changed.")
                return 0
            if not approved_by:
                approved_by = _ask(input_fn, output_fn, "Your name (plan approver)")
        report = migrate(
            old=old, new=new, records=records, evidence=evidence,
            out_dir=out_dir, approved_by=approved_by, provider=provider,
            fixtures=fixtures, model=getattr(args, "model", None),
            deployment=getattr(args, "deployment", None),
            provider_max_calls=getattr(args, "provider_max_calls", None),
            dry_run=bool(getattr(args, "dry_run", False)),
            force=bool(getattr(args, "force", False)),
            backup_dir=getattr(args, "backup_dir", None),
            concurrency=getattr(args, "concurrency", 1) or 1)
        output_fn(format_report(report))
        return 1 if report.get("dead_letter_records") else 0
    except ExtractMigrateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    except EOFError:
        print("error: no input available. Use flags with --yes instead, "
              "for example: fieldlock run --v1 schemas:RecordV1 "
              "--v2 schemas:RecordV2 --records records.jsonl "
              "--approved-by your-name --yes", file=sys.stderr)
        return 2
