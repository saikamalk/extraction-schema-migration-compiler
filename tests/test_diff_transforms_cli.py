import json
from typing import Literal

import pytest
from pydantic import BaseModel, Field

from extract_migrate.cli import main
from extract_migrate.errors import PlanError
from extract_migrate.plan import dump_plan, load_plan, plan_from_diff, validate_plan
from extract_migrate.schema import diff_models
from extract_migrate.transforms import TransformError, get_transform


class V1(BaseModel):
    name: str
    score: int
    status: str
    legacy: str | None = None
    note: str | None = Field(default=None, description="free note")


class V2(BaseModel):
    name: str
    score: float
    status: Literal["active", "closed"]
    employer: str | None = None
    note: str | None = Field(default=None, description="reviewer-only note; meaning changed")


def test_diff_classification():
    diff = diff_models(V1, V2)
    by_path = {(c["old_path"] or c["new_path"]): c for c in diff["changes"]}
    assert by_path["name"]["classification"] == "unchanged_locked"
    assert by_path["score"]["classification"] == "deterministic_transform"  # int -> float widening
    assert by_path["status"]["classification"] == "ambiguous_human"  # str -> Literal needs mapping
    assert by_path["legacy"]["classification"] == "removed_destructive"
    assert by_path["employer"]["classification"] == "semantic_reextract"
    assert by_path["note"]["semantic_warning"] is True  # description-only change flagged


def test_plan_generation_gates_and_yaml_roundtrip(tmp_path):
    plan = plan_from_diff(diff_models(V1, V2), plan_id="t")
    path = tmp_path / "plan.yaml"
    dump_plan(plan, path)
    loaded = load_plan(path)
    assert loaded.content_fingerprint() == plan.content_fingerprint()
    with pytest.raises(PlanError):  # unapproved + unacknowledged drop + ambiguous status
        validate_plan(loaded, require_approved=True)
    for op in loaded.operations:
        if op.action == "drop":
            op.destructive_acknowledged = True
            op.parameters = {"acknowledged": True}
        if op.action == "ambiguous":
            op.human_decision = {"resolution": "transform", "transform_name": "enum_map"}
            op.transform_name, op.transform_version = "enum_map", "1"
            op.parameters = {"mapping": {"active": "active", "closed": "closed"}}
    loaded.approve("reviewer")
    validate_plan(loaded, require_approved=True)


def test_transform_registry_safety():
    with pytest.raises(PlanError):
        get_transform("os.system", "1", {})  # no arbitrary YAML code
    transform, params = get_transform("cast_int_to_float", "1", {})
    data = {"score": 3}
    transform.func(data, ["score"], ["score"], params)
    assert data == {"score": 3.0}
    with pytest.raises(TransformError):
        transform.func({"score": True}, ["score"], ["score"], params)  # bool is not an int here
    rename, params = get_transform("rename_copy", "1", {})
    with pytest.raises(TransformError):  # collision refused
        rename.func({"a": 1, "b": 2}, ["a"], ["b"], params)
    enum_map, params = get_transform("enum_map", "1", {"mapping": {"x": "y"}})
    with pytest.raises(TransformError):  # unknown value fails, never guessed
        enum_map.func({"s": "z"}, ["s"], ["s"], params)


def test_cli_demo_and_benchmark(capsys):
    assert main(["demo", "--offline", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["gold_queries_passed"] == "5/5"
    assert main(["benchmark", "--json"]) == 0
    bench = json.loads(capsys.readouterr().out)
    assert bench["modes"]["partial"]["requested_fields"] == 180
    assert bench["modes"]["full"]["requested_fields"] == 780


def test_cli_diff_plan_validate(tmp_path, capsys):
    diff_path = tmp_path / "diff.json"
    assert main(["diff", "--v1", "extract_migrate.demo:GraphExtractionV1",
                 "--v2", "extract_migrate.demo:GraphExtractionV2",
                 "--out", str(diff_path), "--json"]) == 0
    capsys.readouterr()
    plan_path = tmp_path / "plan.yaml"
    assert main(["plan", "--diff", str(diff_path), "--out", str(plan_path), "--json"]) == 0
    capsys.readouterr()
    # Generated plan is unapproved and has unresolved gates -> exit 4 when approval required.
    assert main(["validate-plan", str(plan_path), "--require-approved", "--json"]) == 4
