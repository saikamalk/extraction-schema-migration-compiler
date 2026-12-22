"""Migrate one record, safely.

Purpose: apply the approved plan to one record. Simple copy rules run first. Only new boxes go to the extractor. Locked boxes (do not touch) are checked value by value and can never be overwritten. Every change gets a provenance note: a small note saying where the value came from.

What it does NOT do: it does not read or write files; the runner module does that for many records.
"""
from __future__ import annotations

import copy
import threading
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel

from ..core.errors import GuardrailError
from ..core.canonical import sha256_hex, values_equal
from ..core.paths import MISSING, delete_path, get_path, set_path
from ..extraction.specs import field_specs
from ..extraction.types import EvidenceChunk, ExtractionRequest, Extractor
from ..extraction.validation import check_envelope, validate_extracted_value
from ..planning.plan import FieldMigration, MigrationPlan
from ..planning.transforms import TransformError, get_transform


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
    budget_lock: threading.Lock | None = None,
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
        # Reserve the call slot atomically so parallel runs cannot
        # overshoot the plan cap between check and increment.
        lock = budget_lock or threading.Lock()
        with lock:
            if (plan.limits.max_extraction_calls is not None
                    and extractor_budget[0] >= plan.limits.max_extraction_calls):
                raise GuardrailError("max_extraction_calls guardrail reached")
            extractor_budget[0] += 1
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
        envelope = extractor.extract(ExtractionRequest(
            record_id=record_id, dirty_fields=dirty_fields,
            field_specs=field_specs(v2_model, dirty_fields), evidence=chunks))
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
