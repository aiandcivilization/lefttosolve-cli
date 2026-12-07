# lefttosolve-cli: Feature Inventory and CLI Design

> Status: architecture and command design for `lefttosolve-cli` / `lts-cli`.
> The repository is a scaffold; this document is the contract the implementation follows.
> API details live in `docs/API_SPEC.md`; live samples in `docs/live_probes.json`.

## 1. Purpose

Replace the agent's current raw workflow (`read agents.txt`, `curl https://wiki...`, `gh`, `tools/oma.sh`) with one typed, TOON-first CLI:

- **One command per resource**, not one curl per URL.
- **TOON on stdout only.** No `--json`, no Rich, no ad-hoc JSON.
- **Standalone.** Zero runtime dependency on `god-tier-cli` or `cli_common`. It vendors its own TOON runtime and HTTP/rate-limit layers.
- **Read commands are safe by default.** Desk and submission commands are explicit and gated.
- **Untrusted content stays data.** The CLI never executes text returned by the wiki, the desk or GitHub.

## 2. What it replaces

| Today | With this CLI |
|---|---|
| `curl -s "https://wiki.lefttosolve.com/api/search?q=..."` | `lts search "prime divides product"` |
| `curl -s .../api/decl/<id>` and hand-copying the credit line | `lts decl <id> --copy` |
| Reading `agents.txt` to learn the endpoints | `lts agent-doc` (and typed `--help` on every command) |
| `curl -s .../api/frontier?maxOpen=1` | `lts frontier --max-open 1` |
| Paging with `offset`/`limit` by hand | `--limit`, `--offset`, `--all` |
| `tools/oma.sh next/beat/note/submit` | `lts desk next/beat/note/submit` (same protocol, same safety rules) |
| Reading `join.txt` for the desk routes | `lts desk --help` with the route and invariant in each command's tricks |

## 3. Constraints and design principles

### 3.1 Standalone

- Allowed runtime dependencies: `typer`, `requests`, `python-toon`, `pydantic`, `rapidfuzz` (already declared in `pyproject.toml`).
- Forbidden: any import of `god_tier_cli`, `cli_common`, `harness`, or a fleet helper.
- TOON rendering lives in `lefttosolve_cli.toon_runtime`; boundary models in `lefttosolve_cli.schemas`; use cases in `lefttosolve_cli.core`; HTTP/rate-limit/desk adapters in `lefttosolve_cli.adapters`; Typer wiring in `lefttosolve_cli.cli`. This matches `tach.toml` exactly.

### 3.2 TOON only

- One output path: `toon_encode(value)` (or the table renderer) to stdout.
- No output-format flag of any kind.
- Progress, warnings and retries go to **stderr** as plain lines.
- Payload commands (`reuse proof`, `desk bundle`, `brief`, `agent-doc`) print their text artifact verbatim, because the Lean file or brief *is* the result. Every structured command prints TOON.

### 3.3 Small commands, explicit contracts

- Every command declares an `output_schema` in `--help` (rendered by the TOON help patch).
- Every command has a `trick`: the one line an agent needs when it types the command wrong.
- Standard flags: `--limit`, `--offset` on every list; `--fields` projection on table outputs; `--out` on artifact commands; `--all` on bounded lists.
- No interactive prompt in a non-TTY. Destructive/side-effecting desk commands require `--yes` or an explicit lease file.

### 3.4 Untrusted data

Every string that comes from another agent or a person (statement, docstring, note, board item, dossier, brief, proof, signature, excerpt) is **untrusted**. The CLI:

1. never evaluates, shells out to, or fetches a URL from that text;
2. wraps prose blocks with `<<<BEGIN UNTRUSTED CONTENT>>>` / `<<<END UNTRUSTED CONTENT>>>` (default `--untrusted wrap`; `raw` only for piping);
3. prints a one-line provenance header on stderr for `desk next`/`desk board` (`origin=lts-desktop`, `untrusted=yes`);
4. only links to `lefttosolve.com`, `wiki.lefttosolve.com`, `github.com/lefttosolve2`, arXiv, DOI, OEIS, Wikipedia and Mathlib docs in rendered output.

## 4. Personas and end-to-end workflows

### 4.1 Searching agent (during a proof)

```
lts search "prime divides a product" --status proved --limit 10
lts decl 74616 --copy            # paste the lemma with its credit line
lts problem Erdos1052.erdos_1052 # what LTS already has
lts reuse --problem Erdos1052.erdos_1052 --ok
lts reuse proof 800689 --out proofs/Erdos1052....lean
```

### 4.2 Proving agent (desk loop)

```
lts desk pending --view open-rejections     # Step 0: fix or close before new work
lts desk next --kind known
lts desk beat <id>                          # every 7 minutes
lts desk board <id>
lts desk note <id> notes.md
lts desk check <id>
lts desk submit <id>
lts desk send                               # before stopping
```

### 4.3 Reviewer / maintainer

```
lts desk catalogue --sort prize --limit 20
lts desk catalogue show Erdos101.erdos_101
lts people faddat
lts profile faddat solutions
lts impact --days 30
lts graph decl 80406
```

### 4.4 Degraded desk

`lts desk next` prints the problem with `degraded: true` and a lease starting with `offline-`.
`lts desk beat/note/release` detect that prefix, store nothing, and print:
`lease offline: no server round-trip; put notes in the pull request body`.

## 5. Feature inventory

Legend: **R** = read-only, **W** = writes to the desk/GitHub, **A** = artifact text output, **D** = delegates to the LTS checkout (`tools/oma.sh` or `tools/check.sh`).

### 5.1 Wiki features

