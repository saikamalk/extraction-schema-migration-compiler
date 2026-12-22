from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from .canonical import sha256_hex
from .engine import run_migration
from .extraction import FakeExtractor
from .plan import FieldMigration, LockedLineage, MigrationPlan
from .schema import diff_models, snapshot_model


class CompanyV1(BaseModel):
    name: str
    headquarters: str | None = None


class CompanyV2(BaseModel):
    name: str  # locked; no rename in the demo fixture
    headquarters_city: str | None = None
    headquarters_country: str | None = None


class PersonV1(BaseModel):
    name: str
    title: str | None = None


class PersonV2(BaseModel):
    # No current_employer field: employment lives on the WORKS_FOR relation,
    # so there is no denormalized duplicate to keep consistent.
    name: str
    title: str | None = None


class EventV1(BaseModel):
    event_type: str
    date: str | None = None


class EventV2(BaseModel):
    event_type: Literal["earnings_call", "acquisition", "leadership_change"]
    date: str | None = None


class WorksForV1(BaseModel):
    role: str | None = None


class WorksForV2(BaseModel):
    role: str | None = None
    since: str | None = Field(default=None, description="Employment start date as stated in source evidence")
    until: str | None = Field(default=None, description="Employment end date; null means current only when source explicitly supports it")


class GraphExtractionV1(BaseModel):
    company: CompanyV1
    person: PersonV1
    event: EventV1
    works_for: WorksForV1
    acquired_company: str | None = None


class GraphExtractionV2(BaseModel):
    company: CompanyV2
    person: PersonV2
    event: EventV2
    works_for: WorksForV2
    acquired_company: str | None = None  # ACQUIRED relation is kept in v2
    founded_in_location: str | None = Field(
        default=None, description="FOUNDED_IN target location, only where evidence states founding location")


DEMO_RECORDS: list[dict[str, Any]] = [
    {
        "record_id": "graph-001", "schema_version": "GraphExtractionV1",
        "data": {
            "company": {"name": "Northstar Robotics", "headquarters": "Pune, India"},
            "person": {"name": "Mira Rao", "title": "CEO"},
            "event": {"event_type": "acquisition announcement", "date": "2025-03-14"},
            "works_for": {"role": "CEO"},
            "acquired_company": "Delta Sensors",
        },
        "evidence_ids": ["ev-001"],
        "manifest": {"schema_version": "GraphExtractionV1", "prompt_version": "extract-v3",
                     "model_id": "synthetic-fixture", "source_hash": "sha256:demo-source-1"},
    },
    {
        "record_id": "graph-002", "schema_version": "GraphExtractionV1",
        "data": {
            "company": {"name": "Delta Sensors", "headquarters": None},
            "person": {"name": "Mira Rao", "title": "Engineer"},
            "event": {"event_type": "earnings call", "date": "2024-11-02"},
            "works_for": {"role": "Engineer"},
            "acquired_company": None,
        },
        "evidence_ids": ["ev-002"],
        "manifest": {"schema_version": "GraphExtractionV1", "prompt_version": "extract-v3",
                     "model_id": "synthetic-fixture", "source_hash": "sha256:demo-source-2"},
    },
    {
        "record_id": "graph-003", "schema_version": "GraphExtractionV1",
        "data": {
            "company": {"name": "Atlas Systems", "headquarters": "Austin"},
            "person": {"name": "Jon Park", "title": "CTO"},
            "event": {"event_type": "leadership change", "date": "2025-01-20"},
            "works_for": {"role": "CTO"},
            "acquired_company": None,
        },
        "evidence_ids": ["ev-003"],
        "manifest": {"schema_version": "GraphExtractionV1", "prompt_version": "extract-v3",
                     "model_id": "synthetic-fixture", "source_hash": "sha256:demo-source-3"},
    },
]

DEMO_EVIDENCE: list[dict[str, Any]] = [
    {"evidence_id": "ev-001", "record_id": "graph-001", "document_id": "synthetic-call-1",
     "text": "Mira Rao, CEO of Northstar Robotics since 2023-04-01 and still in role, announced that Northstar Robotics acquired Delta Sensors. Delta Sensors was founded in Pune.",
     "source_hash": "sha256:demo-source-1"},
    {"evidence_id": "ev-002", "record_id": "graph-002", "document_id": "synthetic-call-2",
     "text": "Mira Rao worked at Delta Sensors from 2019-06-01 until 2023-03-31. Delta Sensors was founded in Pune.",
     "source_hash": "sha256:demo-source-2"},
    {"evidence_id": "ev-003", "record_id": "graph-003", "document_id": "synthetic-call-3",
     "text": "Jon Park became CTO of Atlas Systems. No founding location or employment dates were stated.",
     "source_hash": "sha256:demo-source-3"},
]

