"""Diff: compare the old form with the new form.

Purpose: list every change and sort it into a safe group: locked (do not touch), simple copy rule, default value, ask AI again, ask a human, removed, or not supported. When unsure, it asks a human. It never guesses.

What it does NOT do: it does not run the migration and does not approve anything. A human still approves the plan.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from pydantic import BaseModel

from .snapshot import FieldSchema, SchemaSnapshot, snapshot_model


@dataclass
class SchemaChange:
    change_id: str
    change_kind: str
    classification: str
    old_path: str | None = None
    new_path: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    confidence: float = 0.5
    rationale: str = ""
    approval_required: bool = True
    destructive: bool = False
    rename_suggestions: list[dict[str, Any]] = field(default_factory=list)
    semantic_warning: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _change_id(prefix: str, path: str) -> str:
    # items[].discount -> add-items-item-discount; plain paths unchanged.
    slug = re.sub(r"[^A-Za-z0-9]+", "-", path.replace("[]", "-item")).strip("-")
    return f"{prefix}-{slug}"


def _base_annotation(desc: str) -> str:
    return desc.removesuffix("|None")


def _classify_same_path(old: FieldSchema, new: FieldSchema) -> SchemaChange | None:
    cid = _change_id("change", new.path)
    common = dict(change_id=cid, old_path=old.path, new_path=new.path,
                  before=asdict(old), after=asdict(new))
    if new.unsupported_reason or old.unsupported_reason:
        return SchemaChange(change_kind="unsupported", classification="unsupported",
                            confidence=0.0, rationale=new.unsupported_reason or old.unsupported_reason or "", **common)
    old_base, new_base = _base_annotation(old.annotation), _base_annotation(new.annotation)
    if old.nested_model and new.nested_model and old.container == new.container:
        kind = "list_container" if new.container == "list" else "nested_container"
        why = ("list of items; item fields are classified separately and "
               "matched by the key declared in the plan"
               if new.container == "list"
               else "nested container; leaf fields are classified separately")
        return SchemaChange(change_kind=kind, classification="unchanged_locked",
                            confidence=0.95, rationale=why, **common)
    if old.container != new.container and (old.nested_model or new.nested_model):
        return SchemaChange(change_kind="type_change", classification="ambiguous_human",
                            confidence=0.5,
                            rationale=f"container changed {old.annotation} -> {new.annotation}; "
                                      "a list of items is not the same shape as one item",
                            **common)
    if old_base != new_base:
        if old_base == "int" and new_base == "float":
            return SchemaChange(change_kind="type_widening", classification="deterministic_transform",
                                confidence=0.9, rationale="int widens losslessly to float for finite values", **common)
        if old.enum_values is not None or new.enum_values is not None:
            if old.enum_values is None and new.enum_values is not None:
                return SchemaChange(change_kind="str_to_enum", classification="ambiguous_human",
                                    confidence=0.65, rationale="deterministic only if every historical value maps exactly; requires explicit enum_map", **common)
            removed = [v for v in (old.enum_values or []) if v not in (new.enum_values or [])]
            if removed:
                return SchemaChange(change_kind="enum_values_removed", classification="ambiguous_human",
                                    confidence=0.55, rationale=f"removed/renamed enum values {removed!r} need an explicit mapping", **common)
            return SchemaChange(change_kind="enum_values_added", classification="unchanged_locked",
                                confidence=0.95, rationale="existing values remain valid", **common)
        return SchemaChange(change_kind="type_change", classification="ambiguous_human",
                            confidence=0.55, rationale=f"type changed {old.annotation} -> {new.annotation}; narrowing/conversion is never assumed lossless", **common)
    if old.required != new.required:
        if new.required:
            if new.has_default and not new.default_factory:
                return SchemaChange(change_kind="optional_to_required", classification="default_backfill",
                                    confidence=0.9, rationale="approved literal default fills missing values", **common)
            return SchemaChange(change_kind="optional_to_required", classification="semantic_reextract",
                                confidence=0.75, rationale="newly required value needs source evidence or an approved default", **common)
        return SchemaChange(change_kind="required_to_optional", classification="unchanged_locked",
                            confidence=0.98, rationale="schema relaxation preserves existing values", **common)
    if old.constraints != new.constraints:
        # A removed constraint is a loosening; anything else is treated conservatively.
        if set(new.constraints) < set(old.constraints):
            return SchemaChange(change_kind="constraint_loosening", classification="unchanged_locked",
                                confidence=0.95, rationale="constraints loosened; values preserved", **common)
        return SchemaChange(change_kind="constraint_tightening", classification="ambiguous_human",
                            confidence=0.75, rationale="historical values may violate tightened constraints; validate, do not coerce silently", **common)
    if old.alias != new.alias or old.serialization_alias != new.serialization_alias:
        return SchemaChange(change_kind="alias_change", classification="deterministic_transform",
                            confidence=0.9, rationale="serialization alias changed; records are normalized to serialization keys", **common)
    if old.description != new.description:
        return SchemaChange(change_kind="description_change", classification="unchanged_locked",
                            confidence=0.6, semantic_warning=True,
                            rationale="description changed with identical shape; reviewer must confirm meaning did not change", **common)
    if old.has_default != new.has_default or old.default != new.default:
        return SchemaChange(change_kind="default_change", classification="unchanged_locked",
                            confidence=0.9, rationale="default change does not rewrite populated historical values", **common)
    return SchemaChange(change_kind="unchanged", classification="unchanged_locked",
                        confidence=0.99, rationale="identical field shape; value is locked", **common)


def _rename_suggestions(removed: list[FieldSchema], added: list[FieldSchema]) -> dict[str, list[dict[str, Any]]]:
    suggestions: dict[str, list[dict[str, Any]]] = {}
    for old in removed:
        cands = []
        for new in added:
            score = difflib.SequenceMatcher(None, old.path.split(".")[-1], new.path.split(".")[-1]).ratio()
            reasons = []
            if old.alias and old.alias == new.path.split(".")[-1]:
                score = max(score, 0.95); reasons.append("old alias equals new field name")
            if old.description and old.description == new.description:
                score = max(score, 0.9); reasons.append("identical description")
            if _base_annotation(old.annotation) == _base_annotation(new.annotation):
                reasons.append("same type")
            if score >= 0.55:
                cands.append({"candidate": new.path, "score": round(score, 3), "reasons": reasons,
                              "note": "suggestion only; a human must declare the mapping"})
        if cands:
            suggestions[old.path] = sorted(cands, key=lambda c: -c["score"])
    return suggestions


def diff_snapshots(old: SchemaSnapshot, new: SchemaSnapshot) -> list[SchemaChange]:
    old_map, new_map = old.field_map(), new.field_map()
    changes: list[SchemaChange] = []
    removed = [old_map[p] for p in old_map if p not in new_map]
    added = [new_map[p] for p in new_map if p not in old_map]
    suggestions = _rename_suggestions(removed, added)
    for path in sorted(set(old_map) & set(new_map)):
        change = _classify_same_path(old_map[path], new_map[path])
        if change:
            changes.append(change)
    for f in sorted(removed, key=lambda x: x.path):
        changes.append(SchemaChange(
            change_id=_change_id("remove", f.path), change_kind="removed",
            classification="removed_destructive", old_path=f.path, before=asdict(f),
            confidence=1.0, destructive=True,
            rationale="field removed; explicit drop acknowledgement required",
            rename_suggestions=suggestions.get(f.path, []),
        ))
    for f in sorted(added, key=lambda x: x.path):
        if f.unsupported_reason:
            cls, conf, why = "unsupported", 0.0, f.unsupported_reason
        elif f.has_default and not f.default_factory and (f.required or f.default is not None):
            # A real literal default (not just blank) is the approved
            # fill value; no AI call is needed for this box.
            cls, conf, why = "default_backfill", 0.95, "added field with literal default"
        elif f.nested_model and f.container == "list":
            cls, conf, why = ("semantic_reextract", 0.7,
                              "added list of items; whole new items are extracted "
                              "only if the plan allows added items")
        elif f.nested_model:
            cls, conf, why = "semantic_reextract", 0.7, "added nested model; leaf fields are classified separately"
        else:
            cls, conf, why = "semantic_reextract", 0.85, "added field must be extracted from retained source evidence or abstain"
        changes.append(SchemaChange(
            change_id=_change_id("add", f.path), change_kind="added",
            classification=cls, new_path=f.path, after=asdict(f),
            confidence=conf, rationale=why,
        ))
    return changes


def diff_models(old: type[BaseModel], new: type[BaseModel]) -> dict[str, Any]:
    old_snap, new_snap = snapshot_model(old), snapshot_model(new)
    changes = diff_snapshots(old_snap, new_snap)
    if any(c.classification == "unsupported" for c in changes):
        # Still return the report; the CLI maps this to exit code 3.
        pass
    return {
        "source": {"model": old_snap.model_name, "fingerprint": old_snap.fingerprint},
        "target": {"model": new_snap.model_name, "fingerprint": new_snap.fingerprint},
        "changes": [c.to_dict() for c in changes],
        "summary": _summarize(changes),
    }


def _summarize(changes: list[SchemaChange]) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in changes:
        out[c.classification] = out.get(c.classification, 0) + 1
    return out
