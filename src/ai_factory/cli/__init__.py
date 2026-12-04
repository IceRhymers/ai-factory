"""The `aif` command line.

Results go to stdout; issues, warnings and errors to stderr.
"""

from pathlib import Path
from typing import Annotated

import typer

from ai_factory import __version__
from ai_factory.render.files import check
from ai_factory.render.pipeline import graphviz
from ai_factory.render.tree import changes, write
from ai_factory.spec.issues import Issue
from ai_factory.spec.load import LoadedSpec, SpecReadError, load

app = typer.Typer(
    name="aif",
    help="Validate and render an AI factory from its factory.yaml.",
    no_args_is_help=True,
    add_completion=False,
)

INVALID = 2
"""`aif render`'s exit code for a spec it can't read or that isn't valid."""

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
        _report(loaded, checked.issues)
        raise typer.Exit(INVALID)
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
        if error.line:
            message = f"{path}:{error.line}: {error.message}"
        elif str(path) in error.message:
            message = error.message
        else:
            message = f"{path}: {error.message}"
        typer.echo(message, err=True)
        raise typer.Exit(INVALID) from None


def _report(loaded: LoadedSpec, issues: list[Issue]) -> None:
    for issue in issues:
        where = f"{loaded.source}:{issue.line}" if issue.line else loaded.source
        path = f" {issue.path}:" if issue.path else ""
        typer.echo(f"{where}:{path} {issue.message} [rule {issue.rule}]", err=True)
        if issue.fix:
            typer.echo(f"  fix: {issue.fix}", err=True)
    typer.echo(f"{_count(len(issues), 'issue')}.", err=True)


def _warn(message: str) -> None:
    typer.echo(f"warning: {message}", err=True)


def _count(n: int, noun: str = "file") -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def main() -> None:
    app()
