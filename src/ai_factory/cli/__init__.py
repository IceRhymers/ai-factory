"""The `aif` command line.

Results go to stdout: `aif validate`'s issues are its result. Other
commands' issues, and warnings and errors, go to stderr.
"""

import json
import logging
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal, NoReturn

import typer

from ai_factory import __version__
from ai_factory.cli import status as status_cli
from ai_factory.clients.http import HttpError
from ai_factory.doctor import checks
from ai_factory.errors import AifError
from ai_factory.identity import credential
from ai_factory.provision import registration, retire, run
from ai_factory.provision.context import Context
from ai_factory.provision.model import ProviderName
from ai_factory.provision.paths import Paths
from ai_factory.provision.registration import spec_path
from ai_factory.provision.run import Machine
from ai_factory.provision.state import State
from ai_factory.render.files import check
from ai_factory.render.pipeline import graphviz
from ai_factory.render.tree import changes, write
from ai_factory.spec.issues import Issue
from ai_factory.spec.load import LoadedSpec, SpecReadError, load
from ai_factory.spec.model import SLUG_PATTERN
from ai_factory.spec.schema import schema_text

app = typer.Typer(
    name="aif",
    help="Validate, render, plan and apply an AI factory from its factory.yaml.",
    no_args_is_help=True,
    add_completion=False,
)

UNREADABLE = 2
"""The exit code for a spec that can't be read; `aif render` and `aif doctor`
use it for an invalid spec too. `plan` and `apply` use 1: their 2 and 3 mean
other things."""

SPEC = Path("factory.yaml")

SpecOption = Annotated[
    Path | None,
    typer.Option(
        "--spec",
        help="The spec, by default ./factory.yaml. The factory repo is the directory it is in.",
        dir_okay=False,
    ),
]
FactoryOption = Annotated[
    str | None,
    typer.Option(
        "--factory",
        help="The factory, by name: its repo is the one aif apply registered on this machine.",
        metavar="NAME",
    ),
]
OnlyOption = Annotated[
    ProviderName | None,
    typer.Option(
        "--only", help="Only this provider; what it needs is read, but not shown or changed."
    ),
]
ProfileOption = Annotated[
    str | None,
    typer.Option(
        "--databricks-profile",
        help="Your Databricks CLI profile, when more than one points at the workspace.",
        metavar="PROFILE",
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
    ctx: typer.Context,
    as_json: Annotated[bool, typer.Option("--json", help="Print the result as JSON.")] = False,
    spec: SpecOption = None,
    factory: FactoryOption = None,
) -> None:
    """Check the spec: rules 1 to 19, with rule 13 on the bundles it renders.
    Writes nothing. Exits 0 if it is valid, 1 if not, 2 if it can't be read."""
    try:
        path = _spec_path(ctx, spec, factory)
        loaded = load(path)
    except (AifError, SpecReadError) as error:
        if not as_json:
            if isinstance(error, AifError):
                _error(error)
            else:
                _read_error(path, error)
        else:
            error_data = (
                {"message": error.message, "line": None}
                if isinstance(error, AifError)
                else {"message": _read_message(path, error), "line": error.line}
            )
            typer.echo(json.dumps({"valid": False, "error": error_data, "issues": []}, indent=2))
        raise typer.Exit(UNREADABLE) from None
    issues = check(loaded, path.parent).issues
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
    ctx: typer.Context,
    check_only: Annotated[
        bool,
        typer.Option(
            "--check", help="Write nothing; exit 1 if a generated file differs from a fresh render."
        ),
    ] = False,
    spec: SpecOption = None,
    factory: FactoryOption = None,
) -> None:
    """Write the generated files into the factory repo."""
    path = _found(ctx, spec, factory, UNREADABLE)
    loaded = _load(path, UNREADABLE)
    dot = None if check_only else graphviz()
    if dot is None and not check_only:
        _warn("Graphviz isn't installed, so docs/pipeline.svg isn't drawn")
    checked = check(loaded, path.parent, dot=dot)
    if checked.tree is None:
        _report(loaded, checked.issues, err=True)
        raise typer.Exit(UNREADABLE)
    for warning in checked.tree.warnings:
        _warn(warning)
    if check_only:
        stale = changes(path.parent, checked.tree.files)
        for change in stale:
            typer.echo(str(change))
        if stale:
            typer.echo("Run aif render, then commit the result.", err=True)
            raise typer.Exit(1)
        typer.echo("The generated files are current.")
        return
    done = write(path.parent, checked.tree.files)
    for change in done:
        typer.echo(f"{change.kind} {change.path}")
    typer.echo(f"{_count(len(done))} changed." if done else "The generated files are current.")


