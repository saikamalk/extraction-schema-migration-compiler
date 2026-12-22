"""Migrate one record, safely.

Purpose: apply the approved plan to one record. Simple copy rules run first. Only new boxes go to the extractor. Locked boxes (do not touch) are checked value by value and can never be overwritten. Every change gets a provenance note: a small note saying where the value came from.

List items: a template path like ``items[].discount`` expands over
the record's items into concrete paths like ``items[id=a].discount``,
matched by the key declared in the plan, never by position. Existing
item boxes stay locked, new item boxes are filled per item, added
items are only taken when the plan allows it, and removed items need
the plan's destructive acknowledgement. After the merge, declared
cross-field checks judge whether boxes agree with each other.

What it does NOT do: it does not read or write files; the runner module does that for many records.
"""
from __future__ import annotations

import copy
import threading
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Mapping

from pydantic import BaseModel

from ..core.canonical import sha256_hex, values_equal
from ..core.errors import GuardrailError
from ..core.paths import (
    MISSING,
    apply_selectors,
    delete_path,
    expand_template_path,
    format_selector,
    get_path,
    is_template_path,
    list_prefixes,
    parse_path,
    parse_selector,
    set_path,
)
from ..extraction.specs import field_specs
from ..extraction.types import EvidenceChunk, ExtractionRequest, Extractor
from ..extraction.validation import check_envelope, validate_extracted_value
from ..planning.cross_checks import evaluate_cross_check
from ..planning.plan import FieldMigration, ListMigration, MigrationPlan
from ..planning.transforms import TransformError, get_transform
from .hooks import emit_hook

if TYPE_CHECKING:
    from .io import EvidenceStore


class RecordFailure(Exception):
    def __init__(self, stage: str, code: str, message: str):
        super().__init__(message)
        self.stage, self.code, self.message = stage, code, message


