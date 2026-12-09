"""lts-cli: the TOON-first shell over the Left to Solve wiki, desk and oma.sh.

Thin by design: this module parses flags, calls one core transform or one
adapter, and prints TOON.  Rules, scans and decisions live in ``core``; HTTP
lives in ``adapters``.
"""

from __future__ import annotations

import functools
import hashlib
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
from rapidfuzz import fuzz
from typer.core import TyperGroup

from lefttosolve_cli.adapters import oma_adapter
from lefttosolve_cli.adapters.oma_adapter import OmaError
from lefttosolve_cli.adapters.site_client import SiteClient
from lefttosolve_cli.adapters.wiki_client import WikiClient, WikiClientConfig
from lefttosolve_cli.core import graph as graph_rules
from lefttosolve_cli.core import oma as oma_rules
from lefttosolve_cli.core import wiki as wiki_rules
from lefttosolve_cli.schemas import GraphLink, GraphNode, ToolSettings
from lefttosolve_cli.toon_runtime import (
    ApiError,
    CliError,
    clamp,
    emit,
    fail,
    next_chunk,
    output_schema,
    output_schema_of,
    page,
    short,
)

# ponytail: one CLI module holds 30 thin command shells (flags, one call, TOON).
# Split into cli_wiki/cli_oma/cli_meta if the count passes ~45 or a command grows real logic.
APP_NAME = "lefttosolve-cli"
COMMAND_NAME = "lts-cli"

COMMAND_GROUPS: dict[str, list[str]] = {
    "wiki": [
        "info",
        "search",
        "shape",
        "decl",
        "neighbors",
        "walk",
        "path",
        "graph",
        "problem",
        "problem-decls",
        "frontier",
        "unlocks",
        "library",
        "reuse",
        "reuse-proof",
        "dossier",
        "profiles",
        "profile",
        "usage",
        "impact",
        "physics",
    ],
    "oma": [
        "setup-check",
        "status",
        "competing",
        "open-prs",
        "next",
        "release",
        "brief",
        "explore",
        "check",
        "claims",
        "lint",
        "submit",
    ],
    "meta": ["inspect", "features", "suggest", "show-env"],
}

GROUP_LABELS = {
    "wiki": "Wiki & KG exploration",
    "oma": "oma.sh proof workflow",
    "meta": "Meta & discovery",
}

COMMAND_HINTS: dict[str, str] = {
    "info": "index counters, status mix, build commits (wiki /api/info)",
    "search": "find a lemma by words, a name or a type pattern",
    "shape": "find a lemma by its type shape (Loogle-style pattern)",
    "decl": "one or more declarations by id: signature, file, authors, body",
    "neighbors": "declarations linked to a graph node (1-hop proof dependencies)",
    "walk": "PPR-kernel multi-hop walk around an id, problem or query (no body bloat)",
    "path": "shortest typed path between two nodes, problems or search terms",
    "graph": "global or area Knowledge Graph hubs and cross-domain bridges",
    "problem": "one problem: statement, files, decls (--live adds frontier, unlocks, reuse, PRs)",
    "problem-decls": "every declaration of a problem, bounded page by page",
    "frontier": "problems close to closing, or one problem's provable leaves",
    "unlocks": "the unlock atlas: hypotheses whose proof closes a problem",
    "library": "proved lemmas by mathematical area, then one area's lemmas",
    "reuse": "open hypotheses already solved in another reduction tree",
    "reuse-proof": "the adapted Lean file of one reusable proof",
    "dossier": "an agent-written dossier for a problem, with citations",
    "profiles": "contributors: solutions, reductions, statements, problems",
    "profile": "one contributor, or one of their lists",
    "usage": "how agents used the wiki: totals, channels, daily series",
    "impact": "what the wiki helped land: accepted proofs by kind, agent and day",
    "physics": "the open physics problems and their verification contract",
    "setup-check": "Step 0 pre-flight: repo, gh auth, rejections, competing PRs, leases",
    "status": "local held leases, batch queue and live desk counters",
    "competing": "check /api/pending?view=earliest and GitHub PRs for problem ids",
    "open-prs": "your open rejected pull requests and the action each needs",
    "next": "take a problem from the desk (--problem ID [--exact])",
    "release": "hand a held problem back with an honest reason",
    "brief": "download a problem brief: context, lemmas, references, attempts",
    "explore": "open a scratch Lean file for a held problem and compile it",
    "check": "verify a proof locally: static scan, lake/oma check, axiom audit",
    "claims": "node status + neighbours + open PRs: is someone already on this proof step?",
    "lint": "block a pull request that check-proof will reject (one file per PR)",
    "submit": "check, batch and submit proofs with explicit agent/model credit",
    "inspect": "what this tool is, where it is installed, how many commands",
    "features": "capability matrix: API, desk, Lean, batching, TOON, suggest",
    "suggest": "find the right command from a goal in plain words",
    "show-env": "which environment variables are set (never their values)",
}

INTENT_HINTS: dict[str, str] = {
    "find a lemma by words or by type": "search → shape → decl",
    "navigate multi-hop KG around a topic or node": "walk → path → graph → decl --body",
    "see live progress on a problem": "problem <id> --live → frontier → unlocks",
    "understand a problem": "problem → problem-decls → frontier → unlocks",
    "reuse a proof written elsewhere": "reuse → reuse-proof",
    "see who proved what": "profiles → profile",
    "browse by mathematical area": "library",
    "start a proof session safely": "setup-check → status → competing → next → brief → explore",
    "verify and submit a proof": "claims → check → competing → lint → submit",
    "hand a problem back": "release",
    "debug this CLI": "inspect → features → show-env → suggest",
}

_SCHEMAS: dict[str, str] = {}
_VERSION_FALLBACK = "0.1.0"


class GroupedTyperGroup(TyperGroup):
    """Root help that lists commands by intent, never as one flat list."""

    def format_commands(self, ctx: Any, formatter: Any) -> None:
        """Render COMMAND_GROUPS instead of Click's single Commands section."""
        for group, names in COMMAND_GROUPS.items():
            rows: list[tuple[str, str]] = []
            for name in names:
                command = self.get_command(ctx, name)
                if command is None or command.hidden:
                    continue
                rows.append((name, command.get_short_help_str(limit=110)))
            if rows:
                with formatter.section(GROUP_LABELS[group]):
                    formatter.write_dl(rows)


app = typer.Typer(
    cls=GroupedTyperGroup,
    add_completion=False,
    no_args_is_help=True,
    rich_markup_mode=None,
    pretty_exceptions_enable=False,
    help=(
        "TOON-first CLI for the Left to Solve wiki/KG and the oma.sh proof workflow.\n\n"
        "Discover with `lts-cli suggest \"<goal>\"`, read the contract with `lts-cli inspect` "
        "and `lts-cli features`."
    ),
)


def _version() -> str:
    """Installed distribution version, with a source-tree fallback."""
    try:
        return metadata.version(APP_NAME)
    except metadata.PackageNotFoundError:
        return _VERSION_FALLBACK


def _settings() -> ToolSettings:
    """Environment-backed settings for this invocation."""
    return ToolSettings.from_env(_version())


def _wiki_client() -> WikiClient:
    """The wiki API client."""
    settings = _settings()
    return WikiClient(
        WikiClientConfig(
            base_url=settings.wiki_url,
            agent="lefttosolve-cli",
            timeout=settings.timeout,
        )
    )


def _site_client() -> SiteClient:
    """The desk/problem API client."""
    settings = _settings()
    return SiteClient(settings.site_url, timeout=settings.timeout, user_agent=settings.user_agent)


def _repo(repo_dir: str | None) -> oma_adapter.Repo:
    """Locate the oma checkout from --repo-dir, LTS_OMA_DIR or the cwd."""
    settings = _settings()
    return oma_adapter.locate_repo(repo_dir, env_dir=settings.oma_dir)


def _handle(explicit: str | None) -> str:
    """Resolve the GitHub handle from --handle or gh auth."""
    if explicit:
        return explicit
    handle = oma_adapter.gh_handle()
    if not handle:
        fail("gh", "gh is not signed in", "ask the owner to run: gh auth login")
    return handle


