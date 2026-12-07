# Contributing

Thanks for helping. This repository is a small, standalone Python CLI: keep
changes focused, typed and provable.

## Setup

```bash
git clone https://github.com/aiandcivilization/lefttosolve-cli
cd lefttosolve-cli
uv sync
uv run lts-cli --help
```

Python 3.12+ is required. `uv` creates and owns the virtual environment.

## Before you open a pull request

Run the three gates from the repository root:

```bash
uvx ruff check .        # lint + import order
uvx tach check          # module boundaries
uv run ty check         # types
uv run lts-cli --help    # the CLI still assembles
```

Then run the real command you changed, on a real input, and paste its TOON
output in the pull request. `--help` alone is not proof.

## Architecture

The layers are enforced by `tach.toml` (exact mode):

```text
cli.py  ->  adapters/  ->  schemas.py / toon_runtime.py
   |
   +----->  core/  ------>  schemas.py
```

- `core/` is pure: no file system, no network, no Typer.
- `adapters/` talks to the outside world: HTTP clients and the `oma.sh`
  wrapper. It may not import `core/`.
- `cli.py` is a thin shell: parse flags, call one function, print TOON.
- `schemas.py` owns the boundary models. Parse an external payload once, at
  the adapter, and pass typed values inward.

Do not relax `tach.toml` to make a change pass. Move the code to the right
layer instead.

## Adding a command

1. Pick the group in `COMMAND_GROUPS` (`wiki`, `oma`, `meta`) and add the name.
2. Add a one-line `COMMAND_HINTS` entry; `suggest` reads it.
3. Write the function:

```python
@_register("my-command")
@output_schema("field,rows[]{id,status}")
def my_command(
    ids: Annotated[list[str], typer.Argument(help="One or more ids.")],
) -> None:
    """One line that says what it does.

    Outputs: field,rows[]{id,status}
    """
    ...
```

4. Rules every command follows:
   - TOON only: `emit(...)`, never `print(json.dumps(...))`, never a
     `--json`/`--human`/`--format` flag, never Rich.
   - declare `@output_schema(...)` or an `Outputs:` docstring line;
   - accept a list of independent inputs when it makes sense, and fan out
     with a bounded pool instead of forcing a shell loop;
   - bound long lists with `--limit/--offset` and print the exact `next`
     command;
   - on failure, raise a classified error (`fail(origin, message, next)` or
     `OmaError`/`ApiError`): `error: [<origin>] <message> | next: <command>`;
   - a mutating command prints concrete proof (paths, URLs, PR numbers,
     exit codes), never "done".
5. Add the command to `COMMAND_GROUPS`, then check `lts-cli inspect` counts it.

## Style

- Type every function; prefer `X | None` over `Optional[X]`.
- Google-style docstrings on public functions: purpose, `Args:`, `Returns:`.
- Small functions, early returns, no single-use abstraction.
- Keep comments for intent, not for restating the code.
- No secrets: read credentials from the environment; never commit `.env`.

## Tests and proof

There is no `tests/` mirror of the package. The proof is the real command:

- a wiki command: run it against the live API and show the TOON;
- an oma command: run it against a disposable checkout, or a fake one with a
  stub `tools/oma.sh` that writes the same `.oma/` files;
- a parser: feed it a captured payload and show the exact row.

If you add a pure rule in `core/`, drive it through the CLI in your PR
description; reviewers can then replay one command.

## Commits and pull requests

- One intent per pull request.
- Commit messages: `type(scope): imperative summary` (`feat(cli): add shape
  search`, `fix(oma): release an offline lease locally`).
- Say what you measured: command, input, output, exit code.
- Link the issue the change answers, if any.

## Reporting a bug

Open an issue with:

```bash
uv run lts-cli --version 2>/dev/null || uv run lts-cli inspect
uv run lts-cli <the failing command>   # full output, exit code
uv run lts-cli show-env                # names only, never secrets
```

Redact handles, tokens and private paths before pasting.

## Licence

By contributing you agree that your contribution is published under the MIT
Licence, the same as this repository.