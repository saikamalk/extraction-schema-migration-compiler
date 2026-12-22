"""Old import path, kept working. New code should import from
``extract_migrate.core.errors`` instead. This file only re-exports names;
the real code lives in the new package.
"""

from .core.errors import ExtractMigrateError, GuardrailError, InputError, OutputIntegrityError, PlanError, SchemaLoadError, UnsupportedSchemaError, VerificationError

__all__ = ['ExtractMigrateError', 'GuardrailError', 'InputError', 'OutputIntegrityError', 'PlanError', 'SchemaLoadError', 'UnsupportedSchemaError', 'VerificationError']
