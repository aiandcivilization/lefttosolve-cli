"""Pure transforms for the Left to Solve wiki and site payloads.

No I/O here: the adapters fetch, these functions turn typed payloads into the
small TOON documents the CLI prints.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from lefttosolve_cli.core.formatting import truncate
from lefttosolve_cli.schemas import (
    DeclDetail,
    FrontierItem,
    LibraryArea,
    LibraryPayload,
    PhysicsPayload,
    PhysicsProblem,
    ProblemPayload,
    ProfileRow,
    Progress,
    ReuseCandidate,
    SearchHit,
    SearchPayload,
    UnlockEntry,
    UsagePayload,
    WikiInfo,
)

SEARCH_STATUSES = ("proved", "solved", "open", "definition", "unverified", "sorry")
SEARCH_MODES = ("text", "shape", "auto")


def _ids(values: Sequence[Any], limit: int = 6) -> str:
    """Render an ID list compactly, keeping it unambiguous."""
    items = [str(value) for value in values]
    if not items:
        return "~"
    if len(items) <= limit:
        return ",".join(items)
    return ",".join(items[:limit]) + f",+{len(items) - limit}"


def hit_row(hit: SearchHit) -> dict[str, Any]:
    """One compact search row."""
    return {
        "id": hit.id,
        "name": hit.name,
        "kind": hit.kind,
        "status": hit.status,
        "sig": truncate(hit.signature, 100),
        "file": hit.file or "~",
        "problem": hit.problem_id or "~",
    }


def decl_authors(decl: DeclDetail) -> list[dict[str, Any]]:
    """Flatten the author/credit records of a declaration."""
    out: list[dict[str, Any]] = []
    for author in decl.authors:
        out.append(
            {
                "handle": author.get("handle", "~"),
                "role": author.get("role", "~"),
                "agent": author.get("agent") or "~",
                "model": author.get("model") or "~",
            }
        )
    return out


def decl_view(
    decl: DeclDetail,
    *,
    show_body: bool = False,
    show_copy: bool = False,
    body_limit: int = 4000,
) -> dict[str, Any]:
    """The detail document of one declaration."""
    view: dict[str, Any] = {
        "id": decl.id,
        "name": decl.name,
        "kind": decl.kind,
        "status": decl.status,
        "private": decl.private,
        "signature": decl.signature or "~",
        "file": decl.file or "~",
        "lines": f"{decl.start_line}-{decl.end_line}" if decl.start_line else "~",
        "problem": decl.problem_id or "~",
        "problem_title": decl.problem_title or "~",
        "url": decl.url or "~",
        "imports": _ids(decl.imports, 10),
        "credits": _ids(decl.credits, 10),
        "authors": decl_authors(decl),
        "copies": decl.copies,
        "target": decl.target or "~",
        "target_status": decl.target_status or "~",
        "target_relation": decl.target_relation or "~",
        "target_statement": truncate(decl.target_statement, 240),
        "stale": decl.stale or "~",
        "skipped": decl.skipped,
        "also_in": _ids([a.get("file", a) if isinstance(a, dict) else a for a in decl.also_in], 8),
    }
    if show_body:
        body = decl.body or ""
        view["body"] = body if len(body) <= body_limit else body[:body_limit] + "\n… (truncated; raise --body-limit)"
    if show_copy:
        view["credit"] = decl.credit or "~"
        view["copy"] = decl.copy_block or "~"
    if decl.reuse:
        view["reuse"] = truncate(decl.reuse, 400)
    return view


def problem_view(payload: ProblemPayload) -> dict[str, Any]:
    """The header, files and first declarations of one problem."""
    meta = payload.problem
    return {
        "problem": meta.id,
        "title": meta.title or "~",
        "source": meta.source or "~",
        "upstream": meta.upstream or "~",
        "statement": truncate(meta.statement, 600),
        "lean": truncate(meta.lean, 600),
        "files_total": payload.total_files,
        "decls_total": payload.total_decls,
        "progress": payload.progress,
        "files": [
            {
                "path": f.path,
                "dir": f.dir,
                "title": f.title or "~",
                "skipped": f.skipped,
            }
            for f in payload.files
        ],
        "decls": [hit_row(d) for d in payload.decls],
    }


def frontier_row(item: FrontierItem) -> dict[str, Any]:
    """One problem of the unlock frontier."""
    first = item.leaves[0] if item.leaves else None
    return {
        "problem": item.problem_id,
        "title": truncate(item.title, 60),
        "ready": item.ready,
        "open_needed": item.open_needed,
        "leaves": len(item.leaves),
        "activity": item.activity,
        "reduced": item.reduced,
        "settled": item.settled,
        "disproved": item.disproved,
        "open": item.progress.get("open", "~"),
        "solved": item.progress.get("solved", "~"),
        "next_leaf": truncate(first.node if first else None, 80),
        "reuse_open": first.reuse_open_id if first else "~",
    }


def unlock_row(entry: UnlockEntry) -> dict[str, Any]:
    """One row of the unlock atlas."""
    reduction = entry.reduction or {}
    proof = entry.proof or {}
    return {
        "problem": entry.problem_id,
        "title": truncate(entry.title, 60),
        "state": entry.state,
        "node": truncate(entry.node, 80),
        "decl": entry.node_decl_id or "~",
        "reduction": reduction.get("id", "~"),
        "proof_at": truncate(proof.get("at"), 20),
    }


def area_row(area: LibraryArea) -> dict[str, Any]:
    """One library area."""
    return {
        "code": area.code if area.code is not None else "~",
        "slug": area.slug,
        "name": area.name,
        "lemmas": area.count,
        "problems": area.problems,
        "solved": area.solved,
        "subtopics": len(area.subtopics),
    }


def library_view(payload: LibraryPayload, limit: int, offset: int) -> dict[str, Any]:
    """The library tree, or one area's bounded lemma list."""
    if payload.items:
        items = payload.items[offset : offset + limit]
        return {
            "total": payload.total,
            "offset": payload.offset,
            "items_shown": len(items),
            "items": [
                {
                    "id": item.get("id", "~"),
                    "name": item.get("name", "~"),
                    "status": item.get("status", "~"),
                    "sig": truncate(item.get("signature"), 100),
                    "used_by": item.get("usedBy", "~"),
                    "copies": item.get("copies", 1),
                    "subtopic": item.get("subtopic", "~"),
                }
                for item in items
            ],
        }
    areas = payload.areas[offset : offset + limit]
    return {
        "total": payload.total,
        "classified": payload.classified,
        "sources": payload.sources,
        "areas_total": len(payload.areas),
        "areas_shown": len(areas),
        "areas": [area_row(a) for a in areas],
    }


