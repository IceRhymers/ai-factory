"""The monorepo's files from aif: each stack's project, `AGENTS.md`, the PR
template, `ci.yml` and the issue forms.

On `create` they are the monorepo's first commit; on `adopt`, a PR adds the
ones it lacks, but `ci.yml` and `.gitignore`, since the repo has its own.
After that the files are the monorepo's (D6), so they have no header. The
issue forms go to the tracker repo, whichever repo that is.
"""

import re
from dataclasses import dataclass
from typing import Any, Literal

from ai_factory.catalog.load import CATALOG
from ai_factory.render.jinja import Helpers, render
from ai_factory.render.tree import yaml_text
from ai_factory.spec.model import FactorySpec, Stack

FEATURE_FORM = ".github/ISSUE_TEMPLATE/feature.yml"
BUG_FORM = ".github/ISSUE_TEMPLATE/bug.yml"
HUMAN = "source:human"


@dataclass(frozen=True)
class StackInfo:
    directory: str
    """The project's directory under `projects/`."""
    summary: str


STACKS: dict[Stack, StackInfo] = {
    "dab-python": StackInfo(
        "jobs", "Python jobs, built as one wheel, in a Databricks Asset Bundle"
    ),
    "databricks-app-fastapi": StackInfo(
        "app", "A FastAPI app on Databricks Apps, in a Databricks Asset Bundle"
    ),
}

MONOREPO_FILES = {
    "AGENTS.md": "AGENTS.md.j2",
    ".github/pull_request_template.md": "pull_request_template.md.j2",
}
CREATED_FILES = {
    ".github/workflows/ci.yml": "ci.yml.j2",
    ".gitignore": "gitignore.j2",
}
"""Only a created monorepo's: an adopted one has its own."""


Mode = Literal["development", "production"]


@dataclass(frozen=True)
class Target:
    """A bundle target."""

    name: str
    mode: Mode
    default: bool


def targets(spec: FactorySpec) -> list[Target]:
    """The bundles' targets: one per release environment, a test stage in
    development mode, the rest in production. With no environments, `dev`,
    `staging` and `prod`. The first in development mode is the default, or the
    first if none is."""
    found: list[tuple[str, Mode]] = [
        (env.bundle_target, "development" if env.stage == "test" else "production")
        for env in spec.release.environments
    ] or [("dev", "development"), ("staging", "production"), ("prod", "production")]
    modes: dict[str, Mode] = {}
    for name, mode in found:
        modes.setdefault(name, mode)
    development = [name for name, mode in modes.items() if mode == "development"]
    default = development[0] if development else next(iter(modes))
    return [Target(name, mode, name == default) for name, mode in modes.items()]


def projects(spec: FactorySpec) -> list[dict[str, str]]:
    """A created monorepo's projects, one per stack."""
    return [
        {
            "path": f"projects/{STACKS[stack].directory}",
            "stack": stack,
            "summary": STACKS[stack].summary,
        }
        for stack in spec.repos.monorepo.stacks
    ]


def monorepo_files(spec: FactorySpec) -> dict[str, str]:
    """Each file by its path in the monorepo, in path order."""
    created = spec.repos.monorepo.mode == "create"
    context = _context(spec)
    files = {path: render(f"monorepo/{t}", context) for path, t in MONOREPO_FILES.items()}
    if created:
        files.update({path: render(f"monorepo/{t}", context) for path, t in CREATED_FILES.items()})
        for stack in spec.repos.monorepo.stacks:
            files.update(_stack_files(stack, context))
    if _same(spec.tracker.repo, spec.repos.monorepo.name):
        files.update(issue_forms(spec))
    return dict(sorted(files.items()))


def issue_forms(spec: FactorySpec) -> dict[str, str]:
    """The tracker repo's issue forms, which label a person's issue
    `source:human`; none without `intake.issues.enabled`."""
    if not spec.intake.issues.enabled:
        return {}
    sections = spec.intake.prd.sections
    required = "Summary" if "Summary" in sections else (sections[0] if sections else None)
    feature = _form(
        "Feature",
        "Ask for something new. The clarifier works its details out with you.",
        [(name, _SECTIONS.get(name, ""), name == required) for name in sections],
    )
    bug = _form(
        "Bug",
        "Report something that is broken.",
        [
            ("What happened", "What you did, what you saw, and what you expected.", True),
            ("How to reproduce it", "The steps, as exactly as you can.", False),
            ("Context", "Versions, links and logs.", False),
        ],
    )
    return {BUG_FORM: bug, FEATURE_FORM: feature}


_SECTIONS = {
    "Summary": "What you want, and why, in a sentence or two.",
    "Context": "What led to this: links, data, conversations.",
    "Scope": "What it covers.",
    "Out of scope": "What it doesn't, for now.",
    "Acceptance criteria": "How we know it's done.",
    "Test plan": "How to check it works.",
}
"""Descriptions for the default PRD sections."""


def _form(name: str, description: str, fields: list[tuple[str, str, bool]]) -> str:
    body: list[dict[str, Any]] = []
    ids: set[str] = set()
    for label, about, required in fields:
        attributes = {"label": label, **({"description": about} if about else {})}
        field: dict[str, Any] = {
            "type": "textarea",
            "id": _id(label, ids),
            "attributes": attributes,
        }
        if required:
            field["validations"] = {"required": True}
        body.append(field)
    return yaml_text({"name": name, "description": description, "labels": [HUMAN], "body": body})


def _id(label: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "field"
    found, n = base, 1
    while found in taken:
        n += 1
        found = f"{base}-{n}"
    taken.add(found)
    return found


def _context(spec: FactorySpec) -> dict[str, Any]:
    return Helpers(spec).context(projects=projects(spec), targets=targets(spec))


def _stack_files(stack: Stack, context: dict[str, Any]) -> dict[str, str]:
    root = CATALOG / "stacks" / stack
    out = {}
    for template in sorted(root.rglob("*.j2")):
        path = template.relative_to(root).as_posix().removesuffix(".j2")
        name = template.relative_to(CATALOG).as_posix()
        out[f"projects/{STACKS[stack].directory}/{path}"] = render(name, context)
    return out


def _same(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()
