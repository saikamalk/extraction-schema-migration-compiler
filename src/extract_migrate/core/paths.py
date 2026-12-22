"""Field paths: read, write, and delete one box in a record.

Purpose: a path like 'company.name' means the name box inside the company box. These helpers follow such paths safely.

List paths come in two forms:

- Template path ``items[].discount``: the ``discount`` box of *every*
  item in the ``items`` list. Used in schemas, diffs, and plans.
- Concrete path ``items[id=a].discount``: the ``discount`` box of the
  one item whose ``id`` is ``a``. Used for extraction requests and
  provenance, so answers are matched to items by key, never by position.
  ``items[0].discount`` (by position) is also understood for in-place
  copy rules, where order cannot change.

What it does NOT do: it does not know about schemas, plans, or migration rules.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

MISSING = object()

_SEGMENT_RE = re.compile(r"^([^\[\].]+)(?:\[(.*)\])?$", re.DOTALL)
_SIMPLE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def parse_path(path: str) -> list[tuple[str, str | None]]:
    """Split a path into (name, selector) segments.

    Selector is None for a plain box, "" for a template ``[]`` step,
    ``"id=a"`` for a key selector, or ``"0"`` for a position selector.
    """
    segments: list[tuple[str, str | None]] = []
    for part in path.split("."):
        match = _SEGMENT_RE.match(part)
        if not match:
            raise ValueError(f"invalid field path segment {part!r} in {path!r}")
        segments.append((match.group(1), match.group(2)))
    return segments


def format_selector(key_field: str, value: Any) -> str:
    """Render one concrete selector, e.g. ``id=a`` or ``id="a b"``."""
    if isinstance(value, str) and _SIMPLE_KEY_RE.match(value):
        return f"{key_field}={value}"
    return f"{key_field}={json.dumps(value, ensure_ascii=False, sort_keys=True)}"


def parse_selector(selector: str) -> tuple[str | None, Any]:
    """Parse ``id=a`` -> ("id", "a"); ``0`` -> (None, 0) for position."""
    if "=" not in selector:
        return None, int(selector)
    key_field, _, raw = selector.partition("=")
    try:
        return key_field, json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return key_field, raw


def is_template_path(path: str) -> bool:
    return "[]" in path


def template_path(path: str) -> str:
    """Concrete path -> template path: items[id=a].x -> items[].x."""
    return re.sub(r"\[[^\]]*\]", "[]", path)


def list_prefixes(path: str) -> list[str]:
    """Template list paths inside a path, outermost first.

    ``items[].lines[].sku`` -> ``["items", "items[].lines"]``.
    """
    prefixes: list[str] = []
    built: list[str] = []
    for name, selector in parse_path(path):
        if selector is not None:
            prefixes.append(".".join([*built, name]))
            built.append(f"{name}[]")
        else:
            built.append(name)
    return prefixes


def apply_selectors(template: str, concrete: str) -> str:
    """Put the selectors of a concrete path into a template path.

    ``apply_selectors("line_items[].new", "items[id=a].old")`` gives
    ``"line_items[id=a].new"``. Used for renames inside list items.
    """
    selectors = [sel for _, sel in parse_path(concrete) if sel is not None]
    out: list[str] = []
    used = 0
    for name, selector in parse_path(template):
        if selector is None:
            out.append(name)
        elif selector == "" and used < len(selectors):
            out.append(f"{name}[{selectors[used]}]")
            used += 1
        else:
            out.append(f"{name}[{selector}]")
    return ".".join(out)


def _find_item(items: Any, selector: str) -> Any:
    if not isinstance(items, list) or selector == "":
        return MISSING
    key_field, wanted = parse_selector(selector)
    if key_field is None:
        index = wanted
        return items[index] if -len(items) <= index < len(items) else MISSING
    for item in items:
        if isinstance(item, dict) and key_field in item:
            # Canonical comparison so 1 and "1" never match each other.
            if json.dumps(item[key_field], sort_keys=True) == json.dumps(wanted, sort_keys=True):
                return item
    return MISSING


def get_path(data: Any, path: str, default=MISSING):
    cur = data
    for name, selector in parse_path(path):
        if not isinstance(cur, dict) or name not in cur:
            return default
        cur = cur[name]
        if selector is not None:
            cur = _find_item(cur, selector)
            if cur is MISSING:
                return default
    return cur


def set_path(data: dict, path: str, value: Any) -> None:
    segments = parse_path(path)
    cur: Any = data
    for name, selector in segments[:-1]:
        if not isinstance(cur, dict):
            raise ValueError(f"cannot set {path!r}: parent is not an object")
        nxt = cur.get(name)
        if selector is not None:
            item = _find_item(nxt, selector)
            if item is MISSING or not isinstance(item, dict):
                raise ValueError(f"cannot set {path!r}: list item {name}[{selector}] not found")
            cur = item
        else:
            if not isinstance(nxt, dict):
                nxt = {}
                cur[name] = nxt
            cur = nxt
    name, selector = segments[-1]
    if selector is None:
        if not isinstance(cur, dict):
            raise ValueError(f"cannot set {path!r}: parent is not an object")
        cur[name] = value
        return
    if selector == "":
        # Discovery path (added list items): set the whole list.
        if not isinstance(cur, dict):
            raise ValueError(f"cannot set {path!r}: parent is not an object")
        cur[name] = value
        return
    item = _find_item(cur.get(name) if isinstance(cur, dict) else None, selector)
    if item is MISSING:
        raise ValueError(f"cannot set {path!r}: list item {name}[{selector}] not found")
    items = cur[name]
    for index, existing in enumerate(items):
        if existing is item:
            items[index] = value
            return


def delete_path(data: dict, path: str) -> Any:
    segments = parse_path(path)
    cur: Any = data
    for name, selector in segments[:-1]:
        if not isinstance(cur, dict) or name not in cur:
            return MISSING
        cur = cur[name]
        if selector is not None:
            cur = _find_item(cur, selector)
            if cur is MISSING:
                return MISSING
    name, selector = segments[-1]
    if not isinstance(cur, dict) or name not in cur:
        return MISSING
    if selector is None or selector == "":
        return cur.pop(name, MISSING)
    items = cur[name]
    item = _find_item(items, selector)
    if item is MISSING or not isinstance(items, list):
        return MISSING
    items.remove(item)
    return item


def expand_template_path(
    data: Any,
    template: str,
    key_for_list: Callable[[str], str | None] | None = None,
) -> list[str]:
    """Expand a template path over one record into concrete paths.

    ``key_for_list`` receives each template list path (e.g. ``items``)
    and returns its key field name, or None to select items by position.
    A leaf box that is missing inside an existing item still expands
    (that is the box to fill). A missing parent list expands to nothing,
    except a final discovery step ``items[]``, which always expands so
    added items can be requested even when the list does not exist yet.

    Raises ValueError on a missing, blank, or duplicate item key.
    """
    segments = parse_path(template)
    results: list[str] = []

    def walk(cur: Any, index: int, built: list[str], template_built: list[str]) -> None:
        name, selector = segments[index]
        last = index == len(segments) - 1
        if not isinstance(cur, dict):
            return
        if selector is None:
            if last:
                results.append(".".join([*built, name]))
            elif name in cur and isinstance(cur[name], dict):
                walk(cur[name], index + 1, [*built, name], [*template_built, name])
            return
        list_template = ".".join([*template_built, name])
        items = cur.get(name)
        if selector != "":
            item = _find_item(items, selector)
            if item is MISSING:
                return
            if last:
                results.append(".".join([*built, f"{name}[{selector}]"]))
            elif isinstance(item, dict):
                walk(item, index + 1, [*built, f"{name}[{selector}]"],
                     [*template_built, f"{name}[]"])
            return
        if last:
            # Discovery path: added items for this list.
            results.append(".".join([*built, f"{name}[]"]))
            return
        if items is None:
            return
        if not isinstance(items, list):
            raise ValueError(f"{list_template}: expected a list of items")
        key_field = key_for_list(list_template) if key_for_list else None
        seen: set[str] = set()
        for position, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError(f"{list_template}: every item must be an object")
            if key_field:
                if key_field not in item or item[key_field] is None or item[key_field] == "":
                    raise ValueError(
                        f"{list_template}: item at position {position} has no "
                        f"usable key {key_field!r}; items are matched by key")
                marker = json.dumps(item[key_field], sort_keys=True)
                if marker in seen:
                    raise ValueError(
                        f"{list_template}: duplicate item key "
                        f"{key_field}={item[key_field]!r}; keys must be unique")
                seen.add(marker)
                concrete = f"{name}[{format_selector(key_field, item[key_field])}]"
            else:
                concrete = f"{name}[{position}]"
            walk(item, index + 1, [*built, concrete], [*template_built, f"{name}[]"])

    walk(data, 0, [], [])
    return results
