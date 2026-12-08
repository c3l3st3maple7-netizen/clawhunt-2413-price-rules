"""Bounds for untrusted JSON: body size, nesting depth, item counts and value types.

A publish document is about 1 KB, so anything far beyond that is hostile or broken input.
Without a bound, one request could pin a worker (10 MB body), blow the C stack
(10,000-deep arrays inside `json`/`deepcopy`) or hold a huge list in memory. Everything
here is iterative — never recursive on client data — and rejects as early as possible.

`sanitized_copy` is also the copy step for request details: it rebuilds the document from
JSON types only, so an unknown object can never reach the ORM and nothing is aliased
between two versions.
"""

from __future__ import annotations

from typing import Any

MAX_BODY_BYTES = 256 * 1024  # whole request body; a real document is ~1 KB
MAX_JSON_DEPTH = 6  # `{"details": {"products": [ {…} ]}}` is 4 deep
MAX_LIST_ITEMS = 64  # per section: 4 product types, a handful of brackets
MAX_KEY_CHARS = 64
MAX_SCALAR_CHARS = 512


class LimitExceeded(ValueError):
    """The document is larger, deeper or wider than this service accepts."""


def json_depth_exceeds(raw: bytes, limit: int = MAX_JSON_DEPTH) -> bool:
    """True when the JSON *text* nests `{`/`[` deeper than `limit`.

    A byte scan, not a parse: it runs before `json.loads`, which would itself recurse on
    a deeply nested body, and it ignores braces inside strings.
    """
    depth = 0
    in_string = False
    escaped = False
    for byte in raw:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # double quote
                in_string = False
            continue
        if byte == 0x22:
            in_string = True
        elif byte in (0x7B, 0x5B):  # { [
            depth += 1
            if depth > limit:
                return True
        elif byte in (0x7D, 0x5D):  # } ]
            depth -= 1
    return False


def sanitized_copy(value: Any, *, label: str = "details") -> Any:
    """Copy a JSON value, keeping only JSON types and enforcing depth/size caps.

    Raises `LimitExceeded` for a non-JSON object, an over-long key or string, too many
    items in one container, or nesting deeper than `MAX_JSON_DEPTH`. The returned
    structure shares no mutable state with the input.
    """
    holder: list[Any] = [None]
    stack: list[tuple[Any, Any, Any, int]] = [(value, holder, 0, 1)]
    while stack:
        source, sink, key, depth = stack.pop()
        if depth > MAX_JSON_DEPTH:
            raise LimitExceeded(f"{label} 嵌套超过 {MAX_JSON_DEPTH} 层上限")
        if isinstance(source, dict):
            if len(source) > MAX_LIST_ITEMS:
                raise LimitExceeded(f"{label} 的对象字段超过 {MAX_LIST_ITEMS} 个上限")
            target: dict[str, Any] = {}
            sink[key] = target
            for field, child in source.items():
                if not isinstance(field, str):
                    raise LimitExceeded(f"{label} 的字段名必须是字符串")
                if len(field) > MAX_KEY_CHARS:
                    raise LimitExceeded(f"{label} 的字段名过长（最多 {MAX_KEY_CHARS} 字符）")
                stack.append((child, target, field, depth + 1))
        elif isinstance(source, list):
            if len(source) > MAX_LIST_ITEMS:
                raise LimitExceeded(f"{label} 的数组条目超过 {MAX_LIST_ITEMS} 个上限")
            items: list[Any] = [None] * len(source)
            sink[key] = items
            for index, child in enumerate(source):
                stack.append((child, items, index, depth + 1))
        elif isinstance(source, bool) or source is None or isinstance(source, (int, float)):
            sink[key] = source
        elif isinstance(source, str):
            if len(source) > MAX_SCALAR_CHARS:
                raise LimitExceeded(f"{label} 的字符串超过 {MAX_SCALAR_CHARS} 字符上限")
            sink[key] = source
        else:
            raise LimitExceeded(f"{label} 只能包含 JSON 类型（对象/数组/数字/字符串/布尔/null）")
    return holder[0]
