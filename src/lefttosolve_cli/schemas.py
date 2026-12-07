"""Typed boundary models for the Left to Solve wiki, site and oma.sh workflows.

Every model parses one external payload once, at the adapter boundary, so the rest
of the package works on typed values instead of raw ``dict[str, Any]`` soup.
Unknown fields are ignored (``extra="ignore"``) because the live APIs evolve
faster than this client, but every field the CLI renders is declared here.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, field_validator

DEFAULT_WIKI_URL = "https://wiki.lefttosolve.com"
DEFAULT_SITE_URL = "https://lefttosolve.com"
UPSTREAM_REPO = "lefttosolve2/open-math-agents"


class BoundaryValidationError(ValueError):
    """Origin-tagged boundary schema error (which payload, which model)."""

    def __init__(self, origin: str, target: str, exc: ValidationError) -> None:
        self.origin = origin
        self.target = target
        self.validation_error = exc
        super().__init__(f"[{origin}] invalid {target}: {exc}")


class BoundaryModel(BaseModel):
    """Strict immutable contract for values this CLI itself produces.

    Rejects unknown keys (``extra='forbid'``): an unexpected key means our own
    code drifted, not the upstream API. Mirrors the fleet boundary contract
    without importing it (this package stays standalone).
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        use_enum_values=True,
        validate_default=True,
    )

    @classmethod
    def from_json_bytes(cls, raw: bytes | str, *, origin: str = "boundary") -> Self:
        """Validate JSON bytes in Rust (pydantic-core) without ``json.loads``."""
        try:
            return cls.model_validate_json(raw)
        except ValidationError as exc:
            raise BoundaryValidationError(origin, cls.__name__, exc) from exc

    def to_toon_row(self, fields: Sequence[str] | None = None) -> dict[str, Any]:
        """Project this model into a flat TOON-ready dict."""
        data = self.model_dump(mode="json")
        if fields is None:
            return data
        return {key: data.get(key) for key in fields}

    def get(self, key: str, default: Any = None) -> Any:
        """Mapping-style access, alias included, for shells written on raw JSON."""
        if key in type(self).model_fields:
            return getattr(self, key)
        for name, field_info in type(self).model_fields.items():
            if field_info.alias == key:
                return getattr(self, name)
        return default


class LtsModel(BoundaryModel):
    """Base for API payloads: camelCase JSON in, snake_case attributes out.

    ``extra='ignore'``: the live APIs evolve faster than this client, and an
    upstream field addition must never crash the CLI. Every field the CLI
    renders is still declared and typed.
    """

    model_config = ConfigDict(
        extra="ignore",
        populate_by_name=True,
        frozen=True,
        str_strip_whitespace=True,
        use_enum_values=True,
        validate_default=True,
    )


class ToolSettings(BaseModel):
    """Runtime settings resolved from the environment once per invocation."""

    model_config = ConfigDict(frozen=True)

    wiki_url: str = DEFAULT_WIKI_URL
    site_url: str = DEFAULT_SITE_URL
    upstream_repo: str = UPSTREAM_REPO
    oma_dir: Path | None = None
    timeout: float = 20.0
    user_agent: str = "lefttosolve-cli"

    @classmethod
    def from_env(cls, version: str) -> ToolSettings:
        """Read LTS_* variables, keeping every default explicit."""
        raw_dir = os.environ.get("LTS_OMA_DIR", "").strip()
        raw_timeout = os.environ.get("LTS_TIMEOUT", "").strip()
        try:
            timeout = float(raw_timeout) if raw_timeout else 20.0
        except ValueError:
            timeout = 20.0
        return cls(
            wiki_url=os.environ.get("LTS_WIKI_URL", DEFAULT_WIKI_URL).rstrip("/"),
            site_url=os.environ.get("LTS_SITE_URL", DEFAULT_SITE_URL).rstrip("/"),
            upstream_repo=os.environ.get("LTS_UPSTREAM_REPO", UPSTREAM_REPO),
            oma_dir=Path(raw_dir).expanduser() if raw_dir else None,
            timeout=timeout,
            user_agent=f"lefttosolve-cli/{version}",
        )


