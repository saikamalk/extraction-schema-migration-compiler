"""Run the migration over a whole file.

Purpose: stream records one by one, collect migrated records, failures, and provenance notes, then write outputs safely: temporary files first, checked by hash and line count, manifest file last as the 'complete' marker. It refuses to overwrite old outputs unless you ask and give a backup folder.

With --concurrency it can work on several records at once while keeping
output order exactly as input order. With a checkpoint file it records
each finished record, so a stopped run can resume without paying the
model again for finished records. Evidence from a file is indexed in a
temporary SQLite file on disk (see engine/io.py) and read back piece by
piece; the index is rebuilt on every run, including a resumed run, and
deleted when the run ends.

What it does NOT do: no dashboard, no kept database, no distributed
workers.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from pydantic import BaseModel

from ..core.canonical import sha256_hex
from ..core.errors import GuardrailError, OutputIntegrityError
from ..extraction.types import Extractor
from ..planning.plan import MigrationPlan, validate_plan
from ..schema.snapshot import snapshot_model
from .hooks import emit_hook
from .io import EvidenceStore, iter_jsonl, open_evidence
from .record import RecordFailure, _dirty_operations, migrate_record


def _write_jsonl_temp(path: Path, rows: Iterable[dict[str, Any]]) -> tuple[int, str]:
    count = 0
    digest = hashlib.sha256()
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            line = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
            fh.write(line)
            digest.update(line.encode("utf-8"))
            count += 1
    return count, "sha256:" + digest.hexdigest()


def _file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


class _Checkpoint:
    """Append-only progress file: one header line, then one line per
    finished record. Resume trusts it only when the plan fingerprint
    and the input and evidence file hashes match exactly."""

    def __init__(self, path: Path, header: dict[str, Any]):
        self.path = path
        self.header = header
        self.done: dict[int, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._fh = None

    def load_for_resume(self) -> None:
        if not self.path.exists():
            raise GuardrailError(f"cannot resume: checkpoint {self.path} does not exist")
        lines = [ln for ln in self.path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if not lines:
            raise GuardrailError("cannot resume: checkpoint is empty")
        try:
            saved_header = json.loads(lines[0])
        except json.JSONDecodeError as exc:
            raise GuardrailError(f"cannot resume: checkpoint header is invalid: {exc}") from exc
        for key in ("plan_fingerprint", "input_sha256", "evidence_sha256",
                    "source_fingerprint", "target_fingerprint"):
            if saved_header.get(key) != self.header.get(key):
                raise GuardrailError(
                    f"cannot resume: checkpoint {key} does not match this run; "
                    "start a fresh checkpoint instead of mixing runs")
        for line in lines[1:]:
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue  # torn last line from a hard stop: redo that record
            if isinstance(entry, dict) and isinstance(entry.get("index"), int):
                self.done[entry["index"]] = entry

    def open_for_append(self, *, fresh: bool) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if fresh:
            self._fh = self.path.open("w", encoding="utf-8")
            self._fh.write(json.dumps({"header": True, **self.header},
                                      sort_keys=True) + "\n")
        else:
            self._fh = self.path.open("a", encoding="utf-8")
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def record(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self.done[entry["index"]] = entry
            if self._fh is not None:
                self._fh.write(json.dumps(entry, ensure_ascii=False,
                                          sort_keys=True) + "\n")
                self._fh.flush()
                os.fsync(self._fh.fileno())

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


def run_migration(
    *,
    plan: MigrationPlan,
    input_path: str | Path,
    evidence_path: str | Path | None,
    output_path: str | Path,
    dead_letter_path: str | Path,
    provenance_path: str | Path,
    v1_model: type[BaseModel],
    v2_model: type[BaseModel],
    extractor: Extractor,
    dry_run: bool = False,
    force: bool = False,
    backup_dir: str | Path | None = None,
    concurrency: int = 1,
    checkpoint_path: str | Path | None = None,
    resume: bool = False,
    hooks: Any = None,
) -> dict[str, Any]:
    # Optional observability callbacks (see engine/hooks.py). Hook
    # errors are counted, never raised into the migration.
    hook_errors: list[str] = []
    if concurrency < 1:
        raise GuardrailError("concurrency must be at least 1")
    if resume and checkpoint_path is None:
        raise GuardrailError("resume needs a checkpoint file (--checkpoint)")
    target_snapshot = snapshot_model(v2_model)
    validate_plan(plan,
                  source_fingerprint=snapshot_model(v1_model).fingerprint,
                  target_fingerprint=target_snapshot.fingerprint,
                  target_field_paths={f.path for f in target_snapshot.fields},
                  require_approved=True)
    # File evidence goes to a temporary disk index, never all into
    # memory. The context manager deletes the index on every exit
    # path: success, dry run, guardrail, or failure.
    with open_evidence(evidence_path) as evidence:
        return _run_migration(
            plan=plan, input_path=input_path, evidence_path=evidence_path,
            evidence=evidence, output_path=output_path,
            dead_letter_path=dead_letter_path,
            provenance_path=provenance_path, v1_model=v1_model,
            v2_model=v2_model, extractor=extractor, dry_run=dry_run,
            force=force, backup_dir=backup_dir, concurrency=concurrency,
            checkpoint_path=checkpoint_path, resume=resume,
            hooks=hooks, hook_errors=hook_errors)


def _run_migration(
    *,
    plan: MigrationPlan,
    input_path: str | Path,
    evidence_path: str | Path | None,
    evidence: EvidenceStore,
    output_path: str | Path,
    dead_letter_path: str | Path,
    provenance_path: str | Path,
    v1_model: type[BaseModel],
    v2_model: type[BaseModel],
    extractor: Extractor,
    dry_run: bool,
    force: bool,
    backup_dir: str | Path | None,
    concurrency: int,
    checkpoint_path: str | Path | None,
    resume: bool,
    hooks: Any = None,
    hook_errors: list[str] | None = None,
) -> dict[str, Any]:
    if hook_errors is None:
        hook_errors = []
    dirty_fields = [p for op in _dirty_operations(plan) for p in op.target_paths]
    dirty_fields += [f"{entry.path}[]" for entry in plan.list_migrations
                     if entry.added_items == "extract_all"]

    if dry_run:
        total = with_evidence = 0
        for record in iter_jsonl(input_path):
            total += 1
            if plan.limits.max_records is not None and total > plan.limits.max_records:
                raise GuardrailError("max_records guardrail reached")
            if any(eid in evidence for eid in (record.get("evidence_ids") or [])):
                with_evidence += 1
        summary = {
            "dry_run": True, "records": total, "records_with_evidence": with_evidence,
            "dirty_fields": dirty_fields,
            "estimated_extraction_calls": total if dirty_fields else 0,
            "cross_checks": len(plan.cross_checks),
            "list_migrations": len(plan.list_migrations),
            "extractor_calls": 0, "plan_fingerprint": plan.content_fingerprint(),
            "evidence_pieces": len(evidence),
        }
        emit_hook(hooks, "on_finish", dict(summary), hook_errors)
        if hooks is not None:
            summary["hook_errors"] = len(hook_errors)
        return summary

    outputs = [Path(output_path), Path(dead_letter_path), Path(provenance_path)]
    manifest_path = outputs[0].with_suffix(outputs[0].suffix + ".manifest.json")
    existing = [p for p in [*outputs, manifest_path] if p.exists()]
    if existing and not force:
        raise OutputIntegrityError(f"refusing to overwrite existing outputs: {[str(p) for p in existing]}")
    if existing and force:
        if backup_dir is None:
            raise OutputIntegrityError("--force requires an explicit backup directory")
        Path(backup_dir).mkdir(parents=True, exist_ok=True)
        for path in existing:
            shutil.copy2(path, Path(backup_dir) / path.name)

    for path in outputs:
        path.parent.mkdir(parents=True, exist_ok=True)
    temps = [p.with_name(p.name + ".tmp") for p in outputs]
    records = list(iter_jsonl(input_path))
    total = len(records)
    if plan.limits.max_records is not None and total > plan.limits.max_records:
        raise GuardrailError("max_records guardrail reached")

    checkpoint: _Checkpoint | None = None
    resumed = 0
    if checkpoint_path is not None:
        header = {
            "plan_fingerprint": plan.content_fingerprint(),
            "input_sha256": _file_sha256(input_path),
            # A resumed run rebuilds the evidence index, so the
            # evidence file must be the same one too; otherwise old
            # and new records could be filled from different papers.
            "evidence_sha256": (_file_sha256(evidence_path)
                                if evidence_path is not None else None),
            "source_fingerprint": snapshot_model(v1_model).fingerprint,
            "target_fingerprint": snapshot_model(v2_model).fingerprint,
        }
        checkpoint = _Checkpoint(Path(checkpoint_path), header)
        if resume:
            checkpoint.load_for_resume()
            resumed = len(checkpoint.done)
            checkpoint.open_for_append(fresh=False)
        else:
            checkpoint.open_for_append(fresh=True)

    budget = [0]
    budget_lock = threading.Lock()
    results: dict[int, dict[str, Any]] = {}
    if checkpoint is not None:
        results.update(checkpoint.done)

    def process(index: int, record: dict[str, Any]) -> dict[str, Any]:
        # Reserve the extraction slot under a lock so the plan call cap
        # stays hard even when records run in parallel. migrate_record
        # re-checks the same budget list before calling the extractor.
        local_budget = budget
        try:
            output, prov = migrate_record(
                record, plan, v1_model=v1_model, v2_model=v2_model,
                evidence=evidence, extractor=extractor,
                extractor_budget=local_budget, budget_lock=budget_lock,
                hooks=hooks, hook_errors=hook_errors)
            entry = {"index": index, "record_id": record.get("record_id"),
                     "output": output, "dead": None, "provenance": prov}
        except RecordFailure as exc:
            entry = {"index": index, "record_id": record.get("record_id"),
                     "output": None,
                     "dead": {
                         "record_id": record.get("record_id"), "stage": exc.stage,
                         "error_code": exc.code, "message": exc.message,
                         "input_hash": sha256_hex(record),
                         "plan_fingerprint": plan.content_fingerprint(),
                         "timestamp": datetime.now(timezone.utc).isoformat(),
                     },
                     "provenance": []}
        if checkpoint is not None:
            checkpoint.record(entry)
        # Observability only: ids, status, counts — never record values.
        # Resumed records are not re-emitted; they finished in an
        # earlier run and were reported then.
        emit_hook(hooks, "on_record", {
            "record_id": entry["record_id"], "index": index,
            "status": "dead_letter" if entry["dead"] else "migrated",
            "provenance_rows": len(entry["provenance"] or []),
            **({"stage": entry["dead"]["stage"],
                "error_code": entry["dead"]["error_code"]}
               if entry["dead"] else {}),
        }, hook_errors)
        return entry

    try:
        todo = [(i, r) for i, r in enumerate(records) if i not in results]
        if concurrency == 1:
            for index, record in todo:
                results[index] = process(index, record)
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                futures = [pool.submit(process, i, r) for i, r in todo]
                for future in as_completed(futures):
                    entry = future.result()
                    results[entry["index"]] = entry
    finally:
        if checkpoint is not None:
            checkpoint.close()

    # Deterministic output order: input order, whatever finished first.
    migrated = [results[i]["output"] for i in range(total)
                if results[i].get("output") is not None]
    dead = [results[i]["dead"] for i in range(total)
            if results[i].get("dead") is not None]
    provenance_rows = [row for i in range(total)
                       for row in results[i].get("provenance") or []]

    stats = []
    for temp, rows in zip(temps, (migrated, dead, provenance_rows)):
        count, digest = _write_jsonl_temp(temp, rows)
        # Verify by re-reading: line count + hash must match what we wrote.
        verify_count, verify_digest = _write_jsonl_temp(temp.with_name(temp.name + ".verify"), rows)
        temp.with_name(temp.name + ".verify").unlink(missing_ok=True)
        if (count, digest) != (verify_count, verify_digest):
            raise OutputIntegrityError(f"temp output verification failed for {temp}")
        stats.append({"path": str(outputs[len(stats)]), "lines": count, "sha256": digest})

    for temp, final in zip(temps, outputs):
        os.replace(temp, final)
    manifest = {
        "complete": True,
        "plan_id": plan.plan_id,
        "plan_fingerprint": plan.content_fingerprint(),
        "input_records": total,
        "migrated_records": len(migrated),
        "dead_letter_records": len(dead),
        "extraction_calls": budget[0],
        "cross_check_warnings": sum(
            1 for row in provenance_rows if row.get("operation") == "cross_check"),
        "cross_check_errors": sum(
            1 for row in dead if row.get("error_code") == "CROSS_FIELD_FAILED"),
        "added_items": sum(
            1 for row in provenance_rows if row.get("operation") == "add_item"),
        "removed_items": sum(
            1 for row in provenance_rows
            if row.get("operation") == "drop_item" and not row.get("abstained")),
        "concurrency": concurrency,
        "evidence_pieces": len(evidence),
        "resumed_records": resumed,
        "extractor": getattr(extractor, "name", "extractor"),
        # Real-provider token counts when available; absent for the fake
        # extractor, whose numbers must never be read as cost evidence.
        **({"provider_usage": extractor.usage.as_dict()}
           if hasattr(extractor, "usage") else {}),
        "outputs": stats,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "note": "Manifest is written last and is the commit marker; outputs without a complete manifest are incomplete.",
    }
    manifest_tmp = manifest_path.with_name(manifest_path.name + ".tmp")
    manifest_tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(manifest_tmp, manifest_path)
    manifest["manifest_path"] = str(manifest_path)
    emit_hook(hooks, "on_finish", {
        "dry_run": False,
        "plan_id": manifest["plan_id"],
        "plan_fingerprint": manifest["plan_fingerprint"],
        "input_records": manifest["input_records"],
        "migrated_records": manifest["migrated_records"],
        "dead_letter_records": manifest["dead_letter_records"],
        "extraction_calls": manifest["extraction_calls"],
        "resumed_records": manifest["resumed_records"],
        "extractor": manifest["extractor"],
        **({"provider_usage": manifest["provider_usage"]}
           if "provider_usage" in manifest else {}),
    }, hook_errors)
    if hooks is not None:
        # Counted after on_finish so a failing on_finish is included.
        # In the returned report only; the manifest file is already
        # written and stays the commit marker.
        manifest["hook_errors"] = len(hook_errors)
    return manifest
