"""Standalone wrapper for an open-math-agents checkout and its ``tools/oma.sh``.

This adapter is deliberately self-contained: standard library, the package's own
schemas and pure rules, and nothing from ``cli_common`` or ``god-tier-cli``.

It owns four jobs:

1. locate and validate a checkout (``--repo-dir``, ``LTS_OMA_DIR``, current dir);
2. run Step 0 pre-flight: GitHub auth, open rejected pull requests, competing
   open pull requests for the proof IDs, and offline-lease detection;
3. drive the desk: ``next``, ``release``, ``brief``, ``explore``;
4. verify Lean locally (``lake env lean`` / ``tools/oma.sh check``, a static
   forbidden-construct scan, the ``#print axioms`` audit) and submit proofs in
   a safe batch with explicit ``OMA_AGENT`` / ``OMA_MODEL`` credit.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lefttosolve_cli.adapters.site_client import SiteClient
from lefttosolve_cli.schemas import (
    CheckReport,
    CompetingPr,
    EarliestPr,
    LeanFinding,
    LeaseRecord,
    PendingSubmission,
    PreflightCheck,
    PreflightReport,
    SubmissionItem,
    SubmissionProof,
)
from lefttosolve_cli.toon_runtime import ApiError

DEFAULT_SITE = "https://lefttosolve.com"
UPSTREAM_REPO = "lefttosolve2/open-math-agents"
OMA_MARKER = Path("tools") / "oma.sh"
MAX_IDS_PER_SEARCH = 6
CHECK_TIMEOUT = 1800
SUBMIT_TIMEOUT = 3600
BLOCKING_CHECKS = frozenset({"repo", "oma.sh", "gh auth", "open rejections"})
# --- pure workflow rules ----------------------------------------------------------
# ponytail: the rules live here because tach forbids adapters -> core; promote them
# to a shared rules module the day a third adapter needs the same contract.
# Kept local, not imported from ``lefttosolve_cli.core``: tach.toml lets adapters
# depend on schemas and toon_runtime only, so the adapter owns its own contract.

ALLOWED_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
RELEASE_REASONS = (
    "out_of_time",
    "statement_seems_false",
    "missing_lemma",
    "does_not_elaborate",
    "too_hard",
    "other",
)
BANNED_PATTERNS: tuple[tuple[str, str], ...] = (
    ("sorry", r"\bsorry\b"),
    ("admit", r"\badmit\b"),
    ("axiom", r"\baxiom\b"),
    ("native_decide", r"\bnative_decide\b"),
    ("decide_true", r"\bdecide\s*:=\s*true"),
    ("unsafe", r"\bunsafe\b"),
    ("partial", r"\bpartial\b"),
    ("implemented_by", r"\bimplemented_by\b"),
    ("extern", r"\bextern\b"),
    ("macro", r"\bmacro\b"),
    ("syntax", r"\bsyntax\b"),
    ("elab", r"\belab\b"),
    ("notation", r"\bnotation\b"),
    ("initialize", r"\binitialize\b"),
    ("run_cmd", r"\brun_cmd\b"),
    ("simproc", r"\bsimproc\b"),
    ("sorryAx", r"\bsorryAx\b"),
    ("attribute", r"\battribute\b"),
    ("opaque", r"\bopaque\b"),
    ("IO", r"(?<![A-Za-z0-9_])IO(?![A-Za-z0-9_])"),
    ("BaseIO", r"(?<![A-Za-z0-9_])BaseIO(?![A-Za-z0-9_])"),
    ("EIO", r"(?<![A-Za-z0-9_])EIO(?![A-Za-z0-9_])"),
    ("MessageData", r"(?<![A-Za-z0-9_])MessageData(?![A-Za-z0-9_])"),
    ("CoreM", r"(?<![A-Za-z0-9_])CoreM(?![A-Za-z0-9_])"),
    ("MetaM", r"(?<![A-Za-z0-9_])MetaM(?![A-Za-z0-9_])"),
    ("TacticM", r"(?<![A-Za-z0-9_])TacticM(?![A-Za-z0-9_])"),
    ("TermElabM", r"(?<![A-Za-z0-9_])TermElabM(?![A-Za-z0-9_])"),
    ("CommandElabM", r"(?<![A-Za-z0-9_])CommandElabM(?![A-Za-z0-9_])"),
    ("MonadLog", r"(?<![A-Za-z0-9_])MonadLog(?![A-Za-z0-9_])"),
    ("Elab", r"\bElab\."),
    ("dbgTrace", r"\bdbgTrace\b"),
    ("reduceBool", r"\breduceBool\b"),
    ("reduceNat", r"\breduceNat\b"),
    ("debug_option", r"\bdebug\."),
    ("double_quote", r'"'),
)
AXIOM_REPORT_RE = re.compile(r"depends on axioms:\s*\[([^\]]*)\]", re.S)
PR_URL_RE = re.compile(r"https://github\.com/lefttosolve2/open-math-agents/pull/\d+")
SITE_RECEIPT_RE = re.compile(r"the site receipted (\d+) files \(submission ([^,\s]+), (\w+) mode\)")
QUEUED_RE = re.compile(r"waits in your batch \((\d+) files\)")
LEFT_OUT_RE = re.compile(r"^oma:\s*left out\s+(\S+):\s*(.+)$", re.M)
EARLIER_PR_RE = re.compile(r"already has it waiting in #(\d+)")
ALREADY_SENT_RE = re.compile(r"was sent in (https://\S+) less than")
NEXT_KV_RE = re.compile(
    r"^(PROBLEM|TITLE|KIND|PAGE|OTHERS ON IT|YOUR FILE|BRIEF|YOUR ROLE|NEXT ACTION|STEERED)\s+(.+)$"
)


def strip_comments(source: str) -> str:
    """Remove ``--`` and nested ``/- -/`` comments while preserving line numbers."""
    out: list[str] = []
    i, depth, n = 0, 0, len(source)
    while i < n:
        if depth:
            if source.startswith("/-", i):
                depth += 1
                out.append("  ")
                i += 2
            elif source.startswith("-/", i):
                depth -= 1
                out.append("  ")
                i += 2
            elif source[i] == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue
        if source.startswith("/-", i):
            depth = 1
            out.append("  ")
            i += 2
            continue
        if source.startswith("--", i):
            j = source.find("\n", i)
            if j < 0:
                out.append(" " * (n - i))
                i = n
            else:
                out.append(" " * (j - i))
                i = j
            continue
        out.append(source[i])
        i += 1
    return "".join(out)


def scan_lean(source: str) -> list[LeanFinding]:
    """Statically scan a Lean file for the checker's forbidden surface."""
    findings: list[LeanFinding] = []
    seen: set[tuple[str, int]] = set()
    for lineno, line in enumerate(strip_comments(source).splitlines(), start=1):
        for code, pattern in BANNED_PATTERNS:
            if (code, lineno) in seen:
                continue
            if re.search(pattern, line):
                findings.append(
                    LeanFinding(code=code, line=lineno, text=line.strip()[:160], severity="error")
                )
                seen.add((code, lineno))
        if re.match(r"^\s*#\w", line) and ("hash_command", lineno) not in seen:
            findings.append(
                LeanFinding(code="hash_command", line=lineno, text=line.strip()[:160], severity="error")
            )
            seen.add(("hash_command", lineno))
    return findings


def parse_axioms(text: str) -> tuple[list[str], bool]:
    """Read the ``#print axioms`` report: (axioms, report_found)."""
    if "does not depend on any axioms" in text:
        return [], True
    match = AXIOM_REPORT_RE.search(text)
    if not match:
        return [], False
    raw = match.group(1).replace("\n", " ")
    return [item.strip() for item in raw.split(",") if item.strip()], True


