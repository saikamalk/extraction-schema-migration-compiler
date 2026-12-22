"""Observability hooks: optional callbacks, zero new dependencies."""
import threading
from pathlib import Path

from pydantic import BaseModel

import fieldlock
from extract_migrate.api import migrate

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


class CollectingHooks:
    """Thread-safe example hooks object (concurrency-safe)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.extractions = []
        self.records = []
        self.finishes = []

    def on_extraction(self, event):
        with self.lock:
            self.extractions.append(event)

    def on_record(self, event):
        with self.lock:
            self.records.append(event)

    def on_finish(self, event):
        with self.lock:
            self.finishes.append(event)


def _run(tmp_path, hooks, **overrides):
    return migrate(
        old=RecordV1, new=RecordV2,
        records=SAMPLE / "records.jsonl",
        evidence=SAMPLE / "evidence.jsonl",
        out_dir=tmp_path / "out", approved_by="Test Human",
        provider="fake", fixtures=SAMPLE / "fixtures.json",
        hooks=hooks, **overrides)


def test_hooks_receive_extraction_record_and_finish_events(tmp_path):
    hooks = CollectingHooks()
    result = _run(tmp_path, hooks)
    assert result["migrated_records"] == 2
    assert result["hook_errors"] == 0

    assert len(hooks.extractions) == 2
    for event in hooks.extractions:
        assert event["status"] == "ok"
        assert event["dirty_fields"] == ["founded_city", "working_since"]
        # Events carry ids/field names only, never record values.
        assert "Pune" not in str(event)

    assert [e["status"] for e in hooks.records] == ["migrated", "migrated"]
    assert [e["index"] for e in hooks.records] == [0, 1]

    assert len(hooks.finishes) == 1
    finish = hooks.finishes[0]
    assert finish["dry_run"] is False
    assert finish["input_records"] == 2
    assert finish["migrated_records"] == 2
    assert finish["dead_letter_records"] == 0
    assert finish["extraction_calls"] == 2


def test_hooks_may_be_a_dict_and_may_be_partial(tmp_path):
    finishes = []
    result = _run(tmp_path, {"on_finish": finishes.append})
    assert result["migrated_records"] == 2
    assert len(finishes) == 1


def test_failing_hook_never_fails_the_migration(tmp_path):
    def boom(event):
        raise RuntimeError("tracer is down")

    result = _run(tmp_path, {"on_record": boom, "on_finish": boom})
    assert result["migrated_records"] == 2
    assert result["locked_field_violations"] == 0
    # 2 on_record failures + 1 on_finish failure, counted not raised.
    assert result["hook_errors"] == 3


def test_no_hooks_keeps_report_shape(tmp_path):
    result = migrate(
        old=RecordV1, new=RecordV2,
        records=SAMPLE / "records.jsonl",
        evidence=SAMPLE / "evidence.jsonl",
        out_dir=tmp_path / "out", approved_by="Test Human",
        provider="fake", fixtures=SAMPLE / "fixtures.json")
    assert result["migrated_records"] == 2
    assert "hook_errors" not in result


def test_dry_run_fires_on_finish_only(tmp_path):
    hooks = CollectingHooks()
    result = _run(tmp_path, hooks, dry_run=True)
    assert result["dry_run"] is True
    assert hooks.extractions == []
    assert hooks.records == []
    assert len(hooks.finishes) == 1
    assert hooks.finishes[0]["dry_run"] is True


def test_migration_hooks_is_exported():
    assert fieldlock.MigrationHooks is not None
    import extract_migrate
    assert extract_migrate.MigrationHooks is fieldlock.MigrationHooks
