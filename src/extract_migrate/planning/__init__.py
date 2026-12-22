"""Plans: the human-approved list of changes, plus simple copy rules.

Simple words: nothing runs until a human approves the exact plan.
If the plan is edited after approval, approval stops being valid.
"""

from .cross_checks import CrossCheck, evaluate_cross_check
from .plan import (
    Action,
    Classification,
    EvidencePolicy,
    FieldMigration,
    ListMigration,
    LockedLineage,
    MigrationPlan,
    PlanLimits,
    dump_plan,
    load_plan,
    plan_from_diff,
    validate_plan,
)
from .transforms import REGISTRY, Transform, TransformError, get_transform

__all__ = [
    "REGISTRY",
    "Action",
    "Classification",
    "CrossCheck",
    "EvidencePolicy",
    "FieldMigration",
    "ListMigration",
    "LockedLineage",
    "MigrationPlan",
    "PlanLimits",
    "Transform",
    "TransformError",
    "dump_plan",
    "evaluate_cross_check",
    "get_transform",
    "load_plan",
    "plan_from_diff",
    "validate_plan",
]