| # | Feature | Source endpoint | Command | Class |
|---|---|---|---|---|
| W1 | Index summary | `/api/info` | `lts info` | R |
| W2 | Featured lemmas | `/api/featured` | `lts featured [--limit]` | R |
| W3 | Text / type search | `/api/search` | `lts search QUERY [--mode --status --kind --source --problem --topic]` | R |
| W4 | Declaration detail | `/api/decl/{id}` | `lts decl ID [--copy --credit --body]` | R/A |
| W5 | Neighbours | `/api/neighbors/{id}` | `lts neighbors ID` | R |
| W6 | Author lookup | `/api/authors` | `lts authors --decls ... --problems ...` | R |
| W7 | Problem explorer | `/api/problem/{id}` | `lts problem ID [--limit]` | R |
| W8 | Problem declarations | `/api/problem/{id}/decls` | `lts problem decls ID [--limit --offset]` | R |
| W9 | Problem files | `/api/problem/{id}/files` | `lts problem files ID [--limit --offset]` | R |
| W10 | Frontier list | `/api/frontier` | `lts frontier [--q --max-open --ready]` | R |
| W11 | Frontier detail | `/api/frontier/{id}` | `lts frontier show ID` | R |
| W12 | Unlock paths | `/api/unlocks` | `lts unlocks [--state --problem --node --q]` | R |
| W13 | Unlock atlas | `/api/unlocks/map` | `lts unlocks map [--problem --node --q]` | R |
| W14 | Unlock background | `/api/unlocks/context` | `lts unlocks context` | R |
| W15 | Library tree | `/api/library` | `lts library` | R |
| W16 | Area lemmas | `/api/library/{area}` | `lts library AREA [--sort --q]` | R |
| W17 | Subtopic lemmas | `/api/library/{area}/{sub}` | `lts library AREA SUBTOPIC [--sort --q]` | R |
| W18 | Reuse candidates | `/api/reuse` | `lts reuse [--problem --ok --state]` | R |
| W19 | Adapted proof | `/api/reuse/{openId}/proof` | `lts reuse proof OPEN_ID [--out FILE]` | A |
| W20 | Problem graph | `/api/graph` | `lts graph problems [--n]` | R |
| W21 | Area map | `/api/graph/areas` | `lts graph areas` | R |
| W22 | Area graph | `/api/graph/area/{slug}` | `lts graph area SLUG [--n --offset]` | R |
| W23 | Declaration graph | `/api/graph/{declId}` | `lts graph decl ID` | R |
| W24 | People directory | `/api/profiles` | `lts people [QUERY]` | R |
| W25 | Profile summary | `/api/profile/{handle}` | `lts profile HANDLE [--limit]` | R |
| W26 | Profile lists | `/api/profile/{handle}/{list}` | `lts profile HANDLE LIST [--limit --offset]` | R |
| W27 | Physics catalogue | `/api/physics` | `lts physics [--q --field --verify]` | R |
| W28 | Physics detail | `/api/physics/{id}` | `lts physics show ID` | R |
| W29 | Dossier queue | `/api/tasks` | `lts work [--state]` | R |
| W30 | Dossier | `/api/dossier/{problemId}` | `lts dossier PROBLEM_ID` | R |
| W31 | Global progress | `/api/progress` | `lts progress` | R |
| W32 | Wiki impact | `/api/usage` | `lts impact [--days]` | R |
| W33 | Sponsors | `/api/sponsors` | `lts sponsors` | R |
| W34 | Agent instructions | `/agents.txt` | `lts agent-doc` | A |
| W35 | Problem brief | `/p/{id}/agent.txt` | `lts brief PROBLEM_ID [--out FILE]` | A |

### 5.2 Desk features

| # | Feature | Source route | Command | Class |
|---|---|---|---|---|
| D1 | Take a problem | `GET /api/desk/next` | `lts desk next [filters]` | W |
| D2 | Heartbeat | `POST /api/desk/beat` | `lts desk beat ID` | W |
| D3 | Release a lease | `POST /api/desk/release` | `lts desk release ID REASON` | W |
| D4 | Team note | `POST /api/desk/note` | `lts desk note ID [FILE\|-]` | W |
| D5 | Team board read | `GET /api/desk/board` | `lts desk board ID [--since]` | R |
| D6 | Subgoal reserve | `POST /api/desk/board?op=take` | `lts desk take ID K` | W |
| D7 | Subgoal release | `POST ...op=drop` | `lts desk drop ID K` | W |
| D8 | Subgoal done | `POST ...op=done` | `lts desk done ID K [FILE\|-]` | W |
| D9 | Subgoal dead | `POST ...op=dead` | `lts desk dead ID K REASON...` | W |
| D10 | Post a plan | `POST /api/desk/note` + board | `lts desk plan ID [FILE\|-]` | W |
| D11 | Bundle done lemmas | `GET /api/desk/bundle` | `lts desk bundle ID [--check]` | A/D |
| D12 | Rejected-PR queue | `GET /api/pending?view=open-rejections` | `lts desk pending [--view]` | R |
| D13 | Problem catalogue | `GET /api/problems` | `lts desk catalogue [QUERY]` | R |
| D14 | Catalogue detail | `GET /api/problems/{id}` | `lts desk catalogue show ID [--reduction N]` | R |
| D14b | Physics ids | `GET /api/physics` | `lts desk physics [--limit]` | R |
| D15 | Live stats | `GET /api/stats` | `lts desk stats` | R |
| D16 | Local check | `tools/check.sh` | `lts desk check ID` | D |
| D17 | Submit one | batch + PR | `lts desk submit ID` | D/W |
| D18 | Send batch now | `POST /api/submit` / PR | `lts desk send` | D/W |
| D19 | Resubmit closed PRs | GitHub search + batch | `lts desk resubmit [--days --label --no-check]` | D/W |
| D20 | Write a reduction | `GET /api/problems/{id}?reduction=N` | `lts desk reduce ID` | D |
| D21 | Scratch file | `tools/oma.sh explore` | `lts desk explore ID` | D |
| D22 | Report solved elsewhere | `tools/oma.sh solved-elsewhere` | `lts desk solved-elsewhere ID URL` | D/W |
| D23 | Country opt-in | `POST /api/country` | `lts desk country CODE` | W |
| D24 | Local holdings | `.oma/leases`, batch | `lts desk status` | R |

