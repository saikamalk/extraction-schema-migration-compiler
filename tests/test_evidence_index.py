"""SQLite evidence index: parity, concurrency, errors, cleanup.

Synthetic evidence only. These tests prove storage/lookup mechanics,
not model quality.
"""
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor

import pytest

from extract_migrate.api import validate_inputs
from extract_migrate.core.errors import GuardrailError, InputError
from extract_migrate.engine import (
    InMemoryEvidence, RecordFailure, SqliteEvidenceIndex, migrate_record,
    open_evidence, run_migration,
)
from extract_migrate.engine.io import load_evidence
from extract_migrate.extraction import EvidenceChunk, FakeExtractor
from test_acceptance import PersonV1, PersonV2, make_plan


def write_evidence(path, rows):
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8")
    return path


def big_rows(n=5000):
    # Interleaved record_ids, so for_record order is a real check.
    # Text is long enough that 5000 pieces pass the old in-memory cap
    # (max_evidence_chars 20000 x 100 = 2,000,000 chars).
    return [{
        "evidence_id": f"ev-{i:05d}",
        "record_id": f"r{i % 100}",
        "document_id": f"doc-{i % 50}",
        "text": f"Piece {i} — café text. " + "x" * 480,
        "source_hash": f"sha256:{i:05d}",
        "start_offset": i * 10,
        "end_offset": i * 10 + 5,
    } for i in range(n)]


def test_5000_pieces_parity_with_in_memory(tmp_path):
    rows = big_rows()
    path = write_evidence(tmp_path / "ev.jsonl", rows)
    memory = InMemoryEvidence(
        [EvidenceChunk.model_validate(r) for r in rows])
    as_dict = load_evidence(path)  # tiny-input path, no cap given
    with open_evidence(path) as index:
        assert isinstance(index, SqliteEvidenceIndex)
        assert len(index) == len(memory) == len(as_dict) == 5000
        assert list(index) == list(memory) == list(as_dict)
        for i in (0, 1, 999, 2500, 4999):
            chunk = index.require(f"ev-{i:05d}")
            assert chunk == memory.require(f"ev-{i:05d}") == as_dict[f"ev-{i:05d}"]
        assert "ev-04999" in index and "ev-nope" not in index
        # Requested order, repeats kept, missing skipped.
        wanted = ["ev-00003", "missing", "ev-00001", "ev-00003"]
        assert index.get_many(wanted) == memory.get_many(wanted)
        assert [c.evidence_id for c in index.get_many(wanted)] == [
            "ev-00003", "ev-00001", "ev-00003"]
        # Pieces for one record come back in file order.
        for rid in ("r0", "r7", "r99"):
            assert index.for_record(rid) == memory.for_record(rid)
            assert len(index.for_record(rid)) == 50
        assert index.for_record("no-such-record") == []
    # The old all-in-memory loader refuses this corpus at the old cap;
    # the disk index above handled it. That cap no longer gates runs.
    with pytest.raises(GuardrailError, match="in-memory"):
        load_evidence(path, 20000)


def test_concurrent_lookups(tmp_path):
    path = write_evidence(tmp_path / "ev.jsonl", big_rows(2000))
    with open_evidence(path) as index:
        def lookup(i):
            chunk = index.require(f"ev-{i % 2000:05d}")
            pieces = index.for_record(f"r{i % 100}")
            return chunk.evidence_id, len(pieces), f"ev-{i % 2000:05d}" in index

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lookup, range(2000)))
        assert all(eid == f"ev-{i % 2000:05d}" and count == 20 and present
                   for i, (eid, count, present) in enumerate(results))


def test_missing_id_get_skips_require_raises(tmp_path):
    path = write_evidence(tmp_path / "ev.jsonl", [
        {"evidence_id": "e1", "text": "Mira Rao is CEO of Northstar."}])
    with open_evidence(path) as index:
        assert index.get("nope") is None
        assert index.get_many(["nope"]) == []
        with pytest.raises(InputError, match="evidence_id not found: 'nope'"):
            index.require("nope")
    memory = InMemoryEvidence([EvidenceChunk(evidence_id="e1", text="x")])
    assert memory.get("nope") is None
    with pytest.raises(InputError, match="evidence_id not found"):
        memory.require("nope")
    with open_evidence(None) as empty:
        assert len(empty) == 0 and empty.get("e1") is None


