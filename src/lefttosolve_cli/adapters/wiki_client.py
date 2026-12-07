"""Thread-safe HTTP client for the Left to Solve Wiki API.

The wiki is a read-only JSON API served from ``https://wiki.lefttosolve.com``
(its own contract is documented at ``/agents.txt``). This adapter owns the
transport policy - one keep-alive session per worker thread, a sliding-window
read limiter, ``429``/``502``/``503`` backoff - and parses every payload into
the typed boundary models of :mod:`lefttosolve_cli.schemas`.

The JSON API already serves the ``/physics``, ``/impact`` and ``/unlocks``
pages (``/api/physics``, ``/api/usage``, ``/api/unlocks*``), so no HTML or JS
scraping is needed.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Literal, TypeVar
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter

from lefttosolve_cli.schemas import (
    BatchEnvelope,
    BatchResult,
    BoundaryModel,
    DeclDetail,
    DeclPage,
    Dossier,
    FrontierItem,
    FrontierPage,
    GraphPage,
    InfoSummary,
    LibraryIndex,
    LibraryPage,
    NeighborGraph,
    PhysicsDetail,
    PhysicsPage,
    ProblemSummary,
    ProfileDetail,
    ProfileListPage,
    ProfilePage,
    ProfileSolutionPage,
    ReusePage,
    SearchResult,
    UnlockContext,
    UnlockMap,
    UnlockPage,
    UsageReport,
)
from lefttosolve_cli.toon_runtime import ApiError, api_error_from_response

WIKI_BASE_URL = "https://wiki.lefttosolve.com"
MAX_BATCH_WORKERS = 4
DEFAULT_AGENT = "lefttosolve-cli"
PROFILE_SECTIONS = ("solutions", "reductions", "statements", "lemmas", "problems")

ModelT = TypeVar("ModelT", bound=BoundaryModel)


@dataclass(frozen=True, slots=True)
class WikiClientConfig:
    """Transport, identity and retry policy of one wiki client.

    Attributes:
        base_url: wiki root, without a trailing slash.
        agent: value sent in ``X-Agent`` so the wiki can credit the caller.
        timeout: per-request socket timeout, seconds.
        pool_size: keep-alive connections per worker session.
        max_reads_per_window: GET budget of the sliding window (wiki: 50).
        window_seconds: sliding window length (wiki: 10 s).
        rate_limit_retries: how many times a ``429`` is retried.
        retry_after_default: backoff when ``429`` carries no ``Retry-After``.
        server_error_backoffs: backoff for each ``502``/``503`` retry, in order.
        retry_statuses: statuses that mean "the wiki is restarting", not "wrong request".
        trust_env: honour proxy environment variables.
    """

    base_url: str = WIKI_BASE_URL
    agent: str = DEFAULT_AGENT
    timeout: float = 30.0
    pool_size: int = 8
    max_reads_per_window: int = 50
    window_seconds: float = 10.0
    rate_limit_retries: int = 3
    retry_after_default: float = 10.0
    server_error_backoffs: tuple[float, ...] = (60.0, 120.0, 240.0)
    retry_statuses: frozenset[int] = frozenset({502, 503})
    trust_env: bool = False


class SlidingWindowRateLimiter:
    """Thread-safe limiter: at most *max_calls* calls per sliding window.

    The wiki allows 50 API reads every 10 seconds per address; exceeding it
    returns ``429`` with ``Retry-After``. Waiting here is cheaper than paying
    that round trip, and the lock is released while sleeping so parallel
    workers do not serialise on the wait itself.
    """

    def __init__(
        self,
        max_calls: int = 50,
        window_seconds: float = 10.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._max_calls = max(1, int(max_calls))
        self._window = max(0.0, float(window_seconds))
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._calls: deque[float] = deque()

    def acquire(self) -> None:
        """Block until a call fits the window, then record it."""
        while True:
            with self._lock:
                now = self._clock()
                while self._calls and now - self._calls[0] >= self._window:
                    self._calls.popleft()
                if len(self._calls) < self._max_calls:
                    self._calls.append(now)
                    return
                wait_for = self._window - (now - self._calls[0])
            self._sleep(max(wait_for, 0.0))


class _SessionPool:
    """One keep-alive ``requests.Session`` per worker thread.

    ``requests.Session`` is not safe to share across threads; a thread-local
    session gives each worker its own connection pool while a registry keeps
    every session closable at shutdown.
    """

    def __init__(
        self,
        *,
        headers: Mapping[str, str],
        pool_size: int,
        trust_env: bool,
    ) -> None:
        self._headers = dict(headers)
        self._pool_size = max(1, int(pool_size))
        self._trust_env = trust_env
        self._local = threading.local()
        self._lock = threading.Lock()
        self._sessions: list[requests.Session] = []

    def get(self) -> requests.Session:
        """Return this thread's session, creating it on first use."""
        session = getattr(self._local, "session", None)
        if session is None:
            session = self._new_session()
            self._local.session = session
            with self._lock:
                self._sessions.append(session)
        return session

    def _new_session(self) -> requests.Session:
        session = requests.Session()
        adapter = HTTPAdapter(
            pool_connections=self._pool_size,
            pool_maxsize=self._pool_size,
            max_retries=0,
        )
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update(self._headers)
        session.trust_env = self._trust_env
        return session

    def close_all(self) -> None:
        """Close every session created so far."""
        with self._lock:
            sessions, self._sessions = self._sessions, []
        for session in sessions:
            session.close()
        self._local = threading.local()


