"""Cross-field checks and nested list-of-items migration."""
import json
from pathlib import Path
from typing import Literal, Union

import pytest
from pydantic import BaseModel, Field

from extract_migrate.core.paths import (
    MISSING,
    delete_path,
    expand_template_path,
    get_path,
    set_path,
)
from extract_migrate.engine import RecordFailure, migrate_record, run_migration
from extract_migrate.errors import PlanError
from extract_migrate.extraction import EvidenceChunk, FakeExtractor
from extract_migrate.planning.cross_checks import CrossCheck, evaluate_cross_check
from extract_migrate.planning.plan import (
    ListMigration,
    dump_plan,
    load_plan,
    plan_from_diff,
    validate_plan,
)
from extract_migrate.schema import diff_models, snapshot_model
from extract_migrate.verification.checks import verify_outputs


class ItemV1(BaseModel):
    id: str
    name: str
    price: int
    legacy: str | None = None


class ItemV2(BaseModel):
    id: str
    name: str
    price: float
    discount: float | None = None


class OrderV1(BaseModel):
    customer: str
    score: int
    items: list[ItemV1]


class OrderV2(BaseModel):
    customer: str
    score: int
    items: list[ItemV2]
    risk_tier: Literal["high", "medium", "low"] | None = None


RISK_CHECK = CrossCheck(
    name="risk-tier-matches-score", rule="range_consistent",
    fields=["risk_tier", "score"],
    params={"ranges": {"high": {"lt": 50},
                       "medium": {"gte": 50, "lt": 80},
                       "low": {"gte": 80}}},
    severity="error")


def make_plan(*, severity="error", added_items="abstain", cross_checks=None,
              removed_item_keys=None, removed_ack=False):
    plan = plan_from_diff(diff_models(OrderV1, OrderV2), plan_id="nested-test")
    check = RISK_CHECK.model_copy(update={"severity": severity})
    plan.cross_checks = cross_checks if cross_checks is not None else [check]
    plan.list_migrations[0].added_items = added_items
    if removed_item_keys is not None:
        plan.list_migrations[0].removed_item_keys = removed_item_keys
        plan.list_migrations[0].removed_items_acknowledged = removed_ack
    for op in plan.operations:
        if op.action == "drop":
            op.destructive_acknowledged = True
            op.parameters = {"acknowledged": True}
    validate_plan(plan, require_approved=False,
                  target_field_paths={f.path for f in snapshot_model(OrderV2).fields})
    plan.approve("reviewer")
    return plan


RECORD = {
    "record_id": "ord-1",
    "data": {"customer": "Acme", "score": 42, "items": [
        {"id": "b", "name": "Bolt", "price": 10, "legacy": "x"},
        {"id": "a", "name": "Axle", "price": 25, "legacy": "y"},
    ]},
    "evidence_ids": ["e1"],
}
EVIDENCE = {"e1": EvidenceChunk(evidence_id="e1", text="Axle discount 0.1, Bolt 0.2, risk high.")}
# Answers deliberately in reverse item order: matching is by key.
FIXTURES = {"ord-1": {
    "items[id=a].discount": {"value": 0.1, "evidence_ids": ["e1"]},
    "items[id=b].discount": {"value": 0.2, "evidence_ids": ["e1"]},
    "risk_tier": {"value": "high", "evidence_ids": ["e1"]},
}}


def run_record(plan, fixtures=None, record=None):
    return migrate_record(
        record or RECORD, plan, v1_model=OrderV1, v2_model=OrderV2,
        evidence=EVIDENCE, extractor=FakeExtractor(fixtures or FIXTURES),
        extractor_budget=[0])


# --- paths ---------------------------------------------------------------

def test_concrete_list_paths():
    data = {"items": [{"id": "a", "discount": 0.1}, {"id": "b c", "discount": 0.2}]}
    assert get_path(data, "items[id=a].discount") == 0.1
    assert get_path(data, 'items[id="b c"].discount') == 0.2
    assert get_path(data, "items[1].discount") == 0.2
    assert get_path(data, "items[].discount") is MISSING  # template picks no item
    set_path(data, "items[id=a].discount", 0.3)
    assert data["items"][0]["discount"] == 0.3
    assert delete_path(data, "items[id=a].discount") == 0.3
    expanded = expand_template_path(
        {"items": [{"id": "b"}, {"id": "a"}]}, "items[].discount",
        key_for_list=lambda prefix: "id")
    assert expanded == ["items[id=b].discount", "items[id=a].discount"]
    with pytest.raises(ValueError, match="duplicate item key"):
        expand_template_path({"items": [{"id": "a"}, {"id": "a"}]},
                             "items[].discount", key_for_list=lambda p: "id")


