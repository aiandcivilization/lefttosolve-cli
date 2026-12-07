"""TOON-only output runtime: encoding, output-schema registry, pagination hints.

One output path for the whole CLI: python-toon on stdout, never JSON, never a
``--json``/``--human`` flag, never Rich.  Errors go to stderr with their origin
and the exact next command, per the fleet error contract.
"""

from __future__ import annotations

import argparse
import functools
import re
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn, TypeVar, cast

from toon import encode

F = TypeVar("F", bound=Callable[..., Any])


class CliError(Exception):
    """A failure that already knows its layer and the next command to run."""

    def __init__(self, origin: str, message: str, next_hint: str) -> None:
        super().__init__(message)
        self.origin = origin
        self.message = message
        self.next_hint = next_hint

    def __str__(self) -> str:
        return f"error: [{self.origin}] {self.message} | next: {self.next_hint}"


def fail(origin: str, message: str, next_hint: str) -> NoReturn:
    """Raise a fully classified CLI error.

    Args:
        origin: the layer that failed (tool, api, desk, gh, repo, lean).
        message: the exact message, never sliced.
        next_hint: one copy-pasteable command or action.
    """
    cleaned = message
    if cleaned.startswith("error: [") and "] " in cleaned:
        cleaned = cleaned.split("] ", 1)[1]
    if " | next: " in cleaned:
        cleaned, existing_next = cleaned.split(" | next: ", 1)
        if existing_next.strip():
            next_hint = existing_next.strip()
    raise CliError(origin, cleaned, next_hint)


def plain(value: Any) -> Any:
    """Turn pydantic models, paths and tuples into TOON-encodable values."""
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump()
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, Path):
        return str(value)
    return value


def to_toon(value: Any) -> str:
    """Encode one value as TOON."""
    return encode(plain(value))


def emit(value: Any) -> None:
    """Print one TOON document on stdout."""
    print(to_toon(value))


def short(value: Any, limit: int = 120, collapse: bool = True) -> str:
    """Collapse whitespace and truncate for a table cell."""
    if value is None:
        return "~"
    text = str(value)
    if collapse:
        text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def rows(models: Sequence[Any], fields: Sequence[str]) -> list[dict[str, Any]]:
    """Project models onto the exact columns a table renders."""
    out: list[dict[str, Any]] = []
    for model in models:
        data = model.model_dump() if hasattr(model, "model_dump") else dict(model)
        out.append({field: plain(data.get(field)) for field in fields})
    return out


def join_ids(values: Sequence[Any], limit: int = 6) -> str:
    """Render an ID list compactly, keeping it unambiguous."""
    ids = [str(v) for v in values]
    if not ids:
        return "~"
    if len(ids) <= limit:
        return ",".join(ids)
    return ",".join(ids[:limit]) + f",+{len(ids) - limit}"


def _schema_text(value: Any) -> str | None:
    """Normalise a declared schema to one compact string."""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        joined = ",".join(str(part).strip() for part in value if str(part).strip())
        return joined or None
    text = str(value).strip()
    return text or None


def _schema_from_doc(text: Any) -> str | None:
    """Extract an ``Outputs: …`` / ``output_schema: …`` line from a docstring."""
    for line in str(text or "").splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        for prefix in ("outputs:", "output_schema:"):
            if lowered.startswith(prefix):
                return _schema_text(stripped.split(":", 1)[1])
    return None


def output_schema(schema: str | Sequence[str]) -> Callable[[F], F]:
    """Declare a command's output schema on its function object.

    The schema is stored under both ``output_schema`` (the attribute every
    fleet help renderer reads) and ``__output_schema__`` (the historical
    private name), so a decorator, a hand-set attribute and the TOON help
    patch all agree.
    """
    declared = _schema_text(schema) or ""

    def decorate(fn: F) -> F:
        target = cast(Any, fn)
        target.output_schema = declared
        target.__output_schema__ = declared
        return fn

    return decorate