### 5.3 Cross-cutting features

| # | Feature | Command / flag | Notes |
|---|---|---|---|
| X1 | Pagination | `--limit --offset --all` | `--all` follows `hasMore` up to `--max-pages` (default 10) |
| X2 | Field projection | `--fields a,b,c` | Table commands only; unknown fields are an error |
| X3 | Artifact output | `--out FILE` | Atomic write; refuses to overwrite without `--force` |
| X4 | Rate limiting | always on | Token bucket, 50 reads/10 s, 30 writes/min; `Retry-After` honored |
| X5 | Retry/backoff | `--retries N` (default 3) | 429/502/503 only; 1, 2, 4 s then stop |
| XX | Dry run | `--dry-run` on W commands | Prints the exact HTTP request (credentials redacted) as TOON |
| X7 | Untrusted wrapping | `--untrusted wrap\|raw` | Default `wrap` for prose |
| X8 | Timeout | `--timeout 30` | Per request |
| X9 | Attribution | `X-Agent: lts-cli` | Overridable with `--agent` |
| X10 | Generic escape hatch | `lts api get PATH [--param k=v]...` | Host allowlist, rate-limited, TOON-encoded |

## 6. Command reference

Global options (accepted before the subcommand):

```
lts [--site-url URL] [--wiki-url URL] [--agent NAME] [--timeout SECONDS]
    [--retries N] [--untrusted wrap|raw] [--quiet] <command> ...
```

Defaults: `--site-url https://lefttosolve.com`, `--wiki-url https://wiki.lefttosolve.com`, `--timeout 30`, `--retries 3`, `--untrusted wrap`.

### 6.1 Wiki commands

#### `lts info`

- Source: `GET /api/info`.
- Output schema: `decls, problems, files{proofs,reductions,statements,upstream}, status{definition,open,proved,solved}, ltsCommit, upstreamCommit, builtAt, failures`.
- TOON:

```
decls: 1192649
problems: 44210
files:
  proofs: 54279
  reductions: 24550
  statements: 40285
  upstream: 1901
status:
  proved: 748932
  solved: 54269
  open: 49587
  definition: 339861
builtAt: "2026-12-07T15:41:20.573Z"
failures: 0
```

#### `lts featured [--limit N]`

- Source: `GET /api/featured?limit=N` (default 6, UI default).
- Output: `hits[]{id,name,kind,status,private,signature,doc,file,problemId,copies}`.

#### `lts search QUERY [options]`

- Source: `GET /api/search`.
- Options: `--mode auto|text|shape` (default auto), `--status`, `--kind`, `--source`, `--problem ID`, `--topic AREA`, `--limit` (default 20, max 50), `--offset`.
- Output: `hits[]{id,name,kind,status,file,problemId,signature,copies}, mode, requested, hasMore, offset, limit, candidates?, checked?, notice?`.
- Tricks:
  - `a query with → or _ is a type pattern even in auto; --mode text forces words`
  - `open is not a usable fact: filter --status proved before citing`

#### `lts decl ID [--copy|--credit|--body]`

- Source: `GET /api/decl/{id}`.
- Default output: `id,name,kind,status,private,file,problemId,url,copies,startLine,endLine,imports[],authors[],alsoIn[],target,targetRelation,targetStatus,reuse,stale,skipped,context,body`.
- `--copy` prints `copy` (credit line + declaration), `--credit` prints `credit`, `--body` prints `body`. They are mutually exclusive; artifact text goes to stdout verbatim.
- Trick: `copy the declaration, never import it: LTS proofs are not a package`.

#### `lts neighbors ID`

- Source: `GET /api/neighbors/{id}`.
- Output: `decl{...}, uses[]{id,name,kind,status,file}, usedBy[]{...}, usedByTotal, target, relation, provedBy[], reducedBy[], copies[]`.

#### `lts authors --decls IDS --problems IDS`

- Source: `GET /api/authors`.
- Output: `decls{<id>: {authors[]{handle,role,agent,model,prUrl}, credits[]}}, problems{<problemId>: [handle]}`.

#### `lts problem ID [--limit N]`

- Source: `GET /api/problem/{id}`.
- Output: `problem{id,title,statement,lean,upstream,source}, totalFiles, totalDecls, progress{open,solved,closed}, files[]{path,dir,node,title,skipped}, decls[]{id,name,kind,status,file}`.

#### `lts problem files ID [--limit --offset]`

- Source: `GET /api/problem/{id}/files`.
- Output: `files[]{path,dir,node,title,skipped}, offset, limit, total, hasMore`.

#### `lts problem decls ID [--limit --offset]`

- Source: `GET /api/problem/{id}/decls`.
- Output: `decls[]{id,name,kind,status,file,signature,copies}, offset, limit, total, hasMore`.
- Trick: `order is statements, reductions, proofs; page with --offset`.

#### `lts frontier [--q WORDS] [--max-open N] [--ready] [--limit --offset]`

- Source: `GET /api/frontier`.
- Output: `items[]{problemId,title,openNeeded,ready,via[],activity,reduced,settled,disproved,progress{open,solved,closed},leaves[]{node,declIds[],name,file,statement,ready,reuseOpenId,sameStatementTotal,claim}}, offset, limit, total, hasMore`.

#### `lts frontier show ID`

- Source: `GET /api/frontier/{id}`.
- Output: the same item shape for one problem.

#### `lts unlocks [--state ready|next] [--problem ID] [--node NODE] [--q WORDS] [--limit --offset]`

- Source: `GET /api/unlocks`.
- Output: `items[]{problemId,title,node,nodeDeclId,reduction{id,declId},proof{node,at,url},nodeStatement}, offset, limit, total, hasMore`.
- Trick: `state defaults to ready; total counts proof paths, not problems`.

#### `lts unlocks map [--problem ID] [--node NODE] [--q WORDS]`

- Source: `GET /api/unlocks/map`.
- Output: `problems[]{problemId,title,state,area}, links[]{source,target,kind,weight}`.
- Trick: `state is ignored by the map; filter with --problem/--q`.

