"""Date boxes: one exact format, no guessing.

Purpose: spot fields that hold a calendar date (by type, name, or
description), tell the extractor to answer in ISO format
(YYYY-MM-DD), and rewrite clear date answers like "Jan. 15, 2018"
into that format before validation.

What it does NOT do: it never guesses an ambiguous date. A value
like "01/02/2018" could be 1 February or January 2, so it is left
exactly as returned and validation judges it honestly.
"""
from __future__ import annotations

import datetime
import re
import types
import typing
from typing import Any, Union, get_args, get_origin

ISO_DATE_HINT = (
    "ISO date exactly as YYYY-MM-DD (for example 2018-01-15); "
    "convert any date format in the document to this format"
)

_DATE_NAME_TOKENS = {
    "date", "dates", "since", "until", "dob", "birthdate", "birthday",
    "deadline", "expiry", "expiration", "expires",
}
_DATE_WORDS = re.compile(
    r"\b(date|dates|day of birth|date of birth|deadline|expiry|expiration)\b",
    re.IGNORECASE,
)


def _unwrap(annotation: Any) -> Any:
    """Strip Optional/Annotated wrappers down to the core type."""
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType) or str(origin) == "typing.Annotated":
        args = [a for a in get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return _unwrap(args[0])
    return annotation


def is_date_like(path: str, annotation: Any = None,
                 description: str | None = None) -> bool:
    """True when a field holds a calendar date, by type, name, or text."""
    core = _unwrap(annotation)
    if isinstance(core, type) and issubclass(core, datetime.date):
        return True
    tokens = set(re.split(r"[^a-z]+", path.lower())) - {""}
    if tokens & _DATE_NAME_TOKENS:
        return True
    return bool(description and _DATE_WORDS.search(description))


# Formats whose meaning is never in doubt: year first, or a named month.
_CLEAR_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d",
    "%d %B %Y", "%d %b %Y", "%d-%B-%Y", "%d-%b-%Y",
    "%B %d, %Y", "%b %d, %Y", "%b. %d, %Y",
    "%B %d %Y", "%b %d %Y", "%b. %d %Y",
)
_ORDINAL = re.compile(r"(\d{1,2})(?:st|nd|rd|th)\b", re.IGNORECASE)
_NUMERIC = re.compile(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})$")
_ISO_DATETIME = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ]\d{2}:\d{2}")


def normalize_date_value(value: Any) -> Any:
    """Rewrite a clear date string as YYYY-MM-DD; leave the rest alone.

    Non-strings, unparseable strings, and ambiguous numeric dates
    (both parts <= 12, e.g. 01/02/2018) are returned unchanged.
    """
    if not isinstance(value, str):
        return value
    text = " ".join(value.strip().split())
    if not text:
        return value
    match = _ISO_DATETIME.match(text)
    if match:
        text = match.group(1)
    text = _ORDINAL.sub(r"\1", text)
    for fmt in _CLEAR_FORMATS:
        try:
            return datetime.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    match = _NUMERIC.match(text)
    if match:
        first, second, year = (int(part) for part in match.groups())
        if first > 12 and second <= 12:
            day, month = first, second
        elif second > 12 and first <= 12:
            month, day = first, second
        else:
            return value  # ambiguous: never guess
        try:
            return datetime.date(year, month, day).isoformat()
        except ValueError:
            return value
    return value