def output_schema_of(obj: Any, *texts: Any) -> str | None:
    """Resolve a command's output schema from its three sources.

    Priority: an explicit ``output_schema`` attribute (decorator or hand-set),
    then an ``Outputs: …`` line in the object's own docstring, then the same
    line in any *texts* the caller passes (help string, callback docstring).
    Frameworks hide the user function one attribute deep, so ``callback``,
    ``default``, ``func``, ``function`` and ``command`` are inspected too.
    """
    candidates: list[Any] = [obj]
    for attribute in ("callback", "default", "func", "function", "command"):
        nested = getattr(obj, attribute, None)
        if nested is not None:
            candidates.append(nested)
    for candidate in candidates:
        declared = _schema_text(
            getattr(candidate, "output_schema", None)
            or getattr(candidate, "__output_schema__", None)
        )
        if declared:
            return declared
    for candidate in candidates:
        found = _schema_from_doc(getattr(candidate, "__doc__", ""))
        if found:
            return found
    for text in texts:
        found = _schema_from_doc(text)
        if found:
            return found
    return None


def clamp(value: int, low: int, high: int) -> int:
    """Bound a user-supplied count."""
    return max(low, min(high, int(value)))


def next_chunk(
    command: str,
    offset: int,
    limit: int,
    shown: int,
    total: int | None = None,
) -> str | None:
    """The exact next-page command, or None when the page is the last one.

    A bounded chunk always states where to continue: an agent that sees a
    truncated list without the continuation command has to guess the flags.
    """
    if shown <= 0:
        return None
    if total is not None and offset + shown >= total:
        return None
    if total is None and shown < limit:
        return None
    return f"{command} --offset {offset + shown} --limit {limit}"


def page[T](items: Sequence[T], limit: int, offset: int) -> tuple[list[T], bool]:
    """Slice a local sequence and say whether another page exists."""
    start = max(0, offset)
    chunk = list(items[start : start + limit])
    return chunk, start + len(chunk) < len(items)


def guarded[F: Callable[..., Any]](fn: F) -> F:
    """Translate CliError into a clean exit while preserving the Typer signature."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except CliError as exc:
            print(str(exc), file=__import__("sys").stderr)
            raise SystemExit(1) from exc

    return cast(F, wrapper)

# --- TOON tables ----------------------------------------------------------------


def encode_primitive(value: Any, delimiter: str = ",") -> str:
    """Encode one scalar as a TOON-safe primitive (quoted+escaped when unsafe)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
            .replace("\t", "\\t")
        )
        unsafe_chars = (":", delimiter, "[", "]", "{", "}", '"', "\\", "\n", "\r", "\t")
        safe = (
            bool(value)
            and value == value.strip()
            and value not in ("null", "true", "false")
            and not value.startswith("-")
            and not any(char in value for char in unsafe_chars)
        )
        if safe:
            try:
                float(value)
            except ValueError:
                return value
            safe = False
        return f'"{escaped}"' if not safe else value
    return encode_primitive(str(value), delimiter)


def render_table_toon(
    columns: Sequence[str],
    rows: Sequence[Mapping[str, Any]],
    indent_size: int = 2,
) -> str:
    """Render columns + row mappings as a compact TOON table block.

    The header is ``rows[N]{col,col}:`` - the form the python-toon decoder
    accepts - so a caller can print a table and read it back.
    """
    encoded_cols = [encode_primitive(column) for column in columns]
    lines = [f"columns[{len(columns)}]: {','.join(encoded_cols)}"]
    lines.append(f"rows[{len(rows)}]{{{','.join(columns)}}}:")
    indent = " " * indent_size
    for row in rows:
        lines.append(indent + ",".join(encode_primitive(row.get(column)) for column in columns))
    return "\n".join(lines)


def emit_toon(value: Any) -> None:
    """Print one TOON document on stdout: the CLI's only output path."""
    print(to_toon(value))


# --- stderr logging (never Rich) -------------------------------------------------


_STYLE_WORDS = (
    "bold|dim|italic|underline|reverse|strike|blink|red|green|yellow|blue|magenta"
    "|cyan|white|black|grey\\d*|gray\\d*|bright_\\w+|link=[^\\]]*"
)
#: `[yellow]`, `[/yellow]`, `[bold cyan]`, `[/]`: Rich style tags only.
_TAG_RE = re.compile(rf"(?<!\\)\[/?(?:(?:{_STYLE_WORDS})(?:\s+(?:{_STYLE_WORDS}))*)?\]")
_STDERR_LOCK = threading.Lock()


