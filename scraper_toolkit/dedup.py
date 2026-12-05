"""Deduplication and incremental update helpers based on primary keys."""
from __future__ import annotations

from typing import Any, Iterable, Sequence


def make_key(row: dict[str, Any], key_fields: Sequence[str]) -> tuple[str, ...]:
    """Build a normalized string tuple key from one or more fields."""
    if not key_fields:
        raise ValueError("key_fields must contain at least one field name")
    return tuple("" if row.get(k) is None else str(row.get(k)).strip() for k in key_fields)


def deduplicate_rows(
    rows: Iterable[dict[str, Any]],
    key_fields: Sequence[str],
    *,
    keep: str = "first",
) -> list[dict[str, Any]]:
    """Remove duplicate rows within a single batch by primary key.

    Args:
        rows: Input row dicts.
        key_fields: Field name(s) forming the primary key.
        keep: "first" (default) or "last".
    """
    if keep not in ("first", "last"):
        raise ValueError("keep must be 'first' or 'last'")

    if keep == "first":
        seen: set[tuple[str, ...]] = set()
        result: list[dict[str, Any]] = []
        for row in rows:
            key = make_key(row, key_fields)
            if key not in seen:
                seen.add(key)
                result.append(row)
        return result

    ordered: dict[tuple[str, ...], dict[str, Any]] = {}
    for row in rows:
        key = make_key(row, key_fields)
        if key in ordered:
            del ordered[key]
        ordered[key] = row
    return list(ordered.values())


def filter_new_rows(
    existing_rows: Iterable[dict[str, Any]],
    incoming_rows: Iterable[dict[str, Any]],
    key_fields: Sequence[str],
) -> list[dict[str, Any]]:
    """Return only incoming rows whose primary key is not in existing_rows.

    Also deduplicates within incoming_rows (keeping first occurrence).
    """
    existing_keys = {make_key(r, key_fields) for r in existing_rows}
    new_rows: list[dict[str, Any]] = []
    for row in incoming_rows:
        key = make_key(row, key_fields)
        if key not in existing_keys:
            existing_keys.add(key)
            new_rows.append(row)
    return new_rows


def merge_incremental(
    existing_rows: Sequence[dict[str, Any]],
    incoming_rows: Iterable[dict[str, Any]],
    key_fields: Sequence[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Merge incoming rows into existing rows, appending only unseen keys.

    Returns:
        `(merged_rows, added_rows)`
    """
    added = filter_new_rows(existing_rows, incoming_rows, key_fields)
    merged = list(existing_rows) + added
    return merged, added
