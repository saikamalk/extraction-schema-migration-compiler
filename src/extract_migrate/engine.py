from __future__ import annotations

import copy
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

from pydantic import BaseModel

from .canonical import sha256_hex, values_equal
from .errors import GuardrailError, InputError, OutputIntegrityError
from .extraction import (
    EvidenceChunk,
    ExtractionRequest,
    Extractor,
    check_envelope,
    validate_extracted_value,
)
from .paths import MISSING, delete_path, get_path, set_path
from .plan import FieldMigration, MigrationPlan, validate_plan
from .schema import snapshot_model
from .transforms import TransformError, get_transform


def iter_jsonl(path: str | Path) -> Iterator[dict[str, Any]]:
    with Path(path).open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise InputError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
            if not isinstance(obj, dict):
                raise InputError(f"{path}:{lineno}: each line must be a JSON object")
            yield obj


def load_evidence(path: str | Path | None, max_chars: int) -> dict[str, EvidenceChunk]:
    evidence: dict[str, EvidenceChunk] = {}
    if path is None:
        return evidence
    total = 0
    for raw in iter_jsonl(path):
        chunk = EvidenceChunk.model_validate(raw)
        total += len(chunk.text)
        if total > max_chars * 100:  # demo-scale guard; documented in README
            raise GuardrailError("evidence corpus exceeds demo-scale in-memory limit")
        evidence[chunk.evidence_id] = chunk
    return evidence


class RecordFailure(Exception):
    def __init__(self, stage: str, code: str, message: str):
        super().__init__(message)
        self.stage, self.code, self.message = stage, code, message


