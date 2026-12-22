"""Migration plan: the human-approved list of changes.

Purpose: hold the plan, save and load it as YAML, check it, and fingerprint it. If anyone edits the plan after approval, the fingerprint changes and approval is no longer valid.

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
from ..schema.diff import SchemaChange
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


class MigrationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_version: str = "1"
    plan_id: str
    source_schema_fingerprint: str
    target_schema_fingerprint: str
    operations: list[FieldMigration]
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
    for raw in diff["changes"]:
        change = SchemaChange(**raw)
        operations.append(_operation_for(change))
    return MigrationPlan(
        plan_id=plan_id,
        source_schema_fingerprint=diff["source"]["fingerprint"],
        target_schema_fingerprint=diff["target"]["fingerprint"],
        operations=operations,
        notes="Generated plan. Review every operation, resolve ambiguous/destructive items, then approve explicitly.",
    )


def _operation_for(change: SchemaChange) -> FieldMigration:
    base = dict(change_id=change.change_id, classification=change.classification,
                rationale=change.rationale)
    src = [change.old_path] if change.old_path else []
    tgt = [change.new_path] if change.new_path else []
    if change.classification == "unchanged_locked":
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
                                  rationale=change.rationale + " (parent container)", **base)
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


def validate_plan(
    plan: MigrationPlan,
    *,
    source_fingerprint: str | None = None,
    target_fingerprint: str | None = None,
    require_approved: bool = True,
) -> list[str]:
    """Return warnings; raise PlanError on anything that blocks execution."""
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
    if require_approved:
        if not plan.approved or not plan.approved_by:
            raise PlanError("plan is not approved; review it and approve explicitly")
        if plan.approval_fingerprint != plan.content_fingerprint():
            raise PlanError(
                "approval fingerprint mismatch: plan content changed after approval; re-review and re-approve"
            )
    return warnings