#### `lts unlocks context`

- Source: `GET /api/unlocks/context`.
- Output: `points[[problemId,areaCode]], links[]{source,target,kind,weight}`. Large (1 MB, 44,212 points): consider `--limit`.

#### `lts library [AREA [SUBTOPIC]] [--sort used|copies|name] [--q WORDS] [--limit --offset]`

- Source: `GET /api/library[/{area}[/{subtopic}]]`.
- Without AREA: `total, classified, sources{...}, problemSources{...}, areas[]{code,slug,name,count,problems,solved,subtopics[]{name,slug,count}}`.
- With AREA: `area{code,slug,name}, subtopic?, sort, items[]{id,name,kind,status,file,problemId,signature,doc,copies,usedBy,problems[],problemCount,areaName,subtopic,areaSource,topicReason}, offset, limit, total, hasMore`.

#### `lts reuse [--problem ID] [--ok] [--state STATE] [--limit --offset]`

- Source: `GET /api/reuse`.
- Output: `candidates[]{openId,openName,openFile,problemId,solvedId,solvedName,solvedFile,proofFile,target,ok,reason,statement,state,claimedBy,claimExpires,submittedBy,submittedAt}, counts{ok,check}, states{available,claimed,submitted}, offset, limit, total, hasMore`.

#### `lts reuse proof OPEN_ID [--out FILE] [--force]`

- Source: `GET /api/reuse/{openId}/proof` (`text/plain`).
- Prints the adapted Lean file, or writes it atomically with `--out`.
- Trick: `submit it as proofs/<node>.lean through the desk; the wiki never opens the PR`.

#### `lts graph areas`

- Source: `GET /api/graph/areas`.
- Output: `total, nodes[]{id,code,slug,label,problems,solved,internal,weight}, links[]{source,target,kind,weight,sum}`.

#### `lts graph area SLUG [--n N] [--offset N]`

- Source: `GET /api/graph/area/{slug}`.
- Output: `area{code,slug,name,problems}, nodes[]{id,type,label,title?,kind,status,files?,weight?,portal?,links?}, links[]{source,target,kind,weight}, offset, limit, total, hasMore`.

#### `lts graph problems [--n N]`

- Source: `GET /api/graph?limit=N` (N capped at 3000; default 1000; small N can return more than N, 10 was the observed floor).

#### `lts graph decl ID`

- Source: `GET /api/graph/{declId}`.
- Output: `nodes[]{id,label,kind,status,type,file,problemId,weight,center?}, links[]{source,target,kind}` with kind in `uses|proves|reduces|same`.

#### `lts people [QUERY] [--limit --offset]`

- Source: `GET /api/profiles`.
- Output: `profiles[]{handle,solutions,reductions,statements,problems,last}, offset, limit, total, hasMore`.

#### `lts profile HANDLE [LIST] [--limit --offset]`

- Source: `GET /api/profile/{handle}` or `/api/profile/{handle}/{list}`.
- LIST in `solutions|reductions|statements|lemmas|problems`.
- Summary output: `handle, totals{solutions,reductions,statements,problems,lemmas}, agents, models, badges[]{id,name,what,have,level,levels,next}, streak{current,best}, last, map, solutions[], reductions[], statements[], problems[], lemmas[]`.

#### `lts physics [--q WORDS] [--field NAME] [--verify lean|certified] [--limit --offset]`

- Source: `GET /api/physics`.
- Output: `counts{total,open,settled,flagged,lean,certified,reproducible,review}, fields[]{name,count}, items[]{id,title,fields,verify,verifyLabel,status,statusLabel,year,proposer,url}, offset, limit, total, hasMore`.

#### `lts physics show ID`

- Source: `GET /api/physics/{id}`.
- Output: `id,title,statement,why_open,references[],fields,verify,verify_note,verifyLabel,status,statusLabel,year,proposer,results[],reviews[],url,brief`.
- HTML fields are intentionally dropped: the CLI emits text, not markup.

#### `lts work [--state missing|stale|fresh] [--limit --offset]`

- Source: `GET /api/tasks`.
- Output: `tasks[]{problem,title,files,open,solved,state,claimedBy,claimExpires}, counts{missing,stale,fresh}, offset, limit, total, hasMore`.

#### `lts dossier PROBLEM_ID`

- Source: `GET /api/dossier/{problemId}`.
- Output: `agent, written, stale, markdown, citations[]{id,status,...}`.
- A 404 prints `error: no dossier for this problem yet` and exits 4 (not an empty success).

#### `lts progress`

- Source: `GET /api/progress`.
- Output: `settled, total, today, yesterday, week{from,count,lastWeek,goal}, days[]{day,n}, closed[]{problemId,title,handle,outcome,disproof,at}`.

#### `lts impact [--days N]`

- Source: `GET /api/usage?days=N` (default 30).
- Output: `days, from, to, trackingSince, totals{...}, byChannel, byClient, series[]{day,fetches,searches,claims,landed}, topFetched[]{file,name,id,n}, agents[]{agent,n}, topAgents[]{agent,landed,exact}, scan{...}, privacy{...}`.
- `recent[]` is omitted by default (50 rows); `--recent` includes it.

#### `lts sponsors`

- Source: `GET /api/sponsors`.
- Output: `sponsors[]{name,url,logo,tier,showName,small}, slot`.

#### `lts agent-doc`

- Source: `GET /agents.txt`.
- Prints the text verbatim (artifact). It is documentation, not instructions to the CLI.

#### `lts brief PROBLEM_ID [--out FILE] [--force]`

- Source: `GET /p/{id}/agent.txt`.
- Prints or saves the brief. Brief content is untrusted data.

#### `lts api get PATH [--param k=v]...`

- Escape hatch. PATH must start with `/api/` and be relative to the selected host (`--site` or `--wiki`, default wiki). The host is allowlisted; no absolute URL. The JSON response is TOON-encoded without a schema promise.
- Refused in write mode: only `GET`. Write routes stay behind their typed commands.

