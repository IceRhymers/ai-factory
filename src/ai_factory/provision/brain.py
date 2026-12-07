"""The brain provider: the factory's Brain (m2-plan.md, Resources, row 15).

The Brain is a service of its own, `ai-factory-<factory>`, beside the factory
host's: launchd or systemd runs `aif brain serve` from the host's venv, with
the host's environment. It reads the applied spec, which `apply` copies to
`~/.config/ai-factory/<factory>/brain/` with the factory repo's prompts it
names, so a branch checked out in the factory repo doesn't change the running
factory (D6).

A changed spec is a reload (`POST /api/reload`). A changed unit, venv or
`brain.listen` restarts the Brain, with no drain: the factory host is
another service, and its sessions run on. Then `apply` waits for `/healthz`.
"""

import hashlib
import math
import shlex
from dataclasses import dataclass
from pathlib import Path

from ai_factory.clients import command
from ai_factory.clients.command import MISSING, Result, Runner
from ai_factory.clients.http import HttpError, redact
from ai_factory.errors import AifError
from ai_factory.provision import host as fh
from ai_factory.provision.context import Context
from ai_factory.provision.model import Change, Resource
from ai_factory.provision.paths import Paths, private_dir
from ai_factory.provision.registration import SPEC, Registration, registrations
from ai_factory.provision.state import atomic_write
from ai_factory.render.context import roles
from ai_factory.spec.model import FactorySpec
from ai_factory.spec.resolve import automations

NAME = "brain"
SERVICE = "service"
TIMEOUT = 60.0
"""Seconds to wait for `/healthz`, or for launchd to stop the Brain."""
POLL = 1.0
SPEC_PART = "the applied spec"
VENV_PART = "the venv"
LISTEN_PART = "brain.listen"
STARTS = "starts the Brain"
RESTARTS = "restarts the Brain"
RELOADS = "reloads the Brain"
SPEC_FILE = "spec.yaml"
"""The applied spec's name under `brain/`, as `Paths.brain_spec` has it."""


# what the Brain runs with


def unit_command(spec: FactorySpec, paths: Paths) -> list[str]:
    """`/bin/sh`, sourcing `host.env` and then running the Brain."""
    aif = shlex.quote(str(paths.venv / "bin" / "aif"))
    script = (
        f"set -a; . {shlex.quote(str(paths.host_env))}; set +a; "
        f"exec {aif} brain serve --factory {spec.factory.name}"
    )
    return ["/bin/sh", "-c", script]


def unit_text(spec: FactorySpec, paths: Paths) -> str:
    command = unit_command(spec, paths)
    if paths.platform == "darwin":
        return fh.launchd_plist(paths.brain_unit_name, command, paths.brain_log)
    description = f"ai-factory: {spec.factory.name}'s Brain"
    return fh.systemd_service(description, command, paths.brain_log)


def brain_dir(paths: Paths) -> Path:
    return paths.brain_spec.parent


def applied_files(spec: FactorySpec, root: Path) -> dict[str, bytes]:
    """The applied spec, by its path under `brain/`: `spec.yaml`, and the
    factory repo's prompts and overlays it names, at their own paths."""
    files = {SPEC_FILE: (root / SPEC).read_bytes()}
    named = [role.prompt for role in roles(spec).values()]
    named += [a.settings.prompt for a in automations(spec)]
    for path in sorted({p for p in named if p is not None}):
        try:
            files[path] = (root / path).read_bytes()
        except OSError as error:
            raise AifError(f"can't read {path}: {error}", "run aif validate") from None
    return files


def url(spec: FactorySpec) -> str:
    return f"http://{spec.brain.listen}"


# what this machine holds


@dataclass(frozen=True)
class Look:
    """The Brain's parts that differ from what the spec wants, and its unit's state."""

    todo: list[str]
    loaded: bool
    running: bool
    made: bool
    """Whether apply made the Brain before: its unit or its record is there."""