def _prov(record_id: str, change_id: str, operation: str, path: str,
          old: Any, new: Any, *, transform_name: str | None = None,
          evidence_ids: list[str] | None = None, abstained: bool = False,
          reason: str | None = None, extractor: str | None = None,
          extra: dict[str, Any] | None = None) -> dict[str, Any]:
    row = {
        "record_id": record_id,
        "field_path": path,
        "change_id": change_id,
        "operation": operation,
        "old_value_hash": None if old is MISSING else sha256_hex(old),
        "new_value_hash": None if new is MISSING else sha256_hex(new),
        "evidence_ids": evidence_ids or [],
        "transform_name": transform_name,
        "extractor": extractor,
        "abstained": abstained,
        "abstention_reason": reason,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if extra:
        row.update(extra)
    return row


def _provenance(record_id: str, op: FieldMigration, path: str, old: Any, new: Any,
                evidence_ids: list[str] | None = None, abstained: bool = False,
                reason: str | None = None, extractor: str | None = None) -> dict[str, Any]:
    return _prov(record_id, op.change_id, op.action, path, old, new,
                 transform_name=op.transform_name, evidence_ids=evidence_ids,
                 abstained=abstained, reason=reason, extractor=extractor)


def _dirty_operations(plan: MigrationPlan) -> list[FieldMigration]:
    ops = []
    for op in plan.operations:
        if op.action == "semantic_extract":
            ops.append(op)
        elif op.action == "ambiguous" and (op.human_decision or {}).get("resolution") == "semantic_extract":
            ops.append(op)
    return ops


def _policies(plan: MigrationPlan) -> dict[str, ListMigration]:
    return {entry.path: entry for entry in plan.list_migrations}


def _expand(data: dict[str, Any], template: str,
            policies: dict[str, ListMigration]) -> list[str]:
    """Template path -> concrete paths over this record (plain = itself)."""
    if not is_template_path(template):
        return [template]
    try:
        return expand_template_path(
            data, template,
            key_for_list=lambda prefix: (
                policies[prefix].key if prefix in policies else None))
    except ValueError as exc:
        raise RecordFailure("list", "LIST_KEY_ERROR", str(exc)) from exc


def _pairs(data: dict[str, Any], source: str, target: str,
           policies: dict[str, ListMigration]) -> list[tuple[str, str]]:
    """Concrete (source, target) pairs for one template pair."""
    if not is_template_path(source) and not is_template_path(target):
        return [(source, target)]
    anchor = source if is_template_path(source) else target
    pairs = []
    for concrete in _expand(data, anchor, policies):
        pairs.append((
            apply_selectors(source, concrete) if is_template_path(source) else source,
            apply_selectors(target, concrete) if is_template_path(target) else target,
        ))
    return pairs


def _is_removed_item(concrete: str, policies: dict[str, ListMigration]) -> bool:
    built: list[str] = []
    for name, selector in parse_path(concrete):
        if selector:
            prefix = ".".join([*built, name])
            policy = policies.get(prefix)
            if policy is not None and policy.key and policy.removed_item_keys:
                key_field, value = parse_selector(selector)
                if key_field == policy.key and any(
                        values_equal(value, removed)
                        for removed in policy.removed_item_keys):
                    return True
            built.append(f"{name}[]")
        else:
            built.append(name)
    return False


def _remove_declared_items(record_id: str, staged: dict[str, Any],
                           plan: MigrationPlan,
                           policies: dict[str, ListMigration],
                           provenance: list[dict[str, Any]]) -> None:
    for policy in plan.list_migrations:
        if not policy.removed_item_keys:
            continue
        if not policy.removed_items_acknowledged:
            raise RecordFailure(
                "plan", "DESTRUCTIVE_NOT_ACKNOWLEDGED",
                f"list {policy.path!r}: removing items is destructive and "
                "the plan does not acknowledge it")
        if not policy.key:
            raise RecordFailure(
                "plan", "LIST_KEY_REQUIRED",
                f"list {policy.path!r}: removed_item_keys needs a declared key")
        for container in _expand(staged, policy.path, policies):
            items = get_path(staged, container)
            if not isinstance(items, list):
                continue
            for wanted in policy.removed_item_keys:
                match = next(
                    (item for item in items if isinstance(item, dict)
                     and policy.key in item
                     and values_equal(item[policy.key], wanted)), None)
                path = f"{container}[{format_selector(policy.key, wanted)}]"
                if match is None:
                    provenance.append(_prov(
                        record_id, f"list:{policy.path}", "drop_item", path,
                        MISSING, MISSING, abstained=True,
                        reason="declared removed item was not in this record"))
                    continue
                items.remove(match)
                provenance.append(_prov(
                    record_id, f"list:{policy.path}", "drop_item", path,
                    match, MISSING,
                    extra={"list_migration": {
                        "path": policy.path, "key": policy.key,
                        "removed_item_key": wanted}}))


def _run_transform(record_id: str, op: FieldMigration, staged: dict[str, Any],
                   original: dict[str, Any], policies: dict[str, ListMigration],
                   provenance: list[dict[str, Any]],
                   transform_name: str | None = None) -> None:
    transform, params = get_transform(
        transform_name or op.transform_name or "", op.transform_version, op.parameters)
    sources, targets = op.source_paths, op.target_paths
    template = any(is_template_path(p) for p in [*sources, *targets])
    if template and len(sources) == len(targets) and sources:
        for source, target in zip(sources, targets):
            for concrete_source, concrete_target in _pairs(staged, source, target, policies):
                if _is_removed_item(concrete_source, policies):
                    continue
                transform.func(staged, [concrete_source], [concrete_target], params)
                provenance.append(_provenance(
                    record_id, op, concrete_target,
                    get_path(original, concrete_source),
                    get_path(staged, concrete_target)))
        return
    if template and targets and not sources:
        for target in targets:
            for concrete in _expand(staged, target, policies):
                transform.func(staged, [], [concrete], params)
                provenance.append(_provenance(
                    record_id, op, concrete, MISSING, get_path(staged, concrete)))
        return
    transform.func(staged, sources, targets, params)
    for path in targets:
        provenance.append(_provenance(
            record_id, op, path,
            get_path(original, sources[0]) if sources else MISSING,
            get_path(staged, path)))


def migrate_record(
    record: dict[str, Any],
    plan: MigrationPlan,
    *,
    v1_model: type[BaseModel],
    v2_model: type[BaseModel],
    evidence: Mapping[str, EvidenceChunk] | EvidenceStore,
    extractor: Extractor,
    extractor_budget: list[int],
    budget_lock: threading.Lock | None = None,
    hooks: Any = None,
    hook_errors: list[str] | None = None,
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
    policies = _policies(plan)
    dirty_ops = _dirty_operations(plan)

    # Declared removed items go first, so nothing fills boxes for them.
    _remove_declared_items(record_id, staged, plan, policies, provenance)

    # Deterministic / default / drop / ambiguous-abstain operations first.
    for op in plan.operations:
        try:
            if op.action == "locked_copy":
                for lineage in op.locked_lineage:
                    for source, target in _pairs(original, lineage.source,
                                                 lineage.target, policies):
                        if _is_removed_item(source, policies):
                            continue
                        value = get_path(original, source)
                        if value is not MISSING:
                            set_path(staged, target, copy.deepcopy(value))
            elif op.action == "transform":
                _run_transform(record_id, op, staged, original, policies, provenance)
            elif op.action == "default_backfill":
                for target in op.target_paths:
                    for concrete in _expand(staged, target, policies):
                        if get_path(staged, concrete) is MISSING:
                            set_path(staged, concrete, copy.deepcopy(op.default_value))
                            provenance.append(_provenance(
                                record_id, op, concrete, MISSING, op.default_value))
            elif op.action == "drop":
                transform, params = get_transform(
                    op.transform_name or "drop_path", op.transform_version, op.parameters)
                for source in op.source_paths:
                    for concrete in _expand(staged, source, policies):
                        before = get_path(staged, concrete)
                        transform.func(staged, [concrete], [], params)
                        provenance.append(_provenance(
                            record_id, op, concrete,
                            before if is_template_path(source)
                            else get_path(original, concrete),
                            MISSING))
            elif op.action == "ambiguous":
                resolution = (op.human_decision or {}).get("resolution")
                if resolution == "abstain":
                    for target in op.target_paths:
                        for concrete in _expand(staged, target, policies):
                            set_path(staged, concrete, None)
                            provenance.append(_provenance(
                                record_id, op, concrete,
                                get_path(original, apply_selectors(
                                    op.source_paths[0], concrete))
                                if op.source_paths else MISSING,
                                None, abstained=True,
                                reason=(op.human_decision or {}).get(
                                    "reason", "human decision: abstain")))
                    for source in op.source_paths:
                        if source not in op.target_paths:
                            for concrete in _expand(staged, source, policies):
                                delete_path(staged, concrete)
                elif resolution == "drop":
                    for source in op.source_paths:
                        for concrete in _expand(staged, source, policies):
                            delete_path(staged, concrete)
                elif resolution == "transform":
                    name = ((op.human_decision or {}).get("transform_name")
                            or op.transform_name or "")
                    _run_transform(record_id, op, staged, original, policies,
                                   provenance, transform_name=name)
        except TransformError as exc:
            raise RecordFailure("transform", "TRANSFORM_FAILED", str(exc)) from exc
        except ValueError as exc:
            raise RecordFailure("merge", "MERGE_FAILED", str(exc)) from exc

    # Partial semantic extraction: dirty fields only. Template paths
    # expand per item, matched by key; added-item discovery paths
    # (items[]) are included only when the plan allows added items.
    dirty: list[tuple[str, FieldMigration | None, ListMigration | None]] = []
    seen_dirty: set[str] = set()
    for op in dirty_ops:
        for target in op.target_paths:
            if is_template_path(target):
                for prefix in list_prefixes(target):
                    policy = policies.get(prefix)
                    if policy is None or not policy.key:
                        raise RecordFailure(
                            "plan", "LIST_KEY_REQUIRED",
                            f"operation {op.change_id!r} fills {target!r} inside "
                            f"a list; declare list_migrations for {prefix!r} "
                            "with the item key box, e.g. key: id")
            for concrete in _expand(staged, target, policies):
                if concrete not in seen_dirty:
                    seen_dirty.add(concrete)
                    dirty.append((concrete, op, None))
    for policy in plan.list_migrations:
        if policy.added_items != "extract_all":
            continue
        for concrete in _expand(staged, f"{policy.path}[]", policies):
            if concrete not in seen_dirty:
                seen_dirty.add(concrete)
                dirty.append((concrete, None, policy))
    dirty_fields = [path for path, _op, _policy in dirty]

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
        wanted = evidence_ids[: plan.evidence_policy.max_chunks_per_record]
        # Missing IDs are skipped, as before: the extractor then
        # abstains instead of guessing. Order and repeats in
        # evidence_ids are preserved either way; a disk index fetches
        # the pieces in one query, a plain dict looks them up one by
        # one (demo/tiny in-memory path).
        get_many = getattr(evidence, "get_many", None)
        if get_many is not None:
            found = get_many(wanted)
        else:
            found = [evidence[eid] for eid in wanted if eid in evidence]
        chunks: list[EvidenceChunk] = []
        manifest_hash = (record.get("manifest") or {}).get("source_hash")
        for chunk in found:
            if (plan.evidence_policy.require_source_hash_match and manifest_hash
                    and chunk.source_hash and chunk.source_hash != manifest_hash):
                raise RecordFailure("evidence", "SOURCE_HASH_MISMATCH",
                                    f"evidence {chunk.evidence_id} source hash does not match record manifest")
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
            emit_hook(hooks, "on_extraction", {
                "record_id": record_id, "status": "error",
                "extractor": getattr(extractor, "name", "extractor"),
                "dirty_fields": list(dirty_fields),
                "evidence_ids": [c.evidence_id for c in chunks],
                "error": str(exc)[:300],
            }, hook_errors)
            raise RecordFailure("extraction", "INVALID_EXTRACTION", str(exc)) from exc
        # Observability only: ids and field names, never values or text.
        emit_hook(hooks, "on_extraction", {
            "record_id": record_id, "status": "ok",
            "extractor": getattr(extractor, "name", "extractor"),
            "dirty_fields": list(dirty_fields),
            "evidence_ids": [c.evidence_id for c in chunks],
            "filled_fields": [p for p in dirty_fields
                              if envelope.fields.get(p) is not None
                              and not envelope.fields[p].abstained],
            "abstained_fields": [p for p in dirty_fields
                                 if envelope.fields.get(p) is None
                                 or envelope.fields[p].abstained],
        }, hook_errors)
        extractor_name = getattr(extractor, "name", "extractor")
        for path, op, policy in dirty:
            extracted = envelope.fields.get(path)
            if policy is not None:
                _merge_added_items(record_id, staged, v2_model, path, policy,
                                   extracted, extractor_name, provenance)
                continue
            assert op is not None
            if extracted is None or extracted.abstained:
                reason = (extracted.abstention_reason if extracted else "extractor omitted field") or "abstained"
                if op.abstention_policy == "dead_letter":
                    raise RecordFailure("extraction", "ABSTAINED_REQUIRED",
                                        f"{path}: required field abstained ({reason})")
                set_path(staged, path, None)
                provenance.append(_provenance(record_id, op, path, MISSING, None,
                                              abstained=True, reason=reason,
                                              extractor=extractor_name))
                continue
            try:
                value = validate_extracted_value(v2_model, path, extracted.value)
            except Exception as exc:  # noqa: BLE001
                raise RecordFailure("extraction", "FIELD_VALIDATION_FAILED",
                                    f"{path}: {str(exc)[:300]}") from exc
            set_path(staged, path, value)
            provenance.append(_provenance(record_id, op, path, MISSING, value,
                                          evidence_ids=extracted.evidence_ids,
                                          extractor=extractor_name))

    # Locked lineage: canonical source value must equal canonical target
    # value, item by item for list paths. Declared removed items are
    # exempt: dropping them was the approved destructive change.
    for op in plan.operations:
        if not op.locked:
            continue
        pairs = [(l.source, l.target) for l in op.locked_lineage]
        if not pairs and op.source_paths and op.target_paths:
            pairs = list(zip(op.source_paths, op.target_paths))
        for source, target in pairs:
            for concrete_source, concrete_target in _pairs(
                    original, source, target, policies):
                if _is_removed_item(concrete_source, policies):
                    continue
                before = get_path(original, concrete_source)
                after = get_path(staged, concrete_target)
                if before is MISSING and after is MISSING:
                    continue
                if before is MISSING or after is MISSING or not values_equal(before, after):
                    raise RecordFailure(
                        "merge", "LOCK_VIOLATION",
                        f"locked lineage {concrete_source} -> {concrete_target} changed value")

    try:
        validated = v2_model.model_validate(staged)
    except Exception as exc:  # noqa: BLE001
        raise RecordFailure("validate_v2", "INVALID_V2", str(exc)[:500]) from exc

    # Cross-field checks judge the merged record. Error dead-letters;
    # warning passes with a provenance note counted in the report.
    for check in plan.cross_checks:
        for label, values in _cross_check_value_sets(staged, check.fields, policies):
            failure = evaluate_cross_check(check, values)
            if failure is None:
                continue
            message = f"cross-check {check.name!r} ({check.rule}): {failure}"
            if check.message:
                message = f"{message}. {check.message}"
            if label != check.fields[0]:
                message = f"{message} [at {label}]"
            if check.severity == "error":
                raise RecordFailure("cross_check", "CROSS_FIELD_FAILED", message)
            provenance.append(_prov(
                record_id, check.name, "cross_check", label,
                MISSING, values[check.fields[0]],
                extra={"cross_check": {
                    "name": check.name, "rule": check.rule,
                    "severity": check.severity, "fields": check.fields,
                    "message": failure}}))

    output = {
        "record_id": record_id,
        "schema_version": v2_model.__name__,
        "data": validated.model_dump(mode="json", by_alias=True),
        "evidence_ids": record.get("evidence_ids") or [],
        "manifest": record.get("manifest") or {},
    }
    return output, provenance


def _merge_added_items(record_id: str, staged: dict[str, Any],
                       v2_model: type[BaseModel], discovery_path: str,
                       policy: ListMigration, extracted: Any,
                       extractor_name: str,
                       provenance: list[dict[str, Any]]) -> None:
    """Added items: complete new items only, never existing ones."""
    container = discovery_path[:-2]  # items[] -> items
    if extracted is None or extracted.abstained:
        reason = (extracted.abstention_reason if extracted
                  else "extractor omitted field") or "abstained"
        provenance.append(_prov(
            record_id, f"list:{policy.path}", "semantic_extract", discovery_path,
            MISSING, None, abstained=True, reason=reason,
            extractor=extractor_name))
        return
    try:
        value = validate_extracted_value(v2_model, discovery_path, extracted.value)
    except Exception as exc:  # noqa: BLE001
        raise RecordFailure("extraction", "FIELD_VALIDATION_FAILED",
                            f"{discovery_path}: {str(exc)[:300]}") from exc
    if value is None:
        value = []
    if not isinstance(value, list):
        raise RecordFailure("extraction", "FIELD_VALIDATION_FAILED",
                            f"{discovery_path}: added items must be a list")
    existing = get_path(staged, container)
    if existing is MISSING or existing is None:
        existing = []
        set_path(staged, container, existing)
    if not isinstance(existing, list):
        raise RecordFailure("merge", "MERGE_FAILED",
                            f"{container}: expected a list of items")
    if not value:
        provenance.append(_prov(
            record_id, f"list:{policy.path}", "semantic_extract", discovery_path,
            MISSING, [], evidence_ids=extracted.evidence_ids,
            extractor=extractor_name))
        return
    existing_keys = {
        sha256_hex(item[policy.key])
        for item in existing
        if policy.key and isinstance(item, dict) and policy.key in item
    }
    added_keys: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise RecordFailure("extraction", "FIELD_VALIDATION_FAILED",
                                f"{discovery_path}: every added item must be an object")
        if policy.key:
            if policy.key not in item or item[policy.key] is None or item[policy.key] == "":
                raise RecordFailure(
                    "extraction", "ADDED_ITEM_KEY_MISSING",
                    f"{discovery_path}: added item has no usable key {policy.key!r}")
            marker = sha256_hex(item[policy.key])
            if marker in existing_keys:
                raise RecordFailure(
                    "extraction", "ADDED_ITEM_EXISTS",
                    f"{discovery_path}: item {policy.key}={item[policy.key]!r} "
                    "already exists and is locked; added items must be new")
            if marker in added_keys:
                raise RecordFailure(
                    "extraction", "ADDED_ITEM_DUPLICATE",
                    f"{discovery_path}: duplicate added item "
                    f"{policy.key}={item[policy.key]!r}")
            added_keys.add(marker)
            path = f"{container}[{format_selector(policy.key, item[policy.key])}]"
        else:
            path = f"{container}[{len(existing)}]"
        existing.append(copy.deepcopy(item))
        provenance.append(_prov(
            record_id, f"list:{policy.path}", "add_item", path,
            MISSING, item, evidence_ids=extracted.evidence_ids,
            extractor=extractor_name,
            extra={"list_migration": {"path": policy.path, "key": policy.key}}))


def _cross_check_value_sets(
        staged: dict[str, Any], fields: list[str],
        policies: dict[str, ListMigration]) -> list[tuple[str, dict[str, Any]]]:
    """One value set per record, or one per list item for template fields."""
    if not any(is_template_path(f) for f in fields):
        return [(fields[0], {f: get_path(staged, f) for f in fields})]
    anchor = next(f for f in fields if is_template_path(f))
    sets = []
    for concrete in _expand(staged, anchor, policies):
        values = {
            f: get_path(staged, apply_selectors(f, concrete)
                        if is_template_path(f) else f)
            for f in fields
        }
        sets.append((apply_selectors(fields[0], concrete)
                     if is_template_path(fields[0]) else concrete, values))
    return sets