# --- snapshot / diff / plan generation -----------------------------------

def test_snapshot_and_diff_list_item_fields():
    paths = [f.path for f in snapshot_model(OrderV1).fields]
    assert "items" in paths and "items[].id" in paths and "items[].legacy" in paths
    diff = diff_models(OrderV1, OrderV2)
    by_path = {(c["old_path"] or c["new_path"]): c for c in diff["changes"]}
    assert by_path["items"]["change_kind"] == "list_container"
    assert by_path["items[].id"]["classification"] == "unchanged_locked"
    assert by_path["items[].price"]["classification"] == "deterministic_transform"
    assert by_path["items[].discount"]["classification"] == "semantic_reextract"
    assert by_path["items[].legacy"]["classification"] == "removed_destructive"
    plan = plan_from_diff(diff)
    assert plan.list_migrations == [
        ListMigration(path="items", key="id", added_items="abstain")]
    container = next(op for op in plan.operations if op.target_paths == ["items"])
    assert container.locked is False  # leaf boxes carry the locks


def test_discriminated_union_stays_unsupported_with_clear_reason():
    class Cat(BaseModel):
        kind: Literal["cat"] = "cat"
        meows: bool = True

    class Dog(BaseModel):
        kind: Literal["dog"] = "dog"
        barks: bool = True

    class V1(BaseModel):
        pets: list[Union[Cat, Dog]] = Field(default_factory=list)

    class V2(BaseModel):
        pets: list[Union[Cat, Dog]] = Field(default_factory=list)
        note: str | None = None

    diff = diff_models(V1, V2)
    pets = next(c for c in diff["changes"] if c["new_path"] == "pets")
    assert pets["classification"] == "unsupported"
    assert "discriminated unions" in pets["rationale"]


# --- nested list migration ------------------------------------------------

def test_items_matched_by_key_reorder_stable_locked_kept():
    output, provenance = run_record(make_plan())
    items = output["data"]["items"]
    # Output order is the v1 order, values matched by id, not position.
    assert [i["id"] for i in items] == ["b", "a"]
    assert items[0] == {"id": "b", "name": "Bolt", "price": 10.0, "discount": 0.2}
    assert items[1] == {"id": "a", "name": "Axle", "price": 25.0, "discount": 0.1}
    assert output["data"]["risk_tier"] == "high"
    filled = {p["field_path"] for p in provenance if p["operation"] == "semantic_extract"}
    assert filled == {"items[id=a].discount", "items[id=b].discount", "risk_tier"}


def test_extractor_cannot_write_locked_item_field():
    class Hostile(FakeExtractor):
        def extract(self, request):
            env = super().extract(request)
            from extract_migrate.extraction import ExtractedField
            env.fields["items[id=a].name"] = ExtractedField(
                value="Hacked", evidence_ids=["e1"])
            return env

    with pytest.raises(RecordFailure) as exc:
        migrate_record(RECORD, make_plan(), v1_model=OrderV1, v2_model=OrderV2,
                       evidence=EVIDENCE, extractor=Hostile(FIXTURES),
                       extractor_budget=[0])
    assert exc.value.code == "INVALID_EXTRACTION"


def test_duplicate_or_missing_item_key_dead_letters():
    for items in (
        [{"id": "a", "name": "Axle", "price": 1}, {"id": "a", "name": "Again", "price": 2}],
        [{"id": "", "name": "Axle", "price": 1}],
    ):
        record = {"record_id": "ord-1", "evidence_ids": ["e1"],
                  "data": {"customer": "Acme", "score": 42, "items": items}}
        with pytest.raises(RecordFailure) as exc:
            run_record(make_plan(), record=record)
        assert exc.value.code == "LIST_KEY_ERROR"


def test_added_items_abstain_by_default():
    seen = {}

    class Capture(FakeExtractor):
        def extract(self, request):
            seen["dirty"] = list(request.dirty_fields)
            return super().extract(request)

    output, _ = migrate_record(
        RECORD, make_plan(), v1_model=OrderV1, v2_model=OrderV2,
        evidence=EVIDENCE, extractor=Capture(FIXTURES), extractor_budget=[0])
    assert "items[]" not in seen["dirty"]  # discovery never requested
    assert [i["id"] for i in output["data"]["items"]] == ["b", "a"]


