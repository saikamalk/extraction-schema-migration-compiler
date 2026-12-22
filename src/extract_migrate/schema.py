from __future__ import annotations

import difflib
import enum
import importlib
import types
import typing
from dataclasses import asdict, dataclass, field
from typing import Any

from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from .canonical import sha256_hex
from .errors import SchemaLoadError, UnsupportedSchemaError


def load_model(spec: str) -> type[BaseModel]:
    """Load ``module:Model``. Importing executes trusted local code; callers must warn."""
    if ":" not in spec:
        raise SchemaLoadError(f"schema must be module:Model, got {spec!r}")
    module_name, attr = spec.rsplit(":", 1)
    try:
        obj: Any = importlib.import_module(module_name)
        for part in attr.split("."):
            obj = getattr(obj, part)
    except Exception as exc:  # noqa: BLE001 - surfaced as a CLI input error
        raise SchemaLoadError(f"cannot load schema {spec!r}: {exc}") from exc
    if not (isinstance(obj, type) and issubclass(obj, BaseModel)):
        raise SchemaLoadError(f"{spec!r} is not a Pydantic BaseModel subclass")
    return obj


def _is_union(ann: Any) -> bool:
    return typing.get_origin(ann) is typing.Union or isinstance(ann, types.UnionType)


def _unwrap_optional(ann: Any) -> tuple[Any, bool]:
    if _is_union(ann):
        args = [a for a in typing.get_args(ann) if a is not type(None)]
        nullable = len(args) != len(typing.get_args(ann))
        if len(args) == 1:
            return args[0], nullable
        return ann, nullable
    return ann, False


def annotation_descriptor(ann: Any) -> str:
    ann, nullable = _unwrap_optional(ann)
    origin = typing.get_origin(ann)
    if origin is typing.Literal:
        vals = ",".join(repr(v) for v in typing.get_args(ann))
        base = f"Literal[{vals}]"
    elif origin in (list, set, frozenset):
        args = typing.get_args(ann)
        inner = annotation_descriptor(args[0]) if args else "Any"
        base = f"{origin.__name__}[{inner}]"
    elif origin is dict:
        args = typing.get_args(ann)
        base = "dict[" + ",".join(annotation_descriptor(a) for a in args) + "]" if args else "dict"
    elif isinstance(ann, type) and issubclass(ann, enum.Enum):
        base = f"Enum:{ann.__name__}({','.join(repr(m.value) for m in ann)})"
    elif isinstance(ann, type):
        base = ann.__name__
    else:
        base = str(ann).replace("typing.", "")
    return base + ("|None" if nullable else "")


def _enum_values(ann: Any) -> list[Any] | None:
    ann, _ = _unwrap_optional(ann)
    if typing.get_origin(ann) is typing.Literal:
        return list(typing.get_args(ann))
    if isinstance(ann, type) and issubclass(ann, enum.Enum):
        return [m.value for m in ann]
    return None


def _nested_model(ann: Any) -> type[BaseModel] | None:
    ann, _ = _unwrap_optional(ann)
    if isinstance(ann, type) and issubclass(ann, BaseModel):
        return ann
    return None


def _constraints(info: FieldInfo) -> list[str]:
    out = []
    for meta in info.metadata or []:
        out.append(repr(meta))
    for attr in ("pattern", "strict"):
        val = getattr(info, attr, None)
        if val not in (None, False):
            out.append(f"{attr}={val!r}")
    return sorted(out)


@dataclass
class FieldSchema:
    path: str
    annotation: str
    required: bool
    nullable: bool
    has_default: bool
    default: Any = None
    default_factory: bool = False
    alias: str | None = None
    validation_alias: str | None = None
    serialization_alias: str | None = None
    description: str | None = None
    enum_values: list[Any] | None = None
    constraints: list[str] = field(default_factory=list)
    nested_model: str | None = None
    container: str | None = None
    unsupported_reason: str | None = None