def strip_markup(text: str) -> str:
    """Remove Rich style tags, keep every other bracket, unescape `\\[`."""
    return _TAG_RE.sub("", text).replace("\\[", "[")


class StderrLog:
    """Minimal Console stand-in: one plain line per message, on stderr.

    ``print`` accepts call sites written for Rich (style tags, ``sep``,
    ``end`` and ignored keyword arguments) so no command needs rewriting,
    while stdout stays reserved for TOON data.
    """

    def print(
        self, *objects: Any, sep: str = " ", end: str = "\n", **_ignored: Any
    ) -> None:
        text = sep.join(str(obj) for obj in objects)
        with _STDERR_LOCK:
            sys.stderr.write(strip_markup(text) + end)
            sys.stderr.flush()

    log = print

    def info(self, message: Any) -> None:
        """Log one informational line."""
        self.print(message)

    def hint(self, message: Any) -> None:
        """Log one actionable hint."""
        self.print(f"hint: {message}")

    def warn(self, message: Any) -> None:
        """Log one warning."""
        self.print(f"warning: {message}")

    def error(self, message: Any) -> None:
        """Log one error."""
        self.print(f"error: {message}")


# --- origin-tagged API errors ----------------------------------------------------


class ApiError(RuntimeError):
    """Origin-tagged HTTP failure that keeps the FULL response body.

    The body is never sliced: a truncated 404 or 422 hides the exact field
    the server complained about (fleet error contract, Rule 11 + 17b).
    """

    def __init__(
        self,
        *,
        origin: str,
        method: str,
        url: str,
        status_code: int,
        body: str,
        next_action: str = "",
    ) -> None:
        self.origin = origin
        self.method = method
        self.url = url
        self.status_code = status_code
        self.body = body
        self.next_action = next_action
        suffix = f" | next: {next_action}" if next_action else ""
        super().__init__(
            f"error: [{origin}] {method} {url} -> HTTP {status_code}: {body}{suffix}"
        )


def api_error(
    *,
    origin: str,
    method: str,
    url: str,
    status_code: int,
    body: str,
    next_action: str = "",
) -> ApiError:
    """Build an :class:`ApiError` (kept as a helper so adapters stay one line)."""
    return ApiError(
        origin=origin,
        method=method,
        url=url,
        status_code=status_code,
        body=body,
        next_action=next_action,
    )


def api_error_from_response(
    response: Any, *, origin: str, next_action: str = ""
) -> ApiError:
    """Build an :class:`ApiError` from a requests-like response object."""
    request = getattr(response, "request", None)
    return ApiError(
        origin=origin,
        method=str(getattr(request, "method", "GET")),
        url=str(getattr(response, "url", "")),
        status_code=int(getattr(response, "status_code", 0) or 0),
        body=str(getattr(response, "text", "")),
        next_action=next_action,
    )


# --- TOON --help patch ----------------------------------------------------------