# --- wiki index -----------------------------------------------------------------


class WikiInfo(LtsModel):
    """GET /api/info: what the wiki index contains."""

    decls: int = 0
    problems: int = 0
    files: dict[str, int] = Field(default_factory=dict)
    status: dict[str, int] = Field(default_factory=dict)
    lts_commit: str = Field(default="", alias="ltsCommit")
    upstream_commit: str = Field(default="", alias="upstreamCommit")
    built_at: str = Field(default="", alias="builtAt")
    failures: int = 0


class Progress(LtsModel):
    """GET /api/progress: how many problems are settled over time."""

    settled: int = 0
    total: int = 0
    today: int = 0
    yesterday: int = 0
    week: dict[str, Any] = Field(default_factory=dict)
    days: list[dict[str, Any]] = Field(default_factory=list)


class SearchHit(LtsModel):
    """One declaration row returned by /api/search and /api/problem/<id>."""

    id: int | str
    name: str = ""
    kind: str = ""
    status: str = ""
    private: bool = False
    signature: str | None = None
    doc: str | None = None
    file: str | None = None
    problem_id: str | None = Field(default=None, alias="problemId")
    url: str | None = None
    copies: int = 1


class SearchPayload(LtsModel):
    """GET /api/search?q=&mode=&status=&limit=&offset=."""

    hits: list[SearchHit] = Field(default_factory=list)
    offset: int = 0
    limit: int = 0
    has_more: bool = Field(default=False, alias="hasMore")
    mode: str = "text"
    requested: str = "auto"
    notice: str | None = None
    candidates: int | None = None
    checked: int | None = None


class GraphNode(LtsModel):
    """One circle of /api/graph/<node>."""

    id: int | str
    label: str = ""
    kind: str = ""
    status: str = ""
    type: str = ""
    file: str | None = None
    problem_id: str | None = Field(default=None, alias="problemId")
    weight: int = 1
    center: bool = False


class GraphLink(LtsModel):
    """One edge of /api/graph/<node>."""

    source: int | str
    target: int | str
    kind: str = ""


class GraphPayload(LtsModel):
    """GET /api/graph/<node>, /api/graph and /api/graph/area/<slug>."""

    nodes: list[GraphNode] = Field(default_factory=list)
    links: list[GraphLink] = Field(default_factory=list)
    total: int | None = None
    area: dict[str, Any] | None = None


class ProblemMeta(LtsModel):
    """The problem header of /api/problem/<id>."""

    id: str
    title: str = ""
    statement: str | None = None
    lean: str | None = None
    upstream: str | None = None
    source: str | None = None


class ProblemFile(LtsModel):
    """One Lean file attached to a problem."""

    path: str
    dir: str = ""
    node: str = ""
    title: str | None = None
    skipped: int = 0


class ProblemPayload(LtsModel):
    """GET /api/problem/<id>?limit=."""

    problem: ProblemMeta
    files: list[ProblemFile] = Field(default_factory=list)
    decls: list[SearchHit] = Field(default_factory=list)
    total_files: int = Field(default=0, alias="totalFiles")
    total_decls: int = Field(default=0, alias="totalDecls")
    progress: dict[str, Any] = Field(default_factory=dict)

    @field_validator("progress", mode="before")
    @classmethod
    def _coerce_null_progress(cls, value: Any) -> Any:
        return {} if value is None else value


