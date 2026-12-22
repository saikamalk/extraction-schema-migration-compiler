"""Cross-field checks: do two boxes agree with each other?

Purpose: a plan may declare checks like "the new risk_tier must agree
with the locked score". Plans can only name rules from the fixed
registry below, with plain data parameters. They can never run free
code, exactly like copy rules (transforms).

Rules (``fields`` order matters):

- ``equals_locked``: fields [new, locked]. The new value must equal
  the locked value. A blank new value (left blank for no proof) passes.
- ``not_equals_locked``: fields [new, locked]. The new value must not
  equal the locked value. A blank new value passes.
- ``implies_blank``: fields [trigger, must_be_blank], params
  ``{equals: X}``. If the trigger equals X, the other box must be blank.
- ``range_consistent``: fields [category, number], params
  ``{ranges: {high: {lt: 50}, low: {gte: 80}}}``. The category must
  fit the declared numeric range for that category. Bounds are
  ``gt``/``gte``/``lt``/``lte``; declare the ones you need. A blank
  category or blank number passes; an undeclared category fails.
- ``consistent_with``: fields [a, b], params
  ``{allowed: [[a1, b1], [a2, b2]]}``. The pair must be in the list.
  A blank on either side passes.

"Blank" means missing, null, empty text, or an empty list.
Severity ``error`` sends the record to the dead-letter file.
Severity ``warning`` lets the record pass and leaves a provenance
note that is counted in the run report.

What it does NOT do: it does not change values. It only judges.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..core.canonical import values_equal
from ..core.errors import PlanError
from ..core.paths import MISSING


class CrossCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    rule: str
    fields: list[str]
    params: dict[str, Any] = Field(default_factory=dict)
    severity: Literal["error", "warning"] = "error"
    message: str = ""


class _NoParams(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ImpliesBlankParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    equals: Any  # required, may legitimately be null


class _RangeBound(BaseModel):
    model_config = ConfigDict(extra="forbid")
    gt: float | None = None
    gte: float | None = None
    lt: float | None = None
    lte: float | None = None

    @model_validator(mode="after")
    def _sane(self) -> "_RangeBound":
        if self.gt is not None and self.gte is not None:
            raise ValueError("declare gt or gte, not both")
        if self.lt is not None and self.lte is not None:
            raise ValueError("declare lt or lte, not both")
        lower = self.gt if self.gt is not None else self.gte
        upper = self.lt if self.lt is not None else self.lte
        if lower is None and upper is None:
            raise ValueError("a range needs at least one bound (gt/gte/lt/lte)")
        if lower is not None and upper is not None:
            if lower > upper:
                raise ValueError(f"range lower bound {lower} is above upper bound {upper}")
            if lower == upper and (self.gt is not None or self.lt is not None):
                raise ValueError("range can never match: equal bounds with an exclusive side")
        return self

    def contains(self, value: float) -> bool:
        if self.gt is not None and not value > self.gt:
            return False
        if self.gte is not None and not value >= self.gte:
            return False
        if self.lt is not None and not value < self.lt:
            return False
        if self.lte is not None and not value <= self.lte:
            return False
        return True

    def describe(self) -> str:
        parts = []
        if self.gt is not None:
            parts.append(f"> {self.gt:g}")
        if self.gte is not None:
            parts.append(f">= {self.gte:g}")
        if self.lt is not None:
            parts.append(f"< {self.lt:g}")
        if self.lte is not None:
            parts.append(f"<= {self.lte:g}")
        return " and ".join(parts)


class _RangeParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ranges: dict[str, _RangeBound]

    @field_validator("ranges")
    @classmethod
    def _non_empty(cls, value: dict[str, _RangeBound]) -> dict[str, _RangeBound]:
        if not value:
            raise ValueError("ranges must declare at least one category")
        return value


class _ConsistentParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed: list[list[Any]]

    @field_validator("allowed")
    @classmethod
    def _pairs(cls, value: list[list[Any]]) -> list[list[Any]]:
        if not value:
            raise ValueError("allowed must declare at least one pair")
        for pair in value:
            if len(pair) != 2:
                raise ValueError(f"each allowed entry must be a pair, got {pair!r}")
        return value


def is_blank(value: Any) -> bool:
    return value is MISSING or value is None or value == "" or value == []


def _equal(a: Any, b: Any) -> bool:
    if a is MISSING or b is MISSING:
        return a is b
    return values_equal(a, b)


def _show(value: Any) -> str:
    return "blank" if value is MISSING else repr(value)


# Each rule receives (check, values-by-field, parsed params) and
# returns a failure message, or None when the record passes.
def _equals_locked(check: CrossCheck, values: dict[str, Any], _params: BaseModel) -> str | None:
    new_field, locked_field = check.fields
    if is_blank(values[new_field]):
        return None
    if _equal(values[new_field], values[locked_field]):
        return None
    return (f"{new_field}={_show(values[new_field])} must equal locked "
            f"{locked_field}={_show(values[locked_field])}")


def _not_equals_locked(check: CrossCheck, values: dict[str, Any], _params: BaseModel) -> str | None:
    new_field, locked_field = check.fields
    if is_blank(values[new_field]):
        return None
    if not _equal(values[new_field], values[locked_field]):
        return None
    return (f"{new_field}={_show(values[new_field])} must not equal locked "
            f"{locked_field}={_show(values[locked_field])}")


def _implies_blank(check: CrossCheck, values: dict[str, Any], params: _ImpliesBlankParams) -> str | None:
    trigger, other = check.fields
    if not _equal(values[trigger], params.equals):
        return None
    if is_blank(values[other]):
        return None
    return (f"{trigger}={_show(values[trigger])} means {other} must be blank, "
            f"but it is {_show(values[other])}")


def _range_consistent(check: CrossCheck, values: dict[str, Any], params: _RangeParams) -> str | None:
    category_field, number_field = check.fields
    category, number = values[category_field], values[number_field]
    if is_blank(category) or is_blank(number):
        return None
    bound = params.ranges.get(str(category))
    if bound is None:
        return (f"{category_field}={_show(category)} has no declared range; "
                f"declared categories: {sorted(params.ranges)}")
    if isinstance(number, bool) or not isinstance(number, (int, float)):
        return f"{number_field}={_show(number)} is not a number, so the range cannot be checked"
    if bound.contains(float(number)):
        return None
    return (f"{category_field}={_show(category)} needs {number_field} "
            f"{bound.describe()}, but {number_field}={_show(number)}")


def _consistent_with(check: CrossCheck, values: dict[str, Any], params: _ConsistentParams) -> str | None:
    first, second = check.fields
    if is_blank(values[first]) or is_blank(values[second]):
        return None
    for allowed_first, allowed_second in params.allowed:
        if _equal(values[first], allowed_first) and _equal(values[second], allowed_second):
            return None
    return (f"pair ({first}={_show(values[first])}, {second}={_show(values[second])}) "
            f"is not in the allowed pairs {params.allowed!r}")


@dataclass(frozen=True)
class CrossCheckRule:
    name: str
    params_model: type[BaseModel]
    field_count: int
    func: Callable[[CrossCheck, dict[str, Any], Any], str | None]


REGISTRY: dict[str, CrossCheckRule] = {
    rule.name: rule
    for rule in [
        CrossCheckRule("equals_locked", _NoParams, 2, _equals_locked),
        CrossCheckRule("not_equals_locked", _NoParams, 2, _not_equals_locked),
        CrossCheckRule("implies_blank", _ImpliesBlankParams, 2, _implies_blank),
        CrossCheckRule("range_consistent", _RangeParams, 2, _range_consistent),
        CrossCheckRule("consistent_with", _ConsistentParams, 2, _consistent_with),
    ]
}


def get_cross_check_rule(check: CrossCheck) -> tuple[CrossCheckRule, BaseModel]:
    """Resolve a declared check to its registry rule + parsed params."""
    rule = REGISTRY.get(check.rule)
    if rule is None:
        raise PlanError(
            f"cross-check {check.name!r}: unknown rule {check.rule!r}; "
            f"plans may only name registered rules {sorted(REGISTRY)}")
    if len(check.fields) != rule.field_count:
        raise PlanError(
            f"cross-check {check.name!r}: rule {check.rule!r} needs exactly "
            f"{rule.field_count} fields, got {check.fields!r}")
    if len(set(check.fields)) != len(check.fields):
        raise PlanError(f"cross-check {check.name!r}: fields must be different boxes")
    try:
        params = rule.params_model.model_validate(check.params or {})
    except Exception as exc:  # noqa: BLE001
        raise PlanError(
            f"cross-check {check.name!r}: invalid params for rule "
            f"{check.rule!r}: {exc}") from exc
    return rule, params


def evaluate_cross_check(check: CrossCheck, values: dict[str, Any]) -> str | None:
    """Failure message for one check on one set of values, else None."""
    rule, params = get_cross_check_rule(check)
    return rule.func(check, values, params)
