"""Simple copy rules (deterministic transforms).

Purpose: small named rules that need no AI, for example copy a renamed box, change 5 to 5.0, or map an old label to a new label. Plans can only use these named rules, never free code.

What it does NOT do: it does not call an AI model and does not decide which rule to use; the approved plan decides.
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from ..core.errors import PlanError
from ..core.paths import MISSING, delete_path, get_path, set_path


class TransformError(ValueError):
    pass


class RenameParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_overwrite: bool = False


class EnumMapParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mapping: dict[str, Any]
    on_unknown: str = Field(default="fail", pattern="^(fail|keep)$")


class ConstantParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: Any = None
    only_if_missing: bool = True


class DropParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    acknowledged: bool = False


class NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class Transform:
    name: str
    version: str
    params_model: type[BaseModel]
    func: Callable[[dict, list[str], list[str], BaseModel], None]
    deterministic: bool = True
    reversible: bool = False


def _rename(data: dict, sources: list[str], targets: list[str], params: RenameParams) -> None:
    if len(sources) != 1 or len(targets) != 1:
        raise TransformError("rename/move requires exactly one source and one target")
    value = get_path(data, sources[0])
    if value is MISSING:
        return
    existing = get_path(data, targets[0])
    if existing is not MISSING and sources[0] != targets[0] and not params.allow_overwrite:
        raise TransformError(f"target {targets[0]!r} already populated; refusing collision")
    set_path(data, targets[0], copy.deepcopy(value))
    if sources[0] != targets[0]:
        delete_path(data, sources[0])


def _int_to_float(data: dict, sources: list[str], targets: list[str], params: NoParams) -> None:
    path = targets[0] if targets else sources[0]
    value = get_path(data, sources[0] if sources else path)
    if value is MISSING or value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise TransformError(f"{path}: expected int for lossless widening, got {type(value).__name__}")
    converted = float(value)
    if not math.isfinite(converted) or int(converted) != value:
        raise TransformError(f"{path}: int value cannot widen losslessly to float")
    set_path(data, path, converted)


def _enum_map(data: dict, sources: list[str], targets: list[str], params: EnumMapParams) -> None:
    path = targets[0] if targets else sources[0]
    value = get_path(data, sources[0] if sources else path)
    if value is MISSING or value is None:
        return
    key = str(value)
    if key in params.mapping:
        set_path(data, path, copy.deepcopy(params.mapping[key]))
    elif params.on_unknown == "fail":
        raise TransformError(f"{path}: unmapped enum value {value!r}")


def _copy_constant(data: dict, sources: list[str], targets: list[str], params: ConstantParams) -> None:
    if not targets:
        raise TransformError("copy_constant requires a target path")
    existing = get_path(data, targets[0])
    if params.only_if_missing and existing is not MISSING and existing is not None:
        return
    set_path(data, targets[0], copy.deepcopy(params.value))


def _drop(data: dict, sources: list[str], targets: list[str], params: DropParams) -> None:
    if not params.acknowledged:
        raise TransformError("drop_path requires acknowledged=true")
    for path in sources or targets:
        delete_path(data, path)


REGISTRY: dict[str, Transform] = {
    t.name: t
    for t in [
        Transform("rename_copy", "1", RenameParams, _rename, reversible=True),
        Transform("move_path", "1", RenameParams, _rename, reversible=True),
        Transform("cast_int_to_float", "1", NoParams, _int_to_float),
        Transform("enum_map", "1", EnumMapParams, _enum_map),
        Transform("copy_constant", "1", ConstantParams, _copy_constant),
        Transform("drop_path", "1", DropParams, _drop),
    ]
}


def get_transform(name: str, version: str | None, parameters: dict[str, Any]) -> tuple[Transform, BaseModel]:
    transform = REGISTRY.get(name)
    if transform is None:
        raise PlanError(f"unknown transform {name!r}; YAML may only name registered transforms")
    if version is not None and str(version) != transform.version:
        raise PlanError(f"transform {name!r} version {version!r} != registered {transform.version!r}")
    if not transform.deterministic:
        raise PlanError(f"transform {name!r} is not deterministic")
    try:
        params = transform.params_model.model_validate(parameters or {})
    except Exception as exc:  # noqa: BLE001
        raise PlanError(f"invalid parameters for transform {name!r}: {exc}") from exc
    return transform, params
