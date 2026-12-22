"""Field specs: tell the extractor the exact shape of each box.

Purpose: build a short human/model-readable spec per field path from the
target Pydantic model: type, allowed values for Literal/enum fields,
whether blank is allowed, and the field description. This stops format
mistakes like returning "earnings call" when the form only accepts
"earnings_call".

What it does NOT do: it does not validate answers (validation.py does)
and it never includes record values.
"""
from __future__ import annotations

import enum
import types
import typing
from typing import Any, Union, get_args, get_origin

from pydantic import BaseModel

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
        inner = _describe_annotation(args[0]) if args else "value"
        return f"list of {inner}"
    if isinstance(annotation, type):
        return {str: "text", int: "integer", float: "number",
                bool: "true/false"}.get(annotation, annotation.__name__)
    return str(annotation)


def field_specs(model: type[BaseModel], paths: list[str]) -> dict[str, str]:
    """Short spec string per dotted field path on the target model."""
    specs: dict[str, str] = {}
    for path in paths:
        current: Any = model
        description = None
        annotation: Any = None
        for part in path.split("."):
            fields = getattr(current, "model_fields", None) or {}
            info = fields.get(part)
            if info is None:
                annotation = None
                break
            annotation = info.annotation
            description = info.description
            # Descend into nested models (unwrap Optional).
            inner = [a for a in get_args(annotation) if a is not type(None)]
            candidate = inner[0] if len(inner) == 1 else annotation
            current = candidate
        if annotation is None:
            specs[path] = "value as proven by evidence, or null if not proven"
            continue
        spec = _describe_annotation(annotation)
        if is_date_like(path, annotation, description):
            spec = f"{spec}; {ISO_DATE_HINT}"
        if description:
            spec = f"{spec}. {description}"
        specs[path] = spec
    return specs
