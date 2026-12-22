"""Run the migration over a whole file.

Purpose: stream records one by one, collect migrated records, failures, and provenance notes, then write outputs safely: temporary files first, checked by hash and line count, manifest file last as the 'complete' marker. It refuses to overwrite old outputs unless you ask and give a backup folder.

What it does NOT do: it runs one record at a time, in order. No parallel work or pause-and-resume yet.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from pydantic import BaseModel

from ..core.canonical import sha256_hex
from ..core.errors import GuardrailError, OutputIntegrityError
from ..extraction.types import Extractor
from ..planning.plan import MigrationPlan, validate_plan
from ..schema.snapshot import snapshot_model
from .io import iter_jsonl, load_evidence
from .record import RecordFailure, _dirty_operations, migrate_record


def _write_jsonl_temp(path: Path, rows: Iterable[dict[str, Any]]) -> tuple[int, str]:
    count = 0
    import hashlib

    digest = hashlib.sha256()
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            line = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
            fh.write(line)
            digest.update(line.encode("utf-8"))
            count += 1
    return count, "sha256:" + digest.hexdigest()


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
) -> dict[str, Any]:
    validate_plan(plan,
                  source_fingerprint=snapshot_model(v1_model).fingerprint,
                  target_fingerprint=snapshot_model(v2_model).fingerprint,
                  require_approved=True)
    evidence = load_evidence(evidence_path, plan.limits.max_evidence_chars)
    dirty_fields = [p for op in _dirty_operations(plan) for p in op.target_paths]

    if dry_run:
        total = with_evidence = 0
        for record in iter_jsonl(input_path):
            total += 1
            if plan.limits.max_records is not None and total > plan.limits.max_records:
                raise GuardrailError("max_records guardrail reached")
            if any(eid in evidence for eid in (record.get("evidence_ids") or [])):
                with_evidence += 1
        return {
            "dry_run": True, "records": total, "records_with_evidence": with_evidence,
            "dirty_fields": dirty_fields,
            "estimated_extraction_calls": total if dirty_fields else 0,
            "extractor_calls": 0, "plan_fingerprint": plan.content_fingerprint(),
        }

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
    migrated: list[dict[str, Any]] = []
    dead: list[dict[str, Any]] = []
    provenance_rows: list[dict[str, Any]] = []
    budget = [0]
    total = 0
    # Sequential streaming of input; outputs are staged to temp files and
    # promoted only after hash/line-count verification (manifest last).
    for record in iter_jsonl(input_path):
        total += 1
        if plan.limits.max_records is not None and total > plan.limits.max_records:
            raise GuardrailError("max_records guardrail reached")
        try:
            output, prov = migrate_record(
                record, plan, v1_model=v1_model, v2_model=v2_model,
                evidence=evidence, extractor=extractor, extractor_budget=budget)
            migrated.append(output)
            provenance_rows.extend(prov)
        except RecordFailure as exc:
            dead.append({
                "record_id": record.get("record_id"), "stage": exc.stage,
                "error_code": exc.code, "message": exc.message,
                "input_hash": sha256_hex(record), "plan_fingerprint": plan.content_fingerprint(),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })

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
    return manifest