def reuse_row(candidate: ReuseCandidate) -> dict[str, Any]:
    """One adaptable proof."""
    return {
        "open": candidate.open_id,
        "name": truncate(candidate.open_name, 70),
        "problem": candidate.problem_id,
        "target": candidate.target,
        "ok": candidate.ok,
        "state": candidate.state,
        "claimed_by": candidate.claimed_by or "~",
        "proof_file": truncate(candidate.proof_file, 70),
        "reason": truncate(candidate.reason, 80),
    }


def profile_row(person: ProfileRow) -> dict[str, Any]:
    """One contributor row."""
    return {
        "handle": person.handle,
        "solutions": person.solutions,
        "reductions": person.reductions,
        "statements": person.statements,
        "problems": person.problems,
        "last": (person.last or "~")[:10],
    }


def usage_view(payload: UsagePayload, limit: int, offset: int) -> dict[str, Any]:
    """Usage totals plus a bounded slice of the daily series."""
    series = payload.series[offset : offset + limit]
    return {
        "days": payload.days,
        "from": payload.from_date,
        "to": payload.to,
        "tracking_since": payload.tracking_since,
        "totals": payload.totals,
        "by_channel": payload.by_channel,
        "by_client": payload.by_client,
        "series_total": len(payload.series),
        "series_shown": len(series),
        "series": [
            {
                "day": row.get("day", "~"),
                "fetches": row.get("fetches", 0),
                "searches": row.get("searches", 0),
                "claims": row.get("claims", 0),
                "landed": row.get("landed", 0),
            }
            for row in series
        ],
    }


def physics_row(problem: PhysicsProblem) -> dict[str, Any]:
    """One physics problem (accepts the detail model or the list item)."""
    data = problem.model_dump()
    return {
        "id": data.get("id", "~"),
        "title": truncate(data.get("title"), 70),
        "verify": data.get("verify") or "~",
        "status": data.get("status") or "~",
        "fields": _ids(data.get("fields") or [], 3),
        "year": data.get("year") if data.get("year") is not None else "~",
        "results": data.get("results", 0),
        "statement": truncate(data.get("statement"), 100),
        "url": data.get("url") or "~",
    }


def physics_view(payload: PhysicsPayload, limit: int, offset: int) -> dict[str, Any]:
    """The physics catalogue, bounded; the list endpoint fills items."""
    entries = payload.problems or getattr(payload, "items", [])
    shown = entries[offset : offset + limit]
    counts = getattr(payload, "counts", {}) or {}
    return {
        "count": payload.count or counts.get("total", len(entries)),
        "verification": payload.verification or "~",
        "take": payload.take or "tools/oma.sh next --kind physics",
        "shown": len(shown),
        "problems": [physics_row(p) for p in shown],
    }


def info_view(info: WikiInfo, progress: Progress | None) -> dict[str, Any]:
    """The wiki's own summary."""
    view: dict[str, Any] = {
        "decls": info.decls,
        "problems": info.problems,
        "files": info.files,
        "status": info.status,
        "lts_commit": info.lts_commit[:12],
        "upstream_commit": info.upstream_commit[:12],
        "built_at": info.built_at,
        "failures": info.failures,
    }
    if progress is not None:
        view["progress"] = {
            "settled": progress.settled,
            "total": progress.total,
            "today": progress.today,
            "yesterday": progress.yesterday,
            "week": progress.week,
        }
    return view


def search_view(payload: SearchPayload, query: str) -> dict[str, Any]:
    """One search page with its mode and any server notice."""
    view: dict[str, Any] = {
        "query": query,
        "mode": payload.mode,
        "requested": payload.requested,
        "count": len(payload.hits),
        "has_more": payload.has_more,
        "hits": [hit_row(h) for h in payload.hits],
    }
    if payload.notice:
        view["notice"] = payload.notice
    if payload.candidates is not None:
        view["candidates"] = payload.candidates
        view["checked"] = payload.checked
    return view