def _first_line(text: Any) -> str:
    """First non-empty line of a help string."""
    for line in str(text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def _click_document(obj: Any, *, command: str, default_desc: str) -> dict[str, Any]:
    """Build the TOON help document of one Click/Typer command or group."""
    raw_help = getattr(obj, "help", "") or ""
    document: dict[str, Any] = {
        "name": command,
        "description": _first_line(raw_help) or default_desc,
    }
    subcommands = getattr(obj, "commands", None) or {}
    if subcommands:
        document["commands"] = [
            {"name": str(name), "description": _first_line(getattr(cmd, "help", ""))}
            for name, cmd in subcommands.items()
            if not str(name).startswith("-")
        ]
    else:
        parameters: list[dict[str, Any]] = []
        for parameter in getattr(obj, "params", []):
            opts = [opt for opt in (getattr(parameter, "opts", []) or []) if opt]
            entry: dict[str, Any] = {
                "name": "/".join(opts) or getattr(parameter, "name", ""),
                "type": (
                    "boolean"
                    if getattr(parameter, "is_flag", False)
                    else getattr(getattr(parameter, "type", None), "name", "text")
                ),
                "help": _first_line(getattr(parameter, "help", "")),
                "required": bool(getattr(parameter, "required", False)),
            }
            default = getattr(parameter, "default", None)
            if default is not None:
                entry["default"] = str(default)
            parameters.append(entry)
        if parameters:
            document["parameters"] = parameters
    schema = output_schema_of(
        obj,
        raw_help,
        getattr(getattr(obj, "callback", None), "__doc__", ""),
    )
    if schema:
        document["output_schema"] = schema
    return document


def _patch_click(command: str, default_desc: str) -> None:
    """Patch Click and Typer so every ``--help`` prints TOON."""
    try:
        try:
            import typer._click as click
        except ImportError:
            import click  # ty: ignore[unresolved-import]
    except ImportError:
        return

    def _format_help(self: Any, ctx: Any, formatter: Any) -> None:
        try:
            click.echo(
                encode(_click_document(self, command=command, default_desc=default_desc))
            )
        except Exception:
            formatter.write_text(self.help or "")

    click.Command.format_help = _format_help  # type: ignore[method-assign]
    try:
        import typer.core as typer_core
    except ImportError:
        typer_core = None
    if typer_core is not None:
        for class_name in ("TyperCommand", "TyperGroup"):
            klass = getattr(typer_core, class_name, None)
            if klass is not None:
                klass.format_help = _format_help  # type: ignore[attr-defined]

    # Typer renders help through rich_utils when Rich is enabled; that path
    # never reaches Command.format_help, so patch it too (no Rich import here).
    try:
        import typer.rich_utils as rich_utils
    except ImportError:
        return

    def _rich_format_help(*, obj: Any, ctx: Any, markup_mode: Any = None) -> None:
        try:
            click.echo(
                encode(_click_document(obj, command=command, default_desc=default_desc))
            )
        except Exception:
            click.echo(getattr(obj, "help", "") or "")

    rich_utils.rich_format_help = _rich_format_help  # ty: ignore[invalid-assignment]


def _argparse_document(
    parser: argparse.ArgumentParser, *, default_desc: str
) -> dict[str, Any]:
    """Build the TOON help document of one argparse parser."""
    document: dict[str, Any] = {
        "name": parser.prog,
        "description": _first_line(parser.description) or default_desc,
    }
    usage = parser.format_usage().strip()
    if usage.startswith("usage: "):
        usage = usage[len("usage: ") :]
    if usage:
        document["usage"] = usage
    commands: list[dict[str, str]] = []
    parameters: list[dict[str, Any]] = []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            choices_help = {
                choice.dest: (choice.help or "")
                for choice in getattr(action, "_choices_actions", [])
            }
            for name, subparser in action.choices.items():
                commands.append(
                    {
                        "name": str(name),
                        "description": _first_line(
                            getattr(subparser, "description", "")
                            or choices_help.get(name, "")
                        ),
                    }
                )
            continue
        if not action.option_strings:
            continue
        parameters.append(
            {
                "name": "/".join(action.option_strings),
                "type": getattr(action.type, "__name__", "text") if action.type else "text",
                "help": _first_line(action.help),
                "required": bool(action.required),
            }
        )
    if commands:
        document["commands"] = commands
    if parameters:
        document["parameters"] = parameters
    schema = output_schema_of(parser, parser.description, parser.epilog)
    if schema:
        document["output_schema"] = schema
    return document


def _patch_argparse(default_desc: str) -> None:
    """Patch argparse so ``--help`` (subparsers included) prints TOON."""
    original = argparse.ArgumentParser.format_help

    def _format_help(self: argparse.ArgumentParser) -> str:
        try:
            return encode(_argparse_document(self, default_desc=default_desc)) + "\n"
        except Exception:
            return original(self)

    argparse.ArgumentParser.format_help = _format_help  # type: ignore[method-assign]


def install_toon_help_patch(default_name: str = "", default_desc: str = "") -> None:
    """Render every ``--help`` as TOON, output schema included.

    Patches Typer/Click commands and argparse parsers in place; call it before
    building the Typer app. Frameworks are imported lazily, so a command that
    never asks for help pays nothing.

    Args:
        default_name: tool name shown in the help header (``argv[0]`` otherwise).
        default_desc: fallback description when the command declares none.
    """
    command = default_name or Path(sys.argv[0]).name
    _patch_click(command, default_desc)
    _patch_argparse(default_desc)