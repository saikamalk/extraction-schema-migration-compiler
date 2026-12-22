"""Migration plan: the human-approved list of changes.

Purpose: hold the plan, save and load it as YAML, check it, and fingerprint it. If anyone edits the plan after approval, the fingerprint changes and approval is no longer valid.

A plan may also declare ``cross_checks`` (do two boxes agree? see
cross_checks.py) and ``list_migrations`` (how list items are matched
by key, and whether added/removed items are allowed). Both are part
of the approval fingerprint when present.

What it does NOT do: it does not run the migration. Nothing runs without an approved plan.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from ..core.canonical import sha256_hex
from ..core.errors import PlanError
from ..core.paths import is_template_path, list_prefixes
from ..schema.diff import SchemaChange
from .cross_checks import CrossCheck, get_cross_check_rule
from .transforms import get_transform

Classification = Literal[
    "unchanged_locked", "deterministic_transform", "default_backfill",
    "semantic_reextract", "ambiguous_human", "removed_destructive", "unsupported",
]
Action = Literal[
    "locked_copy", "transform", "default_backfill", "semantic_extract",
    "drop", "ambiguous", "unsupported",
]


class LockedLineage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    target: str


class FieldMigration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    change_id: str
    source_paths: list[str] = Field(default_factory=list)
    target_paths: list[str] = Field(default_factory=list)
    classification: Classification
    action: Action
    transform_name: str | None = None
    transform_version: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    default_value: Any = None
    locked: bool = False
    locked_lineage: list[LockedLineage] = Field(default_factory=list)
    required_evidence: bool = False
    abstention_policy: Literal["abstain_null", "dead_letter", "not_applicable"] = "not_applicable"
    destructive_acknowledged: bool = False
    human_decision: dict[str, Any] | None = None
    rationale: str = ""


class PlanLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_records: int | None = None
    max_extraction_calls: int | None = None
    max_estimated_cost_usd: float | None = None
    max_evidence_chars: int = 20000


class EvidencePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    require_source_hash_match: bool = True
    require_citations: bool = True
    max_chunks_per_record: int = 20


class ListMigration(BaseModel):
    """How one list of items (``items: list[Item]``) is migrated.

    ``path`` is the list box, e.g. ``items``. ``key`` is the item box
    that identifies an item, e.g. ``id``; existing items are matched
    by this key, never by position, so reordering cannot mix values up.
    ``added_items``: ``abstain`` (default; items that only appear in
    the evidence are not added) or ``extract_all`` (the extractor is
    asked for complete new items only, never existing ones).
    ``removed_item_keys`` lists item keys to drop; dropping items is
    destructive, so it also needs ``removed_items_acknowledged: true``.
    """

    model_config = ConfigDict(extra="forbid")
    path: str
    key: str | None = None
    added_items: Literal["abstain", "extract_all"] = "abstain"
    removed_item_keys: list[Any] = Field(default_factory=list)
    removed_items_acknowledged: bool = False


class MigrationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_version: str = "1"
    plan_id: str
    source_schema_fingerprint: str
    target_schema_fingerprint: str
    operations: list[FieldMigration]
    cross_checks: list[CrossCheck] = Field(default_factory=list)
    list_migrations: list[ListMigration] = Field(default_factory=list)
    limits: PlanLimits = Field(default_factory=PlanLimits)
    evidence_policy: EvidencePolicy = Field(default_factory=EvidencePolicy)
    notes: str = ""
    approved: bool = False
    approved_by: str | None = None
    approved_at: str | None = None
    approval_fingerprint: str | None = None

    def content_payload(self) -> dict[str, Any]:
        """Every execution-relevant field; only approval metadata is excluded."""
        data = self.model_dump(mode="json")
        for key in ("approved", "approved_by", "approved_at", "approval_fingerprint"):
            data.pop(key, None)
        # Empty cross_checks/list_migrations are omitted so plans
        # approved before these features keep their fingerprint.
        # As soon as one is declared, it is fingerprinted.
        for key in ("cross_checks", "list_migrations"):
            if not data.get(key):
                data.pop(key, None)
        return data

    def content_fingerprint(self) -> str:
        return sha256_hex(self.content_payload())

    def approve(self, approved_by: str) -> None:
        self.approved = True
        self.approved_by = approved_by
        self.approved_at = datetime.now(timezone.utc).isoformat()
        self.approval_fingerprint = self.content_fingerprint()


def plan_from_diff(diff: dict[str, Any], plan_id: str = "migration-plan") -> MigrationPlan:
    operations: list[FieldMigration] = []
    changes = [SchemaChange(**raw) for raw in diff["changes"]]
    for change in changes:
        operations.append(_operation_for(change))
    # A brand-new list has no existing items to fill box by box: whole
    # added items come from the discovery path (items[]), so its leaf
    # operations are informational only.
    added_lists = [
        c.new_path for c in changes
        if c.change_kind == "added" and c.new_path
        and (c.after or {}).get("container") == "list"
        and (c.after or {}).get("nested_model")]
    for op in operations:
        if op.action != "semantic_extract":
            continue
        if any(target.startswith(f"{path}[].")
               for path in added_lists for target in op.target_paths):
            op.action = "locked_copy"
            op.required_evidence = False
            op.abstention_policy = "not_applicable"
            op.rationale += " (whole added items come from the discovery path)"
    return MigrationPlan(
        plan_id=plan_id,
        source_schema_fingerprint=diff["source"]["fingerprint"],
        target_schema_fingerprint=diff["target"]["fingerprint"],
        operations=operations,
        list_migrations=_list_migrations_for(changes),
        notes="Generated plan. Review every operation, resolve ambiguous/destructive items, then approve explicitly.",
    )


def _list_migrations_for(changes: list[SchemaChange]) -> list[ListMigration]:
    """One entry per list-of-items container seen in the diff.

    The key is only guessed as ``id`` when an ``id`` item box exists;
    otherwise it is left blank for a human to declare, and validation
    blocks item-level extraction until they do. A brand-new list gets
    ``added_items: extract_all`` because its items can only come from
    the evidence; an existing list defaults to ``abstain``.
    """
    leaf_paths = {p for c in changes for p in (c.old_path, c.new_path) if p}
    entries: dict[str, ListMigration] = {}
    for change in changes:
        for side, path in (("before", change.old_path), ("after", change.new_path)):
            info = getattr(change, side) or {}
            if not path or info.get("container") != "list" or not info.get("nested_model"):
                continue
            if path in entries:
                continue
            key = "id" if f"{path}[].id" in leaf_paths else None
            added = change.change_kind == "added"
            entries[path] = ListMigration(
                path=path, key=key,
                added_items="extract_all" if added else "abstain")
    return [entries[path] for path in sorted(entries)]


def _operation_for(change: SchemaChange) -> FieldMigration:
    base = dict(change_id=change.change_id, classification=change.classification,
                rationale=change.rationale)
    src = [change.old_path] if change.old_path else []
    tgt = [change.new_path] if change.new_path else []
    if change.classification == "unchanged_locked":
        if change.change_kind in ("nested_container", "list_container"):
            # Parent container only; leaf boxes carry the locks, because
            # the container value itself legitimately changes when a
            # leaf is added or removed.
            return FieldMigration(source_paths=src, target_paths=tgt,
                                  action="locked_copy", **base)
        lineage = [LockedLineage(source=change.old_path, target=change.new_path)] if change.old_path and change.new_path else []
        return FieldMigration(source_paths=src, target_paths=tgt, action="locked_copy",
                              locked=True, locked_lineage=lineage, **base)
    if change.classification == "deterministic_transform":
        name = "cast_int_to_float" if change.change_kind == "type_widening" else "rename_copy"
        lineage = []
        if name == "rename_copy" and change.old_path and change.new_path:
            lineage = [LockedLineage(source=change.old_path, target=change.new_path)]
        return FieldMigration(source_paths=src, target_paths=tgt, action="transform",
                              transform_name=name, transform_version="1",
                              locked=bool(lineage), locked_lineage=lineage, **base)
    if change.classification == "default_backfill":
        default = (change.after or {}).get("default")
        return FieldMigration(source_paths=src, target_paths=tgt, action="default_backfill",
                              default_value=default, **base)
    if change.classification == "semantic_reextract":
        # Nested-model parent rows are informational; leaves carry the work.
        if (change.after or {}).get("nested_model"):
            return FieldMigration(source_paths=src, target_paths=tgt, action="locked_copy",
                                  **{**base, "rationale": change.rationale + " (parent container)"})
        nullable = bool((change.after or {}).get("nullable"))
        return FieldMigration(source_paths=src, target_paths=tgt, action="semantic_extract",
                              required_evidence=True,
                              abstention_policy="abstain_null" if nullable else "dead_letter", **base)
    if change.classification == "removed_destructive":
        return FieldMigration(source_paths=src, target_paths=[], action="drop",
                              transform_name="drop_path", transform_version="1",
                              parameters={"acknowledged": False}, **base)
    if change.classification == "unsupported":
        return FieldMigration(source_paths=src, target_paths=tgt, action="unsupported", **base)
    return FieldMigration(source_paths=src, target_paths=tgt, action="ambiguous", **base)


def dump_plan(plan: MigrationPlan, path: str | Path) -> None:
    Path(path).write_text(
        yaml.safe_dump(plan.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )


def load_plan(path: str | Path) -> MigrationPlan:
    text = Path(path).read_text(encoding="utf-8")
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise PlanError(f"invalid YAML plan: {exc}") from exc
    if not isinstance(raw, dict):
        raise PlanError("plan YAML must be a mapping")
    try:
        return MigrationPlan.model_validate(raw)
    except Exception as exc:  # noqa: BLE001
        raise PlanError(f"invalid migration plan: {exc}") from exc


def _known_fields(plan: MigrationPlan,
                  target_field_paths: set[str] | None) -> set[str]:
    if target_field_paths is not None:
        return set(target_field_paths)
    known: set[str] = set()
    for op in plan.operations:
        known.update(op.target_paths)
        known.update(op.source_paths)
    return known


def _validate_cross_checks(plan: MigrationPlan, known: set[str],
                           warnings: list[str]) -> None:
    locked_targets = {
        lineage.target
        for op in plan.operations if op.locked
        for lineage in op.locked_lineage
    } | {p for op in plan.operations if op.locked for p in op.target_paths}
    seen: set[str] = set()
    for check in plan.cross_checks:
        if not check.name.strip():
            raise PlanError("cross-check name must not be blank")
        if check.name in seen:
            raise PlanError(f"duplicate cross-check name {check.name!r}")
        seen.add(check.name)
        if check.severity not in ("error", "warning"):
            raise PlanError(
                f"cross-check {check.name!r}: severity must be error or "
                f"warning, got {check.severity!r}")
        get_cross_check_rule(check)  # unknown rule / fields / params
        for field_path in check.fields:
            if field_path not in known:
                raise PlanError(
                    f"cross-check {check.name!r}: unknown field {field_path!r}; "
                    "it is not a box on the new form (or in the plan operations)")
        prefixes = [list_prefixes(f) for f in check.fields]
        if any(prefixes) and len({tuple(p) for p in prefixes}) != 1:
            raise PlanError(
                f"cross-check {check.name!r}: item-level fields must all "
                "belong to the same list, e.g. items[].tier and items[].score")
        if check.rule in ("equals_locked", "not_equals_locked"):
            locked_field = check.fields[1]
            if locked_field not in locked_targets:
                warnings.append(
                    f"cross-check {check.name}: {locked_field} is not a locked "
                    "field in this plan; the rule still compares the two values")


def _validate_list_migrations(plan: MigrationPlan, known: set[str]) -> None:
    policies: dict[str, ListMigration] = {}
    for entry in plan.list_migrations:
        if entry.path in policies:
            raise PlanError(f"duplicate list_migrations entry for {entry.path!r}")
        policies[entry.path] = entry
        if entry.key is not None:
            if not entry.key.isidentifier():
                raise PlanError(
                    f"list {entry.path!r}: key {entry.key!r} must be one item "
                    "box name, e.g. id")
            key_path = f"{entry.path}[].{entry.key}"
            if known and key_path not in known and entry.path in known:
                raise PlanError(
                    f"list {entry.path!r}: key box {key_path!r} is not on the form")
        if entry.added_items not in ("abstain", "extract_all"):
            raise PlanError(
                f"list {entry.path!r}: added_items must be abstain or extract_all")
        if entry.removed_item_keys:
            if not entry.removed_items_acknowledged:
                raise PlanError(
                    f"list {entry.path!r}: removing items "
                    f"{entry.removed_item_keys!r} is destructive; set "
                    "removed_items_acknowledged: true to approve it")
            if not entry.key:
                raise PlanError(
                    f"list {entry.path!r}: removed_item_keys needs a declared key")
            markers = [repr(k) for k in entry.removed_item_keys]
            if len(set(markers)) != len(markers):
                raise PlanError(f"list {entry.path!r}: duplicate removed_item_keys")
    # Item-level extraction is matched by key, so it needs a declared key.
    # In-place copy rules may run by position and do not.
    for op in plan.operations:
        is_extract = op.action == "semantic_extract" or (
            op.action == "ambiguous"
            and (op.human_decision or {}).get("resolution") == "semantic_extract")
        for path in [*op.source_paths, *op.target_paths]:
            if not is_template_path(path):
                continue
            for prefix in list_prefixes(path):
                policy = policies.get(prefix)
                if is_extract and (policy is None or not policy.key):
                    raise PlanError(
                        f"operation {op.change_id!r} fills {path!r} inside a list; "
                        f"declare list_migrations for {prefix!r} with the item "
                        "key box, e.g. key: id, so answers match items by key")
                if policy is not None and policy.key:
                    key_path = f"{prefix}[].{policy.key}"
                    if path == key_path and op.action in ("semantic_extract", "drop"):
                        raise PlanError(
                            f"operation {op.change_id!r} would change the item "
                            f"key {key_path!r}; the key box is the item identity "
                            "and must stay locked")


def validate_plan(
    plan: MigrationPlan,
    *,
    source_fingerprint: str | None = None,
    target_fingerprint: str | None = None,
    target_field_paths: set[str] | None = None,
    require_approved: bool = True,
) -> list[str]:
    """Return warnings; raise PlanError on anything that blocks execution.

    ``target_field_paths`` (template paths from the v2 snapshot) makes
    cross-check and list-key field validation authoritative; without
    it, fields named in the plan operations are the known set.
    """
    warnings: list[str] = []
    if source_fingerprint and plan.source_schema_fingerprint != source_fingerprint:
        raise PlanError("plan source schema fingerprint does not match the loaded v1 schema")
    if target_fingerprint and plan.target_schema_fingerprint != target_fingerprint:
        raise PlanError("plan target schema fingerprint does not match the loaded v2 schema")
    seen: set[str] = set()
    for op in plan.operations:
        if op.change_id in seen:
            raise PlanError(f"duplicate change_id {op.change_id!r}")
        seen.add(op.change_id)
        if op.action == "unsupported" or op.classification == "unsupported":
            raise PlanError(f"operation {op.change_id!r} is unsupported and blocks execution")
        if op.action == "ambiguous":
            decision = op.human_decision or {}
            if decision.get("resolution") not in ("abstain", "semantic_extract", "transform", "drop"):
                raise PlanError(
                    f"operation {op.change_id!r} is ambiguous; record human_decision.resolution "
                    "(abstain|semantic_extract|transform|drop) before approval"
                )
        if op.classification == "removed_destructive" or op.action == "drop":
            ack = op.destructive_acknowledged or bool(op.parameters.get("acknowledged"))
            if not ack:
                raise PlanError(f"destructive operation {op.change_id!r} is not acknowledged")
        if op.transform_name:
            get_transform(op.transform_name, op.transform_version, op.parameters)
        if op.locked and not op.locked_lineage and op.source_paths and op.target_paths:
            warnings.append(f"{op.change_id}: locked without explicit lineage; same-path comparison assumed")
    known = _known_fields(plan, target_field_paths)
    _validate_cross_checks(plan, known, warnings)
    _validate_list_migrations(plan, known)
    if require_approved:
        if not plan.approved or not plan.approved_by:
            raise PlanError("plan is not approved; review it and approve explicitly")
        if plan.approval_fingerprint != plan.content_fingerprint():
            raise PlanError(
                "approval fingerprint mismatch: plan content changed after approval; re-review and re-approve"
            )
    return warnings
