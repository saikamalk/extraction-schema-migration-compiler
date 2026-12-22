"""Old import path, kept working. New code should import from
``extract_migrate.planning.plan`` instead. This file only re-exports names;
the real code lives in the new package.
"""

from .planning.plan import Action, Classification, EvidencePolicy, FieldMigration, LockedLineage, MigrationPlan, PlanLimits, dump_plan, load_plan, plan_from_diff, validate_plan

__all__ = ['Action', 'Classification', 'EvidencePolicy', 'FieldMigration', 'LockedLineage', 'MigrationPlan', 'PlanLimits', 'dump_plan', 'load_plan', 'plan_from_diff', 'validate_plan']
