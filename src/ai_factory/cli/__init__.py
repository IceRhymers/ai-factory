"""The `aif` command line.

Results go to stdout: `aif validate`'s issues are its result. Other
commands' issues, and warnings and errors, go to stderr.
"""

import json
from pathlib import Path
from typing import Annotated

import typer

from ai_factory import __version__
from ai_factory.render.files import check
from ai_factory.render.pipeline import graphviz
from ai_factory.render.tree import changes, write
from ai_factory.spec.issues import Issue
from ai_factory.spec.load import LoadedSpec, SpecReadError, load
from ai_factory.spec.schema import schema_text

app = typer.Typer(
    name="aif",
    help="Validate and render an AI factory from its factory.yaml.",
    no_args_is_help=True,
    add_completion=False,
)

UNREADABLE = 2
"""The exit code for a spec that can't be read; `aif render` uses it for an
invalid spec too."""

SpecOption = Annotated[
    Path,
    typer.Option(
        "--spec",
        help="The spec. The factory repo is the directory it is in.",
        dir_okay=False,
    ),
]


def _version(value: bool) -> None:
    if value:
        typer.echo(f"aif {__version__}")
        raise typer.Exit()


@app.callback()
def root(
    version: Annotated[
        bool,
        typer.Option("--version", callback=_version, is_eager=True, help="Print the version."),
    ] = False,
) -> None:
    """Validate and render an AI factory from its factory.yaml."""


@app.command("validate")
def validate_command(
    as_json: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
    spec: SpecOption = Path("factory.yaml"),
) -> None:
    """Check the spec: rules 1 to 19, with rule 13 on the bundles it renders.
    Writes nothing. Exits 0 if it is valid, 1 if not, 2 if it can't be read."""
    try:
        loaded = load(spec)
    except SpecReadError as error:
        if not as_json:
            _read_error(spec, error)
        else:
            error_data = {"message": _read_message(spec, error), "line": error.line}
            typer.echo(json.dumps({"valid": False, "error": error_data, "issues": []}, indent=2))
        raise typer.Exit(UNREADABLE) from None
    issues = check(loaded, spec.parent).issues
    if as_json:
        result = {"valid": not issues, "issues": [issue.as_dict() for issue in issues]}
        typer.echo(json.dumps(result, indent=2, ensure_ascii=False))
    elif issues:
        _report(loaded, issues, err=False)
    else:
        typer.echo(f"{loaded.source} is valid.")
    if issues:
        raise typer.Exit(1)


@app.command("schema")
def schema_command() -> None:
    """Print the FactorySpec's JSON Schema, for editors."""
    typer.echo(schema_text(), nl=False)


@app.command("render")
def render_command(
    check_only: Annotated[
        bool,
        typer.Option(
            "--check", help="Write nothing; exit 1 if a generated file differs from a fresh render."
        ),
    ] = False,
    spec: SpecOption = Path("factory.yaml"),
) -> None:
    """Write the generated files into the factory repo."""
    loaded = _load(spec)
    dot = None if check_only else graphviz()
    if dot is None and not check_only:
        _warn("Graphviz isn't installed, so docs/pipeline.svg isn't drawn")
    checked = check(loaded, spec.parent, dot=dot)
    if checked.tree is None:
        _report(loaded, checked.issues, err=True)
        raise typer.Exit(UNREADABLE)
    for warning in checked.tree.warnings:
        _warn(warning)
    if check_only:
        stale = changes(spec.parent, checked.tree.files)
        for change in stale:
            typer.echo(str(change))
        if stale:
            typer.echo("Run aif render, then commit the result.", err=True)
            raise typer.Exit(1)
        typer.echo("The generated files are current.")
        return
    done = write(spec.parent, checked.tree.files)
    for change in done:
        typer.echo(f"{change.kind} {change.path}")
    typer.echo(f"{_count(len(done))} changed." if done else "The generated files are current.")


def _load(path: Path) -> LoadedSpec:
    try:
        return load(path)
    except SpecReadError as error:
        _read_error(path, error)
        raise typer.Exit(UNREADABLE) from None


def _read_error(path: Path, error: SpecReadError) -> None:
    where = f"{path}:{error.line}: " if error.line else ""
    typer.echo(where + _read_message(path, error), err=True)


def _read_message(path: Path, error: SpecReadError) -> str:
    """The error, naming the file if the message doesn't."""
    if error.line or str(path) in error.message:
        return error.message
    return f"{path}: {error.message}"


def _report(loaded: LoadedSpec, issues: list[Issue], *, err: bool) -> None:
    for issue in issues:
        where = f"{loaded.source}:{issue.line}" if issue.line else loaded.source
        path = f" {issue.path}:" if issue.path else ""
        typer.echo(f"{where}:{path} {issue.message} [rule {issue.rule}]", err=err)
        if issue.fix:
            typer.echo(f"  fix: {issue.fix}", err=err)
    typer.echo(f"{_count(len(issues), 'issue')}.", err=err)


def _warn(message: str) -> None:
    typer.echo(f"warning: {message}", err=True)


def _count(n: int, noun: str = "file") -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def main() -> None:
    app()
