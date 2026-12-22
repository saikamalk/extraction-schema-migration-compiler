"""FieldLock (formerly Extraction Schema Migration Compiler).

Simple words: when the form design changes, keep correct answers locked,
fill only the new boxes from the original document, and leave a box blank
when there is no proof. Never guess.

This top-level package re-exports the most-used names. The real code
lives in small packages: core, schema, planning, extraction, engine,
verification, demo, and cli. See docs/modules.md for a plain-English map.
"""

from .api import migrate, plan_summary, validate_inputs
from .engine.hooks import MigrationHooks
from .planning.cross_checks import CrossCheck
from .planning.plan import (
    ListMigration,
    MigrationPlan,
    load_plan,
    plan_from_diff,
    validate_plan,
)
from .schema.diff import diff_models
from .schema.snapshot import snapshot_model

__version__ = "1.2.0"
__all__ = [
    "MigrationHooks",
    "CrossCheck",
    "ListMigration",
    "MigrationPlan",
    "__version__",
    "diff_models",
    "load_plan",
    "migrate",
    "plan_summary",
    "validate_inputs",
    "plan_from_diff",
    "snapshot_model",
    "validate_plan",
]
