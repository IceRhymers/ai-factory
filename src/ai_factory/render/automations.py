"""Each automation as `automations/<key>.yaml`: what `aif apply` creates as an
Omnigent scheduled task (M1), so its schedule and prompt are reviewed in PRs.

The keys are the scheduled task's, except three that `aif apply` resolves:
`agent` and `project` are names, not ids, and `model` is `model_override`.
The task's host and workspace are the factory host's, which the spec doesn't
hold. Every task is created paused; the file has no state.
"""

from pathlib import Path
from typing import Any

from ai_factory.catalog.load import automation_template
from ai_factory.render.bundle import read_prompt
from ai_factory.render.context import Role, agent_name, project_name, roles
from ai_factory.render.jinja import Helpers, RenderError, render, render_text
from ai_factory.render.tree import with_header, yaml_text
from ai_factory.spec.issues import Loc
from ai_factory.spec.model import FactorySpec
from ai_factory.spec.resolve import ResolvedAutomation, automations, resolve_model

DIRECTORY = "automations"

WORKTREE_KEYS = frozenset({"release"})
"""Automations whose runs each get a fresh worktree of the base branch (spike S7),
as the remote has it: the clone is fetched, but its own branch isn't moved."""


def automation_path(key: str) -> str:
    return f"{DIRECTORY}/{key}.yaml"


def automation_files(spec: FactorySpec, root: Path) -> dict[str, str]:
    """`automations/<key>.yaml` for each automation the factory has. `root` is the
    factory repo, which holds any prompt the spec sets."""
    resolved = roles(spec)
    out = {}
    for automation in automations(spec):
        path = automation_path(automation.key)
        data = automation_data(spec, automation, resolved[automation.role], root)
        out[path] = with_header(path, yaml_text(data))
    return out


def automation_data(
    spec: FactorySpec, automation: ResolvedAutomation, role: Role, root: Path
) -> dict[str, Any]:
    settings = automation.settings
    data: dict[str, Any] = {
        "name": f"{spec.factory.name}:{automation.key}",
        "agent": agent_name(spec, role.name),
        "project": project_name(spec, role.meta.project),
        "rrule": automation.rrule,
        "timezone": spec.factory.timezone,
        "session_mode": "new",
    }
    if automation.key in WORKTREE_KEYS:
        data["base_branch"] = f"origin/{spec.pipeline.base_branch}"
    if settings.max_cost_usd is not None:
        data["max_cost_usd"] = settings.max_cost_usd
    if settings.model is not None:
        data["model"] = resolve_model(spec, settings.model)
    data["prompt"] = prompt(spec, automation, role, root)
    return data


def prompt(spec: FactorySpec, automation: ResolvedAutomation, role: Role, root: Path) -> str:
    """The catalog's prompt for the automation, or the file the spec names instead.
    Either is rendered like the role's prompt, so it can use `tool()`."""
    context = Helpers(spec, role.meta, role.harness).context(automation=automation.key)
    path = automation.settings.prompt
    if path is None:
        text = render(automation_template(automation.key), context)
    else:
        loc: Loc = ("automations", automation.key, "prompt")
        text = render_text(read_prompt(root, path, loc), path, context, loc)
        if not text.strip():
            raise RenderError(f"{path} is empty", loc)
    return text.strip("\n") + "\n"
