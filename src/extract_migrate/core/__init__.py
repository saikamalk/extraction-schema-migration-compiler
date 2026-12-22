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
from .paths import (
    MISSING,
    apply_selectors,
    delete_path,
    expand_template_path,
    format_selector,
    get_path,
    is_template_path,
    list_prefixes,
    parse_path,
    parse_selector,
    set_path,
    template_path,
)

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
    "apply_selectors",
    "canonical_bytes",
    "canonical_json",
    "delete_path",
    "expand_template_path",
    "format_selector",
    "get_path",
    "is_template_path",
    "list_prefixes",
    "parse_path",
    "parse_selector",
    "set_path",
    "template_path",
    "sha256_hex",
    "values_equal",
]