@app.command("doctor")
def doctor_command(
    ctx: typer.Context,
    as_json: Annotated[bool, typer.Option("--json", help="Print the checks as JSON.")] = False,
    databricks_profile: ProfileOption = None,
    spec: SpecOption = None,
    factory: FactoryOption = None,
) -> None:
    """Check that the Omnigent server, your logins, the factory's names, the
    harness config, the models, the tools and this machine are ready for aif
    apply, then what apply has made. Writes nothing but the sandbox check's
    agent and session, which it deletes. Exits 0 if no check failed (warnings
    allowed), 1 if one did, 2 if the spec can't be read or is invalid."""
    machine = _machine(ctx)
    path = _found(ctx, spec, factory, UNREADABLE)
    loaded = _load(path, UNREADABLE)
    root = path.parent
    checked = check(loaded, root)
    if checked.tree is None or loaded.spec is None:
        _report(loaded, checked.issues, err=True)
        raise typer.Exit(UNREADABLE)
    for warning in checked.tree.warnings:
        _warn(warning)
    the_spec = loaded.spec
    clients = None
    try:
        state = State.load(root, the_spec.factory.name)
        paths = Paths(the_spec.factory.name, machine.home, machine.platform)
        clients = machine.clients(the_spec, databricks_profile)
        doctor = checks.Doctor(the_spec, root, checked.tree, state, paths, clients, machine.system)
        found = checks.run(doctor)
    except (AifError, HttpError) as error:
        _fail(error, run.FAILED)
    finally:
        if clients is not None:
            clients.close()
    name = the_spec.factory.name
    if as_json:
        typer.echo(json.dumps(checks.as_dict(found, name), indent=2, ensure_ascii=False))
    else:
        checks.show(found, name, typer.echo)
    if checks.any_failed(found):
        raise typer.Exit(run.FAILED)


@app.command("plan")
def plan_command(
    ctx: typer.Context,
    only: OnlyOption = None,
    as_json: Annotated[bool, typer.Option("--json", help="Print the plan as JSON.")] = False,
    detailed: Annotated[
        bool, typer.Option("--detailed-exitcode", help="Exit 2 when there are changes.")
    ] = False,
    databricks_profile: ProfileOption = None,
    spec: SpecOption = None,
    factory: FactoryOption = None,
) -> None:
    """Show what aif apply would change. Writes nothing but .aif/state.json.
    Exits 0, or 1 on an error; with --detailed-exitcode, 2 when there are
    changes, waits included."""
    machine = _machine(ctx)
    with _provisioning(ctx, spec, factory, databricks_profile, quiet=as_json) as context:
        planned = run.plan(context, machine.providers, only)
    if as_json:
        typer.echo(json.dumps(planned.as_dict(), indent=2, ensure_ascii=False))
    else:
        run.show(planned, typer.echo)
    if detailed and planned.has_changes:
        raise typer.Exit(run.CHANGES)