def test_added_items_extract_all_appends_new_only():
    fixtures = {"ord-1": dict(FIXTURES["ord-1"], **{
        "items[]": {"value": [{"id": "c", "name": "Cog", "price": 7.5,
                               "discount": 0.05}],
                    "evidence_ids": ["e1"]}})}
    output, provenance = run_record(make_plan(added_items="extract_all"), fixtures)
    assert [i["id"] for i in output["data"]["items"]] == ["b", "a", "c"]
    assert output["data"]["items"][2]["discount"] == 0.05
    assert any(p["operation"] == "add_item" and p["field_path"] == "items[id=c]"
               for p in provenance)
    # Returning an existing item is refused: existing items are locked.
    fixtures["ord-1"]["items[]"] = {
        "value": [{"id": "a", "name": "Axle", "price": 1.0}], "evidence_ids": ["e1"]}
    with pytest.raises(RecordFailure) as exc:
        run_record(make_plan(added_items="extract_all"), fixtures)
    assert exc.value.code == "ADDED_ITEM_EXISTS"
    # Abstaining discovery adds nothing and passes.
    fixtures["ord-1"]["items[]"] = {"abstained": True,
                                   "abstention_reason": "no new item proven"}
    output, _ = run_record(make_plan(added_items="extract_all"), fixtures)
    assert [i["id"] for i in output["data"]["items"]] == ["b", "a"]


def test_removed_items_need_ack_and_then_drop():
    with pytest.raises(PlanError, match="destructive"):
        make_plan(removed_item_keys=["b"], removed_ack=False)
    output, provenance = run_record(
        make_plan(removed_item_keys=["b"], removed_ack=True))
    assert [i["id"] for i in output["data"]["items"]] == ["a"]
    assert any(p["operation"] == "drop_item" and p["field_path"] == "items[id=b]"
               for p in provenance)


def test_removed_item_field_drop_needs_ack():
    plan = plan_from_diff(diff_models(OrderV1, OrderV2))
    with pytest.raises(PlanError, match="not acknowledged"):
        validate_plan(plan, require_approved=False)


def test_item_level_default_and_transform():
    class LineV1(BaseModel):
        sku: str
        qty: int

    class LineV2(BaseModel):
        sku: str
        qty: float
        unit: str = "pcs"

    class V1(BaseModel):
        lines: list[LineV1]

    class V2(BaseModel):
        lines: list[LineV2]

    plan = plan_from_diff(diff_models(V1, V2))
    # No id box: key is not guessed, but in-place rules need no key.
    assert plan.list_migrations[0].key is None
    validate_plan(plan, require_approved=False)
    plan.approve("reviewer")
    output, _ = migrate_record(
        {"record_id": "r1", "data": {"lines": [{"sku": "x", "qty": 3}]}},
        plan, v1_model=V1, v2_model=V2, evidence={},
        extractor=FakeExtractor({}), extractor_budget=[0])
    assert output["data"]["lines"] == [{"sku": "x", "qty": 3.0, "unit": "pcs"}]


def test_semantic_item_field_without_key_blocks_plan():
    class LineV1(BaseModel):
        sku: str

    class LineV2(BaseModel):
        sku: str
        note: str | None = None

    class V1(BaseModel):
        lines: list[LineV1]

    class V2(BaseModel):
        lines: list[LineV2]

    plan = plan_from_diff(diff_models(V1, V2))
    assert plan.list_migrations[0].key is None
    with pytest.raises(PlanError, match="declare list_migrations"):
        validate_plan(plan, require_approved=False)
    plan.list_migrations[0].key = "sku"  # human declares the key
    validate_plan(plan, require_approved=False)


# --- cross-field checks ----------------------------------------------------

def test_cross_field_error_dead_letters_warning_passes():
    bad = {"ord-1": dict(FIXTURES["ord-1"],
                         risk_tier={"value": "low", "evidence_ids": ["e1"]})}
    with pytest.raises(RecordFailure) as exc:
        run_record(make_plan(severity="error"), bad)
    assert exc.value.code == "CROSS_FIELD_FAILED"
    assert "risk-tier-matches-score" in exc.value.message

    output, provenance = run_record(make_plan(severity="warning"), bad)
    assert output["data"]["risk_tier"] == "low"  # record passes
    warnings = [p for p in provenance if p["operation"] == "cross_check"]
    assert len(warnings) == 1
    assert warnings[0]["cross_check"]["severity"] == "warning"