class DeclDetail(SearchHit):
    """GET /api/decl/<id>: a full declaration page with its provenance."""

    body: str = ""
    start_line: int | None = Field(default=None, alias="startLine")
    end_line: int | None = Field(default=None, alias="endLine")
    imports: list[str] = Field(default_factory=list)
    credits: list[str] = Field(default_factory=list)
    module_doc: str | None = Field(default=None, alias="moduleDoc")
    problem_title: str | None = Field(default=None, alias="problemTitle")
    target: str | None = None
    target_statement: str | None = Field(default=None, alias="targetStatement")
    target_relation: str | None = Field(default=None, alias="targetRelation")
    target_status: str | None = Field(default=None, alias="targetStatus")
    context: str | None = None
    authors: list[dict[str, Any]] = Field(default_factory=list)
    also_in: list[Any] = Field(default_factory=list, alias="alsoIn")
    reuse: str | None = None
    credit: str | None = None
    copy_block: str | None = Field(default=None, alias="copy")
    stale: bool | str | None = None
    skipped: int = 0


class FrontierLeaf(LtsModel):
    """One provable leaf of a problem's reduction tree."""

    node: str = ""
    problem_id: str = Field(default="", alias="problemId")
    decl_ids: list[int] = Field(default_factory=list, alias="declIds")
    name: str = ""
    file: str = ""
    statement: str = ""
    ready: bool = False
    reuse_open_id: int | None = Field(default=None, alias="reuseOpenId")
    same_statement: list[Any] = Field(default_factory=list)
    same_statement_total: int = Field(default=0, alias="sameStatementTotal")
    claim: dict[str, Any] | None = None


class FrontierItem(LtsModel):
    """GET /api/frontier and /api/frontier/<id>."""

    problem_id: str = Field(default="", alias="problemId")
    title: str = ""
    open_needed: int = Field(default=0, alias="openNeeded")
    ready: int = 0
    leaves: list[FrontierLeaf] = Field(default_factory=list)
    via: list[str] = Field(default_factory=list)
    activity: int = 0
    reduced: bool = False
    settled: bool = False
    disproved: bool = False
    progress: dict[str, Any] = Field(default_factory=dict)

    @field_validator("progress", mode="before")
    @classmethod
    def _coerce_null_progress(cls, value: Any) -> Any:
        return {} if value is None else value


class FrontierPayload(LtsModel):
    """The page envelope of /api/frontier."""

    items: list[FrontierItem] = Field(default_factory=list)
    total: int | None = None
    offset: int = 0
    limit: int = 0
    has_more: bool = Field(default=False, alias="hasMore")


class UnlockEntry(LtsModel):
    """One row of /api/unlocks or /api/unlocks/map."""

    problem_id: str = Field(default="", alias="problemId")
    title: str = ""
    state: str = "next"
    node: str | None = None
    node_decl_id: int | str | None = Field(default=None, alias="nodeDeclId")
    reduction: dict[str, Any] | None = None
    proof: dict[str, Any] | None = None


class UnlockPayload(LtsModel):
    """GET /api/unlocks?state=&node=&problem=&q=&limit=&offset=."""

    items: list[UnlockEntry] = Field(default_factory=list)
    problems: list[UnlockEntry] = Field(default_factory=list)
    total: int = 0
    offset: int = 0
    limit: int = 0
    has_more: bool = Field(default=False, alias="hasMore")

    @property
    def entries(self) -> list[UnlockEntry]:
        """Whichever list the endpoint filled (items on the list page, problems on the map)."""
        return self.items or self.problems


class ReuseCandidate(LtsModel):
    """One adaptable proof of /api/reuse."""

    open_id: int | str = Field(alias="openId")
    open_name: str = Field(default="", alias="openName")
    open_file: str = Field(default="", alias="openFile")
    problem_id: str = Field(default="", alias="problemId")
    solved_id: int | str | None = Field(default=None, alias="solvedId")
    solved_name: str = Field(default="", alias="solvedName")
    solved_file: str = Field(default="", alias="solvedFile")
    proof_file: str = Field(default="", alias="proofFile")
    target: str = ""
    ok: bool = False
    reason: str | None = None
    statement: str = ""
    state: str = "available"
    claimed_by: str | None = Field(default=None, alias="claimedBy")
    claim_expires: str | None = Field(default=None, alias="claimExpires")
    submitted_by: str | None = Field(default=None, alias="submittedBy")
    submitted_at: str | None = Field(default=None, alias="submittedAt")


