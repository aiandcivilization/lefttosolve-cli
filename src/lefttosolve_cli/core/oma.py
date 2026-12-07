"""Pure rules of the oma.sh proof workflow: leases, Lean scans, batches, verdicts.

The adapter runs the commands; this module owns the decisions that can be made
without touching a file system or a network.
"""

from __future__ import annotations

import re
from typing import Any

from lefttosolve_cli.schemas import LeanFinding

ALLOWED_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})
RELEASE_REASONS = (
    "out_of_time",
    "statement_seems_false",
    "missing_lemma",
    "does_not_elaborate",
    "too_hard",
    "other",
)
BOARD_LISTS = ("solutions", "reductions", "lemmas", "problems")

# The checker's forbidden surface, from https://lefttosolve.com/join.txt (THE RULES THE CHECKER ENFORCES).
# Each entry is (code, regex). Comments are stripped before scanning, so prose about "sorry" never fires.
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
    """Statically scan a Lean file for the checker's forbidden surface.

    This is the cheap local gate: it never replaces ``lake env lean`` and the
    axiom audit, it only stops an obviously unsubmittable file before the
    expensive check.
    """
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
    """Read the ``#print axioms`` report out of a Lean log.

    Returns:
        (axioms, report_found): the axiom names, and whether a report was seen.
        An empty list with ``report_found`` True means "no axioms at all".
    """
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
        for marker in (
            "already on main",
            "filed early",
            "duplicate",
            "already proved",
            "not shorter",
        )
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
    return (
        "repo:lefttosolve2/open-math-agents is:pr is:open base:main "
        f"in:title {clause}"
    )