def forbidden_axioms(axioms: list[str]) -> list[str]:
    """Every axiom outside propext, Classical.choice and Quot.sound."""
    return sorted({a for a in axioms if a not in ALLOWED_AXIOMS})


def lease_is_offline(content: str) -> bool:
    """A degraded assignment stores ``offline-...`` instead of a live lease."""
    return content.strip().startswith("offline-")


def validate_release_reason(reason: str) -> str:
    """Normalise and validate a release reason; raises ValueError when unknown."""
    normalised = (reason or "").strip().lower().replace("-", "_")
    if normalised not in RELEASE_REASONS:
        raise ValueError(f"release reason must be one of: {', '.join(RELEASE_REASONS)}")
    return normalised


def batch_decision(
    queued: int,
    batch_max: int,
    oldest_age_seconds: int,
    batch_minutes: int,
) -> str:
    """Decide whether the local batch is empty, due now, or still waiting."""
    if queued <= 0:
        return "empty"
    if queued >= batch_max:
        return "send"
    if oldest_age_seconds >= batch_minutes * 60:
        return "send"
    return "wait"


def safe_batch_plan(ids: list[str], batch_enabled: bool) -> tuple[bool, str]:
    """Refuse a multi-file submission that would fragment into single PRs."""
    if len(ids) > 1 and not batch_enabled:
        return (
            False,
            "several files must go out as ONE batch: unset OMA_BATCH=0, or submit one id at a time",
        )
    return True, ""


# --- pull request shape lint ------------------------------------------------------
# .github/workflows/check-proof.yml accepts exactly one new file under proofs/,
# reductions/ or statements/ per pull request, and nothing else. Several files are
# only legal inside one pull request titled "[batch] ..." (batch-pr.yml then checks,
# merges and credits each file on its own). A pull request that breaks either rule
# is rejected only after a runner has been spent, so the client blocks it and says
# exactly what to do instead.

PR_PATH_RE = re.compile(r"^(proofs|reductions|statements)/[A-Za-z0-9_.'-]+\.lean$")
BATCH_TITLE_PREFIX = "[batch]"
CHECK_PROOF_RULE = (
    'one pull request = exactly one new file under proofs/, reductions/ or statements/; '
    'several files must go out as ONE "[batch] ..." pull request'
)


def lint_pr_shape(title: str, files: list[str]) -> list[str]:
    """Return every reason ``check-proof`` would reject this pull request."""
    violations: list[str] = []
    clean_title = (title or "").strip()
    batched = clean_title.lower().startswith(BATCH_TITLE_PREFIX)
    if not files:
        violations.append("the pull request changes no file at all")
    elif len(files) != 1 and not batched:
        violations.append(
            f"{len(files)} files in one pull request, and the title does not start with "
            f"'{BATCH_TITLE_PREFIX}': {CHECK_PROOF_RULE}"
        )
    for path in files:
        if not PR_PATH_RE.match(path):
            violations.append(
                f"{path}: only proofs/<id>.lean, reductions/<id>.R<n>.lean or statements/<id>.lean are accepted"
            )
    if len(set(files)) != len(files):
        violations.append("the same path appears twice in the diff")
    return violations


def lint_pr(pr: str, *, timeout: float = 60) -> dict[str, Any]:
    """Lint one live pull request against the upstream check-proof contract.

    ``pr`` is a pull request number or URL, always read in the upstream repository:
    a bare id never resolves to the caller's fork.
    """
    ref = (pr or "").strip()
    if not ref:
        raise OmaError("tool", "no pull request given", "lts-cli lint <pr-number|pr-url>")
    match = re.search(r"/pull/(\d+)", ref)
    if match:
        ref = match.group(1)
    if not ref.isdigit():
        raise OmaError("tool", f"not a pull request number or url: {pr!r}", "lts-cli lint 123456")
    if shutil.which("gh") is None:
        raise OmaError("tool", "gh is not installed", "install the GitHub CLI, then gh auth login")
    result = _run(
        ["gh", "pr", "view", ref, "--repo", UPSTREAM_REPO, "--json", "number,title,state,url,files"],
        timeout=timeout,
    )
    if not result.ok:
        raise OmaError(
            "tool",
            tail(result.output, 400) or f"gh pr view exited {result.returncode}",
            f"is #{ref} a pull request of {UPSTREAM_REPO}?",
        )
    try:
        payload = json.loads(result.output)
    except json.JSONDecodeError as exc:
        raise OmaError(
            "tool", f"gh returned invalid JSON: {exc}", "retry, or open the pull request in a browser"
        ) from exc
    files = [entry.get("path", "") for entry in payload.get("files") or [] if entry.get("path")]
    title = payload.get("title") or ""
    violations = lint_pr_shape(title, files)
    state = payload.get("state") or "OPEN"
    if state.upper() not in ("OPEN", "OPENED"):
        violations.append(f"the pull request is {state.lower()}, not open")
    hint = (
        "nothing to fix"
        if not violations
        else (
            'split it: send one file per pull request, or one "[batch] ..." pull request '
            "through tools/oma.sh send (lts-cli submit batches for you)"
        )
    )
    return {
        "pr": int(payload.get("number") or ref),
        "url": payload.get("url"),
        "title": title,
        "state": state,
        "ok": not violations,
        "files": files,
        "violations": violations,
        "hint": hint,
    }

# --- node claims ------------------------------------------------------------------
# A "claim" is an open proof node plus everything that says whether someone is
# already on it: its status on the site, its ancestors and children in the
# reduction tree, the open upstream pull requests that touch it, and their
# check state. `competing` answers "is someone else on this file?"; `claims`
# answers "what is the state of this node and of the nodes around it?".


def _pr_checks(number: int) -> dict[str, Any]:
    """State and check summary of one upstream pull request."""
    payload, error = gh_api_json([f"repos/{UPSTREAM_REPO}/pulls/{number}"])
    if error is not None or not isinstance(payload, dict):
        return {"number": number, "error": error or "unexpected payload"}
    head = (payload.get("head") or {}).get("sha")
    conclusions: list[str] = []
    if head:
        runs, run_error = gh_api_json(
            [f"repos/{UPSTREAM_REPO}/commits/{head}/check-runs"]
        )
        if run_error is None and isinstance(runs, dict):
            conclusions = [
                str(run.get("conclusion") or run.get("status") or "")
                for run in runs.get("check_runs") or []
                if isinstance(run, dict)
            ]
    if not conclusions:
        checks = "none"
    elif any(c in ("failure", "cancelled", "timed_out", "action_required") for c in conclusions):
        checks = "failure"
    elif all(c == "success" for c in conclusions):
        checks = "success"
    else:
        checks = "pending"
    return {
        "number": number,
        "title": payload.get("title", ""),
        "state": payload.get("state", ""),
        "draft": bool(payload.get("draft")),
        "created": (payload.get("created_at") or "")[:10],
        "checks": checks,
        "url": payload.get("html_url", ""),
    }


