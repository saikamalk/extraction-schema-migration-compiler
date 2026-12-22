"""Load a form design (schema) from Python code.

Purpose: turn text like 'my_module:MyModel' into the real Pydantic model class.

What it does NOT do: it does not compare forms or change records. Warning: loading runs trusted local code, so only load code you trust.
"""
from __future__ import annotations

import importlib
from typing import Any

from pydantic import BaseModel

from ..core.errors import SchemaLoadError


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
