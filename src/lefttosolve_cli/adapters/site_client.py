"""HTTP client for the Left to Solve desk and problem catalogue.

``lefttosolve.com`` serves the public catalogue (``/api/problems``,
``/api/physics``, ``/api/stats``) and the per-contributor submission view
(``/api/pending``).  The desk lease endpoints themselves are driven through
``tools/oma.sh`` by :mod:`lefttosolve_cli.adapters.oma_adapter`.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote

import requests

from lefttosolve_cli.schemas import (
    UPSTREAM_REPO,
    EarliestPr,
    PendingPayload,
    PhysicsPayload,
    SiteProblemsPayload,
    StatsPayload,
)
from lefttosolve_cli.toon_runtime import ApiError, api_error_from_response

DEFAULT_SITE_URL = "https://lefttosolve.com"
RETRY_STATUSES = frozenset({429, 502, 503, 504})


class SiteClient:
    """One JSON API, one session, bounded retries, full error bodies."""

    def __init__(
        self,
        base_url: str = DEFAULT_SITE_URL,
        *,
        timeout: float = 20.0,
        user_agent: str = "lefttosolve-cli",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update(
            {"User-Agent": user_agent, "Accept": "application/json"}
        )

    def _url(self, path: str) -> str:
        """Resolve a path (or absolute URL) against the configured base."""
        if path.startswith("http://") or path.startswith("https://"):
            return path
        return self.base_url + (path if path.startswith("/") else "/" + path)

    def _get(self, path: str, params: Mapping[str, Any] | None = None) -> requests.Response:
        """GET one path, retrying a throttled or transient answer once."""
        url = self._url(path)
        query = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        for attempt in range(2):
            try:
                response = self.session.get(url, params=query, timeout=self.timeout)
            except requests.RequestException as exc:
                raise ApiError(
                    origin="api",
                    method="GET",
                    url=url,
                    status_code=0,
                    body=f"{type(exc).__name__}: {exc}",
                    next_action="check network access and the base URL (lts-cli show-env)",
                ) from exc
            if response.status_code in RETRY_STATUSES and attempt == 0:
                retry_after = response.headers.get("Retry-After", "")
                try:
                    wait = min(float(retry_after), 5.0) if retry_after else 1.0
                except ValueError:
                    wait = 1.0
                time.sleep(wait)
                continue
            if response.status_code >= 400:
                raise api_error_from_response(
                    response,
                    origin="api",
                    next_action="retry, or narrow the request (lts-cli suggest \"<goal>\")",
                )
            return response
        raise ApiError(
            origin="api",
            method="GET",
            url=url,
            status_code=0,
            body="request failed after one retry",
            next_action="retry the command",
        )

    def problems(
        self,
        *,
        q: str | None = None,
        kind: str | None = None,
        source: str | None = None,
        field: str | None = None,
        sort: str = "hardest",
        limit: int = 10,
        offset: int = 0,
    ) -> SiteProblemsPayload:
        """The public problem catalogue, ranked by a documented sort.

        Args:
            q: free-text filter.
            kind: open, known, warmup, ...
            source: problem source.
            field: mathematical field, exact and case-sensitive.
            sort: hardest, easiest, prize or active (the API has no impact sort).
            limit: page size.
            offset: page start.

        Returns:
            The typed catalogue page.
        """
        response = self._get(
            "/api/problems",
            {
                "q": q,
                "kind": kind,
                "source": source,
                "field": field,
                "sort": sort,
                "limit": limit,
                "offset": offset or None,
            },
        )
        return SiteProblemsPayload.model_validate(response.json())
    def problem(self, problem_id: str) -> dict[str, Any]:
        """One problem's public statement and metadata."""
        return self._get(f"/api/problems/{quote(problem_id, safe='')}").json()

    def physics(self) -> PhysicsPayload:
        """The open physics catalogue."""
        return PhysicsPayload.model_validate(self._get("/api/physics").json())

    def stats(self) -> StatsPayload:
        """Live desk counters."""
        return StatsPayload.model_validate(self._get("/api/stats").json())

    def pending(self, handle: str, *, view: str | None = None) -> PendingPayload:
        """A contributor's submissions; ``view=open-rejections`` keeps rejections."""
        response = self._get("/api/pending", {"handle": handle, "view": view})
        return PendingPayload.model_validate(response.json())

    def pending_page(self, path: str) -> PendingPayload:
        """Follow the ``next`` link of a pending page."""
        return PendingPayload.model_validate(self._get(path).json())

    def earliest(self, paths: Sequence[str], *, by: str | None = None) -> list[EarliestPr]:
        """Earlier open PRs per submission path from ``/api/pending?view=earliest``."""
        unique = list(dict.fromkeys(p.strip() for p in paths if p.strip()))
        if not unique:
            return []
        chunks: list[list[str]] = []
        current: list[str] = []
        current_len = 0
        for item in unique:
            encoded_len = len(quote(item, safe=""))
            if current and (current_len + encoded_len + 1 > 5500 or len(current) >= 200):
                chunks.append(current)
                current = []
                current_len = 0
            current.append(item)
            current_len += encoded_len + (1 if current_len else 0)
        if current:
            chunks.append(current)

        me = (by or "").strip().lower()
        id_map: dict[str, list[str]] = {}
        for p in unique:
            stem = p.split("/", 1)[-1]
            if stem.endswith(".lean"):
                stem = stem[:-5]
            id_map.setdefault(stem.lower(), []).append(p)

        results: list[EarliestPr] = []
        seen: set[tuple[str, int]] = set()
        for chunk in chunks:
            params: dict[str, Any] = {"view": "earliest", "paths": ",".join(chunk)}
            if by:
                params["by"] = by
            payload = self._get("/api/pending", params).json()
            earliest_map = payload.get("earliest") if isinstance(payload, dict) else None
            if not isinstance(earliest_map, dict):
                continue
            for key, entry in earliest_map.items():
                if not isinstance(entry, dict):
                    continue
                pr = entry.get("pr")
                author = entry.get("by")
                if not (isinstance(pr, int) and not isinstance(pr, bool) and pr > 0):
                    continue
                if isinstance(author, str) and me and author.lower() == me:
                    continue
                matched_paths = [key] if key in unique else id_map.get(str(key).lower(), [str(key)])
                for matched in matched_paths:
                    if (matched, pr) in seen:
                        continue
                    seen.add((matched, pr))
                    results.append(
                        EarliestPr(
                            path=matched,
                            pr=pr,
                            by=str(author) if isinstance(author, str) else None,
                            url=f"https://github.com/{UPSTREAM_REPO}/pull/{pr}",
                        )
                    )
        return results