class BrainLive:
    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.spec = ctx.spec
        self.paths = ctx.paths
        self.run: Runner = ctx.clients.run or command.run

    @property
    def label(self) -> str:
        return self.paths.brain_unit_name

    @property
    def unit_part(self) -> str:
        return fh.unit_part(self.paths)

    def status(self) -> fh.Service:
        return fh.service_status(self.paths, self.run, self.label)

    def record(self) -> dict[str, str] | None:
        found = self.ctx.state.get(NAME, SERVICE, self.label)
        return dict(found) if isinstance(found, dict) else None

    def spec_ok(self) -> bool:
        base = brain_dir(self.paths)
        for path, data in applied_files(self.spec, self.ctx.root).items():
            try:
                if (base / path).read_bytes() != data:
                    return False
            except OSError:
                return False
        return True

    def unit_ok(self) -> bool:
        try:
            return self.paths.brain_unit.read_text(encoding="utf-8") == unit_text(
                self.spec, self.paths
            )
        except OSError:
            return False

    def venv(self) -> str | None:
        """The lock the host's venv was synced from."""
        try:
            return (self.paths.venv / fh.MARKER).read_text(encoding="utf-8").strip()
        except OSError:
            return None

    def wanted_venv(self) -> str | None:
        """The lock the host's venv is synced from once the host applies."""
        try:
            return hashlib.sha256((self.ctx.root / "uv.lock").read_bytes()).hexdigest()
        except OSError:
            return self.venv()

    def look(self, venv: str | None) -> Look:
        record = self.record()
        service = self.status()
        todo = []
        if not self.spec_ok():
            todo.append(SPEC_PART)
        if not self.unit_ok():
            todo.append(self.unit_part)
        if record is not None and record.get("venv") != venv:
            todo.append(VENV_PART)
        if record is not None and record.get("listen") != self.spec.brain.listen:
            todo.append(LISTEN_PART)
        made = record is not None or self.paths.brain_unit.exists()
        return Look(todo, service.loaded, service.running, made)

    def must(self, args: list[str]) -> Result:
        result = self.run(args)
        if result.ok:
            return result
        shown = " ".join(args[:3] if args[0] == "systemctl" else args[:2])
        if result.returncode == MISSING:
            raise AifError(f"{args[0]} isn't on PATH", "run aif doctor, which checks the tools")
        said = _last_line(result.stderr or result.stdout)
        raise AifError(f"{shown} failed" + (f": {said}" if said else ""), "run aif apply again")


# the provider


class BrainProvider:
    name = NAME
    needs: tuple[str, ...] = ("host", "omnigent")

    def __init__(self, *, timeout: float = TIMEOUT, poll: float = POLL) -> None:
        self.timeout = timeout
        self.poll = poll

    def plan(self, ctx: Context) -> list[Change]:
        live = BrainLive(ctx)
        _check_port(ctx, live)
        resource = Resource(NAME, SERVICE, ctx.paths.brain_unit_name)
        later = Change(Resource(NAME, "budget", "limits.budget"), "later", later="M4")
        look = live.look(live.wanted_venv())
        if not look.made:
            detail = f"{ctx.spec.brain.listen}; {SPEC_PART}; {live.unit_part}"
            return [Change(resource, "create", detail), later]
        running = look.loaded and look.running
        if not look.todo:
            if running:
                return [Change(resource, "no-op"), later]
            return [Change(resource, "update", STARTS), later]
        detail = ", ".join(look.todo)
        if not running:
            detail += f"; {STARTS}"
        elif set(look.todo) - {SPEC_PART}:
            detail += f"; {RESTARTS}"
        else:
            detail += f"; {RELOADS}"
        return [Change(resource, "update", detail), later]

    def apply(self, ctx: Context, change: Change) -> None:
        if change.resource.kind != SERVICE or change.action not in ("create", "update"):
            raise ValueError(f"brain can't {change.action} {change.resource}")
        live = BrainLive(ctx)
        _check_port(ctx, live)
        paths = ctx.paths
        venv = live.venv()
        look = live.look(venv)
        private_dir(paths.state)
        if SPEC_PART in look.todo:
            _write_spec(ctx)
        unit_changed = live.unit_part in look.todo
        if unit_changed:
            paths.brain_unit.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(paths.brain_unit, unit_text(ctx.spec, paths))
        restart = bool({VENV_PART, LISTEN_PART} & set(look.todo))
        started = self._start(ctx, live, look, unit_changed=unit_changed, restart=restart)
        if not started and SPEC_PART in look.todo:
            self._reload(ctx)
        ctx.state.put(
            NAME, SERVICE, paths.brain_unit_name, {"venv": venv, "listen": ctx.spec.brain.listen}
        )
        self._wait_healthy(ctx)

    def _start(
        self, ctx: Context, live: BrainLive, look: Look, *, unit_changed: bool, restart: bool
    ) -> bool:
        """Start the Brain, or restart it. Returns whether it did."""
        paths = ctx.paths
        label = paths.brain_unit_name
        if paths.platform == "darwin":
            target = fh.launchd_target(paths, label)
            loaded = look.loaded
            if loaded and unit_changed:
                live.run(["launchctl", "bootout", target])
                self._wait_unloaded(ctx, live)
                loaded = False
            if not loaded:
                live.must(["launchctl", "bootstrap", fh.launchd_domain(), str(paths.brain_unit)])
            elif restart or not look.running:
                live.must(["launchctl", "kickstart", "-k", target])
            else:
                return False
            return True
        if unit_changed:
            live.must(["systemctl", "--user", "daemon-reload"])
        if not look.loaded:
            live.must(fh.systemctl(paths, "enable", label=label))
        if restart or unit_changed or not look.running:
            live.must(fh.systemctl(paths, "restart", label=label))
            return True
        return False

    def _wait_unloaded(self, ctx: Context, live: BrainLive) -> None:
        for _ in range(_tries(self.timeout, self.poll)):
            if not live.status().loaded:
                return
            ctx.clients.sleep(self.poll)
        raise AifError(
            f"launchd didn't stop {ctx.paths.brain_unit_name} within {self.timeout:g} seconds",
            "run aif apply again",
        )

    def _reload(self, ctx: Context) -> None:
        client = ctx.clients.brain(url(ctx.spec))
        try:
            client.reload()
        except HttpError as error:
            raise AifError(
                f"the Brain didn't reload the applied spec: {error}",
                f"see its log, {ctx.paths.brain_log}",
            ) from None
        finally:
            client.close()

    def _wait_healthy(self, ctx: Context) -> None:
        """Wait for `/healthz` to answer 200, as this factory's Brain."""
        client = ctx.clients.brain(url(ctx.spec))
        said = ""
        try:
            for attempt in range(_tries(self.timeout, self.poll)):
                try:
                    code, body = client.health()
                except (HttpError, ValueError) as error:
                    said = str(error)
                else:
                    if body.get("factory") != ctx.spec.factory.name:
                        raise AifError(
                            f"{url(ctx.spec)} answers as {body.get('factory')!r}'s Brain",
                            "set brain.listen to a free port",
                        )
                    if code == 200:
                        return
                    said = "; ".join(str(v) for v in (body.get("failures") or {}).values())
                if attempt < _tries(self.timeout, self.poll) - 1:
                    ctx.clients.sleep(self.poll)
        finally:
            client.close()
        raise AifError(
            f"the Brain didn't answer /healthz with 200 within {self.timeout:g} seconds"
            + (f": {redact(said)}" if said else ""),
            f"see its log, {ctx.paths.brain_log}; then run aif doctor",
        )