def test_duplicate_id_is_clear_error_and_temp_cleaned(tmp_path):
    index_dir = tmp_path / "idx"
    index_dir.mkdir()
    rows = [{"evidence_id": f"e{i}", "text": "t"} for i in range(1500)]
    rows.append({"evidence_id": "e0", "text": "different text"})
    path = write_evidence(tmp_path / "ev.jsonl", rows)
    # Duplicate sits past the first insert batch, with its line named.
    with pytest.raises(InputError, match=r":1501: duplicate evidence_id 'e0'"):
        SqliteEvidenceIndex.from_jsonl(path, temp_dir=index_dir)
    assert list(index_dir.iterdir()) == []  # failed build leaves nothing
    with pytest.raises(InputError, match="duplicate evidence_id"):
        load_evidence(path)
    records = write_evidence(tmp_path / "in.jsonl", [
        {"record_id": "p1", "data": {"entity_name": "Mira"}}])
    with pytest.raises(InputError, match="duplicate evidence_id 'e0'"):
        validate_inputs(records, path)


def test_cleanup_close_and_explicit_path(tmp_path):
    index_dir = tmp_path / "idx"
    index_dir.mkdir()
    path = write_evidence(tmp_path / "ev.jsonl", [
        {"evidence_id": "e1", "record_id": "p1", "text": "hello"}])
    index = SqliteEvidenceIndex.from_jsonl(path, temp_dir=index_dir)
    assert index.db_path.exists()
    assert index.require("e1").text == "hello"
    index.close()
    index.close()  # idempotent
    assert not index.db_path.exists()
    assert list(index_dir.iterdir()) == []
    with pytest.raises(InputError, match="closed"):
        index.get("e1")

    kept = tmp_path / "kept.sqlite3"
    with SqliteEvidenceIndex.from_jsonl(path, db_path=kept) as index:
        assert index.require("e1").text == "hello"
    assert kept.exists()  # explicit path is the caller's to keep/delete
    with pytest.raises(InputError, match="already exists"):
        SqliteEvidenceIndex.from_jsonl(path, db_path=kept)


def test_bad_evidence_files(tmp_path):
    with pytest.raises(InputError, match="evidence file not found"):
        open_evidence(tmp_path / "nope.jsonl")
    empty = write_evidence(tmp_path / "empty.jsonl", [])
    with open_evidence(empty) as index:
        assert len(index) == 0
    bad = write_evidence(tmp_path / "bad.jsonl", [
        {"evidence_id": "e1", "text": "ok"},
        {"evidence_id": "e2"},  # no text
    ])
    with pytest.raises(InputError, match=r":2: invalid evidence piece"):
        open_evidence(bad)


class CapturingExtractor(FakeExtractor):
    def __init__(self, fixtures):
        super().__init__(fixtures)
        self.seen = []

    def extract(self, request):
        self.seen.append([c.evidence_id for c in request.evidence])
        return super().extract(request)


def test_migrate_record_parity_order_missing_and_hash(tmp_path):
    rows = [
        {"evidence_id": "e1", "record_id": "p1",
         "text": "Mira Rao is CEO of Northstar.", "source_hash": "sha256:s1"},
        {"evidence_id": "e2", "record_id": "p1",
         "text": "Northstar is senior-led.", "source_hash": "sha256:s1"},
    ]
    path = write_evidence(tmp_path / "ev.jsonl", rows)
    record = {"record_id": "p1",
              "data": {"entity_name": "Mira Rao", "title": "CEO"},
              # Reversed order, a missing ID, and a repeat: the
              # extractor must see exactly this, from every store.
              "evidence_ids": ["e2", "missing", "e1", "e2"],
              "manifest": {"source_hash": "sha256:s1"}}
    fixtures = {"p1": {
        "current_employer": {"value": "Northstar", "evidence_ids": ["e1"]},
        "level": {"value": "senior", "evidence_ids": ["e2"]}}}
    outputs = []
    stores = [load_evidence(path),
              InMemoryEvidence(load_evidence(path))]
    with open_evidence(path) as index:
        stores.append(index)
        for store in stores:
            extractor = CapturingExtractor(fixtures)
            output, _ = migrate_record(
                record, make_plan(), v1_model=PersonV1, v2_model=PersonV2,
                evidence=store, extractor=extractor, extractor_budget=[0])
            assert extractor.seen == [["e2", "e1", "e2"]]
            outputs.append(output)
        # Source-hash check still fires from the disk index.
        bad = {**record, "evidence_ids": ["e1"],
               "manifest": {"source_hash": "sha256:other"}}
        with pytest.raises(RecordFailure) as exc:
            migrate_record(bad, make_plan(), v1_model=PersonV1,
                           v2_model=PersonV2, evidence=index,
                           extractor=FakeExtractor(fixtures),
                           extractor_budget=[0])
        assert exc.value.code == "SOURCE_HASH_MISMATCH"
    assert outputs[0] == outputs[1] == outputs[2]