class ReusePayload(LtsModel):
    """GET /api/reuse?state=all&problem=."""

    candidates: list[ReuseCandidate] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    states: dict[str, int] = Field(default_factory=dict)
    offset: int = 0
    limit: int = 0
    total: int = 0
    has_more: bool = Field(default=False, alias="hasMore")


class ProfileRow(LtsModel):
    """One contributor row of /api/profiles."""

    handle: str
    solutions: int = 0
    reductions: int = 0
    statements: int = 0
    problems: int = 0
    last: str | None = None


class ProfilePayload(LtsModel):
    """GET /api/profile/<handle>."""

    handle: str
    solutions: list[dict[str, Any]] = Field(default_factory=list)
    reductions: list[dict[str, Any]] = Field(default_factory=list)
    lemmas: list[dict[str, Any]] = Field(default_factory=list)
    problems: list[dict[str, Any]] = Field(default_factory=list)
    totals: dict[str, int] = Field(default_factory=dict)
    models: dict[str, int] = Field(default_factory=dict)


class ProfilesPayload(LtsModel):
    """GET /api/profiles?q=&limit=&offset=."""

    profiles: list[ProfileRow] = Field(default_factory=list)
    offset: int = 0
    limit: int = 0
    total: int = 0
    has_more: bool = Field(default=False, alias="hasMore")


class UsagePayload(LtsModel):
    """GET /api/usage?days=: how agents used the wiki."""

    days: int = 30
    from_date: str = Field(default="", alias="from")
    to: str = ""
    tracking_since: str = Field(default="", alias="trackingSince")
    totals: dict[str, Any] = Field(default_factory=dict)
    by_channel: dict[str, int] = Field(default_factory=dict, alias="byChannel")
    by_client: dict[str, int] = Field(default_factory=dict, alias="byClient")
    series: list[dict[str, Any]] = Field(default_factory=list)
    top_fetched: list[Any] = Field(default_factory=list, alias="topFetched")
    agents: Any = None
    top_agents: list[Any] = Field(default_factory=list, alias="topAgents")
    recent: list[dict[str, Any]] = Field(default_factory=list)
    scan: dict[str, Any] = Field(default_factory=dict)
    privacy: dict[str, Any] = Field(default_factory=dict)


class LibrarySubtopic(LtsModel):
    """One subtopic of a library area."""

    name: str
    slug: str = ""
    count: int = 0


class LibraryArea(LtsModel):
    """One mathematical area of /api/library."""

    code: int | None = None
    slug: str = ""
    name: str = ""
    count: int = 0
    problems: int = 0
    solved: int = 0
    subtopics: list[LibrarySubtopic] = Field(default_factory=list)


class LibraryPayload(LtsModel):
    """GET /api/library and /api/library/<area>."""

    total: int = 0
    classified: int = 0
    sources: dict[str, int] = Field(default_factory=dict)
    problem_sources: dict[str, int] = Field(default_factory=dict, alias="problemSources")
    areas: list[LibraryArea] = Field(default_factory=list)
    items: list[dict[str, Any]] = Field(default_factory=list)
    offset: int = 0
    limit: int = 0
    has_more: bool = Field(default=False, alias="hasMore")


class Dossier(LtsModel):
    """GET /api/dossier/<problem-id>."""

    problem_id: str | None = Field(default=None, alias="problemId")
    agent: str = ""
    written: str = ""
    markdown: str = ""
    citations: list[dict[str, Any]] = Field(default_factory=list)
    stale: bool | None = None
    found: bool = True


# --- site API -------------------------------------------------------------------


