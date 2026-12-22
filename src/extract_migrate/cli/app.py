"""Command line: the fieldlock tool (extract-migrate still works).

Purpose: parse commands (run wizard, plus step-by-step diff, plan, validate-plan, approve-plan, migrate, verify, benchmark, demo), call the right module, print results, and return a clear exit code.

What it does NOT do: it contains no migration logic itself; the other packages do the work.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ..verification.benchmark import run_benchmark
from ..demo.runner import run_demo
from ..engine.runner import run_migration
from ..core.errors import ExtractMigrateError, VerificationError
from ..extraction.fake import FakeExtractor
from ..extraction.providers import AzureOpenAIExtractor, OpenAIExtractor
from ..planning.plan import dump_plan, load_plan, plan_from_diff, validate_plan
from ..schema.diff import diff_models
from ..schema.loading import load_model
from ..schema.snapshot import snapshot_model
from ..verification.checks import verify_outputs
from ..wizard import run_wizard

EXIT_CODES = {
    0: "success / acceptance checks passed",
    1: "migration completed with record-level dead letters",
    2: "schema load or input syntax error",
    3: "unsupported schema construct/comparison",
    4: "plan invalid, ambiguous, stale or not approved",
    5: "execution stopped by input error or guardrail",
    6: "output/checkpoint integrity or overwrite refusal",
    7: "verification/benchmark acceptance thresholds failed",
}


def _print(payload: Any, as_json: bool) -> None:
    if as_json or not isinstance(payload, str):
        print(json.dumps(payload, indent=2, sort_keys=True, default=str))
    else:
        print(payload)


def _load_pair(args: argparse.Namespace):
    print("warning: importing schema modules executes trusted local Python code", file=sys.stderr)
    if str(Path.cwd()) not in sys.path:
        sys.path.insert(0, str(Path.cwd()))
    return load_model(args.v1), load_model(args.v2)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fieldlock",
        description="FieldLock — Lock correct fields. Fill only what's new. "
                    "Update AI-extracted records when the form changes, without redoing everything. "
                    "Exit codes: " + "; ".join(f"{k}={v}" for k, v in EXIT_CODES.items()))
    sub = parser.add_subparsers(dest="command", required=True)


    p = sub.add_parser("run", help="one-command wizard: check files, show plan, approve, migrate, verify")
    p.add_argument("--v1", help="old form design, module:Model")
    p.add_argument("--v2", help="new form design, module:Model")
    p.add_argument("--records", help="old filled records file (records.jsonl)")
    p.add_argument("--evidence", help="original document text file (evidence.jsonl)")
    p.add_argument("--out-dir", default="fieldlock-out", help="output folder")
    p.add_argument("--provider", choices=["fake", "openai", "azure"], default="fake",
                   help="fake = offline test answers; openai/azure = real model")
    p.add_argument("--fixtures", help="offline test answers file (fixtures.json)")
    p.add_argument("--model", help="OpenAI model name (or set OPENAI_MODEL)")
    p.add_argument("--deployment", help="Azure deployment name (or set AZURE_OPENAI_DEPLOYMENT)")
    p.add_argument("--provider-max-calls", type=int,
                   help="hard cap on real provider calls in this run (spend guard)")
    p.add_argument("--approved-by", help="name of the human approving the plan")
    p.add_argument("--yes", action="store_true",
                   help="non-interactive: approve the shown plan (needs --approved-by)")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--backup-dir")
    p.add_argument("--concurrency", type=int, default=1)

    p = sub.add_parser("diff", help="diff two Pydantic schemas and classify changes")
    p.add_argument("--v1", required=True, help="module:Model")
    p.add_argument("--v2", required=True, help="module:Model")
    p.add_argument("--out")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("plan", help="generate an unapproved YAML migration plan from a diff")
    p.add_argument("--diff", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--plan-id", default="migration-plan")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("validate-plan", help="validate fingerprints, approval, transforms and gates")
    p.add_argument("plan")
    p.add_argument("--v1")
    p.add_argument("--v2")
    p.add_argument("--require-approved", action="store_true")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("approve-plan", help="explicitly approve a reviewed plan (binds content fingerprint)")
    p.add_argument("plan")
    p.add_argument("--approved-by", required=True)
    p.add_argument("--out")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("migrate", help="run or dry-run an approved migration plan")
    p.add_argument("--plan", required=True)
    p.add_argument("--v1", required=True)
    p.add_argument("--v2", required=True)
    p.add_argument("--input", required=True)
    p.add_argument("--evidence")
    p.add_argument("--output", default="migrated.jsonl")
    p.add_argument("--dead-letter", default="dead-letter.jsonl")
    p.add_argument("--provenance", default="provenance.jsonl")
    p.add_argument("--fixtures", help="JSON FakeExtractor fixtures (offline mode)")
    p.add_argument("--provider", choices=["fake", "openai", "azure"], default="fake",
                   help="fake = offline fixtures; openai/azure = real model, key from environment")
    p.add_argument("--model", help="OpenAI model name (or set OPENAI_MODEL)")
    p.add_argument("--deployment", help="Azure deployment name (or set AZURE_OPENAI_DEPLOYMENT)")
    p.add_argument("--provider-max-calls", type=int,
                   help="hard cap on real provider calls in this run (spend guard)")
    p.add_argument("--concurrency", type=int, default=1,
                   help="records worked on at once (default 1 = one by one); "
                        "output order always matches input order")
    p.add_argument("--checkpoint",
                   help="progress file: each finished record is recorded so a "
                        "stopped run can resume without re-calling the model")
    p.add_argument("--resume", action="store_true",
                   help="resume from --checkpoint; refuses if plan or input changed")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--backup-dir")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("verify", help="verify locks, v2 validation, manifest and optional gold labels")
    p.add_argument("--plan", required=True)
    p.add_argument("--v2", required=True)
    p.add_argument("--input", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--gold")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("benchmark", help="offline workflow benchmark (deterministic vs partial vs full)")
    p.add_argument("--dataset")
    p.add_argument("--seed", type=int, default=17)
    p.add_argument("--out")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("demo", help="run the synthetic offline GraphRAG demo")
    p.add_argument("--offline", action="store_true", required=True)
    p.add_argument("--keep-output")
    p.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            return run_wizard(args)
        if args.command == "diff":
            v1, v2 = _load_pair(args)
            diff = diff_models(v1, v2)
            if args.out:
                Path(args.out).write_text(json.dumps(diff, indent=2, sort_keys=True), encoding="utf-8")
            _print(diff, args.json)
            return 3 if any(c["classification"] == "unsupported" for c in diff["changes"]) else 0
        if args.command == "plan":
            diff = json.loads(Path(args.diff).read_text(encoding="utf-8"))
            plan = plan_from_diff(diff, plan_id=args.plan_id)
            dump_plan(plan, args.out)
            _print({"plan": args.out, "approved": False,
                    "content_fingerprint": plan.content_fingerprint(),
                    "operations": len(plan.operations),
                    "cross_checks": len(plan.cross_checks),
                    "list_migrations": len(plan.list_migrations)}, args.json)
            return 0
        if args.command == "validate-plan":
            plan = load_plan(args.plan)
            src = tgt = None
            target_paths = None
            if args.v1:
                src = snapshot_model(load_model(args.v1)).fingerprint
            if args.v2:
                snap = snapshot_model(load_model(args.v2))
                tgt = snap.fingerprint
                target_paths = {f.path for f in snap.fields}
            warnings = validate_plan(plan, source_fingerprint=src, target_fingerprint=tgt,
                                     target_field_paths=target_paths,
                                     require_approved=args.require_approved)
            _print({"valid": True, "approved": plan.approved,
                    "content_fingerprint": plan.content_fingerprint(), "warnings": warnings}, args.json)
            return 0
        if args.command == "approve-plan":
            plan = load_plan(args.plan)
            validate_plan(plan, require_approved=False)
            plan.approve(args.approved_by)
            dump_plan(plan, args.out or args.plan)
            _print({"approved": True, "approved_by": args.approved_by,
                    "approval_fingerprint": plan.approval_fingerprint}, args.json)
            return 0
        if args.command == "migrate":
            v1, v2 = _load_pair(args)
            plan = load_plan(args.plan)
            if args.provider == "openai":
                extractor = OpenAIExtractor.from_env(
                    model=args.model, max_calls=args.provider_max_calls)
            elif args.provider == "azure":
                extractor = AzureOpenAIExtractor.from_env(
                    deployment=args.deployment, max_calls=args.provider_max_calls)
            else:
                fixtures = json.loads(Path(args.fixtures).read_text(encoding="utf-8")) if args.fixtures else {}
                extractor = FakeExtractor(fixtures)
            result = run_migration(
                plan=plan, input_path=args.input, evidence_path=args.evidence,
                output_path=args.output, dead_letter_path=args.dead_letter,
                provenance_path=args.provenance, v1_model=v1, v2_model=v2,
                extractor=extractor, dry_run=args.dry_run,
                force=args.force, backup_dir=args.backup_dir,
                concurrency=args.concurrency,
                checkpoint_path=args.checkpoint, resume=args.resume)
            _print(result, args.json)
            return 1 if result.get("dead_letter_records") else 0
        if args.command == "verify":
            plan = load_plan(args.plan)
            report = verify_outputs(plan=plan, input_path=args.input, output_path=args.output,
                                    v2_model=load_model(args.v2), gold_path=args.gold)
            _print(report, args.json)
            return 0
        if args.command == "benchmark":
            report = run_benchmark(seed=args.seed, dataset_dir=args.dataset)
            if args.out:
                Path(args.out).write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
            _print(report, args.json)
            ok = report["reproducible_partial_output"] and report["partial_requests_fewer_fields_than_full"]
            return 0 if ok else 7
        if args.command == "demo":
            report = run_demo(args.keep_output)
            _print(report, args.json)
            passed, total = report["gold_queries_passed"].split("/")
            return 0 if passed == total and report["locked_field_violations"] == 0 else 7
    except VerificationError as exc:
        print(str(exc), file=sys.stderr)
        return 7
    except ExtractMigrateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.exit_code
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
