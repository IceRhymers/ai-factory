"""Spec + catalog → the roles a factory renders, with every default resolved:
each role's metadata, harness, model, limits and the factory-repo file its
prompt gains."""

from dataclasses import dataclass

from ai_factory.catalog.load import PROJECT_NAMES, Project, RoleMeta, catalog_roles, custom_role
from ai_factory.spec.issues import Loc
from ai_factory.spec.model import CatalogRole, CustomRole, FactorySpec, Harness
from ai_factory.spec.resolve import resolve_model


@dataclass(frozen=True)
class Role:
    """A role the spec lists, as the renderer needs it."""

    meta: RoleMeta
    enabled: bool
    harness: Harness
    model: str
    """The model name, its alias resolved."""
    max_concurrent: int
    prompt: str | None
    """A factory-repo file appended to the catalog prompt: a catalog role's overlay,
    or a custom role's prompt."""
    loc: Loc
    """The role's path in the spec."""

    @property
    def name(self) -> str:
        return self.meta.name

    @property
    def custom(self) -> bool:
        return self.loc[:2] == ("roles", "custom")

    @property
    def prompt_loc(self) -> Loc:
        return (*self.loc, "prompt" if self.custom else "overlay")


def roles(spec: FactorySpec) -> dict[str, Role]:
    """Every role the spec lists, enabled or not: catalog roles in catalog order,
    then custom roles in the spec's order. Assumes a valid spec."""
    out = {}
    for name, role in spec.roles.catalog().items():
        out[name] = _role(spec, catalog_roles()[name], role, role.overlay, ("roles", name))
    kinds = {check.role: check.kind for check in spec.pipeline.checks}
    for name, custom in spec.roles.custom.items():
        lanes = ("daily",) if custom.wiring == "daily" else (kinds.get(name, "review"),)
        meta = custom_role(name, custom.description, custom.wiring, lanes)
        out[name] = _role(spec, meta, custom, custom.prompt, ("roles", "custom", name))
    return out


def _role(
    spec: FactorySpec,
    meta: RoleMeta,
    role: CatalogRole | CustomRole,
    prompt: str | None,
    loc: Loc,
) -> Role:
    ref = role.model or meta.defaults.model
    model = resolve_model(spec, ref)
    if model is None:
        raise ValueError(f"{meta.name}'s model `{ref}` isn't in inference.models (rule 5)")
    return Role(
        meta=meta,
        enabled=role.enabled,
        harness=role.harness or spec.inference.harness,
        model=model,
        max_concurrent=role.max_concurrent or meta.defaults.max_concurrent,
        prompt=prompt,
        loc=loc,
    )


def agent_name(spec: FactorySpec, role: str) -> str:
    """The role's Omnigent agent: `<factory>-<role>`."""
    return f"{spec.factory.name}-{role}"


def project_name(spec: FactorySpec, project: Project) -> str:
    """One of the factory's four Omnigent projects: `<prefix> · <phase>`."""
    return f"{spec.omnigent.project_prefix} · {PROJECT_NAMES[project]}"
