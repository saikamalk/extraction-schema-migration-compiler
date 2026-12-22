"""FieldLock rename: wizard, Python API, and backward compatibility."""
import json
import sys
from argparse import Namespace
from pathlib import Path

import pytest
from pydantic import BaseModel

import fieldlock
from extract_migrate.api import migrate
from extract_migrate.core.errors import InputError, PlanError
from extract_migrate.wizard import run_wizard

SAMPLE = Path(__file__).parent.parent / "examples" / "sample-input"


class RecordV1(BaseModel):
    company: str
    person: str
    job_title: str


class RecordV2(BaseModel):
    company: str
    person: str
    job_title: str
    founded_city: str | None = None
    working_since: int | None = None


def test_fieldlock_package_and_aliases():
    assert fieldlock.__version__ == "1.1.0"
    assert fieldlock.migrate is migrate
    import extract_migrate
    assert extract_migrate.migrate is migrate


def test_python_api_end_to_end_offline(tmp_path):
    result = migrate(
        old=RecordV1, new=RecordV2,
        records=SAMPLE / "records.jsonl",
        evidence=SAMPLE / "evidence.jsonl",
        out_dir=tmp_path / "out", approved_by="Test Human",
        provider="fake", fixtures=SAMPLE / "fixtures.json")
    assert result["migrated_records"] == 2
    assert result["dead_letter_records"] == 0
    assert result["locked_field_violations"] == 0
    rows = [json.loads(line) for line in
            (tmp_path / "out" / "migrated.jsonl").read_text().splitlines()]
    assert rows[0]["data"]["founded_city"] == "Pune"
    assert rows[0]["data"]["working_since"] == 2021
    assert rows[0]["data"]["job_title"] == "CTO"  # locked, untouched
    assert rows[1]["data"]["founded_city"] is None  # blank, never guessed
    assert (tmp_path / "out" / "plan.yaml").exists()
    assert (tmp_path / "out" / "provenance.jsonl").exists()


def test_api_requires_named_approver(tmp_path):
    with pytest.raises(PlanError, match="approved_by"):
        migrate(old=RecordV1, new=RecordV2,
                records=SAMPLE / "records.jsonl",
                evidence=SAMPLE / "evidence.jsonl",
                out_dir=tmp_path / "out", approved_by="")


def test_api_review_callback_can_stop(tmp_path):
    result = migrate(
        old=RecordV1, new=RecordV2,
        records=SAMPLE / "records.jsonl",
        evidence=SAMPLE / "evidence.jsonl",
        out_dir=tmp_path / "out", approved_by="Test Human",
        review=lambda summary: False)
    assert result["stopped"] is True
    assert not (tmp_path / "out" / "migrated.jsonl").exists()


def _wizard_args(tmp_path, **overrides):
    sys.path.insert(0, str(SAMPLE))
    args = Namespace(
        v1="schemas:RecordV1", v2="schemas:RecordV2",
        records=str(SAMPLE / "records.jsonl"),
        evidence=str(SAMPLE / "evidence.jsonl"),
        out_dir=str(tmp_path / "out"), provider="fake",
        fixtures=str(SAMPLE / "fixtures.json"), model=None,
        deployment=None, provider_max_calls=None,
        approved_by="Test Human", yes=True, dry_run=False,
        force=False, backup_dir=None, concurrency=1)
    for key, value in overrides.items():
        setattr(args, key, value)
    return args


def test_wizard_flag_mode_end_to_end(tmp_path):
    out: list[str] = []
    code = run_wizard(_wizard_args(tmp_path), output_fn=out.append)
    assert code == 0
    text = "\n".join(out)
    assert "Locked fields (do not touch): 3" in text
    assert "AI fills from document:       2" in text
    assert "Records updated OK:      2" in text
    assert "Locked fields changed:   0" in text


def test_wizard_approval_refusal_stops(tmp_path):
    answers = iter(["no"])
    out: list[str] = []
    code = run_wizard(
        _wizard_args(tmp_path, yes=False, approved_by=None),
        input_fn=lambda prompt: next(answers), output_fn=out.append)
    assert code == 0
    assert any("Nothing was changed" in line for line in out)
    assert not (tmp_path / "out" / "migrated.jsonl").exists()


def test_wizard_bad_input_simple_error(tmp_path):
    bad = tmp_path / "records.jsonl"
    bad.write_text('{"record_id": "x"}\n', encoding="utf-8")
    code = run_wizard(_wizard_args(tmp_path, records=str(bad)),
                      output_fn=lambda line: None)
    assert code == 5  # InputError exit code


def test_validate_inputs_explains_missing_file(tmp_path):
    with pytest.raises(InputError, match="not found"):
        fieldlock.validate_inputs(tmp_path / "nope.jsonl", None)