@dataclass
class SchemaSnapshot:
    schema_version: str
    model_name: str
    module: str
    fields: list[FieldSchema]
    fingerprint: str = ""

    def field_map(self) -> dict[str, FieldSchema]:
        return {f.path: f for f in self.fields}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def snapshot_model(model: type[BaseModel], schema_version: str = "") -> SchemaSnapshot:
    fields: list[FieldSchema] = []

    def walk(cls: type[BaseModel], prefix: str, seen: tuple[type, ...]) -> None:
        for name, info in cls.model_fields.items():
            path = f"{prefix}.{name}" if prefix else name
            ann = info.annotation
            _, nullable = _unwrap_optional(ann)
            nested = _nested_model(ann)
            origin = typing.get_origin(_unwrap_optional(ann)[0])
            container = origin.__name__ if origin in (list, set, frozenset, dict) else None
            unsupported = None
            if _is_union(ann) and len([a for a in typing.get_args(ann) if a is not type(None)]) > 1:
                unsupported = "multi-branch union requires human review"
            if container in ("set", "frozenset"):
                unsupported = "set ordering/deduplication is not migrated implicitly"
            has_default = info.default is not PydanticUndefined
            default = info.default if has_default else None
            try:
                import json

                json.dumps(default)
            except (TypeError, ValueError):
                default = repr(default)
            fields.append(
                FieldSchema(
                    path=path,
                    annotation=annotation_descriptor(ann),
                    required=info.is_required(),
                    nullable=nullable,
                    has_default=has_default,
                    default=default,
                    default_factory=info.default_factory is not None,
                    alias=info.alias,
                    validation_alias=str(info.validation_alias) if info.validation_alias else None,
                    serialization_alias=info.serialization_alias,
                    description=info.description,
                    enum_values=_enum_values(ann),
                    constraints=_constraints(info),
                    nested_model=nested.__name__ if nested else None,
                    container=container,
                    unsupported_reason=unsupported,
                )
            )
            if nested is not None:
                if nested in seen:
                    fields[-1].unsupported_reason = "recursive nested model"
                else:
                    walk(nested, path, seen + (nested,))

    walk(model, "", (model,))
    snap = SchemaSnapshot(
        schema_version=schema_version or model.__name__,
        model_name=model.__name__,
        module=model.__module__,
        fields=fields,
    )
    payload = {"model_name": snap.model_name, "fields": [asdict(f) for f in fields]}
    snap.fingerprint = sha256_hex(payload)
    return snap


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


def _base_annotation(desc: str) -> str:
    return desc.removesuffix("|None")


def _classify_same_path(old: FieldSchema, new: FieldSchema) -> SchemaChange | None:
    cid = f"change-{new.path.replace('.', '-')}"
    common = dict(change_id=cid, old_path=old.path, new_path=new.path,
                  before=asdict(old), after=asdict(new))
    if new.unsupported_reason or old.unsupported_reason:
        return SchemaChange(change_kind="unsupported", classification="unsupported",
                            confidence=0.0, rationale=new.unsupported_reason or old.unsupported_reason or "", **common)
    old_base, new_base = _base_annotation(old.annotation), _base_annotation(new.annotation)
    if old.nested_model and new.nested_model:
        return SchemaChange(change_kind="nested_container", classification="unchanged_locked",
                            confidence=0.95, rationale="nested container; leaf fields are classified separately", **common)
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
            change_id=f"remove-{f.path.replace('.', '-')}", change_kind="removed",
            classification="removed_destructive", old_path=f.path, before=asdict(f),
            confidence=1.0, destructive=True,
            rationale="field removed; explicit drop acknowledgement required",
            rename_suggestions=suggestions.get(f.path, []),
        ))
    for f in sorted(added, key=lambda x: x.path):
        if f.unsupported_reason:
            cls, conf, why = "unsupported", 0.0, f.unsupported_reason
        elif f.has_default and not f.default_factory and f.required:
            cls, conf, why = "default_backfill", 0.95, "added required field with literal default"
        elif f.nested_model:
            cls, conf, why = "semantic_reextract", 0.7, "added nested model; leaf fields are classified separately"
        else:
            cls, conf, why = "semantic_reextract", 0.85, "added field must be extracted from retained source evidence or abstain"
        changes.append(SchemaChange(
            change_id=f"add-{f.path.replace('.', '-')}", change_kind="added",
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


def field_info_at_path(model: type[BaseModel], path: str) -> FieldInfo:
    cls: Any = model
    info: FieldInfo | None = None
    for part in path.split("."):
        if not (isinstance(cls, type) and issubclass(cls, BaseModel)) or part not in cls.model_fields:
            raise UnsupportedSchemaError(f"field path {path!r} not found on {model.__name__}")
        info = cls.model_fields[part]
        cls = _nested_model(info.annotation)
    assert info is not None
    return info
