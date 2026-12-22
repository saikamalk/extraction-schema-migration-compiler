"""Old import path, kept working. New code should import from
``extract_migrate.verification.checks`` instead. This file only re-exports names;
the real code lives in the new package.
"""

from .verification.checks import verify_outputs

__all__ = ['verify_outputs']
