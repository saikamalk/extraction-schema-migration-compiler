"""Old import path, kept working. New code should import from
``extract_migrate.core.canonical`` instead. This file only re-exports names;
the real code lives in the new package.
"""

from .core.canonical import canonical_bytes, canonical_json, sha256_hex, values_equal

__all__ = ['canonical_bytes', 'canonical_json', 'sha256_hex', 'values_equal']
