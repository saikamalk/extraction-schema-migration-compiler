"""Command line package. The real code lives in cli/app.py."""

from .app import EXIT_CODES, build_parser, main

__all__ = ["EXIT_CODES", "build_parser", "main"]