@app.command("apply")
def apply_command(
    ctx: typer.Context,
    only: OnlyOption = None,
    prune: Annotated[
        bool, typer.Option("--prune", help="Also delete what the spec no longer has.")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Apply without asking.")] = False,
    ai_factory_source: Annotated[
        str | None,
        typer.Option(
            "--ai-factory-source",
            help="The ai-factory a new factory repo pins, as <git url>@<commit>. By default, "
            "the commit this aif was installed from.",
            metavar="URL@COMMIT",
        ),
    ] = None,
    databricks_profile: ProfileOption = None,
    spec: SpecOption = None,
    factory: FactoryOption = None,
) -> None:
    """Plan, show the plan and ask once, then apply it one provider at a time.
    Exits 0 done, 1 failed, 3 stopped: waiting on someone else, whom it names."""
    machine = _machine(ctx)
    with _provisioning(
        ctx,
        spec,
        factory,
        databricks_profile,
        prune=prune,
        dot=machine.dot(),
        ai_factory_source=ai_factory_source,
    ) as context:
        code = run.apply(context, machine.providers, only, confirm=_yes if yes else _ask)
    if code:
        raise typer.Exit(code)


@app.command("retire")
def retire_command(
    ctx: typer.Context,
    list_: Annotated[
        bool,
        typer.Option("--list", help="List what the factory has at each step, and its open work."),
    ] = False,
    write_plan: Annotated[
        bool,
        typer.Option("--write", help="With --list: write the default plan, .aif/retire.yaml."),
    ] = False,
    keep: Annotated[
        Literal["identities"] | None,
        typer.Option(
            "--keep",
            help="With --write: a plan that keeps the App, the principal and the files that "
            "let the host reconnect as itself, so aif apply brings the factory back.",
        ),
    ] = None,
    apply_: Annotated[
        bool, typer.Option("--apply", help="Stop the factory, then carry out .aif/retire.yaml.")
    ] = False,
    confirm: Annotated[
        str | None,
        typer.Option(
            "--confirm",
            help="With --apply: the factory's name, rather than typing it.",
            metavar="NAME",
        ),
    ] = None,
    databricks_profile: ProfileOption = None,
    spec: SpecOption = None,
    factory: FactoryOption = None,
) -> None:
    """Take the factory down to what stays, by the checklist's steps. --list
    writes .aif/retire/inventory.json, and with --write the plan; --apply
    asks for the factory's name, then carries the plan out. Exits 0 done, 1
    failed or cancelled, 3 stopped: waiting on someone else, whom it names."""
    flags = _retire_flags(list_, write_plan, keep, apply_, confirm)
    if flags is not None:
        _fail(flags, run.FAILED)
    with _provisioning(ctx, spec, factory, databricks_profile) as context:
        if list_:
            retire.list_(context, write=write_plan, identities=keep == "identities")
            return
        code = retire.apply(context, ask=_named(confirm))
    if code:
        raise typer.Exit(code)


def _retire_flags(
    list_: bool, write_plan: bool, keep: str | None, apply_: bool, confirm: str | None
) -> AifError | None:
    """What is wrong with `aif retire`'s flags, if anything."""
    if list_ and apply_:
        return AifError(
            "--list and --apply are separate steps",
            "run aif retire --list --write, then aif retire --apply",
        )
    if write_plan and not list_:
        return AifError("--write goes with --list", "run aif retire --list --write")
    if keep is not None and not write_plan:
        return AifError(
            "--keep goes with --write: it chooses the plan --write writes",
            "run aif retire --list --write --keep identities",
        )
    if confirm is not None and not apply_:
        return AifError("--confirm goes with --apply", "run aif retire --apply --confirm NAME")
    if not list_ and not apply_:
        return AifError(
            "aif retire on its own starts the Architect, which comes in M3",
            "run aif retire --list --write, check .aif/retire.yaml, then aif retire --apply",
        )
    return None


def _named(confirm: str | None) -> Callable[[str], str]:
    """How `retire --apply` asks for the factory's name: --confirm's, or typed."""
    if confirm is not None:
        return lambda _: confirm
    return lambda question: str(typer.prompt(question, default="", show_default=False))


@app.command("credential")
def credential_command(
    ctx: typer.Context,
    kind: Annotated[
        Literal["github", "git"],
        typer.Argument(help="github prints a token; git answers git's credential protocol."),
    ],
    factory: Annotated[
        str, typer.Option("--factory", help="The factory, by name.", metavar="NAME")
    ],
    operation: Annotated[
        str | None, typer.Argument(help="For git: git's operation, get, store or erase.")
    ] = None,
) -> None:
    """Not for people: a fresh installation token of the factory's App, for its
    two repos. The gh shim and git's credential helper call it. Exits 1 on an
    error."""
    machine = _machine(ctx)
    transport = machine.transports.get("github")
    try:
        if not re.match(SLUG_PATTERN, factory):
            raise AifError(f"{factory!r} isn't a factory's name", "pass its factory.name")
        paths = Paths(factory, machine.home, machine.platform)
        if kind == "github":
            if operation is not None:
                raise AifError("aif credential github takes no operation", "pass none")
            typer.echo(credential.token(paths, transport=transport).value)
            return
        if operation is None:
            raise AifError("aif credential git needs git's operation", "pass get, store or erase")
        request = typer.get_text_stream("stdin").read()
        typer.echo(credential.git(operation, request, paths, transport=transport), nl=False)
    except (AifError, HttpError) as error:
        _fail(error, run.FAILED)


@app.command("status")
def status_command(
    ctx: typer.Context,
    as_json: Annotated[bool, typer.Option("--json", help="Print the status as JSON.")] = False,
    spec: SpecOption = None,
    factory: FactoryOption = None,
) -> None:
    """The factory's status and reason, its automations, items, what is waiting
    on you and its credentials, from its Brain. Outside a factory repo and
    without --factory, every registered factory, as aif list. Exits 1 when the
    Brain can't be reached."""
    machine = _machine(ctx)
    if spec is None and factory is None and not SPEC.exists():
        _list(machine, as_json)
        return
    try:
        if factory is None:
            loaded = _load(_spec_path(ctx, spec, None), run.FAILED)
            if loaded.spec is None:
                raise AifError(f"{loaded.source} isn't a valid spec", "run aif validate")
            factory = loaded.spec.factory.name
        if not re.match(SLUG_PATTERN, factory):
            raise AifError(f"{factory!r} isn't a factory name", "pass the spec's factory.name")
        paths = Paths(factory, machine.home, machine.platform)
        found = registration.read(paths)
        if found is None:
            raise AifError(f"{factory} isn't registered on this machine", "run aif apply")
        try:
            said = status_cli.fetch(found, machine.transports.get("brain"))
        except (HttpError, ValueError) as error:
            raise status_cli.unreachable(found, paths, error) from None
    except AifError as error:
        _fail(error, run.FAILED)
    if as_json:
        typer.echo(json.dumps(said, indent=2, ensure_ascii=False))
        return
    for line in status_cli.status_lines(said):
        typer.echo(line)


@app.command("list")
def list_command(
    ctx: typer.Context,
    as_json: Annotated[bool, typer.Option("--json", help="Print the list as JSON.")] = False,
) -> None:
    """Every factory registered on this machine: its name, repo, Brain and
    status. A Brain that doesn't answer shows down."""
    _list(_machine(ctx), as_json)


def _list(machine: Machine, as_json: bool) -> None:
    rows = status_cli.listed(machine.home, machine.platform, machine.transports.get("brain"))
    if as_json:
        typer.echo(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    for line in status_cli.list_lines(rows, machine.home):
        typer.echo(line)


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
brain_app = typer.Typer(help="The factory's Brain.", no_args_is_help=True)
app.add_typer(brain_app, name="brain")


@brain_app.command("serve")
def brain_serve_command(
    ctx: typer.Context,
    factory: Annotated[
        str, typer.Option("--factory", help="The factory, by name.", metavar="NAME")
    ],
) -> None:
    """Not for people: run the factory's Brain on brain.listen. Its unit runs it."""
    from ai_factory.brain.app import serve
    from ai_factory.brain.service import Brain

    machine = _machine(ctx)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    try:
        if not re.match(SLUG_PATTERN, factory):
            raise AifError(f"{factory!r} isn't a factory name", "pass the spec's factory.name")
        brain = Brain.open(
            Paths(factory, machine.home, machine.platform), transports=machine.transports
        )
    except AifError as error:
        _fail(error, run.FAILED)
    try:
        serve(brain)
    finally:
        brain.close()


def _machine(ctx: typer.Context) -> Machine:
    """This machine, or the one a test gives as the context's `obj`."""
    return ctx.obj if isinstance(ctx.obj, Machine) else Machine()


def _spec_path(ctx: typer.Context, spec: Path | None, factory: str | None) -> Path:
    if spec is not None and factory is not None:
        raise AifError("--spec and --factory both name the spec", "pass one of them")
    if factory is not None:
        machine = _machine(ctx)
        return spec_path(factory, machine.home, machine.platform)
    return spec or SPEC


def _found(ctx: typer.Context, spec: Path | None, factory: str | None, code: int) -> Path:
    try:
        return _spec_path(ctx, spec, factory)
    except AifError as error:
        _fail(error, code)


@contextmanager
def _provisioning(
    ctx: typer.Context,
    spec: Path | None,
    factory: str | None,
    databricks_profile: str | None,
    *,
    prune: bool = False,
    quiet: bool = False,
    dot: str | None = None,
    ai_factory_source: str | None = None,
) -> Iterator[Context]:
    """The context `plan` and `apply` run in. An invalid spec, an AifError or a
    failed call exits 1. `dot` is Graphviz's, to draw the pipeline with."""
    machine = _machine(ctx)
    path = _found(ctx, spec, factory, run.FAILED)
    loaded = _load(path, run.FAILED)
    root = path.parent
    checked = check(loaded, root, dot=dot)
    if checked.tree is None or loaded.spec is None:
        _report(loaded, checked.issues, err=True)
        raise typer.Exit(run.FAILED)
    for warning in checked.tree.warnings:
        _warn(warning)
    the_spec = loaded.spec
    clients = None
    try:
        state = State.load(root, the_spec.factory.name)
        paths = Paths(the_spec.factory.name, machine.home, machine.platform)
        clients = machine.clients(the_spec, databricks_profile)
        yield Context(
            the_spec,
            root,
            checked.tree,
            state,
            paths,
            clients,
            prune=prune,
            echo=(lambda line: typer.echo(line, err=True)) if quiet else typer.echo,
            warn=_warn,
            ai_factory_source=ai_factory_source,
        )
    except (AifError, HttpError) as error:
        _fail(error, run.FAILED)
    finally:
        if clients is not None:
            clients.close()


def _ask(question: str) -> bool:
    return typer.confirm(question, default=False)


def _yes(question: str) -> bool:
    return True


def _load(path: Path, code: int) -> LoadedSpec:
    try:
        return load(path)
    except SpecReadError as error:
        _read_error(path, error)
        raise typer.Exit(code) from None


def _error(error: AifError | HttpError) -> None:
    message = error.message if isinstance(error, AifError) else str(error)
    typer.echo(f"error: {message}", err=True)
    if isinstance(error, AifError) and error.fix:
        typer.echo(f"  fix: {error.fix}", err=True)


def _fail(error: AifError | HttpError, code: int) -> NoReturn:
    _error(error)
    raise typer.Exit(code)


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
