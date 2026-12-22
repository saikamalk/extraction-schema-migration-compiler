"""Error types for the whole tool.

Purpose: every failure has a clear type, so the command line can give the right exit code and a simple message.

What it does NOT do: it contains no logic; it only names the kinds of failure.
"""
from __future__ import annotations

class ExtractMigrateError(Exception):
    exit_code = 5
class SchemaLoadError(ExtractMigrateError):
    exit_code = 2
class UnsupportedSchemaError(ExtractMigrateError):
    exit_code = 3
class PlanError(ExtractMigrateError):
    exit_code = 4
class InputError(ExtractMigrateError):
    exit_code = 5
class GuardrailError(ExtractMigrateError):
    exit_code = 5
class OutputIntegrityError(ExtractMigrateError):
    exit_code = 6
class VerificationError(ExtractMigrateError):
    exit_code = 7