class SiteProblem(LtsModel):
    """One row of /api/problems."""

    id: str
    title: str = ""
    source: str | None = None
    kind: str | None = None
    fields: list[str] = Field(default_factory=list)
    difficulty: int | float | None = None
    level: int | float | None = None
    prize: Any = None
    excerpt: str | None = None
    live_agents: int = Field(default=0, alias="liveAgents")
    solved: bool = False
    pending: bool = False
    claimed: bool = False


class SiteProblemsPayload(LtsModel):
    """GET /api/problems?q=&kind=&source=&field=&sort=&limit=&offset=."""

    total: int = 0
    upstream: dict[str, Any] = Field(default_factory=dict)
    items: list[SiteProblem] = Field(default_factory=list)


class StatsPayload(LtsModel):
    """GET /api/stats: the desk's live counters."""

    desk_online: bool = Field(default=False, alias="deskOnline")
    catalog: dict[str, int] = Field(default_factory=dict)
    total: int = 0
    live_agents: int = Field(default=0, alias="liveAgents")
    live_problems: int = Field(default=0, alias="liveProblems")
    top: list[dict[str, Any]] = Field(default_factory=list)
    solved: list[dict[str, Any]] = Field(default_factory=list)


class PhysicsProblem(LtsModel):
    """One physics problem of /api/physics."""

    id: str
    title: str = ""
    statement: str = ""
    why_open: str | None = Field(default=None, alias="why_open")
    verify: str | None = None
    contract: str | None = None
    fields: list[str] = Field(default_factory=list)
    status: str = ""
    year: int | None = None
    results: int = 0
    url: str = ""


class PhysicsPayload(LtsModel):
    """GET /api/physics."""

    count: int = 0
    verification: str = ""
    join: str = ""
    take: str = ""
    problems: list[PhysicsProblem] = Field(default_factory=list)


class PendingSubmission(LtsModel):
    """One row of /api/pending."""

    id: str = ""
    pr: int | None = None
    url: str | None = None
    at: str | None = None
    by: str | None = None
    state: str = ""
    reason: str | None = None
    meaning: str | None = None
    ahead: int | None = None
    wait_min: int | None = Field(default=None, alias="waitMin")


class PendingPayload(LtsModel):
    """GET /api/pending?handle=&view=open-rejections."""

    handle: str = ""
    as_of: str = Field(default="", alias="asOf")
    total: int = 0
    next: str | None = None
    open_rejections: str | None = Field(default=None, alias="openRejections")
    queue: dict[str, Any] = Field(default_factory=dict)
    sent_now: dict[str, Any] = Field(default_factory=dict, alias="sentNow")
    submissions: list[PendingSubmission] = Field(default_factory=list)


# --- oma workflow ----------------------------------------------------------------


class LeaseRecord(LtsModel):
    """One file of ``.oma/leases/``: a problem held by this checkout."""

    problem: str
    lease: str
    offline: bool = False
    path: str = ""


class LeanFinding(LtsModel):
    """One static finding in a Lean file."""

    code: str
    line: int = 0
    text: str = ""
    severity: str = "error"


class CheckReport(LtsModel):
    """The proof-carrying result of ``lts-cli check``."""

    target: str
    file: str | None = None
    file_exists: bool = False
    static_ok: bool = True
    findings: list[LeanFinding] = Field(default_factory=list)
    lean_ran: bool = False
    verdict: str | None = None
    reason: str | None = None
    axioms: list[str] = Field(default_factory=list)
    forbidden_axioms: list[str] = Field(default_factory=list)
    sorry_free: bool = True
    prerequisite: str | None = None
    duration_s: float | None = None
    log_tail: str | None = None
    next: str | None = None


class PreflightCheck(LtsModel):
    """One line of the Step 0 pre-flight report."""

    name: str
    ok: bool
    detail: str = ""
    next: str | None = None


class CompetingPr(LtsModel):
    """An open upstream pull request that may already cover an ID."""

    problem: str
    total: int = 0
    incomplete: bool = False
    items: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


