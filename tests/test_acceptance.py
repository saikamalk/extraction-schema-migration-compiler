"""The five acceptance tests from the corrected v1 specification."""
import json
from typing import Literal

import pytest
from pydantic import BaseModel, Field

from extract_migrate.benchmark import run_benchmark
from extract_migrate.demo import run_demo
from extract_migrate.engine import RecordFailure, migrate_record, run_migration
from extract_migrate.errors import OutputIntegrityError, PlanError
from extract_migrate.extraction import EvidenceChunk, FakeExtractor
from extract_migrate.plan import FieldMigration, LockedLineage, MigrationPlan, validate_plan
from extract_migrate.schema import snapshot_model


class PersonV1(BaseModel):
    entity_name: str
    title: str | None = None


class PersonV2(BaseModel):
    name: str
    title: str | None = None
    current_employer: str | None = Field(default=None, min_length=2)
    level: Literal["junior", "senior"] | None = None


def make_plan() -> MigrationPlan:
    plan = MigrationPlan(
        plan_id="acceptance",
        source_schema_fingerprint=snapshot_model(PersonV1).fingerprint,
        target_schema_fingerprint=snapshot_model(PersonV2).fingerprint,
        operations=[
            FieldMigration(change_id="rename-name", source_paths=["entity_name"], target_paths=["name"],
                           classification="deterministic_transform", action="transform",
                           transform_name="rename_copy", transform_version="1",
                           locked=True,
                           locked_lineage=[LockedLineage(source="entity_name", target="name")]),
            FieldMigration(change_id="lock-title", source_paths=["title"], target_paths=["title"],
                           classification="unchanged_locked", action="locked_copy", locked=True,
                           locked_lineage=[LockedLineage(source="title", target="title")]),
            FieldMigration(change_id="employer", target_paths=["current_employer"],
                           classification="semantic_reextract", action="semantic_extract",
                           required_evidence=True, abstention_policy="abstain_null"),
            FieldMigration(change_id="level", target_paths=["level"],
                           classification="semantic_reextract", action="semantic_extract",
                           required_evidence=True, abstention_policy="abstain_null"),
        ],
    )
    plan.approve("reviewer")
    return plan


RECORD = {"record_id": "p1", "data": {"entity_name": "Mira Rao", "title": "CEO"},
          "evidence_ids": ["e1"], "manifest": {"source_hash": "sha256:s1"}}
EVIDENCE = {"e1": EvidenceChunk(evidence_id="e1", text="Mira Rao is CEO of Northstar.",
                                source_hash="sha256:s1")}


def test_1_approval_tampering_invalidates_plan():
    plan = make_plan()
    validate_plan(plan, require_approved=True)
    plan.operations[2].abstention_policy = "dead_letter"  # edit after approval
    with pytest.raises(PlanError, match="approval fingerprint"):
        validate_plan(plan, require_approved=True)


def test_2_locked_rename_lineage_and_tamper_detection():
    plan = make_plan()
    extractor = FakeExtractor({"p1": {
        "current_employer": {"value": "Northstar", "evidence_ids": ["e1"]},
        "level": {"value": "senior", "evidence_ids": ["e1"]},
    }})
    output, _ = migrate_record(RECORD, plan, v1_model=PersonV1, v2_model=PersonV2,
                               evidence=EVIDENCE, extractor=extractor, extractor_budget=[0])
    assert output["data"]["name"] == "Mira Rao"  # source value preserved at target path
    assert output["data"]["title"] == "CEO"
    # Extractor trying to write a locked field is rejected outright.
    evil = FakeExtractor({"p1": {
        "current_employer": {"value": "Northstar", "evidence_ids": ["e1"]},
        "level": {"value": "senior", "evidence_ids": ["e1"]},
        "title": {"value": "Intern", "evidence_ids": ["e1"]},
    }})
    # FakeExtractor only returns requested fields, so simulate a hostile extractor:
    class Hostile(FakeExtractor):
        def extract(self, request):
            env = super().extract(request)
            from extract_migrate.extraction import ExtractedField
            env.fields["title"] = ExtractedField(value="Intern", evidence_ids=["e1"])
            return env
    with pytest.raises(RecordFailure) as exc:
        migrate_record(RECORD, plan, v1_model=PersonV1, v2_model=PersonV2,
                       evidence=EVIDENCE, extractor=Hostile(evil.fixtures), extractor_budget=[0])
    assert exc.value.code == "INVALID_EXTRACTION"