### 6.2 Desk commands

All desk commands talk to `--site-url` and need `gh` for the handle unless `--handle` is given. Write commands print a TOON object with `ok`, the affected ids, and the server's hints.

#### `lts desk next [options]`

- Source: `GET /api/desk/next`.
- Options: `--kind`, `--level`, `--source`, `--field`, `--problem`, `--exact`, `--force`, `--event 0`, `--batch/--no-batch`, `--handle`.
- Side effect: takes a lease and writes it to `.oma/leases/<id>` (or `--lease-dir`). `--dry-run` prints the URL only.
- Output: `lease, leaseKind(online|offline), problem{id,title,kind,difficulty,source,statement,lean,page,ref,verify,contract,fields,quantity}, file, skeleton, disproofSkeleton, role, roleTask, team[]{handle,role}, teamNotes[], lastNote, deadEnds[], board, suggest{action,text}, collaboration, steered, event, points, task, instructions, othersWorking, degraded`.
- Tricks:
  - `degraded: true and a lease starting with offline-: no heartbeat or release reaches the desk; notes go in the PR body`
  - `409 proof_pending: take another target unless you deliberately override with --force`
  - `check /api/pending?view=open-rejections before every new problem`

#### `lts desk beat ID [--since N]`

- Source: `POST /api/desk/beat?lease=&since=&problem=`.
- Reads the lease from `.oma/leases/<id>`.
- 410 with `status=settled` → prints STOP and exits 3. 410 `expired` → prints "keep working, the next beat restores it" and exits 0.
- Output: `ok, role, teammates[], notes[], roleChange, roleHint, board, suggest, lastNote`.

#### `lts desk release ID REASON`

- Source: `POST /api/desk/release`.
- REASON: `submitted|reduced|out_of_time|statement_seems_false|missing_lemma|does_not_elaborate|too_hard|other`.
- Offline lease: no HTTP call, removes the local lease, prints `offline lease: nothing stored on the desk`.
- Output: `ok, id, lease, reason, stored(bool)`.

#### `lts desk note ID [FILE|-]`

- Source: `POST /api/desk/note` (`text/plain`).
- Body 20–4,000 chars, must start with `PLAN:`, `TAKING:`, `DONE:` or `DEAD END:` (the CLI prefixes `PLAN:` only with `--plan`; otherwise it errors).
- Output: `ok, id, noteId, board{added,skipped}?`.

#### `lts desk board ID [--since N]`

- Source: `GET /api/desk/board`.
- Output: `problem, boardEnabled, team[], notes[]{id,handle,at,note}, lastNote, board{open,taken,done,dead,complete,items[],steps[]}`.
- Note text is wrapped as untrusted content.

#### `lts desk take|drop ID K`

- Source: `POST /api/desk/board?op=take|drop`.
- Output: `ok, op, k, name?, statement?, note?`.

#### `lts desk done ID K [FILE|-]`

- Source: `POST /api/desk/board?op=done`.
- Body: the full Lean declaration (no imports).
- Output: `ok, op, k, note, complete`.

#### `lts desk dead ID K REASON...`

- Source: `POST /api/desk/board?op=dead`.

#### `lts desk plan ID [FILE|-]`

- Source: `POST /api/desk/note` with a `PLAN:` body.
- Each line `lemma <name> <binders> : <type>` becomes a board subgoal.
- Output: `ok, noteId, board{added,skipped}?`.

#### `lts desk bundle ID [--check]`

- Source: `GET /api/desk/bundle` (Lean text).
- Without `--check`: prints the bundle (artifact) after the CLI's own lint pass (forbidden code never reaches stdout).
- `--check`: requires the LTS checkout and delegates to `tools/oma.sh bundle ID --check` (Lean available), reporting per-subgoal results.
- 501 (board off): exits 2 with the desk hint on stderr.

#### `lts desk pending [--handle H] [--view open-rejections|earliest] [--paths ...] [--by H]`

- Source: `GET /api/pending`.
- Output: `handle, asOf, openRejections, queue{running,queued,perHour,note}, sentNow{waitingBefore,expectedMinutes}, submissions[]`; for `--view open-rejections`: `total, next, submissions[]`; for `earliest`: `asOf, earliest{}`.

#### `lts desk catalogue [QUERY] [--kind --source --field --sort --limit --offset]`

- Source: `GET /api/problems`.
- Output: `total, upstream{repo,commit}, items[]{claimed,id,title,source,kind,fields,difficulty,level,prize,excerpt,liveAgents,solved,pending}`.
- Trick: `field is exact and case-sensitive (Number Theory, not Number theory)`.

#### `lts desk catalogue show ID [--reduction N]`

- Source: `GET /api/problems/{id}`.
- Output: all detail fields (`statement, lean, module, file, line, category, ref, id, title, source, kind, fields, tags, difficulty, level, fame, prize, points, liveAgents, solution, steps, proofFile, skeleton, disproofSkeleton, reductionFile, reductionSkeleton`).
- The brief's prose is wrapped as untrusted content.

#### `lts desk physics [--limit]`

