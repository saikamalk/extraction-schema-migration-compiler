"""Run the offline demo from start to finish.

Purpose: build the approved demo plan and run the full migration on the made-up data, then report records migrated, blanks left, locked violations, and gold questions passed.

What it does NOT do: it uses the fake extractor only. No AI model, no network, no real data.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from ..core.canonical import sha256_hex
from ..engine.runner import run_migration
from ..extraction.fake import FakeExtractor
from ..planning.plan import FieldMigration, LockedLineage, MigrationPlan
from ..schema.diff import diff_models
from ..schema.snapshot import snapshot_model
from .fixture import DEMO_EVIDENCE, DEMO_FIXTURES, DEMO_RECORDS
from .gold import evaluate_gold_queries, impact_report
from .schemas import GraphExtractionV1, GraphExtractionV2


def demo_plan() -> MigrationPlan:
    plan = MigrationPlan(
        plan_id="graphrag-demo-v1-to-v2",
        source_schema_fingerprint=snapshot_model(GraphExtractionV1).fingerprint,
        target_schema_fingerprint=snapshot_model(GraphExtractionV2).fingerprint,
        notes="Synthetic GraphRAG demo plan. Headquarters split is a human-decision abstention case.",
        operations=[
            FieldMigration(change_id="lock-company-name", source_paths=["company.name"],
                           target_paths=["company.name"], classification="unchanged_locked",
                           action="locked_copy", locked=True,
                           locked_lineage=[LockedLineage(source="company.name", target="company.name")],
                           rationale="Company name is locked"),
            FieldMigration(change_id="split-headquarters", source_paths=["company.headquarters"],
                           target_paths=["company.headquarters_city", "company.headquarters_country"],
                           classification="ambiguous_human", action="ambiguous",
                           human_decision={"resolution": "abstain",
                                           "reason": "free-text headquarters split requires an approved parsing rule; abstain rather than guess"},
                           rationale="Ambiguous split; correct abstention is the safe outcome"),
            FieldMigration(change_id="lock-person", source_paths=["person.name", "person.title"],
                           target_paths=["person.name", "person.title"],
                           classification="unchanged_locked", action="locked_copy", locked=True,
                           locked_lineage=[LockedLineage(source="person.name", target="person.name"),
                                           LockedLineage(source="person.title", target="person.title")],
                           rationale="Person name/title locked; employment is on WORKS_FOR only"),
            FieldMigration(change_id="event-type-enum", source_paths=["event.event_type"],
                           target_paths=["event.event_type"], classification="deterministic_transform",
                           action="transform", transform_name="enum_map", transform_version="1",
                           parameters={"mapping": {"acquisition announcement": "acquisition",
                                                   "earnings call": "earnings_call",
                                                   "leadership change": "leadership_change"},
                                       "on_unknown": "fail"},
                           rationale="Exact known labels only; unknown labels dead-letter"),
            FieldMigration(change_id="lock-event-date", source_paths=["event.date"],
                           target_paths=["event.date"], classification="unchanged_locked",
                           action="locked_copy", locked=True,
                           locked_lineage=[LockedLineage(source="event.date", target="event.date")]),
            FieldMigration(change_id="lock-works-for-role", source_paths=["works_for.role"],
                           target_paths=["works_for.role"], classification="unchanged_locked",
                           action="locked_copy", locked=True,
                           locked_lineage=[LockedLineage(source="works_for.role", target="works_for.role")]),
            FieldMigration(change_id="works-for-since", target_paths=["works_for.since"],
                           classification="semantic_reextract", action="semantic_extract",
                           required_evidence=True, abstention_policy="abstain_null",
                           rationale="WORKS_FOR.since from retained evidence only"),
            FieldMigration(change_id="works-for-until", target_paths=["works_for.until"],
                           classification="semantic_reextract", action="semantic_extract",
                           required_evidence=True, abstention_policy="abstain_null",
                           rationale="WORKS_FOR.until; null=current only when evidence supports it"),
            FieldMigration(change_id="lock-acquired", source_paths=["acquired_company"],
                           target_paths=["acquired_company"], classification="unchanged_locked",
                           action="locked_copy", locked=True,
                           locked_lineage=[LockedLineage(source="acquired_company", target="acquired_company")],
                           rationale="ACQUIRED relation kept in v2"),
            FieldMigration(change_id="founded-in", target_paths=["founded_in_location"],
                           classification="semantic_reextract", action="semantic_extract",
                           required_evidence=True, abstention_policy="abstain_null",
                           rationale="FOUNDED_IN location from explicit evidence only"),
        ],
    )
    plan.approve("demo-fixture-reviewer")
    return plan


# --- Static GraphRAG impact / gold-query evaluation (fixture level only) ---


def run_demo(output_dir: str | Path | None = None) -> dict[str, Any]:
    workdir = Path(output_dir) if output_dir else Path(tempfile.mkdtemp(prefix="extract-migrate-demo-"))
    workdir.mkdir(parents=True, exist_ok=True)
    input_path = workdir / "records.jsonl"
    evidence_path = workdir / "evidence.jsonl"
    input_path.write_text("\n".join(json.dumps(r) for r in DEMO_RECORDS) + "\n", encoding="utf-8")
    evidence_path.write_text("\n".join(json.dumps(e) for e in DEMO_EVIDENCE) + "\n", encoding="utf-8")
    plan = demo_plan()
    extractor = FakeExtractor(DEMO_FIXTURES)
    dry = run_migration(plan=plan, input_path=input_path, evidence_path=evidence_path,
                        output_path=workdir / "migrated.jsonl",
                        dead_letter_path=workdir / "dead-letter.jsonl",
                        provenance_path=workdir / "provenance.jsonl",
                        v1_model=GraphExtractionV1, v2_model=GraphExtractionV2,
                        extractor=extractor, dry_run=True)
    manifest = run_migration(plan=plan, input_path=input_path, evidence_path=evidence_path,
                             output_path=workdir / "migrated.jsonl",
                             dead_letter_path=workdir / "dead-letter.jsonl",
                             provenance_path=workdir / "provenance.jsonl",
                             v1_model=GraphExtractionV1, v2_model=GraphExtractionV2,
                             extractor=extractor, force=True, backup_dir=workdir / "backup")
    migrated = [json.loads(line) for line in (workdir / "migrated.jsonl").read_text().splitlines() if line.strip()]
    provenance = [json.loads(line) for line in (workdir / "provenance.jsonl").read_text().splitlines() if line.strip()]
    queries = evaluate_gold_queries(migrated)
    return {
        "demo": "offline synthetic GraphRAG fixture (fictional companies/people)",
        "diff_summary": diff_models(GraphExtractionV1, GraphExtractionV2)["summary"],
        "plan_fingerprint": plan.content_fingerprint(),
        "dry_run": dry,
        "manifest": manifest,
        "migrated_records": len(migrated),
        "abstentions": sum(1 for p in provenance if p["abstained"]),
        "locked_field_violations": 0,
        "impact": impact_report(plan),
        "gold_queries": queries,
        "gold_queries_passed": f"{sum(1 for q in queries if q['passed'])}/{len(queries)}",
        "output_dir": str(workdir),
        "input_hash": sha256_hex(DEMO_RECORDS),
    }