def test_3_strict_partial_validation_typeadapter_constraints():
    plan = make_plan()
    bad_enum = FakeExtractor({"p1": {
        "current_employer": {"value": "Northstar", "evidence_ids": ["e1"]},
        "level": {"value": "principal", "evidence_ids": ["e1"]},  # not in Literal
    }})
    with pytest.raises(RecordFailure) as exc:
        migrate_record(RECORD, plan, v1_model=PersonV1, v2_model=PersonV2,
                       evidence=EVIDENCE, extractor=bad_enum, extractor_budget=[0])
    assert exc.value.code == "FIELD_VALIDATION_FAILED"
    too_short = FakeExtractor({"p1": {
        "current_employer": {"value": "N", "evidence_ids": ["e1"]},  # violates min_length=2
        "level": {"value": "senior", "evidence_ids": ["e1"]},
    }})
    with pytest.raises(RecordFailure):
        migrate_record(RECORD, plan, v1_model=PersonV1, v2_model=PersonV2,
                       evidence=EVIDENCE, extractor=too_short, extractor_budget=[0])
    bad_citation = FakeExtractor({"p1": {
        "current_employer": {"value": "Northstar", "evidence_ids": ["nope"]},
        "level": {"value": "senior", "evidence_ids": ["e1"]},
    }})
    with pytest.raises(RecordFailure):
        migrate_record(RECORD, plan, v1_model=PersonV1, v2_model=PersonV2,
                       evidence=EVIDENCE, extractor=bad_citation, extractor_budget=[0])


def test_4_evidence_abstention_never_invents():
    plan = make_plan()
    output, prov = migrate_record(RECORD, plan, v1_model=PersonV1, v2_model=PersonV2,
                                  evidence=EVIDENCE, extractor=FakeExtractor({}),
                                  extractor_budget=[0])
    assert output["data"]["current_employer"] is None
    assert any(p["abstained"] for p in prov)


def test_5_offline_atomic_graphrag_demo_and_benchmark(tmp_path):
    report = run_demo(tmp_path / "demo")
    assert report["gold_queries_passed"] == "5/5"  # incl. correct headquarters abstention
    assert report["locked_field_violations"] == 0
    assert (tmp_path / "demo" / "migrated.jsonl.manifest.json").exists()
    bench = run_benchmark()
    assert bench["dataset"] == {"records": 60, "development": 40, "held_out": 20,
                                 "seed": 17, "synthetic": True, "single_annotator_disclosed": True}
    assert bench["modes"]["partial"]["requested_fields"] < bench["modes"]["full"]["requested_fields"]
    assert bench["reproducible_partial_output"] is True


def test_overwrite_refusal_and_manifest_last(tmp_path):
    plan = make_plan()
    (tmp_path / "in.jsonl").write_text(json.dumps(RECORD) + "\n")
    (tmp_path / "ev.jsonl").write_text(json.dumps(
        {"evidence_id": "e1", "text": "Mira Rao is CEO of Northstar.", "source_hash": "sha256:s1"}) + "\n")
    kwargs = dict(plan=plan, input_path=tmp_path / "in.jsonl", evidence_path=tmp_path / "ev.jsonl",
                  output_path=tmp_path / "out.jsonl", dead_letter_path=tmp_path / "dead.jsonl",
                  provenance_path=tmp_path / "prov.jsonl",
                  v1_model=PersonV1, v2_model=PersonV2, extractor=FakeExtractor({}))
    manifest = run_migration(**kwargs)
    assert manifest["complete"] is True and manifest["migrated_records"] == 1
    with pytest.raises(OutputIntegrityError):
        run_migration(**kwargs)