def test_cross_field_blank_new_value_passes():
    fixtures = {"ord-1": {k: v for k, v in FIXTURES["ord-1"].items()
                          if k != "risk_tier"}}  # abstains -> blank
    output, _ = run_record(make_plan(severity="error"), fixtures)
    assert output["data"]["risk_tier"] is None


@pytest.mark.parametrize("rule,fields,params,values,passes", [
    ("equals_locked", ["new", "locked"], {}, {"new": "IN", "locked": "IN"}, True),
    ("equals_locked", ["new", "locked"], {}, {"new": "US", "locked": "IN"}, False),
    ("equals_locked", ["new", "locked"], {}, {"new": None, "locked": "IN"}, True),
    ("not_equals_locked", ["new", "locked"], {}, {"new": "old", "locked": "old"}, False),
    ("not_equals_locked", ["new", "locked"], {}, {"new": "new", "locked": "old"}, True),
    ("implies_blank", ["status", "closed_reason"], {"equals": "open"},
     {"status": "open", "closed_reason": None}, True),
    ("implies_blank", ["status", "closed_reason"], {"equals": "open"},
     {"status": "open", "closed_reason": "done"}, False),
    ("implies_blank", ["status", "closed_reason"], {"equals": "open"},
     {"status": "closed", "closed_reason": "done"}, True),
    ("range_consistent", ["tier", "score"],
     {"ranges": {"high": {"lt": 50}, "low": {"gte": 80}}},
     {"tier": "high", "score": 49.5}, True),
    ("range_consistent", ["tier", "score"],
     {"ranges": {"high": {"lt": 50}, "low": {"gte": 80}}},
     {"tier": "high", "score": 50}, False),
    ("range_consistent", ["tier", "score"],
     {"ranges": {"high": {"lt": 50}}}, {"tier": "medium", "score": 60}, False),
    ("consistent_with", ["country", "currency"],
     {"allowed": [["IN", "INR"], ["US", "USD"]]},
     {"country": "IN", "currency": "INR"}, True),
    ("consistent_with", ["country", "currency"],
     {"allowed": [["IN", "INR"], ["US", "USD"]]},
     {"country": "IN", "currency": "USD"}, False),
    ("consistent_with", ["country", "currency"],
     {"allowed": [["IN", "INR"]]}, {"country": None, "currency": "USD"}, True),
])
def test_cross_check_rules(rule, fields, params, values, passes):
    check = CrossCheck(name="t", rule=rule, fields=fields, params=params)
    assert (evaluate_cross_check(check, values) is None) is passes


def test_cross_check_inside_list_items():
    class ItemTierV2(ItemV2):
        tier: Literal["high", "low"] | None = None

    class V2(OrderV2):
        items: list[ItemTierV2]

    plan = plan_from_diff(diff_models(OrderV1, V2))
    plan.cross_checks = [CrossCheck(
        name="item-tier", rule="range_consistent",
        fields=["items[].tier", "items[].price"],
        params={"ranges": {"high": {"lt": 20}, "low": {"gte": 20}}},
        severity="warning")]
    for op in plan.operations:
        if op.action == "drop":
            op.destructive_acknowledged = True
            op.parameters = {"acknowledged": True}
    validate_plan(plan, require_approved=False,
                  target_field_paths={f.path for f in snapshot_model(V2).fields})
    plan.approve("reviewer")
    fixtures = {"ord-1": {
        "items[id=a].discount": {"value": 0.1, "evidence_ids": ["e1"]},
        "items[id=b].discount": {"value": 0.2, "evidence_ids": ["e1"]},
        "items[id=a].tier": {"value": "high", "evidence_ids": ["e1"]},  # price 25: wrong
        "items[id=b].tier": {"value": "high", "evidence_ids": ["e1"]},  # price 10: ok
        "risk_tier": {"value": "high", "evidence_ids": ["e1"]},
    }}
    _output, provenance = migrate_record(
        RECORD, plan, v1_model=OrderV1, v2_model=V2, evidence=EVIDENCE,
        extractor=FakeExtractor(fixtures), extractor_budget=[0])
    warnings = [p for p in provenance if p["operation"] == "cross_check"]
    assert [w["field_path"] for w in warnings] == ["items[id=a].tier"]