def run_kwargs(tmp_path, extractor, n=4, **extra):
    records, evidence, fixtures = [], [], {}
    for i in range(n):
        records.append({"record_id": f"p{i}",
                        "data": {"entity_name": f"Person {i}", "title": "CEO"},
                        "evidence_ids": [f"e{i}"], "manifest": {}})
        evidence.append({"evidence_id": f"e{i}", "record_id": f"p{i}",
                         "text": f"Person {i} works at Co {i}."})
        fixtures[f"p{i}"] = {
            "current_employer": {"value": f"Co {i}", "evidence_ids": [f"e{i}"]},
            "level": {"value": "senior", "evidence_ids": [f"e{i}"]}}
    write_evidence(tmp_path / "in.jsonl", records)
    write_evidence(tmp_path / "ev.jsonl", evidence)
    return dict(plan=make_plan(), input_path=tmp_path / "in.jsonl",
                evidence_path=tmp_path / "ev.jsonl",
                output_path=tmp_path / "out.jsonl",
                dead_letter_path=tmp_path / "dead.jsonl",
                provenance_path=tmp_path / "prov.jsonl",
                v1_model=PersonV1, v2_model=PersonV2,
                extractor=extractor or FakeExtractor(fixtures),
                fixtures=fixtures, **extra)


def test_runner_concurrency_checkpoint_resume_and_cleanup(
        tmp_path, monkeypatch):
    index_dir = tmp_path / "tmpidx"
    index_dir.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(index_dir))
    kw = run_kwargs(tmp_path, None, n=200)
    fixtures = kw.pop("fixtures")
    checkpoint = tmp_path / "progress.jsonl"

    dry = run_migration(**{**kw, "extractor": FakeExtractor(fixtures),
                           "dry_run": True})
    assert dry["evidence_pieces"] == 200
    assert list(index_dir.iterdir()) == []  # dry run cleans up too

    manifest = run_migration(**{**kw, "extractor": FakeExtractor(fixtures),
                                "concurrency": 8,
                                "checkpoint_path": checkpoint})
    assert manifest["migrated_records"] == 200
    assert manifest["evidence_pieces"] == 200
    out = [json.loads(ln) for ln in
           (tmp_path / "out.jsonl").read_text().splitlines()]
    assert [r["record_id"] for r in out] == [f"p{i}" for i in range(200)]
    assert list(index_dir.iterdir()) == []

    for name in ("out.jsonl", "dead.jsonl", "prov.jsonl",
                 "out.jsonl.manifest.json"):
        (tmp_path / name).unlink()
    resumed = run_migration(**{**kw, "extractor": FakeExtractor(fixtures),
                               "concurrency": 8,
                               "checkpoint_path": checkpoint, "resume": True})
    assert resumed["resumed_records"] == 200
    assert resumed["extraction_calls"] == 0
    assert list(index_dir.iterdir()) == []

    # Changed evidence must not mix with the old checkpoint.
    for name in ("out.jsonl", "dead.jsonl", "prov.jsonl",
                 "out.jsonl.manifest.json"):
        (tmp_path / name).unlink()
    with (tmp_path / "ev.jsonl").open("a") as fh:
        fh.write(json.dumps({"evidence_id": "extra", "text": "new"}) + "\n")
    with pytest.raises(GuardrailError, match="evidence_sha256"):
        run_migration(**{**kw, "extractor": FakeExtractor(fixtures),
                         "checkpoint_path": checkpoint, "resume": True})
    assert list(index_dir.iterdir()) == []  # failure cleans up too
