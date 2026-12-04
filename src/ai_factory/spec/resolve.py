"""Questions about a valid spec that the rules and the renderer both ask."""

from dataclasses import dataclass

from ai_factory.runtime.lifecycle import IntakeMode
from ai_factory.spec.issues import Loc
from ai_factory.spec.model import (
    AUTOMATION_ROLES,
    CATALOG_ROLES,
    DEFAULT_RRULES,
    Automation,
    DatabricksSource,
    FactorySpec,
    GitHubSource,
    is_alias,
)

CUSTOM_ROLE_MODEL = "strong"
"""The alias a custom role runs on when it sets no model."""


def intake_modes(spec: FactorySpec) -> list[IntakeMode]:
    """The intake modes that are on. Factory-found work is always on."""
    intake = spec.intake
    modes: list[IntakeMode] = []
    if intake.issues.enabled:
        modes.append("issues")
    if intake.conversation.enabled:
        modes.append("conversation")
    if intake.scout.enabled:
        modes.append("scout")
    if intake.roadmap.enabled:
        modes.append("roadmap")
    if intake.goals:
        modes.append("goals")
    modes.append("factory")
    return modes


INTAKE_MODE_LOCS: dict[IntakeMode, Loc] = {
    "issues": ("intake", "issues", "enabled"),
    "conversation": ("intake", "conversation", "enabled"),
    "scout": ("intake", "scout", "enabled"),
    "roadmap": ("intake", "roadmap", "enabled"),
    "goals": ("intake", "goals"),
    "factory": (),
}


def source_connections(spec: FactorySpec) -> list[str]:
    """The connections the scout's sources read through, in the order the sources
    first name them. `databricks` and `github` sources need none."""
    names: list[str] = []
    for source in spec.intake.scout.sources:
        if isinstance(source, DatabricksSource | GitHubSource):
            continue
        name = source.connection or source.kind
        if name not in names:
            names.append(name)
    return names


def check_roles(spec: FactorySpec, kind: str) -> set[str]:
    """The roles a check of `kind` may run: the reviewer or the tester, and every
    custom role with `wiring: check`."""
    catalog = {"review": "reviewer", "test": "tester"}[kind]
    custom = {name for name, role in spec.roles.custom.items() if role.wiring == "check"}
    return {catalog, *custom}


@dataclass(frozen=True)
class ResolvedAutomation:
    key: str
    role: str
    rrule: str
    settings: Automation
    """What the spec sets for it; all defaults when the spec sets nothing."""


def automations(spec: FactorySpec) -> list[ResolvedAutomation]:
    """The automations the factory has: one per key whose role is enabled."""
    enabled = spec.roles.enabled()
    out = []
    for key, role in AUTOMATION_ROLES.items():
        if role not in enabled:
            continue
        settings = getattr(spec.automations, key) or Automation()
        out.append(ResolvedAutomation(key, role, settings.rrule or DEFAULT_RRULES[key], settings))
    return out


def model_refs(spec: FactorySpec) -> list[tuple[Loc, str]]:
    """Every model the spec names, with its path: roles first, then automations."""
    refs: list[tuple[Loc, str]] = []
    for name in CATALOG_ROLES:
        role = getattr(spec.roles, name)
        if role is not None and role.model is not None:
            refs.append((("roles", name, "model"), role.model))
    for name, custom in spec.roles.custom.items():
        if custom.model is not None:
            refs.append((("roles", "custom", name, "model"), custom.model))
    for key in AUTOMATION_ROLES:
        settings = getattr(spec.automations, key)
        if settings is not None and settings.model is not None:
            refs.append((("automations", key, "model"), settings.model))
    return refs


def resolve_model(spec: FactorySpec, ref: str) -> str | None:
    """The model name `ref` stands for: an alias's model, or `ref` itself. None
    for an alias `inference.models` lacks."""
    if is_alias(ref):
        return spec.inference.models.get(ref)
    return ref