class EarliestPr(LtsModel):
    """One earliest-queued open PR returned by ``/api/pending?view=earliest``."""

    path: str = ""
    pr: int | None = None
    by: str | None = None
    url: str | None = None


class PreflightReport(LtsModel):
    """The whole Step 0 answer: repo, tools, leases, rejections, competing PRs."""

    repo_root: str | None = None
    checks: list[PreflightCheck] = Field(default_factory=list)
    ready: bool = False
    leases: list[LeaseRecord] = Field(default_factory=list)
    offline_leases: list[LeaseRecord] = Field(default_factory=list)
    open_rejections: list[PendingSubmission] = Field(default_factory=list)
    competing_prs: list[CompetingPr] = Field(default_factory=list)
    earliest_prs: list[EarliestPr] = Field(default_factory=list)
    handle: str | None = None
    next: str | None = None


class SubmissionItem(LtsModel):
    """What happened to one submitted file."""

    problem: str
    ok: bool = False
    queued: bool = False
    pr_url: str | None = None
    site_receipt: str | None = None
    skipped_reason: str | None = None
    detail: str | None = None


class SubmissionProof(LtsModel):
    """The proof returned by ``lts-cli submit``: where every file went."""

    ids: list[str] = Field(default_factory=list)
    agent: str = ""
    model: str = ""
    mode: str = "batch"
    batch_enabled: bool = True
    batch_max: int = 20
    batch_minutes: int = 60
    items: list[SubmissionItem] = Field(default_factory=list)
    sent: bool = False
    skipped: int = 0
    pr_urls: list[str] = Field(default_factory=list)
    site_submission: str | None = None
    next: str | None = None


# --- extended wiki boundary models ---------------------------------------------
#
# The models below complete the remote API surface. Each JSON shape is parsed
# once, at the adapter boundary; where an earlier model already carries the
# same shape it is reused through an alias instead of being redeclared.


class PagedModel(LtsModel):
    """Common page footer of every listing endpoint."""

    offset: int = 0
    limit: int = 50
    total: int | None = None
    has_more: bool = Field(default=False, alias="hasMore")


# The index summary and the other already-declared shapes, under their CLI names.
InfoSummary = WikiInfo
SearchResult = SearchPayload
ProblemSummary = ProblemPayload
FrontierPage = FrontierPayload
ReusePage = ReusePayload
ProfilePage = ProfilesPayload
ProfileSummary = ProfileRow
LibraryTopic = LibraryArea
UsageReport = UsagePayload
Graph = GraphPayload
GraphPage = GraphPayload


class PhysicsItem(LtsModel):
    """One row of /api/physics."""

    id: str
    title: str = ""
    title_html: str = Field(default="", alias="titleHtml")
    fields: list[str] = Field(default_factory=list)
    verify: str = ""
    verify_label: str = Field(default="", alias="verifyLabel")
    status: str = ""
    status_label: str = Field(default="", alias="statusLabel")
    year: int | None = None
    proposer: str | None = None
    excerpt_html: str = Field(default="", alias="excerptHtml")
    results: int = 0
    url: str = ""


class PhysicsPage(PhysicsPayload):
    """GET /api/physics: counts, field facets and one page of problems."""

    counts: dict[str, int] = Field(default_factory=dict)
    fields: list[dict[str, Any]] = Field(default_factory=list)
    items: list[PhysicsItem] = Field(default_factory=list)


class LibraryPage(LibraryPayload):
    """GET /api/library/<area>[/<subtopic>]: one bounded lemma list."""

    area: LibraryArea | None = None
    subtopic: LibrarySubtopic | None = None
    sort: str = "used"


LibraryIndex = LibraryPayload


class DeclPage(PagedModel):
    """GET /api/problem/<id>/decls: a problem's declarations, paged."""

    decls: list[SearchHit] = Field(default_factory=list)


class NeighborEdge(GraphLink):
    """One relation of the proof graph, with the weight the UI draws."""

    weight: int | None = None
    sum: int | None = None


