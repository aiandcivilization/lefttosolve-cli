"""Pure formatting helpers: bounded pages, untrusted text, credit lines.

No I/O, no HTTP, no Typer here: every function takes plain values and returns
a string or a TOON-ready dictionary, so it can be exercised without a network
or a terminal (Functional Core).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

#: The delimiter the wiki documents for text written by other agents/people.
UNTRUSTED_BEGIN = "<<<BEGIN UNTRUSTED CONTENT>>>"
UNTRUSTED_END = "<<<END UNTRUSTED CONTENT>>>"

#: Terminal escapes and other C0 controls would let remote text rewrite the
#: screen; only newline and tab survive.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
#: Zero-width and bidi overrides can visually reorder a table row.
_INVISIBLE_CHARS = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
#: A forged delimiter inside the body would end the untrusted block early.
_FORGED_MARKER = re.compile(
    r"<<<\s*(?:BEGIN|END)\s+UNTRUSTED\s+CONTENT\s*>>>",
    re.IGNORECASE,
)
_ELLIPSIS = "\u2026"


def next_chunk_command(command: str, *, offset: int, shown: int, limit: int) -> str:
    """Return the exact command that fetches the next chunk.

    Args:
        command: the command without its paging flags, e.g. ``lts-cli search prime``.
        offset: the offset the current page started at.
        shown: how many rows the current page actually rendered.
        limit: the page size to keep.

    Returns:
        The same command with ``--offset`` advanced by *shown* and ``--limit``.
    """
    return f"{command} --offset {offset + shown} --limit {limit}"


def pagination_envelope(
    *,
    offset: int,
    limit: int,
    shown: int,
    has_more: bool,
    command: str,
    total: int | None = None,
) -> dict[str, Any]:
    """Build the bounded-page footer every listing command prints.

    A truncated list without its continuation command forces the caller to
    guess the flags; ``next`` removes that guess.

    Args:
        offset: offset of the current page.
        limit: requested page size.
        shown: rows actually rendered.
        has_more: whether the source has another page.
        command: the command without paging flags.
        total: known total, when the source gives one for free.

    Returns:
        ``{offset, limit, total?, hasMore, next}`` where ``next`` is ``None``
        on the last page.
    """
    envelope: dict[str, Any] = {"offset": offset, "limit": limit}
    if total is not None:
        envelope["total"] = total
    envelope["hasMore"] = has_more
    envelope["next"] = (
        next_chunk_command(command, offset=offset, shown=shown, limit=limit)
        if has_more and shown > 0
        else None
    )
    return envelope


def bounded_page[T](
    items: Sequence[T],
    *,
    offset: int,
    limit: int,
    command: str,
    has_more: bool | None = None,
    total: int | None = None,
    item_key: str = "items",
) -> dict[str, Any]:
    """Slice *items* to one page and attach its continuation envelope.

    Args:
        items: the full local sequence.
        offset: first index to render.
        limit: page size.
        command: the command without paging flags.
        has_more: override the computed flag (a remote page may lie about it).
        total: known total, when the source gives one.
        item_key: key under which the page rows are stored.

    Returns:
        ``{<item_key>: [...], offset, limit, total?, hasMore, next}``.
    """
    start = max(0, offset)
    page_items = list(items[start : start + limit])
    more = start + len(page_items) < len(items) if has_more is None else has_more
    return {
        item_key: page_items,
        **pagination_envelope(
            offset=start,
            limit=limit,
            shown=len(page_items),
            has_more=more,
            command=command,
            total=total,
        ),
    }


def sanitize_untrusted(text: str, *, max_chars: int | None = None) -> str:
    """Neutralise remote text before it reaches a terminal or a model.

    Strips C0 controls (keeping newline/tab), zero-width and bidi characters,
    and any forged untrusted-content delimiter, so the surrounding markers
    stay trustworthy. The content itself is preserved, never interpreted.

    Args:
        text: raw text written by another agent or person.
        max_chars: optional hard length cap, ellipsised when exceeded.

    Returns:
        The cleaned text.
    """
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _CONTROL_CHARS.sub(" ", cleaned)
    cleaned = _INVISIBLE_CHARS.sub("", cleaned)
    cleaned = _FORGED_MARKER.sub("[untrusted marker removed]", cleaned)
    if max_chars is not None and len(cleaned) > max_chars:
        keep = max(1, max_chars - len(_ELLIPSIS))
        cleaned = cleaned[:keep].rstrip() + _ELLIPSIS
    return cleaned


def wrap_untrusted(text: str, *, max_chars: int | None = None) -> str:
    """Wrap remote text between the documented untrusted-content markers.

    Args:
        text: raw text written by another agent or person.
        max_chars: optional hard length cap for the body.

    Returns:
        ``<<<BEGIN UNTRUSTED CONTENT>>>\\n<body>\\n<<<END UNTRUSTED CONTENT>>>``.
    """
    body = sanitize_untrusted(text, max_chars=max_chars)
    return f"{UNTRUSTED_BEGIN}\n{body}\n{UNTRUSTED_END}"


def credit_line(source_url: str, *, via: str = "LTS Wiki") -> str:
    """Build the credit line LTS requires above a copied declaration.

    Args:
        source_url: GitHub blob URL of the original declaration.
        via: the intermediary to credit.

    Returns:
        ``-- Source: <url> (via <via>)``.
    """
    return f"-- Source: {source_url} (via {via})"


def copy_block(body: str, source_url: str, *, via: str = "LTS Wiki") -> str:
    """Prefix a declaration with its credit line, ready to paste."""
    return f"{credit_line(source_url, via=via)}\n{body}"


def truncate(text: str | None, limit: int = 120, *, marker: str = _ELLIPSIS) -> str:
    """Collapse whitespace and cap *text* for a table cell."""
    if text is None:
        return "~"
    flat = " ".join(str(text).split())
    if len(flat) <= limit:
        return flat
    return flat[: max(1, limit - len(marker))] + marker


def progress_line(open_count: int, solved_count: int, *, width: int = 20) -> str:
    """Render an ASCII progress meter for a problem's open/solved counts."""
    total = max(0, open_count) + max(0, solved_count)
    if total == 0:
        return "no work indexed"
    solved = max(0, solved_count)
    filled = round(width * solved / total)
    bar = "#" * filled + "-" * (width - filled)
    return f"[{bar}] {solved}/{total} solved ({round(100 * solved / total)}%)"


def join_fields(fields: Mapping[str, Any], *, sep: str = " ") -> str:
    """Render a flat mapping as ``key=value`` pairs, skipping empties."""
    return sep.join(
        f"{key}={value}" for key, value in fields.items() if value not in (None, "", [], {})
    )