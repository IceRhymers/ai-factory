"""The `aif` command line."""

from typing import Annotated

import typer

from ai_factory import __version__

app = typer.Typer(
    name="aif",
    help="Validate and render an AI factory from its factory.yaml.",
    no_args_is_help=True,
    add_completion=False,
)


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


def main() -> None:
    app()
