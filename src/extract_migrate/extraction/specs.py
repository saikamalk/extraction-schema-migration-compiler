"""Field specs: tell the extractor the exact shape of each box.

Purpose: build a short human/model-readable spec per field path from the
target Pydantic model: type, allowed values for Literal/enum fields,
whether blank is allowed, and the field description. This stops format
mistakes like returning "earnings call" when the form only accepts
"earnings_call".

What it does NOT do: it does not validate answers (validation.py does)
and it never includes record values, except the item key in a
concrete list path like ``items[id=a].discount``: the extractor must
know which item it is filling, and the key is that item's identity.
"""
from __future__ import annotations

import enum
import types
import typing
from typing import Any, Union, get_args, get_origin

from pydantic import BaseModel

from ..core.paths import parse_path, parse_selector
from ..schema.snapshot import child_model
from .dates import ISO_DATE_HINT, is_date_like


def _describe_annotation(annotation: Any) -> str:
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is typing.Literal:
        allowed = ", ".join(repr(a) for a in args)
        return f"one of exactly: {allowed}"
    if origin in (Union, types.UnionType):
        non_none = [a for a in args if a is not type(None)]
        inner = " or ".join(_describe_annotation(a) for a in non_none)
        if len(non_none) < len(args):
            return f"{inner}, or null if not proven"
        return inner
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        allowed = ", ".join(repr(m.value) for m in annotation)
        return f"one of exactly: {allowed}"
    if origin in (list, set, tuple):
        inner_ann = args[0] if args else None
        if isinstance(inner_ann, type) and issubclass(inner_ann, BaseModel):
            boxes = ", ".join(
                f"{name} ({_describe_annotation(info.annotation)})"
                for name, info in inner_ann.model_fields.items())
            return f"list of complete items, each an object with boxes: {boxes}"
        inner = _describe_annotation(inner_ann) if inner_ann is not None else "value"
        return f"list of {inner}"
    if isinstance(annotation, type):
        return {str: "text", int: "integer", float: "number",
                bool: "true/false"}.get(annotation, annotation.__name__)
    return str(annotation)


def field_specs(model: type[BaseModel], paths: list[str]) -> dict[str, str]:
    """Short spec string per field path on the target model.

    Paths may be plain (``company.name``), template (``items[].discount``),
    concrete (``items[id=a].discount``), or a discovery path for added
    list items (``items[]``).
    """
    specs: dict[str, str] = {}
    for path in paths:
        current: Any = model
        description = None
        annotation: Any = None
        item_context: list[str] = []
        discovery = path.endswith("[]")
        for name, selector in parse_path(path):
            fields = getattr(current, "model_fields", None) or {}
            info = fields.get(name)
            if info is None:
                annotation = None
                break
            annotation = info.annotation
            description = info.description
            if selector not in (None, ""):
                key_field, key_value = parse_selector(selector)
                if key_field is not None:
                    item_context.append(
                        f"the {name} item whose {key_field} is {key_value!r}")
            current = child_model(info)
        if annotation is None:
            specs[path] = "value as proven by evidence, or null if not proven"
            continue
        spec = _describe_annotation(annotation)
        if discovery:
            spec = (f"NEW items only, not items already in the record: {spec}. "
                    "Return an empty list or abstain if the evidence proves "
                    "no new item")
        if item_context:
            spec = f"{spec}. This box belongs to {' inside '.join(item_context)}"
        if is_date_like(path, annotation, description):
            spec = f"{spec}; {ISO_DATE_HINT}"
        if description:
            spec = f"{spec}. {description}"
        specs[path] = spec
    return specs