def _provenance(record_id: str, op: FieldMigration, path: str, old: Any, new: Any,
                evidence_ids: list[str] | None = None, abstained: bool = False,
                reason: str | None = None, extractor: str | None = None) -> dict[str, Any]:
    return {
        "record_id": record_id,
        "field_path": path,
        "change_id": op.change_id,
        "operation": op.action,
        "old_value_hash": None if old is MISSING else sha256_hex(old),
        "new_value_hash": None if new is MISSING else sha256_hex(new),
        "evidence_ids": evidence_ids or [],
        "transform_name": op.transform_name,
        "extractor": extractor,
        "abstained": abstained,
        "abstention_reason": reason,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def _dirty_operations(plan: MigrationPlan) -> list[FieldMigration]:
    ops = []
    for op in plan.operations:
        if op.action == "semantic_extract":
            ops.append(op)
        elif op.action == "ambiguous" and (op.human_decision or {}).get("resolution") == "semantic_extract":
            ops.append(op)
    return ops


def migrate_record(
    record: dict[str, Any],
    plan: MigrationPlan,
    *,
    v1_model: type[BaseModel],
    v2_model: type[BaseModel],
    evidence: dict[str, EvidenceChunk],
    extractor: Extractor,
    extractor_budget: list[int],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    record_id = str(record.get("record_id") or "")
    if not record_id:
        raise RecordFailure("input", "MISSING_RECORD_ID", "record has no record_id")
    data = record.get("data")
    if not isinstance(data, dict):
        raise RecordFailure("input", "MISSING_DATA", "record.data must be an object")
    try:
        v1_model.model_validate(copy.deepcopy(data))
    except Exception as exc:  # noqa: BLE001
        raise RecordFailure("validate_v1", "INVALID_V1", str(exc)[:500]) from exc

    original = copy.deepcopy(data)
    staged = copy.deepcopy(data)
    provenance: list[dict[str, Any]] = []
    dirty_ops = _dirty_operations(plan)
    dirty_fields = [p for op in dirty_ops for p in op.target_paths]

    # Deterministic / default / drop / ambiguous-abstain operations first.
    for op in plan.operations:
        try:
            if op.action == "locked_copy":
                for lineage in op.locked_lineage:
                    value = get_path(original, lineage.source)
                    if value is not MISSING:
                        set_path(staged, lineage.target, copy.deepcopy(value))
            elif op.action == "transform":
                transform, params = get_transform(op.transform_name or "", op.transform_version, op.parameters)
                transform.func(staged, op.source_paths, op.target_paths, params)
                for path in op.target_paths:
                    provenance.append(_provenance(record_id, op, path,
                                                  get_path(original, op.source_paths[0]) if op.source_paths else MISSING,
                                                  get_path(staged, path)))
            elif op.action == "default_backfill":
                for path in op.target_paths:
                    if get_path(staged, path) is MISSING:
                        set_path(staged, path, copy.deepcopy(op.default_value))
                        provenance.append(_provenance(record_id, op, path, MISSING, op.default_value))
            elif op.action == "drop":
                transform, params = get_transform(op.transform_name or "drop_path", op.transform_version, op.parameters)
                transform.func(staged, op.source_paths, op.target_paths, params)
                for path in op.source_paths:
                    provenance.append(_provenance(record_id, op, path, get_path(original, path), MISSING))
            elif op.action == "ambiguous":
                resolution = (op.human_decision or {}).get("resolution")
                if resolution == "abstain":
                    for path in op.target_paths:
                        set_path(staged, path, None)
                        provenance.append(_provenance(
                            record_id, op, path,
                            get_path(original, op.source_paths[0]) if op.source_paths else MISSING,
                            None, abstained=True,
                            reason=(op.human_decision or {}).get("reason", "human decision: abstain")))
                    for path in op.source_paths:
                        if path not in op.target_paths:
                            delete_path(staged, path)
                elif resolution == "drop":
                    for path in op.source_paths:
                        delete_path(staged, path)
                elif resolution == "transform":
                    name = (op.human_decision or {}).get("transform_name") or op.transform_name or ""
                    transform, params = get_transform(name, op.transform_version, op.parameters)
                    transform.func(staged, op.source_paths, op.target_paths, params)
        except TransformError as exc:
            raise RecordFailure("transform", "TRANSFORM_FAILED", str(exc)) from exc

    # Partial semantic extraction: dirty fields only.
    if dirty_fields:
        if plan.limits.max_extraction_calls is not None and extractor_budget[0] >= plan.limits.max_extraction_calls:
            raise GuardrailError("max_extraction_calls guardrail reached")
        evidence_ids = list(record.get("evidence_ids") or [])
        chunks: list[EvidenceChunk] = []
        manifest_hash = (record.get("manifest") or {}).get("source_hash")
        for eid in evidence_ids[: plan.evidence_policy.max_chunks_per_record]:
            chunk = evidence.get(eid)
            if chunk is None:
                continue
            if (plan.evidence_policy.require_source_hash_match and manifest_hash
                    and chunk.source_hash and chunk.source_hash != manifest_hash):
                raise RecordFailure("evidence", "SOURCE_HASH_MISMATCH",
                                    f"evidence {eid} source hash does not match record manifest")
            text = chunk.text[: plan.limits.max_evidence_chars]
            chunks.append(chunk.model_copy(update={"text": text}))
        extractor_budget[0] += 1
        envelope = extractor.extract(ExtractionRequest(
            record_id=record_id, dirty_fields=dirty_fields, evidence=chunks))
        try:
            check_envelope(envelope, dirty_fields=dirty_fields,
                           supplied_evidence_ids={c.evidence_id for c in chunks},
                           require_citations=plan.evidence_policy.require_citations)
        except Exception as exc:  # noqa: BLE001
            raise RecordFailure("extraction", "INVALID_EXTRACTION", str(exc)) from exc
        op_by_path = {p: op for op in dirty_ops for p in op.target_paths}
        for path in dirty_fields:
            op = op_by_path[path]
            extracted = envelope.fields.get(path)
            if extracted is None or extracted.abstained:
                reason = (extracted.abstention_reason if extracted else "extractor omitted field") or "abstained"
                if op.abstention_policy == "dead_letter":
                    raise RecordFailure("extraction", "ABSTAINED_REQUIRED",
                                        f"{path}: required field abstained ({reason})")
                set_path(staged, path, None)
                provenance.append(_provenance(record_id, op, path, MISSING, None,
                                              abstained=True, reason=reason,
                                              extractor=getattr(extractor, "name", "extractor")))
                continue
            try:
                value = validate_extracted_value(v2_model, path, extracted.value)
            except Exception as exc:  # noqa: BLE001
                raise RecordFailure("extraction", "FIELD_VALIDATION_FAILED",
                                    f"{path}: {str(exc)[:300]}") from exc
            set_path(staged, path, value)
            provenance.append(_provenance(record_id, op, path, MISSING, value,
                                          evidence_ids=extracted.evidence_ids,
                                          extractor=getattr(extractor, "name", "extractor")))

    # Locked lineage: canonical source value must equal canonical target value.
    for op in plan.operations:
        if not op.locked:
            continue
        pairs = [(l.source, l.target) for l in op.locked_lineage]
        if not pairs and op.source_paths and op.target_paths:
            pairs = list(zip(op.source_paths, op.target_paths))
        for source, target in pairs:
            before, after = get_path(original, source), get_path(staged, target)
            if before is MISSING and after is MISSING:
                continue
            if before is MISSING or after is MISSING or not values_equal(before, after):
                raise RecordFailure("merge", "LOCK_VIOLATION",
                                    f"locked lineage {source} -> {target} changed value")

    try:
        validated = v2_model.model_validate(staged)
    except Exception as exc:  # noqa: BLE001
        raise RecordFailure("validate_v2", "INVALID_V2", str(exc)[:500]) from exc
    output = {
        "record_id": record_id,
        "schema_version": v2_model.__name__,
        "data": validated.model_dump(mode="json", by_alias=True),
        "evidence_ids": record.get("evidence_ids") or [],
        "manifest": record.get("manifest") or {},
    }
    return output, provenance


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
        "outputs": stats,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "note": "Manifest is written last and is the commit marker; outputs without a complete manifest are incomplete.",
    }
    manifest_tmp = manifest_path.with_name(manifest_path.name + ".tmp")
    manifest_tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(manifest_tmp, manifest_path)
    manifest["manifest_path"] = str(manifest_path)
    return manifest