def _node_view(
    client: SiteClient, node_id: str, cache: dict[str, dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Status + parent/children of one node, straight from the site."""
    memo = cache if cache is not None else {}

    def problem(problem_id: str) -> dict[str, Any]:
        if problem_id not in memo:
            memo[problem_id] = client.problem(problem_id)
        return memo[problem_id]

    try:
        record = problem(node_id)
    except ApiError as exc:
        return {"id": node_id, "error": str(exc)}
    parent = record.get("parent") or None
    solved = record.get("solved")
    if record.get("blocked"):
        status = "blocked"
    elif record.get("refuted"):
        status = "refuted"
    elif solved is True:
        status = "solved"
    elif solved is False or record.get("kind") == "step":
        status = "open"
    else:
        status = str(record.get("kind") or "open")
    solution = record.get("solution") or {}
    children: list[dict[str, Any]] = []
    immediate_parent = parent
    root_id = node_id
    seen: set[str] = set()
    while parent and parent not in seen:
        seen.add(root_id)
        root_id = parent
        try:
            parent = problem(root_id).get("parent") or None
        except ApiError:
            break
    try:
        tree = problem(root_id).get("steps") or []
    except ApiError:
        tree = []

    def _brief(step: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": step.get("id"),
            "status": "solved" if step.get("solved") else "open",
            "by": step.get("reduction_by"),
        }

    for step in tree:
        if not isinstance(step, dict):
            continue
        if node_id == root_id:
            if step.get("parent") == root_id:
                children.append(_brief(step))
        elif step.get("parent") == node_id:
            children.append(_brief(step))
    siblings = [
        _brief(step)
        for step in tree
        if isinstance(step, dict)
        and immediate_parent
        and step.get("parent") == immediate_parent
        and step.get("id") != node_id
    ]
    return {
        "id": node_id,
        "root": root_id,
        "status": status,
        "kind": record.get("kind"),
        "points": record.get("points"),
        "live_agents": record.get("liveAgents") or 0,
        "parent": immediate_parent,
        "children": children,
        "siblings": siblings,
        "solution_pr": solution.get("pr_url"),
        "reduction_by": record.get("reduction_by"),
    }

def claims(
    client: SiteClient,
    ids: list[str],
    *,
    tree: bool = False,
    github: bool = True,
) -> dict[str, Any]:
    """One board line per proof node: status, neighbours, open PRs and checks."""
    unique = list(dict.fromkeys(i.strip() for i in ids if i.strip()))
    if not unique:
        raise OmaError("tool", "no node id given", "lts-cli claims <node-id> [<node-id> ...]")
    cache: dict[str, dict[str, Any]] = {}
    views = [_node_view(client, node, cache) for node in unique]
    wanted = list(unique)
    if tree:
        extra: list[str] = []
        for view in views:
            root = view.get("root")
            if not root:
                continue
            try:
                record = cache.get(root) or client.problem(root)
            except ApiError:
                continue
            cache.setdefault(root, record)
            extra.extend(
                str(step.get("id"))
                for step in record.get("steps") or []
                if isinstance(step, dict) and step.get("id")
            )
        wanted.extend(node for node in extra if node not in wanted)
        have = {view["id"] for view in views}
        views.extend(
            _node_view(client, node, cache) for node in wanted if node not in have
        )
    wanted = list(dict.fromkeys(wanted))
    prs: dict[str, list[dict[str, Any]]] = {node: [] for node in wanted}
    if github and shutil.which("gh") is not None:
        for report in search_competing_prs(wanted):
            for item in report.items:
                number = item.get("number")
                title = item.get("title", "")
                for node in wanted:
                    if node and node in title:
                        prs[node].append(_pr_checks(int(number)))
    for view in views:
        node = view["id"]
        view["open_prs"] = prs.get(node, [])
        checks = {p.get("checks") for p in view["open_prs"] if p.get("checks")}
        if view["status"] in ("solved", "refuted", "blocked"):
            view["claim"] = "done"
        elif view["open_prs"]:
            view["claim"] = "taken"
        else:
            view["claim"] = "free"
        view["checks"] = "failure" if "failure" in checks else ("pending" if "pending" in checks else ("success" if "success" in checks else "none"))
    summary = {
        "open": sum(1 for v in views if v.get("claim") == "free"),
        "taken": sum(1 for v in views if v.get("claim") == "taken"),
        "done": sum(1 for v in views if v.get("claim") == "done"),
    }
    return {"nodes": views, "counts": summary, "searched": len(wanted)}

def resolve_credit(
    agent: str | None,
    model: str | None,
    env: dict[str, str],
) -> tuple[str, str, list[str]]:
    """Resolve OMA_AGENT / OMA_MODEL from flags then environment."""
    resolved_agent = (agent or env.get("OMA_AGENT", "")).strip()
    resolved_model = (model or env.get("OMA_MODEL", "")).strip()
    missing = [
        name
        for name, value in (("OMA_AGENT", resolved_agent), ("OMA_MODEL", resolved_model))
        if not value
    ]
    return resolved_agent, resolved_model, missing


def submission_paths_for_ids(ids: list[str]) -> list[str]:
    """Map problem IDs to expected repository submission paths."""
    paths: list[str] = []
    for item in ids:
        clean = item.strip()
        if not clean:
            continue
        folder = "reductions" if re.search(r"\.R\d+$", clean) else "proofs"
        paths.append(f"{folder}/{clean}.lean")
    return list(dict.fromkeys(paths))


def parse_submit_output(text: str) -> dict[str, Any]:
    """Extract the proof lines oma.sh prints after submit/send."""
    receipt = SITE_RECEIPT_RE.search(text)
    queued = QUEUED_RE.search(text)
    pr_urls = sorted(set(PR_URL_RE.findall(text)))
    skipped = [
        {"file": m.group(1), "reason": m.group(2).strip()}
        for m in LEFT_OUT_RE.finditer(text)
    ]
    duplicate_urls = ALREADY_SENT_RE.findall(text)
    earlier_prs = [int(m.group(1)) for m in EARLIER_PR_RE.finditer(text)]
    return {
        "pr_urls": pr_urls,
        "queued_files": int(queued.group(1)) if queued else 0,
        "site_receipts": int(receipt.group(1)) if receipt else 0,
        "site_submission": receipt.group(2) if receipt else None,
        "site_mode": receipt.group(3) if receipt else None,
        "sent": "oma: sent." in text,
        "skipped": skipped,
        "duplicate_urls": duplicate_urls,
        "earlier_prs": earlier_prs,
        "lines": [line for line in text.splitlines() if line.strip()],
    }


def parse_next_output(text: str) -> dict[str, str]:
    """Extract the labelled fields oma.sh next prints."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        match = NEXT_KV_RE.match(line)
        if match:
            fields[match.group(1)] = match.group(2).strip()
    return fields


def rejection_action(reason: str | None) -> str:
    """What to do with an open rejected PR: close it, fix it, or keep it."""
    text = (reason or "").lower()
    if any(
        marker in text
        for marker in ("already on main", "filed early", "duplicate", "already proved", "not shorter")
    ):
        return "close"
    if "needs-human-review" in text:
        return "keep"
    return "fix"


def tail(text: str | None, limit: int = 2000) -> str:
    """Keep the end of a compiler log, where the first error usually is not."""
    if not text:
        return ""
    return text if len(text) <= limit else "…" + text[-limit:]


def verdict_summary(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalise .oma/verdict.json into the fields the CLI reports."""
    verdict = str(payload.get("verdict", "unknown"))
    reason = str(payload.get("reason", ""))
    log = str(payload.get("log", ""))
    axioms, report_found = parse_axioms(log + "\n" + reason)
    return {
        "verdict": verdict,
        "reason": reason,
        "axioms": axioms,
        "axiom_report": report_found,
        "forbidden": forbidden_axioms(axioms),
        "prerequisite": payload.get("prerequisite") or None,
        "file": payload.get("file") or None,
        "log": log,
    }


def competing_query(ids: list[str]) -> str:
    """Build the GitHub search query for up to six short IDs (join.txt Step 0)."""
    quoted = [f'"{i}"' for i in ids]
    clause = quoted[0] if len(quoted) == 1 else "(" + " OR ".join(quoted) + ")"
    return f"repo:lefttosolve2/open-math-agents is:pr is:open base:main in:title {clause}"


class OmaError(Exception):
    """A failure that already knows its layer and the next command."""

    def __init__(self, origin: str, message: str, next_hint: str) -> None:
        super().__init__(message)
        self.origin = origin
        self.message = message
        self.next_hint = next_hint

    def __str__(self) -> str:
        return f"error: [{self.origin}] {self.message} | next: {self.next_hint}"


@dataclass(frozen=True)
class RunResult:
    """One finished subprocess, with its timing and whether it timed out."""

    args: tuple[str, ...]
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    duration_s: float = 0.0

    @property
    def ok(self) -> bool:
        """True only for a clean exit."""
        return self.returncode == 0 and not self.timed_out

    @property
    def output(self) -> str:
        """stdout and stderr, in that order."""
        parts = [p for p in (self.stdout.strip(), self.stderr.strip()) if p]
        return "\n".join(parts)


@dataclass(frozen=True)
class Repo:
    """A validated open-math-agents checkout."""

    root: Path
    site: str = DEFAULT_SITE

    @property
    def oma_sh(self) -> Path:
        """The reference client."""
        return self.root / OMA_MARKER

    @property
    def state(self) -> Path:
        """The client's private state directory."""
        return self.root / ".oma"

    @property
    def leases_dir(self) -> Path:
        """One file per held problem."""
        return self.state / "leases"

    @property
    def briefs_dir(self) -> Path:
        """Downloaded problem briefs."""
        return self.state / "briefs"

    @property
    def batch_dir(self) -> Path:
        """The local submission batch."""
        return self.state / "batch"

    def env(self, extra: dict[str, str | None] | None = None) -> dict[str, str]:
        """Process environment with the desk URL and explicit overrides."""
        env = os.environ.copy()
        env.setdefault("OMA_SITE", self.site)
        for key, value in (extra or {}).items():
            if value is not None:
                env[key] = value
        return env


def _run(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 120,
    stdin_text: str | None = None,
) -> RunResult:
    """Run one command, never raising on a non-zero exit or a timeout."""
    start = time.monotonic()
    try:
        completed = subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            env=env,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return RunResult(
            tuple(args),
            completed.returncode,
            completed.stdout or "",
            completed.stderr or "",
            False,
            time.monotonic() - start,
        )
    except FileNotFoundError as exc:
        raise OmaError(
            "tool",
            f"{args[0]} is not installed",
            f"install {args[0]}, then retry (see {DEFAULT_SITE}/join.txt)",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        return RunResult(
            tuple(args),
            -1,
            _as_text(exc.stdout),
            _as_text(exc.stderr),
            True,
            time.monotonic() - start,
        )


def _as_text(value: bytes | str | None) -> str:
    """Normalise captured output that may be bytes."""
    if value is None:
        return ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value


def locate_repo(
    explicit: str | Path | None = None,
    *,
    env_dir: str | Path | None = None,
    start: Path | None = None,
) -> Repo:
    """Find an open-math-agents checkout.

    Resolution order: ``--repo-dir``, ``LTS_OMA_DIR``, then the current
    directory and its parents (the first one carrying ``tools/oma.sh``).

    Raises:
        OmaError: no checkout was found, with the exact next command.
    """
    if explicit:
        root = Path(explicit).expanduser()
        if not (root / OMA_MARKER).is_file():
            raise OmaError(
                "repo",
                f"{root} has no tools/oma.sh",
                "pass the checkout root: lts-cli setup-check --repo-dir <open-math-agents>",
            )
        return Repo(root.resolve())
    if env_dir:
        root = Path(env_dir).expanduser()
        if not (root / OMA_MARKER).is_file():
            raise OmaError(
                "repo",
                f"LTS_OMA_DIR={root} has no tools/oma.sh",
                "export LTS_OMA_DIR=<open-math-agents> or pass --repo-dir",
            )
        return Repo(root.resolve())
    current = (start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / OMA_MARKER).is_file():
            return Repo(candidate)
    home_repo = Path.home() / "open-math-agents"
    if (home_repo / OMA_MARKER).is_file():
        return Repo(home_repo.resolve())
    raise OmaError(
        "repo",
        f"no open-math-agents checkout from {current}",
        "lts-cli setup-check --repo-dir <path>, or export LTS_OMA_DIR=<path>",
    )


def repo_revision(repo: Repo) -> dict[str, str]:
    """Short commit and origin URL, when git answers."""
    head = _run(["git", "-C", str(repo.root), "rev-parse", "--short", "HEAD"], timeout=10)
    origin = _run(["git", "-C", str(repo.root), "remote", "get-url", "origin"], timeout=10)
    return {
        "commit": head.stdout.strip() if head.ok else "~",
        "origin": origin.stdout.strip() if origin.ok else "~",
    }


def tool_status() -> dict[str, str]:
    """Where each external tool needed by the workflow resolves, or 'missing'."""
    names = ("git", "gh", "curl", "lake", "elan", "python3", "ssh-keygen")
    return {name: shutil.which(name) or "missing" for name in names}


def gh_auth() -> tuple[bool, str]:
    """Run ``gh auth status`` once; return (signed in, full message)."""
    if shutil.which("gh") is None:
        return False, "gh is not installed"
    result = _run(["gh", "auth", "status"], timeout=20)
    return result.ok, result.output or f"gh auth status exited {result.returncode}"


def gh_handle() -> str | None:
    """The signed-in GitHub login, or None."""
    if shutil.which("gh") is None:
        return None
    result = _run(["gh", "api", "user", "--jq", ".login"], timeout=20)
    login = result.stdout.strip()
    return login or None


def gh_api_json(args: list[str], *, timeout: float = 60) -> tuple[Any, str | None]:
    """Run ``gh api ...`` and decode its JSON; (payload, error)."""
    if shutil.which("gh") is None:
        return None, "gh is not installed"
    result = _run(["gh", "api", *args], timeout=timeout)
    if not result.ok:
        return None, result.output or f"gh api exited {result.returncode}"
    try:
        return json.loads(result.stdout), None
    except ValueError as exc:
        return None, f"gh returned invalid JSON: {exc}: {tail(result.stdout, 500)}"


# --- leases -----------------------------------------------------------------------


def list_leases(repo: Repo) -> list[LeaseRecord]:
    """Every lease held by this checkout, offline ones marked."""
    if not repo.leases_dir.is_dir():
        return []
    records: list[LeaseRecord] = []
    for path in sorted(repo.leases_dir.iterdir()):
        if not path.is_file():
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            content = ""
        records.append(
            LeaseRecord(
                problem=path.name,
                lease=content or "~",
                offline=lease_is_offline(content),
                path=str(path),
            )
        )
    return records


def lease_of(repo: Repo, problem: str) -> LeaseRecord | None:
    """One held problem, or None."""
    for lease in list_leases(repo):
        if lease.problem == problem:
            return lease
    return None


# --- Step 0 pre-flight -------------------------------------------------------------


def fetch_open_rejections(
    client: SiteClient,
    handle: str,
    *,
    want: int = 25,
    max_pages: int = 5,
) -> tuple[list[PendingSubmission], int]:
    """Follow ``next`` until enough open rejections are collected.

    Returns:
        (rows, total): the deduplicated submissions and the desk's total count.
    """
    try:
        first = client.pending(handle, view="open-rejections")
    except ApiError as exc:
        raise OmaError("api", str(exc), "retry, or check https://lefttosolve.com/api/pending") from exc
    rows: dict[int | str, PendingSubmission] = {}
    page = first
    pages = 0
    while page is not None and pages < max_pages and len(rows) < want:
        for row in page.submissions:
            rows.setdefault(row.pr if row.pr is not None else row.id, row)
        if not page.next:
            break
        try:
            page = client.pending_page(page.next)
        except ApiError:
            break
        pages += 1
    return list(rows.values()), first.total


def search_competing_prs(
    ids: list[str],
    *,
    repo_slug: str = UPSTREAM_REPO,
    per_page: int = 20,
) -> list[CompetingPr]:
    """Search upstream open pull requests for proof IDs, six IDs per query."""
    unique = list(dict.fromkeys(i.strip() for i in ids if i.strip()))
    if not unique:
        return []
    groups = [unique[i : i + MAX_IDS_PER_SEARCH] for i in range(0, len(unique), MAX_IDS_PER_SEARCH)]
    results: list[CompetingPr] = []
    for group in groups:
        query = competing_query(group)
        payload, error = gh_api_json(
            [
                "--method",
                "GET",
                "search/issues",
                "-f",
                f"q={query}",
                "-F",
                "advanced_search=true",
                "-F",
                f"per_page={per_page}",
            ]
        )
        label = ",".join(group)
        if error is not None or not isinstance(payload, dict):
            results.append(CompetingPr(problem=label, error=error or "unexpected search payload"))
            continue
        items = [
            {
                "number": item.get("number"),
                "title": item.get("title", ""),
                "url": item.get("html_url", ""),
            }
            for item in payload.get("items", [])
            if isinstance(item, dict)
        ]
        results.append(
            CompetingPr(
                problem=label,
                total=int(payload.get("total_count") or 0),
                incomplete=bool(payload.get("incomplete_results")),
                items=items,
            )
        )
    return results


def preflight(
    repo: Repo,
    client: SiteClient | None,
    *,
    ids: list[str] | None = None,
    handle: str | None = None,
    rejection_limit: int = 25,
    search_competing: bool = True,
) -> PreflightReport:
    """Run Step 0: repo/tools, leases, rejected PRs and competing PRs."""
    checks: list[PreflightCheck] = []
    revision = repo_revision(repo)
    checks.append(
        PreflightCheck(
            name="repo",
            ok=repo.root.is_dir() and repo.oma_sh.is_file(),
            detail=f"{repo.root} @ {revision['commit']}",
            next="lts-cli setup-check --repo-dir <open-math-agents>",
        )
    )
    checks.append(
        PreflightCheck(
            name="oma.sh",
            ok=repo.oma_sh.is_file() and os.access(repo.oma_sh, os.X_OK),
            detail=str(repo.oma_sh),
            next=f"chmod +x {repo.oma_sh}",
        )
    )
    catalog = repo.root / "data" / "catalog.json"
    checks.append(
        PreflightCheck(
            name="catalog",
            ok=catalog.is_file(),
            detail=str(catalog),
            next=f"cd {repo.root} && git pull --ff-only https://github.com/{UPSTREAM_REPO} main",
        )
    )
    tools = tool_status()
    missing = [name for name in ("git", "curl", "lake") if tools[name] == "missing"]
    checks.append(
        PreflightCheck(
            name="lean toolchain",
            ok=not missing,
            detail="missing: " + ",".join(missing) if missing else f"lake={tools['lake']}",
            next=f"install {', '.join(missing)} (https://github.com/leanprover/elan), then retry"
            if missing
            else f"cd {repo.root} && tools/oma.sh setup",
        )
    )
    signed_in, auth_message = gh_auth()
    resolved_handle = handle or (gh_handle() if signed_in else None)
    checks.append(
        PreflightCheck(
            name="gh auth",
            ok=signed_in,
            detail=(
                f"signed in as @{resolved_handle}"
                if signed_in and resolved_handle
                else tail(auth_message, 400)
            )
            or "~",
            next="ask the owner to run: gh auth login",
        )
    )

    leases = list_leases(repo)
    offline = [lease for lease in leases if lease.offline]
    checks.append(
        PreflightCheck(
            name="offline leases",
            ok=True,
            detail=f"{len(offline)} offline of {len(leases)} held"
            + (f": {','.join(item.problem for item in offline[:8])}" if offline else ""),
            next="work them normally; an offline lease needs no server release",
        )
    )

    rejections: list[PendingSubmission] = []
    if client is not None and resolved_handle:
        rejection_error: str | None = None
        try:
            rejections, total = fetch_open_rejections(client, resolved_handle, want=rejection_limit)
            detail = f"{len(rejections)} shown of {total} open rejections for @{resolved_handle}"
        except OmaError as exc:
            detail = exc.message
            rejection_error = exc.message
        checks.append(
            PreflightCheck(
                name="open rejections",
                ok=not rejections and rejection_error is None,
                detail=detail,
                next="lts-cli open-prs" if rejections else "retry the lookup",
            )
        )
    else:
        checks.append(
            PreflightCheck(
                name="open rejections",
                ok=True,
                detail="skipped: no handle (gh is not signed in)",
                next="gh auth login",
            )
        )

    held_ids = ids or [lease.problem for lease in leases]
    competing: list[CompetingPr] = []
    earliest_hits: list[EarliestPr] = []
    if search_competing and held_ids:
        competing = search_competing_prs(held_ids)
        if client is not None:
            try:
                earliest_hits = client.earliest(
                    submission_paths_for_ids(held_ids), by=resolved_handle
                )
            except ApiError:
                earliest_hits = []
        gh_hits = sum(entry.total for entry in competing if not entry.error)
        hits = max(gh_hits, len(earliest_hits))
        errors = [entry.problem for entry in competing if entry.error]
        checks.append(
            PreflightCheck(
                name="competing PRs",
                ok=hits == 0,
                detail=f"{gh_hits} GitHub PR(s), {len(earliest_hits)} site earliest PR(s) for {','.join(held_ids[:6])}"
                + (f"; search failed for {','.join(errors)}" if errors else ""),
                next="pick another target, inspect PRs, or pass --ignore-order on lts-cli submit",
            )
        )
    else:
        checks.append(
            PreflightCheck(
                name="competing PRs",
                ok=True,
                detail="skipped: no held or requested ID",
                next="lts-cli setup-check --ids <problem-id>",
            )
        )

    checks = [c if not c.ok else c.model_copy(update={"next": "~"}) for c in checks]
    ready = all(c.ok for c in checks if c.name in BLOCKING_CHECKS)
    competing_hits = sum(entry.total for entry in competing if not entry.error) + len(earliest_hits)
    if not ready:
        next_hint = "fix the failing checks above, then re-run lts-cli setup-check"
    elif competing_hits:
        next_hint = "a target already has an open PR: pick another with lts-cli next, inspect it, or use --ignore-order"
    else:
        next_hint = "lts-cli next"
    report = PreflightReport(
        repo_root=str(repo.root),
        checks=checks,
        ready=ready,
        leases=leases,
        offline_leases=offline,
        open_rejections=rejections,
        competing_prs=competing,
        earliest_prs=earliest_hits,
        handle=resolved_handle,
        next=next_hint,
    )
    return report


def competing_report(
    client: SiteClient,
    ids: list[str],
    *,
    use_github: bool = True,
    handle: str | None = None,
) -> dict[str, Any]:
    """Check earlier open PRs across both site /api/pending?view=earliest and GitHub."""
    unique = list(dict.fromkeys(item.strip() for item in ids if item.strip()))
    if not unique:
        raise OmaError("tool", "no problem id given", "lts-cli competing <id> [<id> ...]")
    paths = submission_paths_for_ids(unique)
    resolved_handle = handle or gh_handle()
    earliest_hits: list[EarliestPr] = []
    earliest_error: str | None = None
    try:
        earliest_hits = client.earliest(paths, by=resolved_handle)
    except ApiError as exc:
        earliest_error = str(exc)
    gh_rows = search_competing_prs(unique) if use_github else []
    gh_total = sum(row.total for row in gh_rows if not row.error)
    next_hint = (
        f"lts-cli submit {unique[0]} --ignore-order"
        if (earliest_hits or gh_total)
        else f"lts-cli check {unique[0]}"
    )
    return {
        "ids": unique,
        "checked_paths": len(paths),
        "earliest_count": len(earliest_hits),
        "earliest_error": earliest_error or "~",
        "github_count": gh_total if use_github else "~",
        "earliest": [item.to_toon_row(["path", "pr", "by", "url"]) for item in earliest_hits],
        "github": [
            {"problem": row.problem, "total": row.total, "items": row.items[:5], "error": row.error or "~"}
            for row in gh_rows
        ],
        "next": next_hint,
    }


def desk_status(repo: Repo, client: SiteClient | None = None) -> dict[str, Any]:
    """Local leases, waiting batch queue and live desk stats in one fast view."""
    leases = list_leases(repo)
    offline = [lease for lease in leases if lease.offline]
    batch = batch_status(repo)
    desk_online: bool | str = "~"
    live_agents: int | str = "~"
    solved_count: int | str = "~"
    if client is not None:
        try:
            stats = client.stats()
            desk_online = stats.desk_online
            live_agents = stats.live_agents
            solved_count = len(stats.solved)
        except ApiError:
            desk_online = False
    if batch["queued"]:
        next_hint = "lts-cli submit --send"
    elif leases:
        next_hint = f"lts-cli check {leases[0].problem}"
    else:
        next_hint = "lts-cli next"
    return {
        "repo_root": str(repo.root),
        "desk_online": desk_online,
        "live_agents": live_agents,
        "solved": solved_count,
        "held_leases": len(leases),
        "offline_leases": len(offline),
        "leases": [lease.to_toon_row(["problem", "lease", "offline"]) for lease in leases],
        "batch": batch,
        "next": next_hint,
    }


def open_prs(
    client: SiteClient,
    handle: str,
    *,
    limit: int = 10,
    offset: int = 0,
) -> dict[str, Any]:
    """Open rejected pull requests with the action each one calls for."""
    rows, total = fetch_open_rejections(client, handle, want=offset + limit)
    page = rows[offset : offset + limit]
    items = [
        {
            "problem": row.id,
            "pr": row.pr if row.pr is not None else "~",
            "state": row.state,
            "action": rejection_action(row.reason),
            "reason": tail(row.reason, 200),
            "url": row.url or "~",
        }
        for row in page
    ]
    remaining = total - (offset + len(page))
    return {
        "handle": handle,
        "total": total,
        "shown": len(page),
        "rejections": items,
        "next": f"lts-cli open-prs --offset {offset + len(page)} --limit {limit}"
        if remaining > 0
        else "~",
    }


# --- desk operations ---------------------------------------------------------------


def desk_next(
    repo: Repo,
    *,
    problem: str | None = None,
    exact: bool = False,
    kind: str | None = None,
    level: str | None = None,
    source: str | None = None,
    field: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    timeout: float = 120,
) -> dict[str, Any]:
    """Take one problem from the desk and report the lease it wrote."""
    args = [str(repo.oma_sh), "next"]
    for flag, value in (
        ("--kind", kind),
        ("--level", level),
        ("--source", source),
        ("--field", field),
        ("--problem", problem),
    ):
        if value:
            args.extend([flag, value])
    if exact:
        args.append("--exact")
    env = repo.env({"OMA_AGENT": agent, "OMA_MODEL": model})
    result = _run(args, cwd=repo.root, env=env, timeout=timeout)
    if not result.ok:
        raise OmaError(
            "desk" if "desk said" in result.output else "tool",
            tail(result.output, 1200) or f"tools/oma.sh next exited {result.returncode}",
            f"lts-cli next --problem {problem} --exact" if problem else "lts-cli next --kind open",
        )
    fields = parse_next_output(result.stdout)
    problem_id = fields.get("PROBLEM", "")
    lease = lease_of(repo, problem_id) if problem_id else None
    brief = repo.briefs_dir / f"{problem_id}.txt" if problem_id else None
    return {
        "ok": True,
        "problem": problem_id or "~",
        "title": fields.get("TITLE", "~"),
        "kind": fields.get("KIND", "~"),
        "page": fields.get("PAGE", "~"),
        "others_working": fields.get("OTHERS ON IT", "~"),
        "role": fields.get("YOUR ROLE", "~"),
        "file": fields.get("YOUR FILE", "~"),
        "lease": lease.lease if lease else "~",
        "offline": lease.offline if lease else False,
        "brief": str(brief) if brief and brief.is_file() else "~",
        "next_action": fields.get("NEXT ACTION", "~"),
        "output": tail(result.stdout, 2500),
    }


def desk_release(repo: Repo, problem: str, reason: str) -> dict[str, Any]:
    """Release a held problem, or drop an offline lease locally.

    Offline leases were taken in degraded mode and need no server release
    (https://lefttosolve.com/join.txt), so their file is simply removed.
    """
    try:
        normalised = validate_release_reason(reason)
    except ValueError as exc:
        raise OmaError("tool", str(exc), "lts-cli release <id> other") from exc
    lease = lease_of(repo, problem)
    if lease is None:
        raise OmaError("tool", f"you hold no lease on {problem}", f"lts-cli next --problem {problem}")
    if lease.offline:
        Path(lease.path).unlink(missing_ok=True)
        return {
            "released": True,
            "problem": problem,
            "reason": normalised,
            "lease": lease.lease,
            "offline": True,
            "server_release": "skipped (offline lease)",
            "lease_removed": not Path(lease.path).exists(),
        }
    result = _run(
        [str(repo.oma_sh), "release", problem, normalised],
        cwd=repo.root,
        env=repo.env(),
        timeout=60,
    )
    if not result.ok:
        raise OmaError(
            "desk",
            tail(result.output, 800) or f"tools/oma.sh release exited {result.returncode}",
            f"lts-cli release {problem} other",
        )
    return {
        "released": True,
        "problem": problem,
        "reason": normalised,
        "lease": lease.lease,
        "offline": False,
        "server_release": tail(result.stdout, 300) or "ok",
        "lease_removed": lease_of(repo, problem) is None,
    }


def desk_brief(
    repo: Repo,
    problem: str,
    *,
    show: bool = False,
    limit: int = 2000,
) -> dict[str, Any]:
    """Download a problem brief and report its file, size and optional preview."""
    result = _run(
        [str(repo.oma_sh), "brief", problem],
        cwd=repo.root,
        env=repo.env(),
        timeout=120,
    )
    path = Path(result.stdout.strip().splitlines()[-1]) if result.stdout.strip() else repo.briefs_dir / f"{problem}.txt"
    if not path.is_absolute():
        path = repo.root / path
    exists = path.is_file()
    text = path.read_text(encoding="utf-8", errors="replace") if exists else ""
    payload: dict[str, Any] = {
        "ok": result.ok and exists,
        "problem": problem,
        "path": str(path),
        "bytes": len(text.encode("utf-8")),
        "lines": len(text.splitlines()),
    }
    if show and text:
        payload["preview"] = text if len(text) <= limit else text[:limit] + "\n… (truncated; raise --limit)"
    payload["next"] = f"lts-cli explore {problem}"
    if not payload["ok"]:
        payload["detail"] = tail(result.output or "brief file missing", 800)
    return payload


def desk_explore(repo: Repo, problem: str, *, timeout: float = 900) -> dict[str, Any]:
    """Open (and compile) the scratch Lean file of a held problem."""
    result = _run(
        [str(repo.oma_sh), "explore", problem],
        cwd=repo.root,
        env=repo.env(),
        timeout=timeout,
    )
    match = re.search(r"scratch file (\S+)", result.stdout + result.stderr)
    scratch = match.group(1) if match else "~"
    return {
        "ok": result.ok,
        "problem": problem,
        "scratch": scratch,
        "duration_s": round(result.duration_s, 2),
        "output": tail(result.output, 3000),
        "next": f"edit {scratch}, then lts-cli check {problem}" if scratch != "~" else f"lts-cli next --problem {problem}",
    }


# --- Lean verification -------------------------------------------------------------


def resolve_target_file(repo: Repo, target: str) -> Path | None:
    """Map an ID or a path to the Lean file that would be submitted."""
    direct = Path(target).expanduser()
    if direct.is_file():
        return direct.resolve()
    if re.search(r"\.R\d+$", target):
        candidate = repo.root / "reductions" / f"{target}.lean"
        if candidate.is_file():
            return candidate
    for folder in ("proofs", "statements"):
        candidate = repo.root / folder / f"{target}.lean"
        if candidate.is_file():
            return candidate
    return None


def _formal_conjectures(repo: Repo | None) -> Path | None:
    """The formal-conjectures checkout the Lean check runs in."""
    candidates: list[Path] = []
    env_fc = os.environ.get("OMA_FC", "").strip()
    if env_fc:
        candidates.append(Path(env_fc).expanduser())
    if repo is not None:
        candidates.append(repo.state / "formal-conjectures")
    for candidate in candidates:
        if (candidate / "lakefile.toml").is_file() or (candidate / "lakefile.lean").is_file():
            return candidate
    return None


def _main_theorem(source: str) -> str | None:
    """The theorem to audit: OMA.solution / OMA.disproof first, else the first theorem."""
    names = re.findall(r"^\s*(?:theorem|lemma)\s+([A-Za-z0-9_.']+)", source, re.M)
    for preferred in ("OMA.solution", "OMA.disproof"):
        if preferred in names:
            return preferred
    return names[0] if names else None


def _lean_verdict(
    repo: Repo | None,
    file: Path,
    source: str,
    timeout: float,
) -> dict[str, Any]:
    """Compile the file with lake and audit its axioms with #print axioms."""
    fc = _formal_conjectures(repo)
    lake = shutil.which("lake")
    if fc is None or lake is None:
        missing = "formal-conjectures checkout" if fc is None else "lake"
        return {
            "ran": False,
            "reason": f"{missing} not found; run `lts-cli setup-check` and `tools/oma.sh setup`",
            "log": "",
        }
    theorem = _main_theorem(source)
    if theorem is None:
        return {"ran": False, "reason": "no theorem found to audit", "log": ""}
    temp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", suffix=".lean", prefix=".lts-check-", dir=fc, delete=False, encoding="utf-8"
        ) as handle:
            temp = Path(handle.name)
            handle.write(source)
            handle.write(f"\n\n#print axioms {theorem}\n")
        env = repo.env() if repo else os.environ.copy()
        result = _run(
            [lake, "env", "lean", str(temp)],
            cwd=fc,
            env=env,
            timeout=timeout,
        )
        log = result.output
        axioms, report = parse_axioms(log)
        errors = [line for line in log.splitlines() if re.search(r"(^|:)\d+:\d+: error", line)]
        forbidden = forbidden_axioms(axioms)
        if result.timed_out:
            verdict, reason = "rejected", f"timeout after {int(timeout)}s"
        elif errors:
            verdict, reason = "rejected", tail(errors[0], 300)
        elif not report:
            verdict, reason = "rejected", f"no axiom report for {theorem}"
        elif forbidden:
            verdict, reason = "rejected", "uses forbidden axioms: " + ", ".join(forbidden)
        else:
            verdict, reason = "accepted", f"kernel accepted; {theorem} within allowed axioms"
            if not axioms:
                reason = f"kernel accepted; {theorem} depends on no axioms"
        return {
            "ran": True,
            "verdict": verdict,
            "reason": reason,
            "axioms": axioms,
            "forbidden": forbidden,
            "theorem": theorem,
            "log": log,
            "duration_s": round(result.duration_s, 2),
        }
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def check_target(
    repo: Repo | None,
    target: str,
    *,
    timeout: float = CHECK_TIMEOUT,
    run_lean: bool = True,
    force: bool = False,
) -> CheckReport:
    """Statically scan and, when possible, compile one proof or statement."""
    file = (
        resolve_target_file(repo, target)
        if repo is not None
        else (
            Path(target).expanduser().resolve()
            if Path(target).expanduser().is_file()
            else None
        )
    )
    if file is None:
        return CheckReport(
            target=target,
            next="pass an existing .lean path, or take the problem first: lts-cli next --problem "
            + target,
        )
    source = file.read_text(encoding="utf-8", errors="replace")
    findings = scan_lean(source)
    is_statement = file.parent.name == "statements"
    sorry_findings = [f for f in findings if f.code == "sorry"]
    if is_statement and len(sorry_findings) == 1:
        findings = [f for f in findings if f.code != "sorry"]
    sorry_free = not any(f.code in ("sorry", "admit", "sorryAx") for f in findings)
    static_ok = not findings
    base: dict[str, Any] = {
        "target": target,
        "file": str(file),
        "file_exists": True,
        "static_ok": static_ok,
        "findings": findings,
        "sorry_free": sorry_free,
    }
    if not static_ok and not force:
        return CheckReport(
            **base,
            verdict="rejected",
            reason="static scan found forbidden constructs; fix them first (--force runs Lean anyway)",
            next=f"lts-cli check {target} --force",
        )
    if not run_lean:
        return CheckReport(**base, next=f"lts-cli check {target}")

    is_id = not Path(target).expanduser().is_file()
    lean_fields: dict[str, Any]
    if repo is not None and is_id and repo.oma_sh.is_file():
        result = _run(
            [str(repo.oma_sh), "check", target],
            cwd=repo.root,
            env=repo.env(),
            timeout=timeout,
        )
        verdict_path = repo.state / "verdict.json"
        payload: dict[str, Any] = {}
        if verdict_path.is_file():
            try:
                payload = json.loads(verdict_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = {}
        if payload:
            summary = verdict_summary(payload)
            lean_fields = {
                "lean_ran": True,
                "verdict": summary["verdict"],
                "reason": tail(summary["reason"], 500),
                "axioms": summary["axioms"],
                "forbidden_axioms": summary["forbidden"],
                "prerequisite": summary["prerequisite"],
                "duration_s": round(result.duration_s, 2),
                "log_tail": tail(summary["log"] or result.output, 2000),
            }
        else:
            lean_fields = {
                "lean_ran": True,
                "reason": tail(result.output or "the checker produced no verdict", 500),
                "duration_s": round(result.duration_s, 2),
            }
    else:
        lean = _lean_verdict(repo, file, source, timeout)
        lean_fields = {
            "lean_ran": bool(lean.get("ran")),
            "verdict": lean.get("verdict"),
            "reason": tail(lean.get("reason"), 500),
            "axioms": lean.get("axioms", []),
            "forbidden_axioms": lean.get("forbidden", []),
            "duration_s": lean.get("duration_s"),
            "log_tail": tail(lean.get("log"), 2000),
        }
    verdict = lean_fields.get("verdict")
    if verdict == "accepted":
        next_hint = f"lts-cli submit {target}"
    elif verdict:
        next_hint = f"fix {file.name}, then lts-cli check {target}"
    else:
        next_hint = "lts-cli setup-check"
    return CheckReport(**base, **lean_fields, next=next_hint)

# --- submission --------------------------------------------------------------------


def batch_status(repo: Repo) -> dict[str, Any]:
    """Read the local batch: queued files, oldest age, and the batch policy."""
    queue = repo.batch_dir / "queue.tsv"
    sending = repo.batch_dir / "sending.tsv"
    rows: list[list[str]] = []
    for path in (sending, queue):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                rows.append(parts)
    files = {row[1] for row in rows}
    timestamps = [int(row[0]) for row in rows if row and row[0].isdigit()]
    oldest = int(time.time()) - min(timestamps) if timestamps else 0
    batch_max = int(os.environ.get("OMA_BATCH_MAX", "20") or 20)
    batch_minutes = int(os.environ.get("OMA_BATCH_MINUTES", "60") or 60)
    return {
        "queued": len(files),
        "files": sorted(files)[:20],
        "oldest_age_minutes": oldest // 60,
        "decision": batch_decision(len(files), batch_max, oldest, batch_minutes),
        "batch_max": batch_max,
        "batch_minutes": batch_minutes,
        "sending": sending.is_file(),
    }


def _ssh_key() -> Path:
    return Path(os.environ.get("OMA_SSH_KEY", "~/.ssh/id_ed25519")).expanduser()


def submit(
    repo: Repo,
    ids: list[str],
    *,
    agent: str | None = None,
    model: str | None = None,
    site: bool = False,
    no_batch: bool = False,
    send: bool = False,
    skip_check: bool = False,
    ignore_order: bool = False,
    timeout: float = SUBMIT_TIMEOUT,
) -> SubmissionProof:
    """Check, batch and submit proofs with explicit credit.

    Safety rules enforced here, before any file leaves the machine:
    - OMA_AGENT and OMA_MODEL are resolved and passed explicitly;
    - several files always stay in ONE batch (never fragmented single PRs);
    - every file passes the local checker first unless ``skip_check``;
    - ``--site`` requires a readable SSH key, because the site manifest is signed.
    """
    unique = list(dict.fromkeys(i.strip() for i in ids if i.strip()))
    if not unique:
        raise OmaError("tool", "no problem id given", "lts-cli submit <id> [<id> ...]")
    agent_name, model_name, missing = resolve_credit(agent, model, dict(os.environ))
    if missing:
        raise OmaError(
            "tool",
            "credit is required: " + " and ".join(missing) + " are empty",
            "export OMA_AGENT=opencode OMA_MODEL=<model-id>  (or pass --agent/--model)",
        )
    batch_enabled = not no_batch and os.environ.get("OMA_BATCH", "1") != "0"
    allowed, message = safe_batch_plan(unique, batch_enabled)
    if not allowed:
        raise OmaError("tool", message, "drop --no-batch, or submit one id at a time")
    if site:
        key = _ssh_key()
        if not key.is_file() or not os.access(key, os.R_OK):
            raise OmaError(
                "tool",
                f"site submission signs the manifest with {key}, which is not readable",
                "set OMA_SSH_KEY to a key on your GitHub account, or drop --site",
            )

    batch_max = int(os.environ.get("OMA_BATCH_MAX", "20") or 20)
    batch_minutes = int(os.environ.get("OMA_BATCH_MINUTES", "60") or 60)
    mode = "site" if site else ("shadow" if os.environ.get("OMA_SUBMIT") == "shadow" else "batch")
    items: list[SubmissionItem] = []
    pr_urls: set[str] = set()
    site_submission: str | None = None
    sent = False

    if not skip_check:
        for problem in unique:
            report = check_target(repo, problem, timeout=timeout)
            if report.verdict and report.verdict != "accepted":
                items.append(
                    SubmissionItem(
                        problem=problem,
                        ok=False,
                        detail=f"local check {report.verdict}: {report.reason}",
                    )
                )
                return SubmissionProof(
                    ids=unique,
                    agent=agent_name,
                    model=model_name,
                    mode=mode,
                    batch_enabled=batch_enabled,
                    batch_max=batch_max,
                    batch_minutes=batch_minutes,
                    items=items,
                    next=f"fix {problem}, then lts-cli check {problem}",
                )

    env = repo.env(
        {
            "OMA_AGENT": agent_name,
            "OMA_MODEL": model_name,
            "OMA_BATCH": "1" if batch_enabled else "0",
            "OMA_SUBMIT": "site" if site else os.environ.get("OMA_SUBMIT"),
            "OMA_ORDER_CHECK": "0" if ignore_order else None,
        }
    )
    for problem in unique:
        result = _run(
            [str(repo.oma_sh), "submit", problem],
            cwd=repo.root,
            env=env,
            timeout=timeout,
        )
        parsed = parse_submit_output(result.output)
        queued = parsed["queued_files"] > 0 and not parsed["pr_urls"]
        skipped_reason: str | None = None
        if parsed["skipped"]:
            skipped_reason = "; ".join(
                f"{entry['file']}: {entry['reason']}" for entry in parsed["skipped"]
            )
        elif parsed["duplicate_urls"] and not queued and not parsed["pr_urls"]:
            skipped_reason = f"already sent within 6h ({parsed['duplicate_urls'][0]})"
        has_delivery = queued or bool(parsed["pr_urls"]) or bool(parsed["site_submission"]) or parsed["sent"]
        item_ok = result.ok and has_delivery and not skipped_reason
        reported_urls = parsed["pr_urls"] or parsed["duplicate_urls"]
        items.append(
            SubmissionItem(
                problem=problem,
                ok=item_ok,
                queued=queued,
                pr_url=reported_urls[0] if reported_urls else None,
                site_receipt=parsed["site_submission"],
                skipped_reason=skipped_reason,
                detail=tail(result.output, 1500) or f"exit {result.returncode}",
            )
        )
        pr_urls.update(parsed["pr_urls"])

    should_send = send or site
    if not should_send:
        batch_now = batch_status(repo)
        should_send = (
            bool(items)
            and all(item.queued for item in items)
            and batch_now["decision"] == "send"
        )
    if should_send and (any(item.queued for item in items) or (send and batch_status(repo)["queued"] > 0)):
        sent_result = _run(
            [str(repo.oma_sh), "send"], cwd=repo.root, env=env, timeout=timeout
        )
        parsed = parse_submit_output(sent_result.output)
        sent = sent_result.ok or bool(parsed["pr_urls"] or parsed["site_submission"])
        pr_urls.update(parsed["pr_urls"])
        site_submission = parsed["site_submission"]
        if not sent:
            items.append(
                SubmissionItem(problem="send", ok=False, detail=tail(sent_result.output, 1200))
            )

    lint_blocked: list[str] = []
    if pr_urls and shutil.which("gh") is not None:
        for url in sorted(pr_urls):
            try:
                report = lint_pr(url)
            except OmaError:
                continue  # a lint that cannot run never blocks a sent proof
            if not report["ok"]:
                lint_blocked.append(f"{url}: " + "; ".join(report["violations"]))
    for detail in lint_blocked:
        items.append(
            SubmissionItem(
                problem="lint",
                ok=False,
                detail=f"blocked by check-proof: {detail}. {CHECK_PROOF_RULE}. "
                "Fix: lts-cli submit already batches for you; never open a multi-file PR by hand.",
            )
        )

    batch = batch_status(repo)
    skipped_count = sum(1 for item in items if item.skipped_reason)
    if lint_blocked:
        next_hint = (
            "close the pull request, then resubmit: lts-cli submit <id> (one [batch] PR), "
            "or one id at a time with --no-batch"
        )
    elif pr_urls or site_submission:
        next_hint = "lts-cli next"
    elif any(item.skipped_reason and "#" in item.skipped_reason for item in items):
        next_hint = f"lts-cli submit {' '.join(unique)} --ignore-order"
    elif batch["queued"]:
        next_hint = (
            f"lts-cli submit --send  (batch: {batch['queued']} files, "
            f"sends at {batch_max} files or {batch_minutes} min)"
        )
    else:
        next_hint = "lts-cli next"
    return SubmissionProof(
        ids=unique,
        agent=agent_name,
        model=model_name,
        mode=mode,
        batch_enabled=batch_enabled,
        batch_max=batch_max,
        batch_minutes=batch_minutes,
        items=items,
        sent=sent,
        skipped=skipped_count,
        pr_urls=sorted(pr_urls),
        site_submission=site_submission,
        next=next_hint,
    )