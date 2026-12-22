"""Example form designs: the made-up demo models, old and new.

Try it:
    extract-migrate diff --v1 extract_migrate.demo:GraphExtractionV1 \
                         --v2 extract_migrate.demo:GraphExtractionV2

The real definitions live in extract_migrate.demo.schemas.
This file only re-exports them, so the example stays short.
"""

from extract_migrate.demo.schemas import GraphExtractionV1, GraphExtractionV2  # noqa: F401
