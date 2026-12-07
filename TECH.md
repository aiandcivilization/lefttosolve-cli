# TECH.md

Technology and architecture decisions for `lefttosolve-cli`. This package is a
standalone open-source CLI: it has **no** `cli_common` and no `god-tier-cli`
runtime dependency.

## Technology Matrix

| Layer | Technology | Pin | Why this one |
|---|---|---|---|
| Language | Python | `>=3.12,<3.16` | Modern typing (`X \| None`, PEP 695) and the fleet's supported interpreter range. |
| CLI framework | Typer | `>=0.12` | Typed arguments, variadic positionals, and Click-based help without hand-written parsers. |
| Output | python-toon | `>=0.2.0` | The only stdout format: token-efficient, tabular, and machine-decodable. No JSON mode, no Rich. |
| Boundary models | Pydantic v2 | `>=2.0` | One typed parse per API payload, camelCase aliases, frozen models, strict validation of our own envelopes. |
| HTTP | requests | `>=2.31` | Keep-alive sessions, explicit timeouts, full response bodies on error. |
| Command suggestion | rapidfuzz | `>=3.0` | `suggest "<goal>"` ranks 30 commands by intent without a hand-maintained alias list. |
| Build backend | hatchling | latest | `src/` layout, one wheel target, zero setup.py. |
| Packaging | uv | latest | `uv sync`, `uv run`, `uv lock`: one lock per checkout, never committed. |
| Boundaries | tach | latest | A Rust AST check that `core` cannot import `adapters`, `adapters` cannot import `core`, and `cli` is the only assembler. |
| Lint | ruff | latest | Import order, pyupgrade, bugbear and simplify in one pass. |
| Types | ty | latest | Fast structural type checking through Typer decorators and Pydantic models. |
| Proof workflow | `tools/oma.sh` + `gh` | upstream | The reference client owns desk leases, the batch and the pull request; this CLI wraps it instead of re-implementing it. |
| Lean checking | Lean 4 / lake / elan | repo `lean-toolchain` | The kernel is the only judge: `lake env lean` plus `#print axioms`. |
| Remote data | LTS Wiki API, LTS desk API | live | Read-only JSON: wiki.lefttosolve.com and lefttosolve.com. |

## Layer & Role

The package is a Functional Core / Imperative Shell:

```text
cli.py                  Typer shell: parse flags, call one function, print TOON
  ├── adapters/         imperative shell: HTTP (wiki_client, site_client) and oma.sh (oma_adapter)
  ├── core/             pure transforms: rows, bounded pages, Lean scan, batch rules
  ├── schemas.py        typed boundary models for every external payload
  └── toon_runtime.py   one output path, output-schema registry, error contract
```

`tach.toml` (exact mode) enforces the layering:

- `schemas` and `toon_runtime` depend on nothing internal;
- `core` depends on `schemas` (and its own pure helpers);
- `adapters` depends on `schemas` and `toon_runtime` only;
- `cli` is the only module that may import `core` and `adapters` together.

The oma adapter deliberately re-states its pure rules locally instead of
importing `core`: the boundary says adapters cannot depend on core, and the
adapter must remain usable by any shell (CLI, editor plugin, CI script).

## Strengths & Limitations

**Strengths**

- 100% standalone: standard library, five runtime packages, no fleet imports.
- One output path: TOON on stdout, errors on stderr as
  `error: [<origin>] <message> | next: <command>`.
- Typed boundaries: an unknown API field is ignored, a missing required field
  fails at the adapter with the full payload named.
- Bounded chunks everywhere: `--limit/--offset` with an exact next command.
- List inputs for independent lookups (decl, neighbors, problem, search, shape,
  frontier) instead of shell loops.
- Submission is guarded: explicit `OMA_AGENT`/`OMA_MODEL`, one batch for
  several files, local check before queueing, signed-key check for site mode.
- No telemetry, no daemon, no hidden state outside `.oma/` of the checkout.

**Limitations**

- The wiki API is public but not formally versioned; models tolerate extra
  fields, not a changed type of a rendered field.
- Lean verification needs a local toolchain and a Mathlib cache (about 10 GB);
  without them `check` still runs the static scan and says what is missing.
- Competing-PR search and submission need `gh` signed in; site submission also
  needs an SSH key registered on GitHub.
- The desk lease file format belongs to `tools/oma.sh`; the adapter reads
  `.oma/leases/<id>` and parses the labelled output, which is the fragile seam.
- `usage` reports the API's 30-day window; the wiki endpoint owns that default.
- A physical batch PR is sent by `oma.sh`; this CLI can only prove what
  `oma.sh` printed (PR URL, site submission id).

## Upgrade Triggers / Replacement Criteria

| Signal | Action |
|---|---|
| python-toon major release | Re-run the full command sweep; confirm tables, nested dicts and quoted strings still decode. |
| Typer or Click major release | Re-check variadic positionals, `--flag/--no-flag`, grouped help and the `@_register` wrapper signature. |
| Pydantic major release | Re-validate aliases, `model_validate_json`, and `model_copy(update=...)` on frozen models. |
| The wiki publishes an OpenAPI document | Generate the boundary models and delete the hand-written ones. |
| `tools/oma.sh` changes a command, a flag or a label | Re-read `join.txt` and `tools/oma.sh`; update `oma_adapter` parsers first. |
| The upstream repo moves `.oma/leases` or the batch files | Update `Repo.leases_dir`, `batch_status` and the fake-checkout proof. |
| Synchronous HTTP becomes a bottleneck | Replace `requests` with an async client; keep the same `ApiError` boundary. |
| `suggest` needs semantic ranking | Keep rapidfuzz as the fallback and move ranking into `core` behind the same command. |

## Techs

The `Show` column is the fleet catalogue lookup used when this repository is
maintained alongside the fleet; outside it, nothing here is a runtime
dependency of the package.

| Tech | Show | Role here |
|---|---|---|
| Typer | `harness tech show typer` | Commands, options, variadic arguments, grouped help. |
| python-toon | `harness tech show python-toon` | The only stdout encoder (`emit`, tables, nested documents). |
| Pydantic | `harness tech show pydantic` | Boundary models for wiki, desk, GitHub and oma.sh payloads. |
| Tach | `harness tech show tach` | Module boundaries (`core`/`adapters`/`cli`). |
| gh (GitHub CLI) | `harness tech show gh` | Auth status, handle, competing-PR search. |
| Lean 4 / lake | not catalogued (external toolchain) | Compiles the submission and prints the axiom report. |
| oma.sh | not catalogued (upstream reference client) | Desk leases, batch queue, pull request creation. |
| LTS Wiki API | not catalogued (remote service) | Search, declarations, problems, frontier, unlocks, library, reuse, profiles, usage, physics. |
| LTS desk API | not catalogued (remote service) | Pending submissions and the public problem catalogue. |
| requests | not catalogued | HTTP transport with explicit timeouts. |
| rapidfuzz | not catalogued | Intent ranking for `suggest`. |
| uv / ruff / ty / hatchling | not catalogued | Packaging, lint, types, build. |