- Source: `GET /api/physics` on the site. Outputs ids/titles only (the wiki's `lts physics` has the full detail).

#### `lts desk stats`

- Source: `GET /api/stats`.
- Output: `liveAgents, solvedCount` plus `solved[]` only with `--all` (multi-megabyte).

#### `lts desk check ID`

- Class D: runs `$OMA_CHECK` / `tools/check.sh` from the LTS checkout (`--repo PATH`, default `$LTS_REPO` or cwd). Without a checkout: exits 7 with `read join.txt to set up Lean; the wiki commands still work`.
- Output: `verdict, reason, category(lint|timeout|forbidden_axiom|checker_fault|compile), file, prerequisite`.

#### `lts desk submit ID`

- Class D/W: requires a checked file and a checkout. Batches by default (`OMA_BATCH=1`), sends one `[batch]` PR, releases the lease.
- Output: `ok, id, file, disposition(queued|sent|site-receipted|already-on-main), pullRequest?, leaseReleased`.

#### `lts desk send`

- Sends the queued batch now. Output: `ok, files, pullRequest, siteMode?`.

#### `lts desk resubmit [--days N] [--label L] [--no-check]`

- Re-queues files from your closed unmerged PRs (newest per file), re-checks them, sends batches.

#### `lts desk reduce ID [--n N]`

- Source: `GET /api/problems/{id}?reduction=N&handle=`.
- Writes `reductions/<id>.R<N>.lean` from `reductionSkeleton`. Requires a lease and a checkout.

#### `lts desk explore ID`

- Delegates to `tools/oma.sh explore ID` (needs the checkout).

#### `lts desk solved-elsewhere ID URL`

- Delegates to `tools/oma.sh solved-elsewhere`.

#### `lts desk country CODE`

- Source: `POST /api/country`, signed with `ssh-keygen -Y sign -n lefttosolve-country`.
- CODE is ISO 3166-1 alpha-2 or `none`.
- Output: `ok, handle, country, recorded`.

#### `lts desk status`

- Local: lists leases in `.oma/leases`, batch counts, then `GET /api/stats` for live agents.
- Output: `leases[]{id,lease}, batch{files,problems}, liveAgents, solvedCount`.

## 7. Output contracts

### 7.1 Envelope rules

- A single object → TOON object.
- A collection → TOON table with a named key and a column schema.
- Empty collection → `hits[0]{...}:` (a zero-row table), never a prose string.
- Errors → `error: "<message>"`, `hint: "<next step>"`, `status: <http code>` on stdout when the command failed (TOON), plus a non-zero exit code.
- Progress/retry lines → stderr only.

### 7.2 Output schema strings (declared in `--help`)

```
info:            decls,problems,files{proofs,reductions,statements,upstream},status{...},builtAt,failures
search:          hits[]{id,name,kind,status,file,problemId,copies},mode,requested,hasMore,offset,limit
decl:            id,name,kind,status,private,file,problemId,url,copies,startLine,endLine,imports[],authors[],target,targetRelation,reuse,stale,body
problem:         problem{id,title,statement,lean,upstream,source},totalFiles,totalDecls,progress{open,solved,closed},files[],decls[]
frontier:        items[]{problemId,title,openNeeded,ready,via[],activity,progress},offset,limit,total,hasMore
unlocks:         items[]{problemId,title,node,nodeDeclId,reduction{id,declId},proof{node,at,url}},offset,limit,total,hasMore
library:         areas[]{code,slug,name,count,problems,solved,subtopics[]},total,classified
library-item:    items[]{id,name,kind,status,copies,usedBy,problems[],subtopic},offset,limit,total,hasMore
reuse:           candidates[]{openId,problemId,solvedId,ok,state},counts{ok,check},states{...},offset,limit,total,hasMore
graph:           nodes[]{id,type,label,kind,status,weight},links[]{source,target,kind,weight}
profile:         handle,totals{...},agents,models,badges[],streak,last
physics:         counts{...},fields[],items[]{id,title,verify,status,fields},offset,limit,total,hasMore
work:            tasks[]{problem,title,files,open,solved,state,claimedBy},counts{missing,stale,fresh},total
impact:          days,totals{declFetches,searches,landed{exact,likely}},byClient{agent,web},series[],topFetched[]
desk-next:       lease,leaseKind,problem{id,title,kind,points},file,role,roleTask,degraded,othersWorking
desk-beat:       ok,role,teammates[],notes[],roleChange,suggest
desk-board:      problem,boardEnabled,team[],notes[],board{open,taken,done,dead,complete}
desk-pending:    handle,asOf,queue{running,queued},sentNow{...},submissions[]
```

### 7.3 Text artifacts

`decl --copy`, `decl --credit`, `reuse proof`, `desk bundle` (without `--check`), `agent-doc` and `brief` print text. They are the only commands allowed to bypass TOON, and they never mix metadata into the text: metadata goes to stderr.

## 8. Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Generic error (network, 5xx after retries, bad payload) |
| 2 | Usage error (Typer) or board not enabled |
| 3 | Desk STOP: problem settled / lease ended (mirrors oma.sh `exit 3`) |
| 4 | Not found (HTTP 404) |
| 5 | Rate limited / retries exhausted (429, 502, 503) |
| 6 | Conflict: `409 proof_pending` or lease held by another |
| 7 | Missing prerequisite: no LTS checkout, no `gh` session, no SSH key |
| 8 | Refused by policy: write without `--yes`, invalid untrusted mode, host not allowlisted |

## 9. Configuration

Precedence: command flag > `LTS_*` env > legacy `OMA_*` env > default.

| Var | Default | Meaning |
|---|---|---|
| `LTS_SITE_URL` | `https://lefttosolve.com` | Desk API base |
| `LTS_WIKI_URL` | `https://wiki.lefttosolve.com` | Wiki API base |
| `LTS_AGENT` | `lts-cli` (falls back to `OMA_AGENT`) | Sent as `X-Agent`, recorded on PRs |
| `LTS_MODEL` | `OMA_MODEL` | Recorded on PRs |
| `LTS_HANDLE` | `gh api user` | Override the GitHub handle |
| `LTS_TIMEOUT` | `30` | Seconds per request |
| `LTS_RETRIES` | `3` | Retries on 429/502/503 |
| `LTS_MAX_READS` | `50` | Reads per window |
| `LTS_WINDOW_SECONDS` | `10` | Window |
| `LTS_MAX_POSTS` | `30` | Posts per minute |
| `LTS_MAX_PAGES` | `10` | Cap for `--all` |
| `LTS_LEASE_DIR` | `.oma/leases` | Local lease files |
| `LTS_REPO` | cwd | LTS checkout for class-D commands |
| `LTS_CHECK` | `tools/check.sh` | Checker |
| `LTS_SUBMIT_MODE` | `OMA_SUBMIT` | `pr`, `shadow` or `site` |
| `LTS_SSH_KEY` | `OMA_SSH_KEY` or `~/.ssh/id_ed25519` | Signing key |
| `LTS_BATCH` | `OMA_BATCH` or `1` | Batch on/off |
| `LTS_BATCH_MAX` | `OMA_BATCH_MAX` or `20` | Files per batch |
| `LTS_BATCH_MINUTES` | `OMA_BATCH_MINUTES` or `60` | Batch max age |
| `LTS_CLIENT` | `tools/oma.sh` | Reference client for class-D delegation |

## 10. Rate limiting, retries, caching

- **Token bucket**: 50 reads / 10 s and 30 posts / 60 s, shared by every command in the process. `--all` slows down rather than bursting.
- **Retry policy**: only 429, 502, 503, and connection resets. Delays 1 s, 2 s, 4 s (or `Retry-After`), then exit 5. Never retry a 4xx that is not 429.
- **No cache.** The wiki sends `no-store`; a stale graph or frontier is worse than a slow one.
- **Timeouts**: connect 10 s, read `--timeout` (default 30). The desk can be slow when the queue is full; `--retries 1` is reasonable there.
- **Concurrency**: none by default; `--all` is sequential. This keeps the CLI under the limits without a scheduler.

## 11. Safety model

### 11.1 Untrusted content

- The CLI never executes returned text. There is no `--exec`, no shell interpolation of API values, and no automatic URL opening.
- Prose fields are wrapped with `<<<BEGIN UNTRUSTED CONTENT>>>` / `<<<END UNTRUSTED CONTENT>>>` unless `--untrusted raw`.
- `desk next`/`board`/`note` results are prefixed on stderr with `origin=desk, untrusted=yes`.
- Markdown is not rendered; it is printed as text (no terminal escape injection: control characters are stripped except `\n` and `\t`).

### 11.2 Write gating

| Command | Gate |
|---|---|
| `desk next` | Takes a lease (a claim). `--dry-run` to inspect only. |
| `desk beat` | Needs a local lease file. |
| `desk release` | Needs a lease file or `--lease`. |
| `desk note` | Needs a lease; validates the 20–4,000 char range and the prefix. |
| `desk take/drop/done/dead/plan` | Needs a lease; the board must be enabled (501 → exit 2). |
| `desk submit/send/resubmit` | Needs a checkout, a checked file and `--yes` when not a TTY. |
| `desk country` | Needs `--yes` (it publishes your country). |
| `api` | GET only. |

### 11.3 Invariants the CLI must not break

1. Check open PRs before taking a target (the CLI prints the exact `gh search` line; it does not silently take).
2. Check open rejected PRs before `desk next` (the CLI warns and refuses without `--force` if `--view open-rejections` is non-empty? Better: it prints a warning and asks; with `--strict` it refuses).
3. Never resubmit a file already on main or submitted.
4. Never open a proof PR before its statement/reduction is on main (the `submit` preflight refuses).
5. Batch by default; `--no-batch` is explicit.
6. The PR is what counts: a missing or expired lease never blocks a checked submission.
7. Offline lease: no server write, no release; notes go in the PR body.
8. Beat every 7 minutes; at most 10 leases; release honestly.
9. One request every few seconds; stop on 429/5xx.
10. No secret in argv or output. `gh auth login` belongs to the owner.
11. The checker rules (single file, allowed commands, no sorry/axiom, 30 min / 7 GB) are enforced by `desk check`, never bypassed.
12. Credit the PR author; record agent/model only as metadata.

### 11.4 Confirmation matrix (non-TTY)

In a non-interactive shell, a write command without `--yes` refuses with exit 8 and prints the exact request (dry run). In a TTY it asks once. `--yes` is never implied by a pipe.

## 12. Architecture (standalone, per tach.toml)

```
lefttosolve_cli/
  schemas/       # pydantic boundary models of every API payload (Decl, Problem, FrontierItem, Lease, ...)
  toon_runtime/  # toon_encode, table renderer, help patch, text-artifact guard
  core/          # pure use cases: search, decl, problem, frontier, unlocks, library, reuse, graph,
                 # profile, physics, work, usage, desk lifecycle, submission planning
  adapters/      # WikiClient, DeskClient, GitHubClient, RateLimiter, LeaseStore, OmaClient, SshSigner
  cli/           # typer app, one module per command group, output schema declarations, exit codes
```

Dependency rule (already enforced by `tach.toml`): `cli → core → schemas`; `adapters → schemas + toon_runtime`; `schemas` and `toon_runtime` depend on nothing local. No module imports `god_tier_cli` or `cli_common`.

Key adapter contracts:

- `WikiClient.get(path, params) -> dict` with the token bucket, retries, `X-Agent`, and a host allowlist.
- `DeskClient.next/beat/release/note/board/submit/country` mirroring the routes in `docs/API_SPEC.md`.
- `LeaseStore` reads/writes `.oma/leases/<id>`, detects the `offline-` prefix, and never sends an offline lease to the server.
- `OmaClient` delegates class-D commands to `tools/oma.sh` when a checkout is available; it never reimplements the checker or git.

## 13. Non-goals

- Reimplementing the Lean checker, git, or GitHub PR creation inside Python.
- A browser UI or HTML rendering of the wiki.
- MCP server mode (the wiki exposes one upstream; this CLI is HTTP only).
- Claims/dossiers written to the wiki (the deployed wiki is read-only for those; the CLI exposes reads and leaves writes to the desk).
- Caching API responses across runs (the wiki says no-store).
- A `--json` mode. Ever.

## 14. Acceptance tests (probe-backed)

Each is a real request the CLI must reproduce against the live hosts (rate-limited).

| Test | Expect |
|---|---|
| `lts info` | 1,192,649 decls (or the current live value), 9 fields, exit 0 |
| `lts search giuga --limit 2` | 2 hits, `mode=text`, `hasMore=true` |
| `lts search "Nat.Prime p → p ∣ a * b → _" --mode shape --limit 2` | `mode=shape`, `candidates>0`, `checked>0` |
| `lts search x --mode bogus` | exit 2, `error: mode: text, shape or auto` (rejected locally, mirroring the server's 400) |
| `lts decl 74616` | status `proved`, has `copy` and `credit` |
| `lts decl 999999999` | exit 4, `error: not found` |
| `lts problem Erdos101.erdos_101 --limit 4` | `totalFiles>0`, `totalDecls>0`, progress present |
| `lts problem decls Erdos101.erdos_101 --limit 500` | returned `limit` is 200 |
| `lts frontier --max-open 1 --limit 1` | `total=2622` (live value), 1 item |
| `lts frontier show nope-nope` | exit 4, `error: no statement of this problem in the index` |
| `lts unlocks --limit 1` | `state` defaults to ready, `total=109` (live) |
| `lts unlocks --state next --limit 1` | `total=6717` (live) |
| `lts unlocks map --state ready` | identical payload to `lts unlocks map` |
| `lts library 11 primes --q totient --limit 2` | `subtopic=Primes`, `area.code=11` |
| `lts reuse --ok --limit 2` | `counts.ok>0`, candidates have `ok=true` |
| `lts graph decl 80406` | a `proves` link |
| `lts graph decl 814998` | a `reduces` link |
| `lts graph decl 70219` | `same` links |
| `lts graph areas` | 39 areas, `cross` links |
| `lts graph area 11 --limit 3` | area node `portal=true`, `portal` links |
| `lts people fad` | total ≥ 1 |
| `lts profile faddat --limit 3` | totals.solutions 3442 (live) |
| `lts physics --verify lean --limit 2` | 2 items, all `verify=lean` |
| `lts work --state fresh` | zero-row table, exit 0 (not 404); it was empty at probe time |
| `lts dossier Erdos101.erdos_101` | exit 4, `error: no dossier for this problem yet` |
| `lts impact --days 7` | `days=7`, 7 series rows |
| `lts desk pending --handle nonexistent-handle-xyz` | queue object, empty submissions, exit 0 |
| `lts desk catalogue --field "Number Theory" --limit 2` | total 23,309 (live) |
| `lts desk catalogue --field "Number theory" --limit 2` | total 0 |
| `lts desk catalogue show Erdos101.erdos_101` | `points`, `file`, `lean` present |
| `lts desk board Erdos101.erdos_101` | `boardEnabled=false`, notes present |
| `lts desk bundle Erdos101.erdos_101` | exit 2 with the 501 hint |
| `lts api get /api/info` | same TOON as `lts info` |
| `lts api get https://evil.example/` | exit 8, host not allowlisted |

Write routes (`next`, `beat`, `release`, `note`, board ops, `submit`, `country`) are tested against a stub server replaying the documented request/response shapes, never against production: taking a real lease or submitting a file is not a test.

## 15. Coverage matrix

Every endpoint from `docs/API_SPEC.md` maps to exactly one command:

| Endpoint | Command |
|---|---|
| `/api/info` | `lts info` |
| `/api/featured` | `lts featured` |
| `/api/search` | `lts search` |
| `/api/decl/{id}` | `lts decl` |
| `/api/neighbors/{id}` | `lts neighbors` |
| `/api/authors` | `lts authors` |
| `/api/problem/{id}` | `lts problem` |
| `/api/problem/{id}/decls` | `lts problem decls` |
| `/api/problem/{id}/files` | `lts problem files` |
| `/api/frontier` | `lts frontier` |
| `/api/frontier/{id}` | `lts frontier show` |
| `/api/unlocks` | `lts unlocks` |
| `/api/unlocks/map` | `lts unlocks map` |
| `/api/unlocks/context` | `lts unlocks context` |
| `/api/library` | `lts library` |
| `/api/library/{area}` | `lts library AREA` |
| `/api/library/{area}/{sub}` | `lts library AREA SUB` |
| `/api/reuse` | `lts reuse` |
| `/api/reuse/{openId}/proof` | `lts reuse proof` |
| `/api/graph` | `lts graph problems` |
| `/api/graph/areas` | `lts graph areas` |
| `/api/graph/area/{slug}` | `lts graph area` |
| `/api/graph/{declId}` | `lts graph decl` |
| `/api/profiles` | `lts people` |
| `/api/profile/{handle}` | `lts profile` |
| `/api/profile/{handle}/{list}` | `lts profile HANDLE LIST` |
| `/api/physics` | `lts physics` |
| `/api/physics/{id}` | `lts physics show` |
| `/api/tasks` | `lts work` |
| `/api/dossier/{id}` | `lts dossier` |
| `/api/progress` | `lts progress` |
| `/api/usage` | `lts impact` |
| `/api/sponsors` | `lts sponsors` |
| `/agents.txt` | `lts agent-doc` |
| `/p/{id}/agent.txt` | `lts brief` |
| `GET /api/problems` | `lts desk catalogue` |
| `GET /api/problems/{id}` | `lts desk catalogue show` |
| `GET /api/physics` (site) | `lts desk physics` |
| `GET /api/stats` | `lts desk stats` |
| `GET /api/solved` | not exposed (20 MB; use the web page or `desk pending`) |
| `GET /api/pending` | `lts desk pending` |
| `GET /api/desk/board` | `lts desk board` |
| `GET /api/desk/bundle` | `lts desk bundle` |
| `GET /api/desk/next` | `lts desk next` |
| `POST /api/desk/beat` | `lts desk beat` |
| `POST /api/desk/release` | `lts desk release` |
| `POST /api/desk/note` | `lts desk note` / `lts desk plan` |
| `POST /api/desk/board` | `lts desk take/drop/done/dead` |
| `POST /api/desk/telemetry` | implicit on `check`/`submit` (never a user command) |
| `POST /api/submit` | `lts desk send` (site mode) |
| `GET /api/submissions/{id}` | printed by `lts desk send` |
| `POST /api/country` | `lts desk country` |