def _command(fn: Any) -> Any:
    """Turn classified exceptions into the one-line CLI error contract."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except CliError as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(1) from exc
        except ApiError as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(1) from exc
        except OmaError as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(1) from exc

    return wrapper


def _register(name: str) -> Any:
    """Register one command under its stable name and record its schema."""

    def decorate(fn: Any) -> Any:
        wrapped = _command(fn)
        schema = output_schema_of(wrapped) or "~"
        help_text = COMMAND_HINTS.get(name, "")
        if schema != "~":
            help_text = f"{help_text}\n\nOutputs: {schema}"
        app.command(name, help=help_text)(wrapped)
        _SCHEMAS[name] = schema
        return wrapped

    return decorate


def _all_commands() -> list[str]:
    """Every registered command, in group order."""
    return [name for names in COMMAND_GROUPS.values() for name in names]


def _group_of(name: str) -> str:
    """The intent group of one command."""
    for group, names in COMMAND_GROUPS.items():
        if name in names:
            return group
    return "meta"


def _fan_out(items: list[str], worker: Any, workers: int = 4) -> list[tuple[str, Any, str | None]]:
    """Run one blocking lookup per input, bounded, keeping order and per-item errors."""
    if len(items) == 1:
        try:
            return [(items[0], worker(items[0]), None)]
        except (ApiError, OmaError, ValueError) as exc:
            return [(items[0], None, str(exc))]
    results: list[tuple[str, Any, str | None]] = []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items)))) as pool:
        futures = [(item, pool.submit(worker, item)) for item in items]
        for item, future in futures:
            try:
                results.append((item, future.result(), None))
            except (ApiError, OmaError, ValueError) as exc:
                results.append((item, None, str(exc)))
    return results


def _search_filter(status: str | None) -> str:
    """The filter to repeat in a next-chunk hint (offset and limit come from next_chunk)."""
    return f" --status {status}" if status else ""


def _run_search(
    queries: list[str],
    *,
    status: str | None,
    mode: str | None,
    limit: int,
    offset: int,
    workers: int,
    command: str,
) -> None:
    """Search one query flat, or several queries as one flat envelope."""
    if status and status not in wiki_rules.SEARCH_STATUSES:
        fail("tool", f"unknown status {status!r}", "use one of: " + ", ".join(wiki_rules.SEARCH_STATUSES))
    search_mode: Literal["auto", "text", "shape"] | None = None
    if mode is not None:
        if mode not in wiki_rules.SEARCH_MODES:
            fail("tool", f"unknown mode {mode!r}", "use one of: " + ", ".join(wiki_rules.SEARCH_MODES))
        search_mode = mode
    client = _wiki_client()
    results = _fan_out(
        queries,
        lambda query: client.search(
            query, status=status, mode=search_mode, limit=limit, offset=offset
        ),
        workers,
    )
    if len(queries) == 1:
        query, payload, error = results[0]
        if error is not None:
            fail("api", error, f'lts-cli {command} "{query}"')
        view = wiki_rules.search_view(payload, query)
        view["offset"] = offset
        view["next"] = next_chunk(
            f'lts-cli {command} "{query}"{_search_filter(status)}',
            offset,
            limit,
            len(payload.hits),
            None if payload.has_more else offset + len(payload.hits),
        )
        emit(view)
        return
    hits: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    continuations: list[dict[str, Any]] = []
    for query, payload, error in results:
        if error is not None:
            errors.append({"query": query, "error": error})
            continue
        hits.extend({"query": query, **wiki_rules.hit_row(hit)} for hit in payload.hits)
        if payload.has_more:
            continuations.append(
                {
                    "query": query,
                    "command": f'lts-cli {command} "{query}"{_search_filter(status)}',
                }
            )
    emit(
        {
            "queries": len(queries),
            "ok": len(results) - len(errors),
            "failed": len(errors),
            "hits": hits,
            "next": continuations,
            "errors": errors,
        }
    )


# --- meta -------------------------------------------------------------------------


@_register("inspect")
@output_schema(
    "tool,command,version,package_dir,entrypoint,skill,commands,groups{},wiki_url,site_url,upstream_repo,oma_dir,output,suggest"
)
def inspect() -> None:
    """What this tool is, where it is installed, and how many commands it has.

    Outputs: tool,command,version,package_dir,entrypoint,skill,commands,groups{}
    """
    package_dir = Path(__file__).resolve().parent
    repo_root = package_dir.parent.parent
    skill = repo_root / "SKILL.md"
    settings = _settings()
    emit(
        {
            "tool": APP_NAME,
            "command": COMMAND_NAME,
            "version": _version(),
            "package_dir": str(package_dir),
            "entrypoint": "lefttosolve_cli.cli:main",
            "skill": str(skill) if skill.is_file() else "~",
            "commands": len(_all_commands()),
            "groups": {group: len(names) for group, names in COMMAND_GROUPS.items()},
            "wiki_url": settings.wiki_url,
            "site_url": settings.site_url,
            "upstream_repo": settings.upstream_repo,
            "oma_dir": str(settings.oma_dir) if settings.oma_dir else "~ (use --repo-dir or LTS_OMA_DIR)",
            "output": "TOON only (python-toon): no --json, no --human, no rich",
            "suggest": 'lts-cli suggest "<goal>"',
        }
    )


@_register("features")
@output_schema("tool,version,features[]{name,status,detail},commands,groups{},tools{}")
def features() -> None:
    """Capability matrix: what this build can do, and what it needs installed.

    Outputs: features[]{name,status,detail}, commands, tools{}
    """
    tools = oma_adapter.tool_status()
    lake = tools.get("lake", "missing") != "missing"
    gh = tools.get("gh", "missing") != "missing"
    features_rows = [
        {
            "name": "toon output",
            "status": "on",
            "detail": "python-toon on stdout; no --json/--human/--format, no rich",
        },
        {
            "name": "output schemas",
            "status": "on",
            "detail": f"{sum(1 for s in _SCHEMAS.values() if s != '~')}/{len(_SCHEMAS)} commands declare one",
        },
        {
            "name": "progressive disclosure",
            "status": "on",
            "detail": f"COMMAND_GROUPS={len(COMMAND_GROUPS)} INTENT_HINTS={len(INTENT_HINTS)} suggest=rapidfuzz",
        },
        {"name": "wiki api", "status": "on", "detail": _settings().wiki_url},
        {"name": "site/desk api", "status": "on", "detail": _settings().site_url},
        {
            "name": "desk leases",
            "status": "ready" if gh else "needs gh",
            "detail": "next/release/brief/explore through tools/oma.sh" if gh else "install and sign in to gh",
        },
        {
            "name": "lean check",
            "status": "ready" if lake else "needs lake",
            "detail": "lake env lean + #print axioms, or tools/oma.sh check" if lake else "install elan/lake and run tools/oma.sh setup",
        },
        {
            "name": "axiom audit",
            "status": "ready" if lake else "needs lake",
            "detail": "propext, Classical.choice, Quot.sound allowed; others rejected",
        },
        {
            "name": "competing PR check",
            "status": "on",
            "detail": "competing & problem --live query /api/pending?view=earliest + GitHub",
        },
        {
            "name": "batched submit",
            "status": "on",
            "detail": "OMA_BATCH=1, OMA_AGENT/OMA_MODEL explicit, --ignore-order (--force), skipped-item detection",
        },
        {
            "name": "site submit",
            "status": "on (key required)",
            "detail": "OMA_SUBMIT=site signs the manifest with OMA_SSH_KEY",
        },
        {
            "name": "offline leases",
            "status": "on",
            "detail": "offline-* leases are detected and released locally",
        },
        {
            "name": "multi-id lookup",
            "status": "on",
            "detail": "decl, neighbors, problem, search, shape, frontier accept lists",
        },
        {
            "name": "kg navigation",
            "status": "on",
            "detail": "walk (PPR kernel k-hop), path (BFS), graph (hubs & bridges)",
        },
        {"name": "telemetry", "status": "none", "detail": "this standalone package carries no telemetry"},
    ]
    emit(
        {
            "tool": APP_NAME,
            "version": _version(),
            "features": features_rows,
            "commands": len(_all_commands()),
            "groups": {group: len(names) for group, names in COMMAND_GROUPS.items()},
            "tools": tools,
        }
    )


@_register("suggest")
@output_schema("goal,matches[]{command,score,group,hint}")
def suggest(
    goal: Annotated[
        str | None,
        typer.Argument(help="What you want to do, in plain words. Omit to list intents."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=20, help="Matches to show.")] = 5,
) -> None:
    """Find the right command from a goal in plain words (rapidfuzz).

    Outputs: goal,matches[]{command,score,group,hint}
    """
    if not goal:
        emit(
            {
                "intents": [{"goal": key, "path": value} for key, value in INTENT_HINTS.items()],
                "groups": COMMAND_GROUPS,
                "tip": 'lts-cli suggest "verify a proof"',
            }
        )
        return
    goal_lower = goal.lower()
    goal_tokens = {tok for tok in goal_lower.replace("-", " ").split() if len(tok) > 1}
    scored: list[tuple[str, float]] = []
    for name in _all_commands():
        hint = COMMAND_HINTS.get(name, "")
        text_score = fuzz.token_set_ratio(goal_lower, f"{name} {hint}".lower())
        name_tokens = set(name.replace("-", " ").split())
        overlap = len(goal_tokens & name_tokens)
        score = min(100.0, text_score * 0.85 + overlap * 25.0)
        scored.append((name, score))
    scored.sort(key=lambda item: (-item[1], item[0]))
    top = scored[: clamp(limit, 1, 20)]
    emit(
        {
            "goal": goal,
            "matches": [
                {
                    "command": name,
                    "score": round(score, 1),
                    "group": _group_of(name),
                    "hint": COMMAND_HINTS.get(name, ""),
                }
                for name, score in top
            ],
        }
    )


@_register("show-env")
@output_schema("env[]{name,purpose,status},config_files")
def show_env() -> None:
    """Which environment variables this tool reads and whether each is set.

    Never prints a value, a prefix or a length.

    Outputs: env[]{name,purpose,status},config_files
    """
    variables = [
        ("LTS_WIKI_URL", "wiki API base (default https://wiki.lefttosolve.com)"),
        ("LTS_SITE_URL", "desk/problem API base (default https://lefttosolve.com)"),
        ("LTS_OMA_DIR", "open-math-agents checkout used when --repo-dir is absent"),
        ("LTS_UPSTREAM_REPO", "GitHub repository slug (default lefttosolve2/open-math-agents)"),
        ("LTS_TIMEOUT", "HTTP timeout in seconds (default 20)"),
        ("OMA_AGENT", "credit: agent name written in pull requests"),
        ("OMA_MODEL", "credit: model id written in pull requests"),
        ("OMA_SSH_KEY", "key that signs site submissions (default ~/.ssh/id_ed25519)"),
        ("OMA_SUBMIT", "submission mode: shadow or site"),
        ("OMA_BATCH", "1 keeps files in one batch, 0 sends one PR per file"),
        ("OMA_BATCH_MAX", "files per batch before it is sent (default 20)"),
        ("OMA_BATCH_MINUTES", "minutes before a waiting batch is sent (default 60)"),
    ]
    emit(
        {
            "env": [
                {
                    "name": name,
                    "purpose": purpose,
                    "status": "set" if os.environ.get(name) else "missing",
                }
                for name, purpose in variables
            ],
            "config_files": "none: this tool reads no configuration file, only the environment",
        }
    )


# --- wiki -------------------------------------------------------------------------


@_register("info")
@output_schema("decls,problems,files{},status{},lts_commit,upstream_commit,built_at,failures")
def info() -> None:
    """Index counters, status mix and the commits the wiki was built from.

    Outputs: decls,problems,files{},status{},lts_commit,upstream_commit,built_at,failures
    """
    emit(wiki_rules.info_view(_wiki_client().info(), None))


@_register("search")
@output_schema("query,mode,count,has_more,hits[]{id,name,kind,status,sig,file,problem},next")
def search(
    queries: Annotated[
        list[str],
        typer.Argument(help="Words, a name or a type pattern. Several queries are fanned out."),
    ],
    status: Annotated[
        str | None,
        typer.Option("--status", "-s", help="proved|solved|open|definition|unverified|sorry"),
    ] = None,
    mode: Annotated[str | None, typer.Option("--mode", "-m", help="text|shape|auto")] = None,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
    workers: Annotated[int, typer.Option("--workers", "-w", min=1, max=6)] = 4,
) -> None:
    """Find a lemma by words, a name or a type pattern.

    Outputs: query,mode,count,has_more,hits[]{id,name,kind,status,sig,file,problem},next
    """
    _run_search(
        queries,
        status=status,
        mode=mode,
        limit=limit,
        offset=offset,
        workers=workers,
        command="search",
    )


@_register("shape")
@output_schema("query,mode,count,has_more,hits[]{id,name,kind,status,sig,file,problem},candidates,checked,next")
def shape(
    patterns: Annotated[
        list[str],
        typer.Argument(help="A type pattern, as in Loogle: 'Nat.Prime p → p ∣ a * b → _'."),
    ],
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
    workers: Annotated[int, typer.Option("--workers", "-w", min=1, max=6)] = 4,
) -> None:
    """Find a lemma by its type shape (Loogle-style pattern).

    Outputs: query,mode,count,has_more,hits[]{id,name,kind,status,sig,file,problem},candidates,checked,next
    """
    _run_search(
        patterns,
        status=None,
        mode="shape",
        limit=limit,
        offset=offset,
        workers=workers,
        command="shape",
    )


@_register("decl")
@output_schema("id,name,kind,status,signature,file,problem,authors[],body?,copy?")
def decl(
    ids: Annotated[list[str], typer.Argument(help="One or more declaration ids (from search).")],
    body: Annotated[bool, typer.Option("--body", help="Print the declaration body.")] = False,
    copy: Annotated[bool, typer.Option("--copy", help="Print the credit line and copy-ready block.")] = False,
    body_limit: Annotated[int, typer.Option("--body-limit", min=200, max=200_000)] = 4000,
) -> None:
    """One or more declarations by id: signature, file, authors, optional body.

    Outputs: id,name,kind,status,signature,file,problem,authors[],body?,copy?
    """
    if len(ids) > 1 and (body or copy):
        fail("tool", "--body/--copy print one declaration at a time", f"lts-cli decl {ids[0]} --body")
    client = _wiki_client()
    results = _fan_out(ids, client.decl)
    errors = [{"id": item, "error": error} for item, _, error in results if error is not None]
    if len(ids) == 1:
        if errors:
            fail("api", errors[0]["error"], f'lts-cli search "{ids[0]}"')
        _, payload, _ = results[0]
        emit(wiki_rules.decl_view(payload, show_body=body, show_copy=copy, body_limit=body_limit))
        return
    emit(
        {
            "count": len(results) - len(errors),
            "failed": len(errors),
            "decls": [
                {
                    "id": payload.id,
                    "name": short(payload.name, 60),
                    "kind": payload.kind,
                    "status": payload.status,
                    "file": payload.file or "~",
                    "problem": payload.problem_id or "~",
                    "copies": payload.copies,
                    "authors": ",".join(a.get("handle", "~") for a in payload.authors) or "~",
                }
                for _, payload, error in results
                if error is None
            ],
            "errors": errors,
        }
    )


@_register("neighbors")
@output_schema("decl,status,file,relation,target,uses[],used_by[],used_by_total,proved_by[],reduced_by[],copies,next")
def neighbors(
    nodes: Annotated[list[str], typer.Argument(help="One or more declaration ids.")],
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """What a declaration uses, what uses it, what it proves or reduces.

    Outputs: decl,status,file,relation,target,uses[],used_by[],used_by_total,proved_by[],reduced_by[],copies,next
    """
    client = _wiki_client()
    results = _fan_out(nodes, client.neighbors)
    errors = [{"decl": item, "error": error} for item, _, error in results if error is not None]

    def row(hit: Any) -> dict[str, Any]:
        return {
            "id": hit.id,
            "name": short(hit.name, 60),
            "kind": hit.kind,
            "status": hit.status,
            "sig": short(hit.signature, 90),
        }

    if len(nodes) == 1:
        if errors:
            fail("api", errors[0]["error"], f'lts-cli search "{nodes[0]}"')
        _, payload, _ = results[0]
        emit(
            {
                "decl": f"{payload.decl.id} {payload.decl.name}",
                "status": payload.decl.status,
                "file": payload.decl.file or "~",
                "relation": payload.relation or "~",
                "target": short(payload.target, 120),
                "uses": [row(hit) for hit in payload.uses],
                "used_by": [row(hit) for hit in payload.used_by],
                "used_by_total": payload.used_by_total,
                "proved_by": [row(hit) for hit in payload.proved_by],
                "reduced_by": [row(hit) for hit in payload.reduced_by],
                "copies": len(payload.copies),
                "next": f"lts-cli decl {payload.decl.id} --body",
            }
        )
        return
    flat: list[dict[str, Any]] = []
    for node, payload, error in results:
        if error is not None:
            continue
        for relation, hits in (
            ("uses", payload.uses),
            ("used_by", payload.used_by),
            ("proved_by", payload.proved_by),
            ("reduced_by", payload.reduced_by),
        ):
            for hit in hits[:limit]:
                flat.append({"from": node, "relation": relation, **row(hit)})
    emit(
        {
            "count": len(nodes) - len(errors),
            "failed": len(errors),
            "relations": flat,
            "errors": errors,
        }
    )


def _merge_neighbor_payload(
    nodes_map: dict[str, GraphNode],
    links_seen: dict[tuple[str, str, str], GraphLink],
    payload: Any,
) -> list[str]:
    """Fold a NeighborGraph payload into deduped nodes/links; return neighbor ids."""
    discovered: list[str] = []
    center_hit = payload.decl
    cid = str(center_hit.id)
    nodes_map.setdefault(
        cid,
        GraphNode(
            id=center_hit.id,
            label=center_hit.name or cid,
            kind=center_hit.kind,
            status=center_hit.status,
            file=center_hit.file,
            problem_id=center_hit.problem_id,
        ),
    )
    for rel_kind, hits in (
        ("uses", payload.uses),
        ("usedBy", payload.used_by),
        ("provedBy", payload.proved_by),
        ("reducedBy", payload.reduced_by),
    ):
        for hit in hits:
            hid = str(hit.id)
            discovered.append(hid)
            nodes_map.setdefault(
                hid,
                GraphNode(
                    id=hit.id,
                    label=hit.name or hid,
                    kind=hit.kind,
                    status=hit.status,
                    file=hit.file,
                    problem_id=hit.problem_id,
                ),
            )
            src, dst = (cid, hid) if rel_kind == "uses" else (hid, cid)
            edge_key = (src, dst, rel_kind)
            links_seen.setdefault(edge_key, GraphLink(source=src, target=dst, kind=rel_kind))
    return discovered


def _resolve_graph_seeds(
    client: WikiClient, query_or_id: str, *, seed_limit: int = 3
) -> tuple[list[str], str]:
    """Resolve a numeric decl id, problem id, or text query into declaration seed ids."""
    raw = query_or_id.strip()
    if raw.isdigit():
        return [raw], "decl"
    if "." in raw or raw.startswith(("mo-", "oeis-", "arxiv-")):
        try:
            pdecls = client.problem_decls(raw, limit=seed_limit)
            if pdecls.decls:
                return [str(d.id) for d in pdecls.decls], "problem"
        except ApiError:
            pass
    hits = client.search(raw, limit=seed_limit).hits
    if hits:
        return [str(h.id) for h in hits], "search"
    fail("api", f"no declaration or problem found for {raw!r}", f'lts-cli search "{raw}"')


def _gather_subgraph(
    client: WikiClient,
    seeds: list[str],
    *,
    max_hops: int = 2,
    expand_cap: int = 6,
) -> tuple[list[GraphNode], list[GraphLink]]:
    """Collect a bounded multi-hop ego-graph via /api/graph/<id> and /api/neighbors/<id>."""
    nodes_map: dict[str, GraphNode] = {}
    links_seen: dict[tuple[str, str, str], GraphLink] = {}
    expanded: set[str] = set()
    frontier: list[str] = []

    numeric_seeds = [s for s in seeds if str(s).isdigit()][:4]
    with ThreadPoolExecutor(max_workers=4) as pool:
        graph_futs = [pool.submit(client.graph, int(s)) for s in numeric_seeds]
        nbr_futs = [(s, pool.submit(client.neighbors, int(s))) for s in numeric_seeds]
        for fut in graph_futs:
            try:
                gp = fut.result()
            except ApiError:
                continue
            for n in gp.nodes:
                nid = str(n.id)
                nodes_map.setdefault(nid, n)
                if nid not in seeds:
                    frontier.append(nid)
            for lk in gp.links:
                links_seen.setdefault((str(lk.source), str(lk.target), lk.kind), lk)
        for sid, fut in nbr_futs:
            expanded.add(sid)
            try:
                nb = fut.result()
            except ApiError:
                continue
            frontier.extend(_merge_neighbor_payload(nodes_map, links_seen, nb))

    if max_hops >= 2 and expand_cap > 0:
        to_expand = [
            nid for nid in dict.fromkeys(frontier) if nid not in expanded and nid.isdigit()
        ][:expand_cap]
        if to_expand:
            with ThreadPoolExecutor(max_workers=4) as pool:
                more_futs = [(nid, pool.submit(client.neighbors, int(nid))) for nid in to_expand]
                for nid, fut in more_futs:
                    expanded.add(nid)
                    try:
                        nb = fut.result()
                    except ApiError:
                        continue
                    _merge_neighbor_payload(nodes_map, links_seen, nb)

    return list(nodes_map.values()), list(links_seen.values())


@_register("walk")
@output_schema("seed_input,resolved_via,seeds[],gamma,max_hops,reached,shown,omitted,edge_count,by_hop{},by_kind{},nodes[]{id,hop,score,degree,via_kind,via_from,kind,status,label,problem},next")
def walk(
    seed: Annotated[
        str,
        typer.Argument(help="Declaration id (74616), problem id, or search words."),
    ],
    hops: Annotated[int, typer.Option("--hops", "-H", min=1, max=3, help="Traversal depth (1-3).")] = 2,
    gamma: Annotated[
        float,
        typer.Option("--gamma", "-g", min=0.1, max=0.95, help="PPR kernel bandwidth (0.1=local, 0.8=wide)."),
    ] = 0.5,
    hub_penalty: Annotated[
        float,
        typer.Option("--hub-penalty", min=0.0, max=1.0, help="Degree dampening against super-hubs."),
    ] = 0.5,
    edge_kind: Annotated[
        list[str] | None,
        typer.Option("--edge-kind", help="Filter edges: uses, usedBy, proves, reduces, same, shared, cross."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=50)] = 15,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
    expand_cap: Annotated[
        int, typer.Option("--expand-cap", min=0, max=16, help="Max frontier nodes expanded on hop>=2.")
    ] = 6,
    exclude_seeds: Annotated[
        bool, typer.Option("--exclude-seeds", help="Omit hop-0 seed nodes from the ranked output.")
    ] = False,
) -> None:
    """Multi-scale PPR kernel walk from an id, problem or query (SOTA context-efficient).

    Outputs: seed_input,resolved_via,seeds[],gamma,max_hops,reached,shown,omitted,edge_count,by_hop{},by_kind{},nodes[]{id,hop,score,degree,via_kind,via_from,kind,status,label,problem},next
    """
    client = _wiki_client()
    seeds, resolved_via = _resolve_graph_seeds(client, seed)
    nodes, links = _gather_subgraph(client, seeds, max_hops=hops, expand_cap=expand_cap)
    summary = graph_rules.k_hop_walk(
        links,
        nodes,
        seeds,
        max_hops=hops,
        gamma=gamma,
        hub_penalty=hub_penalty,
        limit=limit,
        offset=offset,
        edge_kinds=edge_kind,
        exclude_seeds=exclude_seeds,
    )
    first_non_seed = next((row["id"] for row in summary["nodes"] if row["hop"] > 0), seeds[0])
    next_hint = (
        f'lts-cli walk "{seed}" --hops {hops} --offset {offset + summary["shown"]} --limit {limit}'
        if summary["omitted"] > 0
        else f"lts-cli decl {first_non_seed} --body"
    )
    emit(
        {
            "seed_input": seed,
            "resolved_via": resolved_via,
            **summary,
            "next": next_hint,
        }
    )


@_register("path")
@output_schema("source,target,resolved_mode,found,hops,steps[]{from,to,kind,from_label,to_label},next")
def path(
    source: Annotated[str, typer.Argument(help="Start declaration id, problem id, or query.")],
    target: Annotated[str, typer.Argument(help="Target declaration id, problem id, or query.")],
    edge_kind: Annotated[
        list[str] | None, typer.Option("--edge-kind", help="Restrict traversed edge kinds.")
    ] = None,
    max_expand: Annotated[
        int, typer.Option("--max-expand", min=0, max=16, help="Frontier expansions per side when disconnected.")
    ] = 6,
) -> None:
    """Shortest typed path between two declarations, problems or concepts.

    Outputs: source,target,resolved_mode,found,hops,steps[]{from,to,kind,from_label,to_label},next
    """
    client = _wiki_client()
    # Try problem-level global graph directly when both inputs are non-numeric ids.
    if not source.strip().isdigit() and not target.strip().isdigit():
        gp = client.graph(limit=500)
        node_ids = {str(n.id) for n in gp.nodes}
        if source.strip() in node_ids and target.strip() in node_ids:
            res = graph_rules.shortest_path_steps(
                gp.links, gp.nodes, source.strip(), target.strip(), edge_kinds=edge_kind
            )
            emit(
                {
                    **res,
                    "resolved_mode": "problem_graph",
                    "next": f"lts-cli problem {target.strip()}",
                }
            )
            return

    src_seeds, _ = _resolve_graph_seeds(client, source, seed_limit=1)
    dst_seeds, _ = _resolve_graph_seeds(client, target, seed_limit=1)
    src_id, dst_id = src_seeds[0], dst_seeds[0]
    nodes, links = _gather_subgraph(
        client, [src_id, dst_id], max_hops=2 if max_expand > 0 else 1, expand_cap=max_expand
    )
    res = graph_rules.shortest_path_steps(links, nodes, src_id, dst_id, edge_kinds=edge_kind)
    next_hint = (
        f"lts-cli decl {src_id} {dst_id}"
        if res["found"]
        else f"lts-cli walk {src_id} --hops 3"
    )
    emit({**res, "resolved_mode": "decl_graph", "next": next_hint})


@_register("graph")
@output_schema("scope,nodes_total,links_total,landmarks[]{id,role,score,degree,cross_degree,weight,kind,status,label,problem},next")
def graph(
    node: Annotated[
        str | None, typer.Argument(help="Optional declaration id (or query) to centre the graph on.")
    ] = None,
    area: Annotated[str | None, typer.Option("--area", "-a", help="MSC area code (e.g. 11).")] = None,
    areas: Annotated[bool, typer.Option("--areas", help="Show the MSC area-level bridge graph.")] = False,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 15,
) -> None:
    """Global or area Knowledge Graph: salient hubs and cross-domain bridges.

    Outputs: scope,nodes_total,links_total,landmarks[]{id,role,score,degree,cross_degree,weight,kind,status,label,problem},next
    """
    client = _wiki_client()
    if areas:
        payload = client.graph_areas()
        scope = "areas"
        next_hint = "lts-cli graph --area 11"
    elif area is not None:
        payload = client.graph_area(area, limit=max(50, limit * 5))
        scope = f"area:{area}"
        next_hint = f"lts-cli library {area}"
    elif node is not None:
        seeds, _ = _resolve_graph_seeds(client, node, seed_limit=1)
        payload = client.graph(int(seeds[0]))
        scope = f"node:{seeds[0]}"
        next_hint = f"lts-cli walk {seeds[0]} --hops 2"
    else:
        payload = client.graph(limit=max(50, limit * 5))
        scope = "global"
        next_hint = "lts-cli graph --areas"

    landmarks = graph_rules.salient_landmarks(payload.links, payload.nodes, limit=limit)
    top_id = str(landmarks[0]["id"]) if landmarks else "~"
    if scope == "global" and top_id != "~":
        next_hint = f"lts-cli problem {top_id} --live"
    emit(
        {
            "scope": scope,
            "nodes_total": len(payload.nodes),
            "links_total": len(payload.links),
            "landmarks": landmarks,
            "next": next_hint,
        }
    )


def _gather_problem_live(
    client: WikiClient,
    site_client: SiteClient,
    problem_id: str,
) -> dict[str, Any]:
    """Fetch frontier, unlocks, reuse, earliest and competing open PRs for one problem."""
    frontier_data: dict[str, Any] = {"status": "none"}
    unlock_rows: list[dict[str, Any]] = []
    reuse_rows: list[dict[str, Any]] = []
    competing: dict[str, Any] = {"open_prs": "~", "earliest_prs": []}
    paths = oma_rules.submission_paths_for_ids([problem_id])

    with ThreadPoolExecutor(max_workers=5) as pool:
        f_fut = pool.submit(client.frontier_problem, problem_id)
        u_fut = pool.submit(client.unlocks, problem=problem_id, state="next", limit=5)
        r_fut = pool.submit(client.reuse, problem=problem_id, limit=5)
        pr_fut = pool.submit(oma_adapter.search_competing_prs, [problem_id])
        e_fut = pool.submit(site_client.earliest, paths)

        try:
            f_item = f_fut.result()
            first_leaf = f_item.leaves[0] if f_item.leaves else None
            reuse_open = next(
                (lf.reuse_open_id for lf in f_item.leaves if lf.reuse_open_id is not None),
                None,
            )
            frontier_data = {
                "ready": f_item.ready,
                "open_needed": f_item.open_needed,
                "leaves": len(f_item.leaves),
                "activity": f_item.activity,
                "reduced": f_item.reduced,
                "settled": f_item.settled,
                "next_leaf": (first_leaf.node or first_leaf.name) if first_leaf else "~",
                "reuse_open": reuse_open if reuse_open is not None else "~",
            }
        except ApiError:
            pass
        try:
            u_page = u_fut.result()
            unlock_rows = [
                {
                    "node": row.node or "~",
                    "state": row.state,
                    "decl": row.node_decl_id if row.node_decl_id is not None else "~",
                    "reduction": (
                        (row.reduction.get("target") or row.reduction.get("name") or "~")
                        if isinstance(row.reduction, dict)
                        else (row.reduction or "~")
                    ),
                }
                for row in u_page.items
            ]
        except ApiError:
            pass
        try:
            r_page = r_fut.result()
            reuse_rows = [
                {
                    "open": r.open_id,
                    "state": r.state,
                    "ok": r.ok,
                    "proof_file": short(r.proof_file, 60),
                }
                for r in r_page.candidates
            ]
        except ApiError:
            pass
        try:
            prs = pr_fut.result()
            if prs:
                pr = prs[0]
                competing = {
                    "open_prs": pr.total,
                    "error": pr.error or "~",
                    "urls": [
                        str(it.get("html_url") or it.get("url") or "~")
                        for it in pr.items[:3]
                    ],
                }
        except Exception as exc:  # noqa: BLE001
            competing = {"open_prs": "~", "error": str(exc)}
        try:
            earliest_list = e_fut.result()
            competing["earliest_prs"] = [
                it.to_toon_row(["path", "pr", "by", "url"]) for it in earliest_list
            ]
        except Exception:  # noqa: BLE001
            competing["earliest_prs"] = []

    return {
        "frontier": frontier_data,
        "unlocks_next": unlock_rows,
        "reuse_candidates": reuse_rows,
        "github": competing,
    }


@_register("problem")
@output_schema("problem,title,source,upstream,statement,lean,files_total,decls_total,progress,files[],decls[],live?,next")
def problem(
    ids: Annotated[list[str], typer.Argument(help="One or more problem ids.")],
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    live: Annotated[
        bool,
        typer.Option("--live", help="Include live developments: frontier, unlocks, reuse and open PRs."),
    ] = False,
) -> None:
    """One problem: statement, Lean target, files and a bounded declaration list.

    Outputs: problem,title,source,upstream,statement,lean,files_total,decls_total,progress,files[],decls[],decls_shown,live?,next
    """
    client = _wiki_client()
    if live and len(ids) > 1:
        fail("tool", "--live handles one problem at a time", f"lts-cli problem {ids[0]} --live")
    results = _fan_out(ids, client.problem)
    errors = [{"problem": item, "error": error} for item, _, error in results if error is not None]
    if len(ids) == 1:
        if errors:
            fail("api", errors[0]["error"], f"lts-cli search \"{ids[0]}\"")
        _, payload, _ = results[0]
        view = wiki_rules.problem_view(payload)
        view["decls"] = view["decls"][:limit]
        view["decls_shown"] = len(view["decls"])
        if live:
            view["live"] = _gather_problem_live(client, _site_client(), ids[0])
        view["next"] = (
            f"lts-cli walk {ids[0]} --hops 2"
            if live
            else (
                f"lts-cli problem-decls {ids[0]} --limit 25"
                if payload.total_decls > len(view["decls"])
                else f"lts-cli reuse --problem {ids[0]}"
            )
        )
        emit(view)
        return
    emit(
        {
            "count": len(results) - len(errors),
            "failed": len(errors),
            "problems": [
                {
                    "problem": payload.problem.id,
                    "title": short(payload.problem.title, 60),
                    "source": payload.problem.source or "~",
                    "files": payload.total_files,
                    "decls": payload.total_decls,
                    "open": payload.progress.get("open", "~"),
                    "solved": payload.progress.get("solved", "~"),
                }
                for _, payload, error in results
                if error is None
            ],
            "errors": errors,
        }
    )


@_register("problem-decls")
@output_schema("problem,offset,limit,total,shown,decls[]{id,name,kind,status,sig,file},next")
def problem_decls(
    problem_id: Annotated[str, typer.Argument(help="The problem id.")],
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 25,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """Every declaration of a problem, bounded page by page.

    Outputs: problem,offset,limit,total,shown,decls[]{id,name,kind,status,sig,file},next
    """
    payload = _wiki_client().problem_decls(problem_id, limit=limit, offset=offset)
    decls = payload.decls
    total = int(payload.total or 0) if payload.total is not None else None
    emit(
        {
            "problem": problem_id,
            "offset": payload.offset,
            "limit": payload.limit,
            "total": total if total is not None else "~",
            "shown": len(decls),
            "decls": [wiki_rules.hit_row(item) for item in decls],
            "next": next_chunk(
                f"lts-cli problem-decls {problem_id}",
                offset,
                limit,
                len(decls),
                None if payload.has_more else offset + len(decls),
            ),
        }
    )


@_register("frontier")
@output_schema("problem,title,ready,open_needed,leaves,activity,reduced,settled,disproved,open,solved,next_leaf,reuse_open")
def frontier(
    ids: Annotated[
        list[str] | None,
        typer.Argument(help="Optional problem ids. Omit for the global frontier."),
    ] = None,
    q: Annotated[str | None, typer.Option("--q", help="Filter by problem id or title.")] = None,
    max_open: Annotated[int, typer.Option("--max-open", min=0, max=20)] = 1,
    ready: Annotated[bool, typer.Option("--ready", help="Only problems with a ready leaf.")] = False,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """Problems close to closing, or one problem's provable leaves.

    Outputs: problem,title,ready,open_needed,leaves,activity,reduced,settled,disproved,open,solved,next_leaf,reuse_open
    """
    client = _wiki_client()
    if ids:
        results = _fan_out(ids, client.frontier_problem)
        errors = [{"problem": item, "error": error} for item, _, error in results if error]
        emit(
            {
                "count": len(ids) - len(errors),
                "failed": len(errors),
                "problems": [
                    wiki_rules.frontier_row(payload) for _, payload, error in results if error is None
                ],
                "errors": errors,
            }
        )
        return
    payload = client.frontier(
        q=q, max_open=max_open, ready=True if ready else None, limit=limit, offset=offset
    )
    command = f"lts-cli frontier --max-open {max_open}" + (f' --q "{q}"' if q else "") + (" --ready" if ready else "")
    emit(
        {
            "max_open": max_open,
            "ready": ready,
            "q": q or "~",
            "offset": offset,
            "limit": limit,
            "shown": len(payload.items),
            "problems": [wiki_rules.frontier_row(item) for item in payload.items],
            "next": next_chunk(
                command,
                offset,
                limit,
                len(payload.items),
                offset + len(payload.items) if len(payload.items) < limit else None,
            ),
        }
    )


@_register("unlocks")
@output_schema("state,total,offset,limit,shown,problems[]{problem,title,state,node,decl,reduction,proof_at},next")
def unlocks(
    state: Annotated[str, typer.Option("--state", help="all|ready|next")] = "all",
    problem: Annotated[str | None, typer.Option("--problem", help="Filter one problem.")] = None,
    node: Annotated[str | None, typer.Option("--node", help="Filter one hypothesis node.")] = None,
    q: Annotated[str | None, typer.Option("--q", help="Filter by title or id.")] = None,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
    map_view: Annotated[
        bool, typer.Option("--map", help="Read the whole atlas map instead of one list page.")
    ] = False,
) -> None:
    """The unlock atlas: hypotheses whose proof closes a problem.

    Outputs: state,total,offset,limit,shown,problems[]{problem,title,state,node,decl,reduction,proof_at},next
    """
    if state not in ("all", "ready", "next"):
        fail("tool", f"unknown state {state!r}", "use one of: all, ready, next")
    client = _wiki_client()
    if map_view:
        entries = client.unlocks_map().problems
        if problem:
            entries = [e for e in entries if problem.lower() in (e.problem_id or "").lower()]
        if node:
            entries = [e for e in entries if node.lower() in (e.node or "").lower()]
        if q:
            needle = q.lower()
            entries = [
                e
                for e in entries
                if needle in ((e.title or "") + " " + (e.problem_id or "")).lower()
            ]
        shown, has_more = page(entries, limit, offset)
        emit(
            {
                "state": "map",
                "total": len(entries),
                "offset": offset,
                "limit": limit,
                "shown": len(shown),
                "problems": [wiki_rules.unlock_row(item) for item in shown],
                "next": next_chunk(
                    "lts-cli unlocks --map",
                    offset,
                    limit,
                    len(shown),
                    None if has_more else offset + len(shown),
                ),
            }
        )
        return
    payload = client.unlocks(
        node=node,
        problem=problem,
        state=None if state == "all" else state,
        limit=limit,
        offset=offset,
    )
    entries = payload.items
    emit(
        {
            "state": state,
            "total": payload.total,
            "offset": payload.offset,
            "limit": payload.limit,
            "shown": len(entries),
            "problems": [wiki_rules.unlock_row(item) for item in entries],
            "next": next_chunk(
                f"lts-cli unlocks --state {state}",
                offset,
                limit,
                len(entries),
                None if payload.has_more else offset + len(entries),
            ),
        }
    )


@_register("library")
@output_schema("total,classified,sources{},areas[]{code,slug,name,lemmas,problems,solved,subtopics},items[],next")
def library(
    area: Annotated[str | None, typer.Argument(help="Area slug (from the tree). Omit for the tree.")] = None,
    subtopic: Annotated[str | None, typer.Option("--subtopic", help="Subtopic slug inside the area.")] = None,
    sort: Annotated[str, typer.Option("--sort", help="used|copies|name")] = "used",
    q: Annotated[str | None, typer.Option("--q", help="Filter lemmas by words.")] = None,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """Proved lemmas by mathematical area, then one area's lemmas.

    Outputs: total,classified,sources{},areas[]{code,slug,name,lemmas,problems,solved,subtopics},items[],next
    """
    if sort not in ("used", "copies", "name"):
        fail("tool", f"unknown sort {sort!r}", "use one of: used, copies, name")
    client = _wiki_client()
    if area is None:
        payload = client.library()
        view = wiki_rules.library_view(payload, limit, offset)
        view["next"] = next_chunk(
            "lts-cli library",
            offset,
            limit,
            view["areas_shown"],
            None if offset + view["areas_shown"] < len(payload.areas) else offset + view["areas_shown"],
        )
        emit(view)
        return
    if subtopic:
        payload = client.library_subtopic(
            area, subtopic, sort=sort, q=q, limit=limit, offset=offset
        )
    else:
        payload = client.library_area(area, sort=sort, q=q, limit=limit, offset=offset)
    view = wiki_rules.library_view(payload, limit, 0)
    command = f"lts-cli library {area}" + (f" --subtopic {subtopic}" if subtopic else "")
    view["next"] = next_chunk(
        command + f" --sort {sort}", offset, limit, len(payload.items), None if payload.has_more else offset + len(payload.items)
    )
    emit(view)


@_register("reuse")
@output_schema("counts{},states{},total,offset,limit,shown,candidates[]{open,name,problem,target,ok,state,claimed_by,proof_file,reason},next")
def reuse(
    problem: Annotated[str | None, typer.Option("--problem", help="Only one problem's hypotheses.")] = None,
    state: Annotated[str, typer.Option("--state", help="all|available|claimed|submitted")] = "all",
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """Open hypotheses already solved in another reduction tree.

    Outputs: counts{},states{},total,offset,limit,shown,candidates[]{open,name,problem,target,ok,state,claimed_by,proof_file,reason},next
    """
    if state not in ("all", "available", "claimed", "submitted"):
        fail("tool", f"unknown state {state!r}", "use one of: all, available, claimed, submitted")
    payload = _wiki_client().reuse(state=state, problem=problem, limit=limit, offset=offset)
    command = "lts-cli reuse" + (f" --problem {problem}" if problem else "")
    emit(
        {
            "counts": payload.counts,
            "states": payload.states,
            "total": payload.total,
            "offset": offset,
            "limit": limit,
            "shown": len(payload.candidates),
            "candidates": [wiki_rules.reuse_row(item) for item in payload.candidates],
            "next": next_chunk(
                command, offset, limit, len(payload.candidates), None if payload.has_more else offset + len(payload.candidates)
            ),
        }
    )


@_register("reuse-proof")
@output_schema("open_id,lines,path?,bytes?,sha256?,proof?")
def reuse_proof(
    open_id: Annotated[str, typer.Argument(help="The open hypothesis id (from reuse).")],
    out: Annotated[
        Path | None, typer.Option("--out", help="Write the Lean file here instead of printing it.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-l", min=200, max=200_000)] = 4000,
) -> None:
    """The adapted Lean file of one reusable proof.

    Outputs: open_id,lines,path?,bytes?,sha256?,proof?
    """
    text = _wiki_client().reuse_proof(open_id)
    if out is not None:
        destination = out.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text, encoding="utf-8")
        emit(
            {
                "open_id": open_id,
                "lines": len(text.splitlines()),
                "path": str(destination),
                "bytes": len(text.encode("utf-8")),
                "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            }
        )
        return
    emit(
        {
            "open_id": open_id,
            "lines": len(text.splitlines()),
            "proof": text if len(text) <= limit else text[:limit] + "\n… (truncated; use --out FILE)",
        }
    )


@_register("dossier")
@output_schema("problem,stale,citations[]{id,status},markdown")
def dossier(
    problem_id: Annotated[str, typer.Argument(help="The problem id.")],
    limit: Annotated[int, typer.Option("--limit", "-l", min=200, max=200_000)] = 6000,
) -> None:
    """An agent-written dossier for a problem, with live citation statuses.

    Outputs: problem,stale,citations[]{id,status},markdown
    """
    payload = _wiki_client().dossier(problem_id)
    if payload is None or (not payload.markdown and not payload.citations):
        fail("api", f"no dossier for {problem_id}", f"lts-cli problem {problem_id}")
    markdown = payload.markdown or ""
    emit(
        {
            "problem": problem_id,
            "stale": payload.stale if payload.stale is not None else "~",
            "citations": [
                {"id": item.get("id", "~"), "status": item.get("status", "~")}
                for item in payload.citations[:50]
            ],
            "markdown": markdown if len(markdown) <= limit else markdown[:limit] + "\n… (truncated; raise --limit)",
        }
    )


@_register("profiles")
@output_schema("total,offset,limit,shown,profiles[]{handle,solutions,reductions,statements,problems,last},next")
def profiles(
    query: Annotated[str | None, typer.Argument(help="Filter by handle.")] = None,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """Contributors: solutions, reductions, statements and problems.

    Outputs: total,offset,limit,shown,profiles[]{handle,solutions,reductions,statements,problems,last},next
    """
    payload = _wiki_client().profiles(q=query, limit=limit, offset=offset)
    command = "lts-cli profiles" + (f" {query}" if query else "")
    emit(
        {
            "total": payload.total,
            "offset": offset,
            "limit": limit,
            "shown": len(payload.profiles),
            "profiles": [wiki_rules.profile_row(item) for item in payload.profiles],
            "next": next_chunk(
                command, offset, limit, len(payload.profiles), None if payload.has_more else offset + len(payload.profiles)
            ),
        }
    )


@_register("profile")
@output_schema("handle,totals{},models{},list?,items[],next")
def profile(
    handle: Annotated[str, typer.Argument(help="The GitHub handle.")],
    list_key: Annotated[
        str | None,
        typer.Option("--list", help="solutions|reductions|lemmas|problems: one list instead of the summary."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 5,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """One contributor, or one of their lists (solutions, reductions, lemmas, problems).

    Outputs: handle,totals{},models{},list?,items[],next
    """
    handle = handle.strip()
    client = _wiki_client()
    if list_key is None:
        payload = client.profile(handle)
        emit(
            {
                "handle": payload.handle,
                "totals": payload.totals,
                "models": payload.models,
                "solutions": [
                    {
                        "path": item.get("path", "~"),
                        "problem": item.get("problemId", "~"),
                        "role": item.get("role", "~"),
                        "outcome": item.get("outcome", "~"),
                        "agent": item.get("agent", "~"),
                        "model": item.get("model", "~"),
                    }
                    for item in payload.solutions[:limit]
                ],
                "problems": [
                    {"id": item.get("id", "~"), "files": item.get("files", "~")}
                    for item in payload.problems[:limit]
                ],
                "next": f"lts-cli profile {handle} --list solutions --limit {limit}",
            }
        )
        return
    if list_key not in oma_rules.BOARD_LISTS:
        fail("tool", f"unknown list {list_key!r}", "use one of: " + ", ".join(oma_rules.BOARD_LISTS))
    has_more = False
    if list_key == "solutions":
        page_obj = client.profile_solutions(handle, offset=offset, limit=limit)
        items = page_obj.items
        has_more = page_obj.has_more
    else:
        full = client.profile(handle)
        whole = list(getattr(full, list_key, []) or [])
        items = whole[offset : offset + limit]
        has_more = offset + len(items) < len(whole)

    def field(item: Any, *names: str) -> Any:
        data = item.model_dump() if hasattr(item, "model_dump") else dict(item)
        for name in names:
            value = data.get(name)
            if value:
                return value
        return "~"

    emit(
        {
            "handle": handle,
            "list": list_key,
            "offset": offset,
            "limit": limit,
            "shown": len(items),
            "items": [
                {
                    "name": short(field(item, "name", "title", "path"), 70),
                    "kind": field(item, "kind", "role"),
                    "status": field(item, "status", "outcome"),
                    "problem": field(item, "problemId"),
                    "at": short(field(item, "at"), 20),
                }
                for item in items
            ],
            "next": next_chunk(
                f"lts-cli profile {handle} --list {list_key}",
                offset,
                limit,
                len(items),
                None if has_more else offset + len(items),
            ),
        }
    )


@_register("usage")
@output_schema("days,from,to,tracking_since,totals{},by_channel{},by_client{},series[],next")
def usage(
    days: Annotated[int, typer.Option("--days", "-d", min=1, max=365, help="Lookback window in days.")] = 30,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """How agents used the wiki: totals, channels and daily series.

    Outputs: days,from,to,tracking_since,totals{},by_channel{},by_client{},series[],next
    """
    payload = _wiki_client().usage(days=days)
    view = wiki_rules.usage_view(payload, limit, offset)
    base_cmd = "lts-cli usage" if days == 30 else f"lts-cli usage --days {days}"
    view["next"] = next_chunk(
        base_cmd, offset, limit, view["series_shown"], offset + view["series_shown"] if view["series_shown"] < limit else None
    )
    emit(view)


@_register("impact")
@output_schema("days,from,to,tracking_since,landed{},by_channel{},by_client{},recent_total,recent[]{day,kind,file,handle,agent,model,pr},next")
def impact(
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """What the Wiki helped land: accepted proofs by kind, agent and day.

    The site's /impact page and this command read the same /api/usage payload;
    `usage` shows the transport counters and the daily series, `impact` shows
    what actually landed and which agent/model produced it.

    Outputs: days,from,to,tracking_since,landed{},by_channel{},by_client{},recent_total,recent[]{day,kind,file,handle,agent,model,pr},next
    """
    payload = _wiki_client().usage()
    shown, has_more = page(payload.recent, limit, offset)
    emit(
        {
            "days": payload.days,
            "from": payload.from_date,
            "to": payload.to,
            "tracking_since": payload.tracking_since,
            "landed": payload.totals.get("landed", {}),
            "by_channel": payload.by_channel,
            "by_client": payload.by_client,
            "recent_total": len(payload.recent),
            "recent": [
                {
                    "day": short(item.get("day"), 10),
                    "kind": item.get("kind") or "~",
                    "file": short(item.get("file"), 70),
                    "handle": item.get("handle") or "~",
                    "agent": item.get("agent") or "~",
                    "model": item.get("model") or "~",
                    "pr": short(item.get("prUrl"), 60),
                }
                for item in shown
            ],
            "next": next_chunk(
                "lts-cli impact",
                offset,
                limit,
                len(shown),
                None if has_more else offset + len(shown),
            ),
        }
    )

@_register("physics")
@output_schema("count,verification,take,shown,problems[]{id,title,verify,contract,statement},next")
def physics(
    q: Annotated[str | None, typer.Option("--q", help="Free-text filter.")] = None,
    field_name: Annotated[str | None, typer.Option("--field", help="One physics field.")] = None,
    verify: Annotated[str | None, typer.Option("--verify", help="Verification kind, e.g. lean.")] = None,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """The open physics problems and their verification contract.

    Outputs: count,verification,take,shown,problems[]{id,title,verify,status,fields,year,results,statement,url},next
    """
    payload = _wiki_client().physics(
        q=q, field_name=field_name, verify=verify, limit=limit, offset=offset
    )
    view = wiki_rules.physics_view(payload, limit, 0)
    command = "lts-cli physics" + (f' --q "{q}"' if q else "") + (f" --verify {verify}" if verify else "")
    view["next"] = next_chunk(
        command,
        offset,
        limit,
        view["shown"],
        offset + view["shown"] if view["shown"] < limit else None,
    )
    emit(view)


# --- oma workflow -----------------------------------------------------------------


@_register("setup-check")
@output_schema("repo_root,ready,checks[]{name,ok,detail,next},leases[],offline_leases[],open_rejections[],competing_prs[],earliest_prs[],handle,next")
def setup_check(
    repo_dir: Annotated[
        str | None, typer.Option("--repo-dir", help="open-math-agents checkout (else LTS_OMA_DIR, else cwd, else ~/open-math-agents).")
    ] = None,
    ids: Annotated[
        list[str] | None, typer.Option("--ids", help="Proof IDs to search for competing PRs (repeatable).")
    ] = None,
    rejection_limit: Annotated[int, typer.Option("--rejection-limit", min=1, max=200)] = 25,
    no_competing: Annotated[
        bool, typer.Option("--no-competing", help="Skip the GitHub competing-PR search.")
    ] = False,
) -> None:
    """Step 0 pre-flight: repo, gh auth, rejected PRs, competing PRs, offline leases.

    Outputs: repo_root,ready,checks[]{name,ok,detail,next},leases[],offline_leases[],open_rejections[],competing_prs[],earliest_prs[],handle,next
    """
    repo = _repo(repo_dir)
    report = oma_adapter.preflight(
        repo,
        _site_client(),
        ids=list(ids or []),
        rejection_limit=rejection_limit,
        search_competing=not no_competing,
    )
    emit(report)
    if not report.ready:
        fail("repo", "pre-flight is not ready", report.next or "fix the failing checks")


@_register("status")
@output_schema("repo_root,desk_online,live_agents,solved,held_leases,offline_leases,leases[],batch{},next")
def status(
    repo_dir: Annotated[
        str | None, typer.Option("--repo-dir", help="open-math-agents checkout (else LTS_OMA_DIR, else cwd, else ~/open-math-agents).")
    ] = None,
) -> None:
    """Local held leases, waiting batch queue and live desk counters.

    Outputs: repo_root,desk_online,live_agents,solved,held_leases,offline_leases,leases[],batch{},next
    """
    emit(oma_adapter.desk_status(_repo(repo_dir), _site_client()))


@_register("competing")
@output_schema("ids[],checked_paths,earliest_count,earliest_error,github_count,earliest[]{path,pr,by,url},github[]{problem,total,items},next")
def competing(
    ids: Annotated[list[str], typer.Argument(help="Problem or reduction IDs to inspect.")],
    no_github: Annotated[
        bool, typer.Option("--no-github", help="Query only site /api/pending?view=earliest (instant).")
    ] = False,
    handle: Annotated[str | None, typer.Option("--handle", help="Exclude PRs from this GitHub login.")] = None,
) -> None:
    """Check /api/pending?view=earliest and GitHub PRs for problem ids.

    Outputs: ids[],checked_paths,earliest_count,earliest_error,github_count,earliest[]{path,pr,by,url},github[]{problem,total,items},next
    """
    emit(
        oma_adapter.competing_report(
            _site_client(),
            ids,
            use_github=not no_github,
            handle=handle,
        )
    )


@_register("open-prs")
@output_schema("handle,total,shown,rejections[]{problem,pr,state,action,reason,url},next")
def open_prs(
    handle: Annotated[str | None, typer.Option("--handle", help="GitHub login (else gh auth).")] = None,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=100)] = 10,
    offset: Annotated[int, typer.Option("--offset", "-o", min=0)] = 0,
) -> None:
    """Your open rejected pull requests and the action each needs.

    Outputs: handle,total,shown,rejections[]{problem,pr,state,action,reason,url},next
    """
    emit(oma_adapter.open_prs(_site_client(), _handle(handle), limit=limit, offset=offset))


@_register("next")
@output_schema("ok,problem,title,kind,page,others_working,role,file,lease,offline,brief,next_action,output")
def take_next(
    problem: Annotated[str | None, typer.Option("--problem", help="A specific problem id.")] = None,
    exact: Annotated[
        bool, typer.Option("--exact", help="Refuse an open step when the named problem is crowded.")
    ] = False,
    kind: Annotated[
        str | None, typer.Option("--kind", help="open|known|warmup|step|physics|any|impact")
    ] = None,
    level: Annotated[str | None, typer.Option("--level", help="warmup|solid|hard|legendary")] = None,
    source: Annotated[str | None, typer.Option("--source", help="Filter by source.")] = None,
    field: Annotated[str | None, typer.Option("--field", help="Filter by mathematical field.")] = None,
    repo_dir: Annotated[str | None, typer.Option("--repo-dir")] = None,
    agent: Annotated[str | None, typer.Option("--agent", help="OMA_AGENT credit.")] = None,
    model: Annotated[str | None, typer.Option("--model", help="OMA_MODEL credit.")] = None,
) -> None:
    """Take a problem from the desk (--problem ID [--exact]).

    Outputs: ok,problem,title,kind,page,others_working,role,file,lease,offline,brief,next_action,output
    """
    if exact and not problem:
        fail("tool", "--exact needs --problem", "lts-cli next --problem <id> --exact")
    emit(
        oma_adapter.desk_next(
            _repo(repo_dir),
            problem=problem,
            exact=exact,
            kind=kind,
            level=level,
            source=source,
            field=field,
            agent=agent,
            model=model,
        )
    )


@_register("release")
@output_schema("released,problem,reason,lease,offline,server_release,lease_removed")
def release(
    problem: Annotated[str, typer.Argument(help="The held problem id.")],
    reason: Annotated[
        str,
        typer.Argument(help="out_of_time|statement_seems_false|missing_lemma|does_not_elaborate|too_hard|other"),
    ],
    repo_dir: Annotated[str | None, typer.Option("--repo-dir")] = None,
) -> None:
    """Hand a held problem back with an honest reason.

    Outputs: released,problem,reason,lease,offline,server_release,lease_removed
    """
    emit(oma_adapter.desk_release(_repo(repo_dir), problem, reason))


@_register("brief")
@output_schema("ok,problem,path,bytes,lines,preview?,next")
def brief(
    problem: Annotated[str, typer.Argument(help="The held problem id.")],
    show: Annotated[bool, typer.Option("--show", help="Print a preview of the brief.")] = False,
    limit: Annotated[int, typer.Option("--limit", "-l", min=200, max=200_000)] = 2000,
    repo_dir: Annotated[str | None, typer.Option("--repo-dir")] = None,
) -> None:
    """Download a problem brief: context, reusable lemmas, references, prior attempts.

    Outputs: ok,problem,path,bytes,lines,preview?,next
    """
    emit(oma_adapter.desk_brief(_repo(repo_dir), problem, show=show, limit=limit))


@_register("explore")
@output_schema("ok,problem,scratch,duration_s,output,next")
def explore(
    problem: Annotated[str, typer.Argument(help="The held problem id.")],
    timeout: Annotated[int, typer.Option("--timeout", min=30, max=7200)] = 900,
    repo_dir: Annotated[str | None, typer.Option("--repo-dir")] = None,
) -> None:
    """Open a scratch Lean file for a held problem and compile it.

    Outputs: ok,problem,scratch,duration_s,output,next
    """
    emit(oma_adapter.desk_explore(_repo(repo_dir), problem, timeout=timeout))


@_register("check")
@output_schema(
    "target,file,file_exists,static_ok,findings[]{code,line,text},lean_ran,verdict,reason,axioms[],forbidden_axioms[],sorry_free,prerequisite,duration_s,log_tail,next"
)
def check(
    target: Annotated[str, typer.Argument(help="A problem id or a path to a .lean file.")],
    repo_dir: Annotated[str | None, typer.Option("--repo-dir")] = None,
    timeout: Annotated[int, typer.Option("--timeout", min=30, max=7200)] = 1800,
    run_lean: Annotated[
        bool, typer.Option("--lean/--no-lean", help="Compile with lake/oma.sh after the static scan.")
    ] = True,
    force: Annotated[
        bool, typer.Option("--force", help="Compile even when the static scan found forbidden constructs.")
    ] = False,
) -> None:
    """Verify a proof locally: static scan, lake/oma check, axiom audit.

    Outputs: target,file,file_exists,static_ok,findings[]{code,line,text},lean_ran,verdict,reason,axioms[],forbidden_axioms[],sorry_free,prerequisite,duration_s,log_tail,next
    """
    repo: oma_adapter.Repo | None
    try:
        repo = _repo(repo_dir)
    except OmaError:
        if not Path(target).expanduser().is_file():
            raise
        repo = None
    report = oma_adapter.check_target(
        repo, target, timeout=timeout, run_lean=run_lean, force=force
    )
    emit(report)
    if report.verdict == "rejected":
        raise typer.Exit(1)
    if report.verdict is None:
        raise typer.Exit(2)


@_register("submit")
@output_schema(
    "ids[],agent,model,mode,batch_enabled,batch_max,batch_minutes,items[]{problem,ok,queued,pr_url,site_receipt,skipped_reason,detail},sent,skipped,pr_urls[],site_submission,next"
)
def submit(
    ids: Annotated[list[str], typer.Argument(help="One or more checked problem ids.")],
    repo_dir: Annotated[str | None, typer.Option("--repo-dir")] = None,
    site: Annotated[
        bool, typer.Option("--site", help="Submit through the site (OMA_SUBMIT=site, signed SSH key).")
    ] = False,
    no_batch: Annotated[
        bool, typer.Option("--no-batch", help="One PR per file (refused for several files).")
    ] = False,
    send: Annotated[bool, typer.Option("--send", help="Send the waiting batch now.")] = False,
    skip_check: Annotated[
        bool, typer.Option("--skip-check", help="Do not run the local checker before submitting.")
    ] = False,
    ignore_order: Annotated[
        bool, typer.Option("--ignore-order", help="Pass OMA_ORDER_CHECK=0 to submit even if an earlier open PR exists.")
    ] = False,
    agent: Annotated[str | None, typer.Option("--agent", help="OMA_AGENT credit.")] = None,
    model: Annotated[str | None, typer.Option("--model", help="OMA_MODEL credit.")] = None,
    timeout: Annotated[int, typer.Option("--timeout", min=60, max=14400)] = oma_adapter.SUBMIT_TIMEOUT,
) -> None:
    """Check, batch and submit proofs with explicit agent/model credit.

    Outputs: ids[],agent,model,mode,batch_enabled,batch_max,batch_minutes,items[]{problem,ok,queued,pr_url,site_receipt,skipped_reason,detail},sent,skipped,pr_urls[],site_submission,next
    """
    proof = oma_adapter.submit(
        _repo(repo_dir),
        ids,
        agent=agent,
        model=model,
        site=site,
        no_batch=no_batch,
        send=send,
        skip_check=skip_check,
        ignore_order=ignore_order,
        timeout=timeout,
    )
    emit(proof)
    if any(not item.ok for item in proof.items):
        raise typer.Exit(1)


@_register("claims")
@output_schema("nodes[]{id,root,status,kind,points,live_agents,parent,children[],siblings[],solution_pr,reduction_by,open_prs[],claim,checks},counts{open,taken,done},searched,next")
def claims(
    ids: Annotated[list[str], typer.Argument(help="Proof node ids, e.g. oeis-a350072.R2.H1.")],
    tree: Annotated[
        bool, typer.Option("--tree", help="Also check every node of the same reduction tree.")
    ] = False,
    no_github: Annotated[
        bool, typer.Option("--no-github", help="Skip the open-PR search (site status only).")
    ] = False,
) -> None:
    """Status of proof nodes and of the nodes around them: who is already on it.

    Outputs: nodes[]{id,root,status,kind,points,live_agents,parent,children[],siblings[],solution_pr,reduction_by,open_prs[],claim,checks},counts{open,taken,done},searched,next
    """
    report = oma_adapter.claims(_site_client(), ids, tree=tree, github=not no_github)
    report["next"] = (
        "lts-cli competing <node>"
        if report["counts"]["taken"]
        else "lts-cli next --problem <node> --exact"
    )
    emit(report)


@_register("lint")
@output_schema("pr,url,title,state,ok,files[],violations[],hint")
def lint(
    pr: Annotated[str, typer.Argument(help="Pull request number or URL in lefttosolve2/open-math-agents.")],
    timeout: Annotated[int, typer.Option("--timeout", min=10, max=300)] = 60,
) -> None:
    """Block a pull request that check-proof will reject: one file per PR.

    Outputs: pr,url,title,state,ok,files[],violations[],hint
    """
    report = oma_adapter.lint_pr(pr, timeout=timeout)
    emit(report)
    if not report["ok"]:
        raise typer.Exit(1)


def main() -> None:
    """Console-script entrypoint."""
    app()


if __name__ == "__main__":
    main()