"""FieldLock — Lock correct fields. Fill only what's new.

Update AI-extracted records when the form changes, without redoing
everything. Correct old answers stay locked, only new fields are
filled from the original document, and every new answer must cite
proof or stay blank. Never guess.

Formerly Extraction Schema Migration Compiler. The old import name
``extract_migrate`` still works; new code should use ``fieldlock``.

Quick start::

    from fieldlock import migrate

    result = migrate(
        old=RecordV1, new=RecordV2,
        records="records.jsonl", evidence="evidence.jsonl",
        out_dir="fieldlock-out", approved_by="your-name",
        provider="azure", provider_max_calls=200,
    )
"""
from extract_migrate import __version__
from extract_migrate.api import migrate, plan_summary, validate_inputs
from extract_migrate.engine.hooks import MigrationHooks
from extract_migrate.planning.cross_checks import CrossCheck
from extract_migrate.planning.plan import (
    ListMigration,
    MigrationPlan,
    load_plan,
    plan_from_diff,
    validate_plan,
)
from extract_migrate.schema.diff import diff_models
from extract_migrate.schema.snapshot import snapshot_model

__all__ = [
    "MigrationHooks",
    "CrossCheck",
    "ListMigration",
    "MigrationPlan",
    "__version__",
    "diff_models",
    "load_plan",
    "migrate",
    "plan_from_diff",
    "plan_summary",
    "snapshot_model",
    "validate_inputs",
    "validate_plan",
]
