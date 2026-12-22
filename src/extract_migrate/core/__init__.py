"""Core helpers shared by every other package.

Simple words: stable value text and hashes, field-path reading and writing,
and the error types. This package depends on nothing else in the project.
"""

from .canonical import canonical_bytes, canonical_json, sha256_hex, values_equal
from .errors import (
    ExtractMigrateError,
    GuardrailError,
    InputError,
    OutputIntegrityError,
    PlanError,
    SchemaLoadError,
    UnsupportedSchemaError,
    VerificationError,
)
from .paths import MISSING, delete_path, get_path, set_path

__all__ = [
    "MISSING",
    "ExtractMigrateError",
    "GuardrailError",
    "InputError",
    "OutputIntegrityError",
    "PlanError",
    "SchemaLoadError",
    "UnsupportedSchemaError",
    "VerificationError",
    "canonical_bytes",
    "canonical_json",
    "delete_path",
    "get_path",
    "set_path",
    "sha256_hex",
    "values_equal",
]
