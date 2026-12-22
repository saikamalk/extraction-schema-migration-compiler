"""Phase C: parallel work, pause-and-resume, retry/backoff.

Fake extractor only: these tests prove ordering, caps and resume
mechanics, not model quality or real rate-limit behaviour.
"""
import json
import threading
import time

import pytest

from extract_migrate.core.errors import GuardrailError
from extract_migrate.engine import run_migration
from extract_migrate.extraction import FakeExtractor
from extract_migrate.extraction.providers import OpenAIExtractor
from extract_migrate.extraction.types import EvidenceChunk, ExtractionRequest
from tests.test_acceptance import PersonV1, PersonV2, make_plan


class CountingExtractor(FakeExtractor):
    def __init__(self, fixtures=None, delay_by_id=None):
        super().__init__(fixtures or {})
        self.seen_ids = []
        self._lock = threading.Lock()
        self.delay_by_id = delay_by_id or {}

    def extract(self, request):
        with self._lock:
            self.seen_ids.append(request.record_id)
        time.sleep(self.delay_by_id.get(request.record_id, 0))
        return super().extract(request)


def write_inputs(tmp_path, n=6):
    records, evidence = [], []
    for i in range(n):
        records.append({"record_id": f"p{i}",
                        "data": {"entity_name": f"Person {i}", "title": "CEO"},
                        "evidence_ids": [f"e{i}"], "manifest": {}})
        evidence.append({"evidence_id": f"e{i}", "text": f"Person {i} works at Co {i}."})
    (tmp_path / "in.jsonl").write_text(
        "\n".join(json.dumps(r) for r in records) + "\n")
    (tmp_path / "ev.jsonl").write_text(
        "\n".join(json.dumps(e) for e in evidence) + "\n")
    fixtures = {f"p{i}": {"current_employer": {"value": f"Co {i}",
                                               "evidence_ids": [f"e{i}"]},
                          "level": {"value": "senior", "evidence_ids": [f"e{i}"]}}
                for i in range(n)}
    return fixtures


def kwargs(tmp_path, extractor, **extra):
    return dict(plan=make_plan(), input_path=tmp_path / "in.jsonl",
                evidence_path=tmp_path / "ev.jsonl",
                output_path=tmp_path / "out.jsonl",
                dead_letter_path=tmp_path / "dead.jsonl",
                provenance_path=tmp_path / "prov.jsonl",
                v1_model=PersonV1, v2_model=PersonV2,
                extractor=extractor, **extra)


def test_concurrency_keeps_input_order(tmp_path):
    fixtures = write_inputs(tmp_path, n=6)
    # Later records finish first; output must still be input order.
    delays = {f"p{i}": (6 - i) * 0.02 for i in range(6)}
    extractor = CountingExtractor(fixtures, delays)
    manifest = run_migration(**kwargs(tmp_path, extractor, concurrency=4))
    assert manifest["migrated_records"] == 6
    assert manifest["concurrency"] == 4
    out = [json.loads(ln) for ln in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert [r["record_id"] for r in out] == [f"p{i}" for i in range(6)]
    assert sorted(extractor.seen_ids) == [f"p{i}" for i in range(6)]


def test_plan_call_cap_stays_hard_in_parallel(tmp_path):
    fixtures = write_inputs(tmp_path, n=6)
    plan = make_plan()
    plan.limits.max_extraction_calls = 3
    plan.approve("reviewer")  # re-approve exact capped plan
    extractor = CountingExtractor(fixtures)
    kw = kwargs(tmp_path, extractor, concurrency=4)
    kw["plan"] = plan
    with pytest.raises(GuardrailError, match="max_extraction_calls"):
        run_migration(**kw)
    assert len(extractor.seen_ids) <= 3


def test_resume_skips_completed_records(tmp_path):
    fixtures = write_inputs(tmp_path, n=4)
    checkpoint = tmp_path / "progress.jsonl"
    first = CountingExtractor(fixtures)
    run_migration(**kwargs(tmp_path, first, checkpoint_path=checkpoint))
    assert len(first.seen_ids) == 4
    # Simulate a fresh output location after a stop: remove outputs,
    # resume must not call the extractor again for finished records.
    for name in ("out.jsonl", "dead.jsonl", "prov.jsonl", "out.jsonl.manifest.json"):
        (tmp_path / name).unlink(missing_ok=True)
    second = CountingExtractor(fixtures)
    manifest = run_migration(**kwargs(tmp_path, second,
                                      checkpoint_path=checkpoint, resume=True))
    assert second.seen_ids == []
    assert manifest["resumed_records"] == 4
    assert manifest["migrated_records"] == 4


def test_resume_refuses_changed_input(tmp_path):
    fixtures = write_inputs(tmp_path, n=2)
    checkpoint = tmp_path / "progress.jsonl"
    run_migration(**kwargs(tmp_path, CountingExtractor(fixtures),
                           checkpoint_path=checkpoint))
    with (tmp_path / "in.jsonl").open("a") as fh:
        fh.write(json.dumps({"record_id": "px", "data": {"entity_name": "X"},
                             "evidence_ids": [], "manifest": {}}) + "\n")
    for name in ("out.jsonl", "dead.jsonl", "prov.jsonl", "out.jsonl.manifest.json"):
        (tmp_path / name).unlink(missing_ok=True)
    with pytest.raises(GuardrailError, match="does not match"):
        run_migration(**kwargs(tmp_path, CountingExtractor(fixtures),
                               checkpoint_path=checkpoint, resume=True))


def test_provider_retries_429_with_backoff_and_counts_attempts():
    attempts = {"n": 0}
    sleeps = []

    def transport(url, headers, payload):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise RuntimeError("provider returned HTTP 429")
        return {"choices": [{"message": {"content": json.dumps({"fields": {
            "level": {"value": "senior", "evidence_ids": ["e1"],
                      "abstained": False, "abstention_reason": None}}})}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}

    extractor = OpenAIExtractor.from_env(
        env={"OPENAI_API_KEY": "test-key", "OPENAI_MODEL": "small-model"},
        transport=transport, max_calls=3)
    extractor.sleep = sleeps.append
    envelope = extractor.extract(ExtractionRequest(
        record_id="p1", dirty_fields=["level"],
        evidence=[EvidenceChunk(evidence_id="e1", text="senior")]))
    assert envelope.fields["level"].value == "senior"
    assert attempts["n"] == 3
    assert sleeps == [1.0, 2.0]  # exponential backoff
    assert extractor.usage.calls == 3  # retries count against the cap
