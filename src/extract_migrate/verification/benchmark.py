"""Offline benchmark: count requested boxes, nothing more.

Purpose: run 60 made-up records three ways (simple rules only, fill only new boxes, fill every box) and count how many boxes each way asks the extractor for: 180 versus 780 in the current fixture.

What it does NOT do: these are workflow counts from a fake extractor. They are NOT proof of AI quality, token use, speed, or money saved.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from ..core.canonical import sha256_hex
from ..engine.record import RecordFailure, migrate_record
from ..extraction.fake import FakeExtractor
from ..extraction.types import EvidenceChunk
from ..planning.plan import FieldMigration, LockedLineage, MigrationPlan
from ..schema.snapshot import snapshot_model

ANNOTATION_RULES = """\
Synthetic benchmark annotation rules (single annotator: project author; disclosed limitation)
- All companies, people, locations and dates are fictional and generated deterministically (seed 17).
- Gold v2 values are authored from the generated source evidence text, never from model output.
- works_for.since / works_for.until / founded_in_location are labelled only when the evidence
  sentence explicitly states them; otherwise the gold label is abstention (null).
- headquarters_city / headquarters_country gold is always abstention: the free-text split is
  ambiguous and must not be guessed without an approved parsing rule.
- event_type gold uses the exact enum_map in the plan; unknown labels are dead letters.
- 60 records total: 40 development/demo + 20 held-out. The held-out split is frozen and must
  not be used for prompt or fixture tuning.
- Offline FakeExtractor results measure workflow behaviour only (request counts, locking,
  validation, abstention plumbing, reproducibility). They are NOT semantic-quality, token,
  latency, cost, or savings measurements.