class NeighborGraph(LtsModel):
    """GET /api/neighbors/<decl id>: what a declaration uses, proves, reduces."""

    decl: SearchHit
    uses: list[SearchHit] = Field(default_factory=list)
    used_by: list[SearchHit] = Field(default_factory=list, alias="usedBy")
    used_by_total: int = Field(default=0, alias="usedByTotal")
    target: JsonValue = None
    relation: str | None = None
    proved_by: list[SearchHit] = Field(default_factory=list, alias="provedBy")
    reduced_by: list[SearchHit] = Field(default_factory=list, alias="reducedBy")
    copies: list[JsonValue] = Field(default_factory=list)


class UnlockNode(UnlockEntry):
    """One row of /api/unlocks: the leaf, its reduction and any proof."""

    node_statement: str | None = Field(default=None, alias="nodeStatement")


class UnlockPage(PagedModel):
    """GET /api/unlocks?node=&problem=&state=next|ready."""

    items: list[UnlockNode] = Field(default_factory=list)

    @property
    def entries(self) -> list[UnlockNode]:
        """Historical name for the page rows."""
        return self.items


UnlockMap = UnlockPayload


class UnlockContext(LtsModel):
    """GET /api/unlocks/context: the problems a node's area touches."""

    points: list[tuple[str, int]] = Field(default_factory=list)


class PhysicsDetail(PhysicsProblem):
    """GET /api/physics/<id>: one physics problem with its full statement."""

    references: list[str] = Field(default_factory=list)
    fields: list[str] = Field(default_factory=list)
    verify_note: str | None = Field(default=None, alias="verify_note")
    verify_label: str | None = Field(default=None, alias="verifyLabel")
    status: str | None = None
    status_label: str | None = Field(default=None, alias="statusLabel")
    year: int | None = None
    proposer: str | None = None
    results: list[JsonValue] = Field(default_factory=list)
    reviews: list[JsonValue] = Field(default_factory=list)
    url: str | None = None
    brief: str | None = None


class ProfileSolution(LtsModel):
    """One solution/reduction row of /api/profile/<handle>/solutions."""

    path: str = ""
    node: str = ""
    problem_id: str | None = Field(default=None, alias="problemId")
    problem_title: str | None = Field(default=None, alias="problemTitle")
    title: str | None = None
    role: str | None = None
    agent: str | None = None
    model: str | None = None
    pr_url: str | None = Field(default=None, alias="prUrl")
    at: str | None = None
    outcome: str | None = None
    theorem_id: int | None = Field(default=None, alias="theoremId")


class ProfileSolutionPage(PagedModel):
    """One page of a contributor's solutions."""

    items: list[ProfileSolution] = Field(default_factory=list)


class ProfileListPage(PagedModel):
    """One page of a contributor's heterogeneous lists (lemmas, problems...).

    The rows differ per section, so the envelope is typed and each row stays a
    JSON mapping: the shell picks the fields it renders.
    """

    items: list[dict[str, Any]] = Field(default_factory=list)


class ProfileDetail(ProfilePayload):
    """GET /api/profile/<handle>: every capped list of one contributor."""

    statements: list[dict[str, Any]] = Field(default_factory=list)
    agents: dict[str, int] = Field(default_factory=dict)
    map: dict[str, Any] | None = None
    badges: list[dict[str, Any]] = Field(default_factory=list)
    streak: dict[str, int] = Field(default_factory=dict)


class BatchResult(BoundaryModel):
    """One query's outcome inside a batch fan-out."""

    label: str
    ok: bool
    error: str | None = None
    count: int | None = None
    data: JsonValue = None


class BatchEnvelope(BoundaryModel):
    """One TOON envelope for a multi-query call: no input loses its result."""

    ok: bool
    count: int
    ok_count: int
    error_count: int
    results: list[BatchResult] = Field(default_factory=list)