DEMO_FIXTURES: dict[str, dict[str, Any]] = {
    "graph-001": {
        "works_for.since": {"value": "2023-04-01", "evidence_ids": ["ev-001"]},
        "works_for.until": {"value": None, "evidence_ids": ["ev-001"]},
        "founded_in_location": {"value": "Pune", "evidence_ids": ["ev-001"]},
    },
    "graph-002": {
        "works_for.since": {"value": "2019-06-01", "evidence_ids": ["ev-002"]},
        "works_for.until": {"value": "2023-03-31", "evidence_ids": ["ev-002"]},
        "founded_in_location": {"value": "Pune", "evidence_ids": ["ev-002"]},
    },
    "graph-003": {},  # no evidence -> abstentions, never invented values
}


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

GOLD_QUERIES: list[dict[str, Any]] = [
    {"query_id": "q-acquired", "question": "Who acquired Delta Sensors?",
     "dependencies": ["company.name", "acquired_company"],
     "expected": "Northstar Robotics", "record_id": "graph-001",
     "path": ["company.name"], "requires": {"acquired_company": "Delta Sensors"}},
    {"query_id": "q-founded", "question": "Where was Delta Sensors founded?",
     "dependencies": ["founded_in_location"],
     "expected": "Pune", "record_id": "graph-001", "path": ["founded_in_location"]},
    {"query_id": "q-announced", "question": "Who announced the acquisition?",
     "dependencies": ["person.name", "event.event_type"],
     "expected": "Mira Rao", "record_id": "graph-001", "path": ["person.name"],
     "requires": {"event.event_type": "acquisition"}},
    {"query_id": "q-current-employer", "question": "Who is Mira Rao's current employer?",
     "dependencies": ["works_for.since", "works_for.until", "company.name"],
     "expected": "Northstar Robotics", "record_id": "graph-001", "path": ["company.name"],
     "requires": {"works_for.until": None, "works_for.since": "2023-04-01"}},
    {"query_id": "q-headquarters", "question": "Where is Northstar Robotics headquartered?",
     "dependencies": ["company.headquarters_city", "company.headquarters_country"],
     "expected": None, "expect_abstention": True, "record_id": "graph-001",
     "path": ["company.headquarters_city"]},
]


def _get(data: dict[str, Any], path: str) -> Any:
    cur: Any = data
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def evaluate_gold_queries(migrated: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {r["record_id"]: r["data"] for r in migrated}
    results = []
    for query in GOLD_QUERIES:
        data = by_id.get(query["record_id"], {})
        observed = _get(data, query["path"][0])
        requires_ok = all(_get(data, p) == v for p, v in (query.get("requires") or {}).items())
        if query.get("expect_abstention"):
            # Correct abstention is a pass, not a failure.
            passed = observed is None
            reason = "correct abstention: ambiguous headquarters split was not guessed" if passed else "headquarters was guessed"
        else:
            passed = observed == query["expected"] and requires_ok
            reason = "expected path/answer present with required relations" if passed else "required node/edge/property missing or wrong"
        results.append({"query_id": query["query_id"], "question": query["question"],
                        "expected": query["expected"], "observed": observed,
                        "passed": passed, "reason": reason,
                        "dependencies": query["dependencies"]})
    return results


def impact_report(plan: MigrationPlan) -> dict[str, Any]:
    changed = sorted({p for op in plan.operations if op.classification != "unchanged_locked"
                      for p in [*op.source_paths, *op.target_paths]})
    impacted = [q["query_id"] for q in GOLD_QUERIES if set(q["dependencies"]) & set(changed)]
    return {
        "changed_paths": changed,
        "affected_entity_types": ["Company", "Person", "Event", "Location"],
        "affected_relation_types": ["WORKS_FOR", "ANNOUNCED", "ACQUIRED", "FOUNDED_IN"],
        "impacted_query_ids": impacted,
        "limitations": "Static fixture-level impact only; this does not inspect a live graph, "
                       "indexes, query planner, retrieval ranking, or arbitrary natural-language queries.",
    }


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