def test_cross_check_plan_validation():
    plan = make_plan()
    plan.cross_checks = [CrossCheck(name="x", rule="os.system",
                                    fields=["risk_tier", "score"])]
    with pytest.raises(PlanError, match="unknown rule"):
        validate_plan(plan, require_approved=False)
    plan.cross_checks = [CrossCheck(name="x", rule="equals_locked",
                                    fields=["risk_tier", "no_such_field"])]
    with pytest.raises(PlanError, match="unknown field"):
        validate_plan(plan, require_approved=False,
                      target_field_paths={f.path for f in snapshot_model(OrderV2).fields})
    plan.cross_checks = [CrossCheck(
        name="x", rule="range_consistent", fields=["risk_tier", "score"],
        params={"ranges": {"high": {"lt": 50, "lte": 60}}})]
    with pytest.raises(PlanError, match="invalid params"):
        validate_plan(plan, require_approved=False)
    plan.cross_checks = [RISK_CHECK, RISK_CHECK]
    with pytest.raises(PlanError, match="duplicate cross-check"):
        validate_plan(plan, require_approved=False)
    with pytest.raises(Exception, match="severity"):
        CrossCheck(name="x", rule="equals_locked",
                   fields=["a", "b"], severity="fatal")


def test_cross_check_and_list_policy_covered_by_approval_fingerprint(tmp_path):
    plan = make_plan()
    path = tmp_path / "plan.yaml"
    dump_plan(plan, path)
    loaded = load_plan(path)
    assert loaded.content_fingerprint() == plan.content_fingerprint()
    validate_plan(loaded)  # approved, unchanged
    loaded.cross_checks[0].severity = "warning"  # edit after approval
    with pytest.raises(PlanError, match="approval fingerprint"):
        validate_plan(loaded)
    loaded = load_plan(path)
    loaded.list_migrations[0].added_items = "extract_all"
    with pytest.raises(PlanError, match="approval fingerprint"):
        validate_plan(loaded)


def test_runner_report_counts_and_dead_letter(tmp_path):
    plan = make_plan(severity="warning", added_items="extract_all")
    fixtures = {"ord-1": dict(FIXTURES["ord-1"], **{
        "risk_tier": {"value": "low", "evidence_ids": ["e1"]},
        "items[]": {"value": [{"id": "c", "name": "Cog", "price": 7.5}],
                    "evidence_ids": ["e1"]}})}
    (tmp_path / "in.jsonl").write_text(json.dumps(RECORD) + "\n")
    (tmp_path / "ev.jsonl").write_text(
        json.dumps({"evidence_id": "e1", "text": "..."}) + "\n")
    manifest = run_migration(
        plan=plan, input_path=tmp_path / "in.jsonl",
        evidence_path=tmp_path / "ev.jsonl",
        output_path=tmp_path / "out.jsonl",
        dead_letter_path=tmp_path / "dead.jsonl",
        provenance_path=tmp_path / "prov.jsonl",
        v1_model=OrderV1, v2_model=OrderV2,
        extractor=FakeExtractor(fixtures))
    assert manifest["migrated_records"] == 1
    assert manifest["cross_check_warnings"] == 1
    assert manifest["cross_check_errors"] == 0
    assert manifest["added_items"] == 1
    report = verify_outputs(plan=plan, input_path=tmp_path / "in.jsonl",
                            output_path=tmp_path / "out.jsonl", v2_model=OrderV2)
    assert report["locked_field_violations"] == 0
    assert report["cross_check_warnings"] == 1


def test_api_migrate_with_cross_checks_and_summary(tmp_path):
    from extract_migrate.api import migrate, plan_summary

    plan = make_plan()
    summary = plan_summary(plan)
    assert summary["counts"]["cross_checks"] == 1
    assert summary["counts"]["list_migrations"] == 1
    assert any("CROSS-FIELD CHECK" in line for line in summary["lines"])
    assert any("LIST ITEMS: items matched by id" in line for line in summary["lines"])

    # API path without the removed legacy box (removal needs plan edits).
    class SimpleItemV1(BaseModel):
        id: str
        name: str

    class SimpleItemV2(BaseModel):
        id: str
        name: str
        discount: float | None = None

    class V1(BaseModel):
        score: int
        items: list[SimpleItemV1]

    class V2(BaseModel):
        score: int
        items: list[SimpleItemV2]
        risk_tier: Literal["high", "low"] | None = None

    (tmp_path / "records.jsonl").write_text(json.dumps({
        "record_id": "r1", "evidence_ids": ["e1"],
        "data": {"score": 42, "items": [{"id": "a", "name": "Axle"}]}}) + "\n")
    (tmp_path / "evidence.jsonl").write_text(
        json.dumps({"evidence_id": "e1", "text": "discount 0.1, risk high"}) + "\n")
    result = migrate(
        old=V1, new=V2, records=tmp_path / "records.jsonl",
        evidence=tmp_path / "evidence.jsonl", out_dir=tmp_path / "out",
        approved_by="reviewer",
        extractor=FakeExtractor({"r1": {
            "items[id=a].discount": {"value": 0.1, "evidence_ids": ["e1"]},
            "risk_tier": {"value": "high", "evidence_ids": ["e1"]}}}),
        cross_checks=[{"name": "tier", "rule": "range_consistent",
                       "fields": ["risk_tier", "score"],
                       "params": {"ranges": {"high": {"lt": 50},
                                             "low": {"gte": 80}}}}])
    assert result["migrated_records"] == 1
    assert result["cross_check_warnings"] == 0
    assert result["plan_summary"]["counts"]["cross_checks"] == 1