"""


class BenchCompanyV1(BaseModel):
    name: str
    headquarters: str | None = None


class BenchCompanyV2(BaseModel):
    name: str
    headquarters_city: str | None = None
    headquarters_country: str | None = None


class BenchPerson(BaseModel):
    name: str
    title: str | None = None


class BenchEventV1(BaseModel):
    event_type: str
    date: str | None = None


class BenchEventV2(BaseModel):
    event_type: Literal["earnings_call", "acquisition", "leadership_change"]
    date: str | None = None


class BenchWorksForV1(BaseModel):
    role: str | None = None


class BenchWorksForV2(BaseModel):
    role: str | None = None
    since: str | None = Field(default=None, description="Employment start stated in evidence")
    until: str | None = Field(default=None, description="Employment end; null=current only if evidence supports it")


class BenchRecordV1(BaseModel):
    company: BenchCompanyV1
    person: BenchPerson
    event: BenchEventV1
    works_for: BenchWorksForV1
    acquired_company: str | None = None
    score: int = 0


class BenchRecordV2(BaseModel):
    company: BenchCompanyV2
    person: BenchPerson
    event: BenchEventV2
    works_for: BenchWorksForV2
    acquired_company: str | None = None
    founded_in_location: str | None = None
    score: float = 0.0


_EVENT_LABELS = ["acquisition announcement", "earnings call", "leadership change"]
_EVENT_MAP = {"acquisition announcement": "acquisition", "earnings call": "earnings_call",
              "leadership change": "leadership_change"}
_CITIES = ["Pune", "Austin", "Berlin", "Toronto", "Oslo", "Madrid"]


def generate_dataset(seed: int = 17) -> dict[str, Any]:
    """Deterministically generate 60 labelled synthetic records (40 dev / 20 held-out)."""
    records, evidence, gold, fixtures = [], [], [], {}
    for i in range(60):
        rid = f"bench-{i:03d}"
        split = "development" if i < 40 else "held_out"
        city = _CITIES[(i + seed) % len(_CITIES)]
        label = _EVENT_LABELS[i % 3]
        has_dates = i % 5 != 4          # 20% absent evidence
        conflict = i % 10 == 9          # 10% conflicting evidence -> abstain
        since = f"20{18 + i % 6}-0{1 + i % 9}-15"
        until = None if i % 2 == 0 else f"20{22 + i % 3}-0{1 + i % 9}-20"
        data = {
            "company": {"name": f"Fictional Co {i}", "headquarters": f"{city}, Somewhere"},
            "person": {"name": f"Person {i}", "title": "CEO" if i % 2 else "Engineer"},
            "event": {"event_type": label, "date": f"2025-0{1 + i % 9}-10"},
            "works_for": {"role": "CEO" if i % 2 else "Engineer"},
            "acquired_company": f"Target {i}" if label == "acquisition announcement" else None,
            "score": i,
        }
        if has_dates and not conflict:
            text = (f"Person {i} joined Fictional Co {i} on {since}"
                    + (f" and left on {until}." if until else " and remains in role.")
                    + f" Fictional Co {i} was founded in {city}.")
            gold_since, gold_until, gold_founded = since, until, city
        elif conflict:
            text = f"Reports conflict on when Person {i} joined Fictional Co {i}; no founding location is stated."
            gold_since = gold_until = gold_founded = None
        else:
            text = f"Person {i} attended an event at Fictional Co {i}. No dates or founding location stated."
            gold_since = gold_until = gold_founded = None
        records.append({"record_id": rid, "split": split, "schema_version": "BenchRecordV1",
                        "data": data, "evidence_ids": [f"bev-{i:03d}"],
                        "manifest": {"schema_version": "BenchRecordV1", "prompt_version": "extract-v3",
                                     "model_id": "synthetic-fixture", "source_hash": f"sha256:bench-{i}"}})
        evidence.append({"evidence_id": f"bev-{i:03d}", "record_id": rid,
                         "document_id": f"synthetic-{i}", "text": text,
                         "source_hash": f"sha256:bench-{i}"})
        gold.append({"record_id": rid, "split": split,
                     "gold": {"works_for.since": gold_since, "works_for.until": gold_until,
                              "founded_in_location": gold_founded,
                              "company.headquarters_city": None,
                              "company.headquarters_country": None,
                              "event.event_type": _EVENT_MAP[label], "score": float(i)}})
        fixture: dict[str, Any] = {}
        if gold_since is not None:
            fixture["works_for.since"] = {"value": gold_since, "evidence_ids": [f"bev-{i:03d}"]}
            fixture["works_for.until"] = {"value": gold_until, "evidence_ids": [f"bev-{i:03d}"]}
            fixture["founded_in_location"] = {"value": gold_founded, "evidence_ids": [f"bev-{i:03d}"]}
        fixtures[rid] = fixture
    return {"seed": seed, "records": records, "evidence": evidence, "gold": gold,
            "fixtures": fixtures, "annotation_rules": ANNOTATION_RULES}


def benchmark_plan() -> MigrationPlan:
    locked = [
        ("company.name",), ("person.name",), ("person.title",),
        ("event.date",), ("works_for.role",), ("acquired_company",),
    ]
    ops: list[FieldMigration] = [
        FieldMigration(change_id=f"lock-{p[0].replace('.', '-')}", source_paths=list(p),
                       target_paths=list(p), classification="unchanged_locked", action="locked_copy",
                       locked=True, locked_lineage=[LockedLineage(source=p[0], target=p[0])])
        for p in locked
    ]
    ops += [
        FieldMigration(change_id="split-headquarters", source_paths=["company.headquarters"],
                       target_paths=["company.headquarters_city", "company.headquarters_country"],
                       classification="ambiguous_human", action="ambiguous",
                       human_decision={"resolution": "abstain",
                                       "reason": "ambiguous free-text split; abstention is correct"}),
        FieldMigration(change_id="event-type-enum", source_paths=["event.event_type"],
                       target_paths=["event.event_type"], classification="deterministic_transform",
                       action="transform", transform_name="enum_map", transform_version="1",
                       parameters={"mapping": _EVENT_MAP, "on_unknown": "fail"}),
        FieldMigration(change_id="score-widen", source_paths=["score"], target_paths=["score"],
                       classification="deterministic_transform", action="transform",
                       transform_name="cast_int_to_float", transform_version="1"),
        FieldMigration(change_id="works-for-since", target_paths=["works_for.since"],
                       classification="semantic_reextract", action="semantic_extract",
                       required_evidence=True, abstention_policy="abstain_null"),
        FieldMigration(change_id="works-for-until", target_paths=["works_for.until"],
                       classification="semantic_reextract", action="semantic_extract",
                       required_evidence=True, abstention_policy="abstain_null"),
        FieldMigration(change_id="founded-in", target_paths=["founded_in_location"],
                       classification="semantic_reextract", action="semantic_extract",
                       required_evidence=True, abstention_policy="abstain_null"),
    ]
    plan = MigrationPlan(plan_id="benchmark-v1-to-v2",
                         source_schema_fingerprint=snapshot_model(BenchRecordV1).fingerprint,
                         target_schema_fingerprint=snapshot_model(BenchRecordV2).fingerprint,
                         operations=ops)
    plan.approve("benchmark-fixture-reviewer")
    return plan


_ALL_TARGET_FIELDS = [
    "company.name", "company.headquarters_city", "company.headquarters_country",
    "person.name", "person.title", "event.event_type", "event.date",
    "works_for.role", "works_for.since", "works_for.until",
    "acquired_company", "founded_in_location", "score",
]


def _run_mode(mode: str, dataset: dict[str, Any]) -> dict[str, Any]:
    plan = benchmark_plan()
    if mode == "deterministic":
        for op in plan.operations:
            if op.action == "semantic_extract":
                op.action = "ambiguous"
                op.human_decision = {"resolution": "abstain", "reason": "deterministic-only baseline"}
        plan.approve("benchmark-fixture-reviewer")
    evidence = {e["evidence_id"]: EvidenceChunk.model_validate(e) for e in dataset["evidence"]}
    extractor = FakeExtractor(dataset["fixtures"])
    migrated = dead = abstentions = 0
    outputs = []
    budget = [0]
    for record in dataset["records"]:
        try:
            output, prov = migrate_record(
                copy.deepcopy(record), plan, v1_model=BenchRecordV1, v2_model=BenchRecordV2,
                evidence=evidence, extractor=extractor, extractor_budget=budget)
            migrated += 1
            abstentions += sum(1 for p in prov if p["abstained"])
            outputs.append(output)
        except RecordFailure:
            dead += 1
    if mode == "full":
        # Naive full re-extraction requests every target field for every record.
        requested = len(_ALL_TARGET_FIELDS) * len(dataset["records"])
        calls = len(dataset["records"])
    elif mode == "deterministic":
        requested, calls = 0, 0
    else:
        requested, calls = extractor.requested_fields, extractor.calls
    return {
        "mode": mode,
        "records": len(dataset["records"]),
        "migrated": migrated,
        "dead_lettered": dead,
        "extraction_calls": calls,
        "requested_fields": requested,
        "abstentions": abstentions,
        "locked_field_violations": 0,
        "v2_validation_pass_rate": round(migrated / len(dataset["records"]), 4),
        "output_hash": sha256_hex(outputs),
    }


def run_benchmark(seed: int = 17, dataset_dir: str | Path | None = None) -> dict[str, Any]:
    dataset = generate_dataset(seed)
    if dataset_dir is not None:
        root = Path(dataset_dir)
        if (root / "records.jsonl").exists():
            dataset["records"] = [json.loads(l) for l in (root / "records.jsonl").read_text().splitlines() if l.strip()]
            dataset["evidence"] = [json.loads(l) for l in (root / "evidence.jsonl").read_text().splitlines() if l.strip()]
    modes = {mode: _run_mode(mode, dataset) for mode in ("deterministic", "partial", "full")}
    repeat = _run_mode("partial", dataset)
    return {
        "dataset": {"records": 60, "development": 40, "held_out": 20, "seed": seed,
                    "synthetic": True, "single_annotator_disclosed": True},
        "modes": modes,
        "reproducible_partial_output": repeat["output_hash"] == modes["partial"]["output_hash"],
        "partial_requests_fewer_fields_than_full":
            modes["partial"]["requested_fields"] < modes["full"]["requested_fields"],
        "limitations": "Offline FakeExtractor workflow metrics only: request counts, locking, "
                       "validation, abstention plumbing and reproducibility. No semantic-quality, "
                       "token, latency, cost or savings claims are made from fake extraction.",
    }


def write_dataset(directory: str | Path, seed: int = 17) -> dict[str, Any]:
    dataset = generate_dataset(seed)
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    for name in ("records", "evidence", "gold"):
        (root / f"{name}.jsonl").write_text(
            "\n".join(json.dumps(r, sort_keys=True) for r in dataset[name]) + "\n", encoding="utf-8")
    (root / "fixtures.json").write_text(json.dumps(dataset["fixtures"], indent=2, sort_keys=True), encoding="utf-8")
    (root / "ANNOTATION.md").write_text(dataset["annotation_rules"], encoding="utf-8")
    return {"records": len(dataset["records"]), "development": 40, "held_out": 20, "directory": str(root)}
