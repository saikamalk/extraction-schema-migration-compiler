"""Old import path, kept working. New code should import from
``extract_migrate.core.paths`` instead. This file only re-exports names;
the real code lives in the new package.
"""

from .core.paths import MISSING, delete_path, get_path, set_path

__all__ = ['MISSING', 'delete_path', 'get_path', 'set_path']