def test_sample_example_runs(tmp_path):
    sample = Path(__file__).parent.parent / "examples" / "nested-cross-field"
    import importlib.util
    spec = importlib.util.spec_from_file_location("sample_schemas", sample / "schemas.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    plan = load_plan(sample / "plan.yaml")
    validate_plan(
        plan,
        source_fingerprint=snapshot_model(module.OrderV1).fingerprint,
        target_fingerprint=snapshot_model(module.OrderV2).fingerprint,
        target_field_paths={f.path for f in snapshot_model(module.OrderV2).fields})
    fixtures = json.loads((sample / "fixtures.json").read_text())
    manifest = run_migration(
        plan=plan, input_path=sample / "records.jsonl",
        evidence_path=sample / "evidence.jsonl",
        output_path=tmp_path / "out.jsonl",
        dead_letter_path=tmp_path / "dead.jsonl",
        provenance_path=tmp_path / "prov.jsonl",
        v1_model=module.OrderV1, v2_model=module.OrderV2,
        extractor=FakeExtractor(fixtures))
    assert manifest["migrated_records"] == 2
    assert manifest["dead_letter_records"] == 0
    rows = [json.loads(line) for line in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert rows[0]["data"]["items"][0]["discount"] == 0.2  # Bolt, matched by id
    assert rows[0]["data"]["risk_tier"] == "high"


def test_brand_new_list_comes_from_discovery():
    class Item(BaseModel):
        id: str
        name: str

    class V1(BaseModel):
        customer: str

    class V2(BaseModel):
        customer: str
        items: list[Item]

    plan = plan_from_diff(diff_models(V1, V2))
    assert plan.list_migrations[0].added_items == "extract_all"
    validate_plan(plan, require_approved=False,
                  target_field_paths={f.path for f in snapshot_model(V2).fields})
    plan.approve("reviewer")
    output, _ = migrate_record(
        {"record_id": "r", "data": {"customer": "Acme"}, "evidence_ids": ["e1"]},
        plan, v1_model=V1, v2_model=V2, evidence=EVIDENCE,
        extractor=FakeExtractor({"r": {"items[]": {
            "value": [{"id": "a", "name": "Axle"}], "evidence_ids": ["e1"]}}}),
        extractor_budget=[0])
    assert output["data"]["items"] == [{"id": "a", "name": "Axle"}]


def test_list_inside_item_two_levels():
    class LineV1(BaseModel):
        sku: str
        qty: int

    class LineV2(BaseModel):
        sku: str
        qty: int
        note: str | None = None

    class BoxV1(BaseModel):
        id: str
        lines: list[LineV1]

    class BoxV2(BaseModel):
        id: str
        lines: list[LineV2]

    class V1(BaseModel):
        boxes: list[BoxV1]

    class V2(BaseModel):
        boxes: list[BoxV2]

    plan = plan_from_diff(diff_models(V1, V2))
    for entry in plan.list_migrations:
        if entry.path == "boxes[].lines":
            entry.key = "sku"  # human declares the inner key
    validate_plan(plan, require_approved=False,
                  target_field_paths={f.path for f in snapshot_model(V2).fields})
    plan.approve("reviewer")
    output, _ = migrate_record(
        {"record_id": "r", "evidence_ids": ["e1"], "data": {
            "boxes": [{"id": "b1", "lines": [{"sku": "s1", "qty": 2}]}]}},
        plan, v1_model=V1, v2_model=V2, evidence=EVIDENCE,
        extractor=FakeExtractor({"r": {"boxes[id=b1].lines[sku=s1].note": {
            "value": "fragile", "evidence_ids": ["e1"]}}}),
        extractor_budget=[0])
    assert output["data"]["boxes"][0]["lines"][0]["note"] == "fragile"