def _retry_after_seconds(value: str | None, default: float) -> float:
    """Read ``Retry-After`` as seconds or an HTTP date."""
    if not value:
        return default
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return default
    if when is None:
        return default
    now = datetime.now(tz=when.tzinfo or UTC)
    return max(0.0, (when - now).total_seconds())


def _clean_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Drop ``None`` values, flatten sequences and turn booleans into 1/0."""
    if not params:
        return {}
    cleaned: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, bool):
            cleaned[key] = "1" if value else "0"
        elif isinstance(value, (list, tuple, set, frozenset)):
            cleaned[key] = ",".join(str(part) for part in value)
        else:
            cleaned[key] = value
    return cleaned


def _to_jsonable(value: Any) -> Any:
    """Turn models, mappings and tuples into plain JSON-compatible data."""
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item) for item in value]
    return value


def _batch_count(data: Any) -> int | None:
    """Cheap row count of one batch result, without re-querying the wiki."""
    if isinstance(data, list):
        return len(data)
    if isinstance(data, Mapping):
        for key in ("hits", "items", "candidates", "profiles", "decls", "nodes"):
            value = data.get(key)
            if isinstance(value, list):
                return len(value)
        total = data.get("total")
        if isinstance(total, int):
            return total
        return len(data)
    return None


@dataclass(frozen=True, slots=True)
class BatchCall:
    """One labelled query of a batch fan-out.

    Attributes:
        label: echoed back in the envelope so every input keeps its result.
        run: the query to execute against a client, in a worker thread.
    """

    label: str
    run: Callable[[WikiClient], object]


class WikiClient:
    """Read-only, thread-safe client for the Left to Solve Wiki API."""

    def __init__(
        self,
        config: WikiClientConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config or WikiClientConfig()
        self._sleep = sleep
        self._limiter = SlidingWindowRateLimiter(
            self.config.max_reads_per_window,
            self.config.window_seconds,
            clock=clock,
            sleep=sleep,
        )
        self._sessions = _SessionPool(
            headers={
                "User-Agent": f"{self.config.agent}/0.1",
                "X-Agent": self.config.agent,
                "Accept": "application/json, text/plain;q=0.9",
            },
            pool_size=self.config.pool_size,
            trust_env=self.config.trust_env,
        )

    # -- transport -----------------------------------------------------------------

    def _url(self, path: str) -> str:
        """Resolve *path* against the configured base URL."""
        base = self.config.base_url.rstrip("/")
        return f"{base}{path if path.startswith('/') else '/' + path}"

    def _request(self, path: str, params: Mapping[str, Any] | None = None) -> requests.Response:
        """GET one path, honouring the window, ``429`` and restart backoff.

        Args:
            path: API path, e.g. ``/api/search``.
            params: query parameters; ``None`` values are dropped.

        Returns:
            A successful response (status < 400).

        Raises:
            ApiError: on transport failure or after the retries are spent; the
                body is the full server response, never sliced.
        """
        url = self._url(path)
        query = _clean_params(params) or None
        rate_attempts = 0
        server_attempts = 0
        while True:
            self._limiter.acquire()
            session = self._sessions.get()
            try:
                response = session.get(url, params=query, timeout=self.config.timeout)
            except requests.RequestException as exc:
                raise ApiError(
                    origin="api",
                    method="GET",
                    url=url,
                    status_code=0,
                    body=f"{type(exc).__name__}: {exc}",
                    next_action="check network access to wiki.lefttosolve.com",
                ) from exc
            if response.status_code == 429 and rate_attempts < self.config.rate_limit_retries:
                delay = _retry_after_seconds(
                    response.headers.get("Retry-After"), self.config.retry_after_default
                )
                rate_attempts += 1
                self._sleep(delay)
                continue
            if (
                response.status_code in self.config.retry_statuses
                and server_attempts < len(self.config.server_error_backoffs)
            ):
                delay = self.config.server_error_backoffs[server_attempts]
                server_attempts += 1
                self._sleep(delay)
                continue
            if response.status_code >= 400:
                raise api_error_from_response(
                    response, origin="api", next_action=self._next_action(response)
                )
            return response

    @staticmethod
    def _next_action(response: requests.Response) -> str:
        """One actionable hint for a failed request."""
        status = response.status_code
        if status == 404:
            return "the id does not exist: find it with `lts-cli search <words>`"
        if status == 429:
            return "the wiki is rate limiting: wait Retry-After seconds and retry"
        if status in (502, 503):
            return "the wiki may be warming up after a deploy: retry in a minute"
        return "retry once, then check the endpoint in `lts-cli --help`"

    def _get_model(
        self,
        path: str,
        model: type[ModelT],
        params: Mapping[str, Any] | None = None,
    ) -> ModelT:
        """GET *path* and parse the JSON bytes into *model*."""
        response = self._request(path, params)
        return model.from_json_bytes(response.content, origin="api")

    def _get_optional_model(
        self,
        path: str,
        model: type[ModelT],
        params: Mapping[str, Any] | None = None,
    ) -> ModelT | None:
        """GET *path*, returning ``None`` on ``404`` (an expected absence)."""
        try:
            return self._get_model(path, model, params)
        except ApiError as exc:
            if exc.status_code == 404:
                return None
            raise

    def _get_text(self, path: str, params: Mapping[str, Any] | None = None) -> str:
        """GET *path* and return the plain-text body."""
        return self._request(path, params).text

    def close(self) -> None:
        """Close every thread-local session."""
        self._sessions.close_all()

    def __enter__(self) -> WikiClient:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # -- index ---------------------------------------------------------------------

    def info(self) -> InfoSummary:
        """What the wiki index contains and which LTS commit built it."""
        return self._get_model("/api/info", InfoSummary)

    def search(
        self,
        query: str,
        *,
        mode: Literal["auto", "text", "shape"] | None = None,
        status: str | None = None,
        kind: str | None = None,
        source: str | None = None,
        problem: str | None = None,
        topic: int | str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> SearchResult:
        """Search declarations by words, name or Loogle-style type shape.

        Args:
            query: plain words, a name, or a shape such as ``A → B → _``.
            mode: force ``text`` or ``shape``; ``auto`` lets the server decide.
            status: proved, solved, open, definition, sorry, unverified.
            kind: theorem, lemma, def, ...
            source: file directory (proofs, reductions, statements, upstream).
            problem: restrict to one problem id.
            topic: restrict to one MSC area code.
            limit: page size (the search endpoint caps it at 50).
            offset: page start.

        Returns:
            The typed search page, with the mode the server actually used.
        """
        return self._get_model(
            "/api/search",
            SearchResult,
            {
                "q": query,
                "mode": mode,
                "status": status,
                "kind": kind,
                "source": source,
                "problem": problem,
                "topic": topic,
                "limit": limit,
                "offset": offset or None,
            },
        )

    def decl(self, decl_id: int | str) -> DeclDetail:
        """Full source of one declaration, with imports, credits and copy block."""
        return self._get_model(f"/api/decl/{quote(str(decl_id), safe='')}", DeclDetail)

    def neighbors(self, decl_id: int | str) -> NeighborGraph:
        """What a declaration uses, what uses it, what it proves or reduces."""
        return self._get_model(
            f"/api/neighbors/{quote(str(decl_id), safe='')}", NeighborGraph
        )

    # -- problems ------------------------------------------------------------------

    def problem(self, problem_id: str, *, limit: int | None = None) -> ProblemSummary:
        """Everything indexed for one problem: header, files, declarations.

        Args:
            problem_id: the problem id.
            limit: optional cap on the embedded declaration list (the server
                also pages it through ``problem_decls``).
        """
        return self._get_model(
            f"/api/problem/{quote(problem_id, safe='')}",
            ProblemSummary,
            {"limit": limit},
        )

    def problem_decls(
        self, problem_id: str, *, offset: int = 0, limit: int = 50
    ) -> DeclPage:
        """One page of a problem's declarations."""
        return self._get_model(
            f"/api/problem/{quote(problem_id, safe='')}/decls",
            DeclPage,
            {"offset": offset or None, "limit": limit},
        )

    # -- frontier & unlocks --------------------------------------------------------

    def frontier(
        self,
        *,
        q: str | None = None,
        max_open: int | None = None,
        ready: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> FrontierPage:
        """Open problems ranked by how close they are to being closed.

        Args:
            q: part of a problem id or title.
            max_open: keep problems with at most this many open leaves.
            ready: keep problems with a ready proof for a leaf.
            limit: page size.
            offset: page start.
        """
        return self._get_model(
            "/api/frontier",
            FrontierPage,
            {
                "q": q,
                "maxOpen": max_open,
                "ready": ready,
                "limit": limit,
                "offset": offset or None,
            },
        )

    def frontier_problem(self, problem_id: str) -> FrontierItem:
        """One problem's cheapest path to closed."""
        return self._get_model(
            f"/api/frontier/{quote(problem_id, safe='')}", FrontierItem
        )

    #: Historical name used by the CLI shell.
    frontier_one = frontier_problem

    def unlocks(
        self,
        *,
        node: str | None = None,
        problem: str | None = None,
        state: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> UnlockPage:
        """What a chosen leaf would unlock.

        Args:
            node: reduction node id (``X.R1.H2``).
            problem: target problem id instead of a node.
            state: ``next`` for remaining routes, ``ready`` for completed
                ones; ``all`` (or ``None``) keeps both.
            q: optional title/id filter honoured by the server.
            limit: page size.
            offset: page start.
        """
        normalised = None if state in (None, "", "all") else state
        return self._get_model(
            "/api/unlocks",
            UnlockPage,
            {
                "node": node,
                "problem": problem,
                "state": normalised,
                "q": q,
                "limit": limit,
                "offset": offset or None,
            },
        )

    def unlocks_map(
        self,
        *,
        problem: str | None = None,
        node: str | None = None,
        q: str | None = None,
    ) -> UnlockMap:
        """Every problem in the unlock atlas with its state and area.

        The map endpoint returns the whole atlas, so the optional filters are
        applied locally: *problem* and *q* match the id or title, *node*
        keeps the problems a reduction node belongs to.
        """
        payload = self._get_model("/api/unlocks/map", UnlockMap)
        wanted = (problem or "").lower()
        node_prefix = (node or "").lower()
        word = (q or "").lower()
        entries = [
            entry
            for entry in payload.problems
            if (not wanted or wanted in entry.problem_id.lower() or wanted in entry.title.lower())
            and (not node_prefix or node_prefix.startswith(entry.problem_id.lower()))
            and (not word or word in entry.problem_id.lower() or word in entry.title.lower())
        ]
        return UnlockMap(
            problems=entries,
            total=len(entries),
            offset=payload.offset,
            limit=len(entries),
            hasMore=False,
        )

    def unlocks_context(self, node: str) -> UnlockContext:
        """The problems a leaf's mathematical area touches."""
        return self._get_model("/api/unlocks/context", UnlockContext, {"node": node})

    # -- library -------------------------------------------------------------------

    def library(self) -> LibraryIndex:
        """Areas and subtopics with their lemma counts."""
        return self._get_model("/api/library", LibraryIndex)

    def library_area(
        self,
        area: int | str,
        *,
        subtopic: str | None = None,
        q: str | None = None,
        sort: Literal["used", "copies", "name"] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> LibraryPage:
        """Proved lemmas of one mathematical area, most used first.

        Args:
            area: MSC area code or slug.
            subtopic: optional subtopic slug inside the area.
            q: optional word filter.
            sort: used|copies|name.
            limit: page size.
            offset: page start.
        """
        if subtopic:
            return self.library_subtopic(
                area, subtopic, q=q, sort=sort, limit=limit, offset=offset
            )
        return self._get_model(
            f"/api/library/{quote(str(area), safe='')}",
            LibraryPage,
            {"q": q, "sort": sort, "limit": limit, "offset": offset or None},
        )

    def library_subtopic(
        self,
        area: int | str,
        subtopic: str,
        *,
        q: str | None = None,
        sort: Literal["used", "copies", "name"] | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> LibraryPage:
        """Proved lemmas of one area subtopic, optionally filtered by words."""
        return self._get_model(
            f"/api/library/{quote(str(area), safe='')}/{quote(subtopic, safe='')}",
            LibraryPage,
            {"q": q, "sort": sort, "limit": limit, "offset": offset or None},
        )

    # -- reusable proofs -----------------------------------------------------------

    def reuse(
        self,
        *,
        ok: bool | None = None,
        state: str | None = None,
        problem: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> ReusePage:
        """Open hypotheses whose statement LTS already proved elsewhere.

        Args:
            ok: keep candidates whose adaptation checks out.
            state: available, claimed or submitted (``all`` keeps everything).
            problem: restrict to one problem id.
            limit: page size.
            offset: page start.
        """
        return self._get_model(
            "/api/reuse",
            ReusePage,
            {
                "ok": ok,
                "state": state,
                "problem": problem,
                "limit": limit,
                "offset": offset or None,
            },
        )

    def reuse_proof(self, open_id: int | str) -> str:
        """The adapted proof file, ready to submit as ``proofs/<node>.lean``."""
        return self._get_text(f"/api/reuse/{quote(str(open_id), safe='')}/proof")

    # -- dossiers ------------------------------------------------------------------

    def dossier(self, problem_id: str) -> Dossier:
        """An agent-written dossier for one problem.

        A ``404`` is an expected absence, not an error: it returns an empty
        ``Dossier`` with ``found=False`` so a shell can print "no dossier yet"
        without an exception.
        """
        found = self._get_optional_model(
            f"/api/dossier/{quote(problem_id, safe='')}", Dossier
        )
        return found if found is not None else Dossier(found=False)

    # -- people --------------------------------------------------------------------

    def profiles(
        self, *, q: str | None = None, limit: int = 50, offset: int = 0
    ) -> ProfilePage:
        """Contributor profiles, optionally filtered by part of a handle."""
        return self._get_model(
            "/api/profiles",
            ProfilePage,
            {"q": q, "limit": limit, "offset": offset or None},
        )

    def profile(self, handle: str, *, limit: int | None = None) -> ProfileDetail:
        """One contributor: capped lists, totals, badges and streak."""
        return self._get_model(
            f"/api/profile/{quote(handle, safe='')}",
            ProfileDetail,
            {"limit": limit},
        )

    def profile_list(
        self,
        handle: str,
        section: str,
        *,
        offset: int = 0,
        limit: int = 50,
    ) -> ProfileListPage:
        """One page of a contributor's solutions, reductions, lemmas or problems.

        Args:
            handle: GitHub handle.
            section: one of :data:`PROFILE_SECTIONS`.
            offset: page start.
            limit: page size.
        """
        if section not in PROFILE_SECTIONS:
            raise ValueError(
                f"unknown profile section {section!r}: "
                f"use one of {', '.join(PROFILE_SECTIONS)}"
            )
        return self._get_model(
            f"/api/profile/{quote(handle, safe='')}/{section}",
            ProfileListPage,
            {"offset": offset or None, "limit": limit},
        )

    def profile_solutions(
        self, handle: str, *, offset: int = 0, limit: int = 50
    ) -> ProfileSolutionPage:
        """One page of a contributor's solutions."""
        return self._get_model(
            f"/api/profile/{quote(handle, safe='')}/solutions",
            ProfileSolutionPage,
            {"offset": offset or None, "limit": limit},
        )

    # -- usage ---------------------------------------------------------------------

    def usage(self, days: int = 30) -> UsageReport:
        """How agents used the wiki (the data behind the /impact page)."""
        return self._get_model("/api/usage", UsageReport, {"days": days})

    # -- proof graph ---------------------------------------------------------------

    def graph(
        self, node: int | str | None = None, *, limit: int = 200
    ) -> GraphPage:
        """The proof graph, whole or around one node.

        Args:
            node: declaration id to centre the circle on; omit for the global
                most-connected view.
            limit: cap on the returned nodes.
        """
        if node is not None:
            return self._get_model(
                f"/api/graph/{quote(str(node), safe='')}", GraphPage
            )
        return self._get_model("/api/graph", GraphPage, {"limit": limit})

    def graph_areas(self) -> GraphPage:
        """The area-level graph: every MSC area and its cross-links."""
        return self._get_model("/api/graph/areas", GraphPage)

    def graph_area(self, area: int | str, *, limit: int = 200) -> GraphPage:
        """The problem graph of one MSC area."""
        return self._get_model(
            f"/api/graph/area/{quote(str(area), safe='')}", GraphPage, {"limit": limit}
        )


    # -- physics -------------------------------------------------------------------

    def physics(
        self,
        *,
        q: str | None = None,
        field_name: str | None = None,
        verify: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> PhysicsPage:
        """Open physics problems, filtered like the /physics page.

        Args:
            q: free-text search.
            field_name: one physics field, e.g. ``Quantum Information``.
            verify: verification kind, e.g. ``lean``.
            limit: page size.
            offset: page start.
        """
        return self._get_model(
            "/api/physics",
            PhysicsPage,
            {
                "q": q,
                "field": field_name,
                "verify": verify,
                "limit": limit,
                "offset": offset or None,
            },
        )

    def physics_problem(self, problem_id: str) -> PhysicsDetail:
        """One physics problem with its full statement and why it is open."""
        return self._get_model(
            f"/api/physics/{quote(problem_id, safe='')}", PhysicsDetail
        )

    # -- batch ---------------------------------------------------------------------

    def _run_call(self, call: BatchCall) -> BatchResult:
        """Run one batch call, capturing its error instead of raising it."""
        try:
            value = call.run(self)
        except Exception as exc:
            return BatchResult(
                label=call.label, ok=False, error=f"{type(exc).__name__}: {exc}"
            )
        data = _to_jsonable(value)
        return BatchResult(label=call.label, ok=True, count=_batch_count(data), data=data)

    def batch(
        self,
        calls: Sequence[BatchCall],
        *,
        workers: int = MAX_BATCH_WORKERS,
    ) -> BatchEnvelope:
        """Fan out independent calls on a bounded thread pool.

        One failing call never cancels the others: each result carries its own
        ``ok``/``error``. The pool is capped at :data:`MAX_BATCH_WORKERS` so a
        caller cannot hammer the wiki's per-address budget.

        Args:
            calls: labelled queries to run.
            workers: requested concurrency (clamped to 1..4).

        Returns:
            One envelope preserving the input order.
        """
        if not calls:
            return BatchEnvelope(ok=True, count=0, ok_count=0, error_count=0, results=[])
        capped = max(1, min(int(workers), MAX_BATCH_WORKERS))
        results: list[BatchResult | None] = [None] * len(calls)
        with ThreadPoolExecutor(max_workers=capped, thread_name_prefix="lts-wiki") as pool:
            futures = {
                pool.submit(self._run_call, call): index
                for index, call in enumerate(calls)
            }
            for future in as_completed(futures):
                results[futures[future]] = future.result()
        filled = [result for result in results if result is not None]
        ok_count = sum(1 for result in filled if result.ok)
        return BatchEnvelope(
            ok=ok_count == len(filled),
            count=len(filled),
            ok_count=ok_count,
            error_count=len(filled) - ok_count,
            results=filled,
        )

    def batch_search(
        self,
        queries: Sequence[str],
        *,
        workers: int = MAX_BATCH_WORKERS,
        **search_kwargs: Any,
    ) -> BatchEnvelope:
        """Search several queries in parallel, one envelope for all of them."""
        calls = [
            BatchCall(
                label=query,
                run=lambda client, query=query: client.search(query, **search_kwargs),
            )
            for query in queries
        ]
        return self.batch(calls, workers=workers)