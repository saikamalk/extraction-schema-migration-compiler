"""Snapshot: a simple list of every box on a form.

Purpose: read a Pydantic model and list each field (box) with its type, default, and rules. The snapshot also gets a fingerprint, a short hash that changes if the form changes.

A list of models, ``items: list[Item]``, is listed as the ``items``
container plus one template path per item box, like ``items[].name``.
The ``[]`` means "every item in the list".

What it does NOT do: it does not compare two forms; that is the diff module. It never changes records.
"""
from __future__ import annotations

import enum
import types
import typing
from dataclasses import asdict, dataclass, field
from typing import Any

from pydantic import BaseModel
from pydantic.fields import FieldInfo
from pydantic_core import PydanticUndefined

from ..core.canonical import sha256_hex
from ..core.errors import UnsupportedSchemaError
from ..core.paths import parse_path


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


UNION_UNSUPPORTED = (
    "multi-branch union (including discriminated unions) is not migrated "
    "yet; it needs a discriminator-aware plan, so a human must review it"
)


def _list_item_model(ann: Any) -> type[BaseModel] | None:
    """Item model of ``list[Item]`` / ``list[Item] | None``, else None."""
    ann, _ = _unwrap_optional(ann)
    if typing.get_origin(ann) is not list:
        return None
    args = typing.get_args(ann)
    if not args:
        return None
    return _nested_model(args[0])


def _list_item_is_union(ann: Any) -> bool:
    ann, _ = _unwrap_optional(ann)
    if typing.get_origin(ann) is not list:
        return False
    args = typing.get_args(ann)
    if not args:
        return False
    item = args[0]
    return _is_union(item) and len(
        [a for a in typing.get_args(item) if a is not type(None)]) > 1


def child_model(info: FieldInfo) -> type[BaseModel] | None:
    """Model to descend into: nested model, or list item model."""
    return _nested_model(info.annotation) or _list_item_model(info.annotation)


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
            item_model = _list_item_model(ann)
            nested = _nested_model(ann) or item_model
            origin = typing.get_origin(_unwrap_optional(ann)[0])
            container = origin.__name__ if origin in (list, set, frozenset, dict) else None
            unsupported = None
            if _is_union(ann) and len([a for a in typing.get_args(ann) if a is not type(None)]) > 1:
                unsupported = UNION_UNSUPPORTED
            if _list_item_is_union(ann):
                unsupported = UNION_UNSUPPORTED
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
            if nested is not None and unsupported is None:
                if nested in seen:
                    fields[-1].unsupported_reason = "recursive nested model"
                else:
                    child_prefix = f"{path}[]" if item_model is not None else path
                    walk(nested, child_prefix, seen + (nested,))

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


def field_info_at_path(model: type[BaseModel], path: str) -> FieldInfo:
    """FieldInfo for a plain, template, or concrete path.

    ``items[].discount`` and ``items[id=a].discount`` both resolve to
    the ``discount`` box on the item model. A final discovery step
    ``items[]`` resolves to the ``items`` list box itself.
    """
    cls: Any = model
    info: FieldInfo | None = None
    for name, _selector in parse_path(path):
        if not (isinstance(cls, type) and issubclass(cls, BaseModel)) or name not in cls.model_fields:
            raise UnsupportedSchemaError(f"field path {path!r} not found on {model.__name__}")
        info = cls.model_fields[name]
        cls = child_model(info)
    assert info is not None
    return info