def _write_spec(ctx: Context) -> None:
    base = brain_dir(ctx.paths)
    files = applied_files(ctx.spec, ctx.root)
    private_dir(base)
    for path, data in files.items():
        target = base / path
        private_dir(target.parent)
        atomic_write(target, data.decode("utf-8"))
    for found in sorted(base.rglob("*"), reverse=True):
        relative = found.relative_to(base).as_posix()
        if found.is_file() and relative not in files:
            found.unlink()
        elif found.is_dir() and not any(found.iterdir()):
            found.rmdir()


def _check_port(ctx: Context, live: BrainLive) -> None:
    """Stop on a port another factory's registration has, or that something
    else listens on."""
    spec = ctx.spec
    port = spec.brain.port
    for found in registrations(ctx.paths.home, ctx.paths.platform):
        other = isinstance(found, Registration) and found.factory != spec.factory.name
        if other and isinstance(found, Registration) and _port(found.brain) == port:
            raise AifError(
                f"{found.factory}'s Brain has port {port} already ({found.brain})",
                "set brain.listen to another port; aif init gives each factory the "
                "next free one from 6790",
            )
    client = ctx.clients.brain(url(spec))
    try:
        _, body = client.health()
    except (HttpError, ValueError) as error:
        if isinstance(error, HttpError) and error.status is None:
            return
        body = {}
    finally:
        client.close()
    answered = body.get("factory")
    if answered == spec.factory.name or (answered is None and live.status().running):
        return
    raise AifError(
        f"something else listens on {spec.brain.listen}, not {spec.factory.name}'s Brain",
        "stop it, or set brain.listen to another port",
    )


def _port(brain_url: str) -> int | None:
    try:
        return int(brain_url.rsplit(":", 1)[1].split("/", 1)[0])
    except (IndexError, ValueError):
        return None


def retire(ctx: Context) -> list[str]:
    """Stop the Brain and remove its unit and the applied spec (retiring,
    step 7). The store goes with the state directory, with the host's."""
    live = BrainLive(ctx)
    paths = ctx.paths
    done = []
    service = live.status()
    label = paths.brain_unit_name
    if paths.platform == "darwin":
        if service.loaded:
            live.run(["launchctl", "bootout", fh.launchd_target(paths, label)])
            BrainProvider()._wait_unloaded(ctx, live)
    elif service.loaded or service.running:
        live.must(fh.systemctl(paths, "disable", "--now", label=label))
    if paths.brain_unit.exists():
        paths.brain_unit.unlink()
        if paths.platform != "darwin":
            live.must(["systemctl", "--user", "daemon-reload"])
        done.append(f"the Brain's {live.unit_part}, {paths.brain_unit}")
    if fh.remove_path(brain_dir(paths)):
        done.append(str(brain_dir(paths)))
    ctx.state.remove(NAME, SERVICE, label)
    return done


def _tries(timeout: float, poll: float) -> int:
    return max(1, math.ceil(timeout / poll)) if poll > 0 else 1


def _last_line(text: str) -> str:
    lines = text.strip().splitlines()
    return redact(lines[-1]) if lines else ""
