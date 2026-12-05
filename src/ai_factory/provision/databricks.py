"""The Databricks provider: the factory's service principal, its
`workspace-consume` entitlement, and its OAuth secret, in a profile of the
factory's Databricks file (docs/design/m1-plan.md, Resources, row 9).

Creating a principal, or changing its entitlements, needs a workspace admin,
and whoever creates one becomes its manager. Its secrets need a manager or an
admin. So an admin's `apply` does it all, and anyone else's waits for an admin
to create the principal and make them its manager. A secret's value comes
only in the response that creates it, so it goes straight to the profile; a
profile the workspace refuses gets a new secret, and the one it had is
deleted. The principal is found by its name, and the state records its ids.
"""

import io
from collections.abc import Mapping
from configparser import ConfigParser
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Any

from ai_factory.clients.databricks import (
    CONSUME,
    SECRET_LIFETIME,
    Databricks,
    Json,
    new_config,
    read_config,
    workspace_host,
)
from ai_factory.clients.http import SECRETS, HttpError
from ai_factory.clients.tokens import FLAKY, REFUSED
from ai_factory.errors import AifError
from ai_factory.provision.context import Context, Waiting
from ai_factory.provision.model import Change, Resource
from ai_factory.provision.paths import write_private
from ai_factory.spec.model import FactorySpec

NAME = "databricks"
PRINCIPAL = "principal"
SECRET = "secret"
ADMINS = "admins"
"""The workspace's admins group, as SCIM `Me` lists it."""
AUTH_TYPE = "oauth-m2m"
PAGE = "/settings/workspace/identity-and-access/service-principals"
"""Where an admin makes principals and their managers, on the workspace."""
DAYS = int(SECRET_LIFETIME.removesuffix("s")) // 86400
SETTINGS = "__settings__"
"""The section of a Databricks file that holds the CLI's own settings, not a profile."""
ADD_CONSUME = {"op": "add", "path": "entitlements", "value": [{"value": CONSUME}]}


# the profile


@dataclass(frozen=True)
class FactoryProfile:
    """The principal's profile in the factory's Databricks file."""

    name: str
    path: Path
    host: str | None
    client_id: str | None
    client_secret: str | None

    def problem(self, workspace: str) -> str | None:
        """What keeps it from signing in to the workspace, to follow "the
        profile"; None when nothing does."""
        values = (self.host, self.client_id, self.client_secret)
        keys = ("host", "client_id", "client_secret")
        missing = [key for key, value in zip(keys, values, strict=True) if not value]
        if missing:
            return f"has no {_and(missing)}"
        host = workspace_host(self.host or "")
        if host != workspace_host(workspace):
            return f"points at {host}"
        return None


def read_profile(path: Path, name: str) -> FactoryProfile | None:
    """The profile `name` in the Databricks file at `path`; None when there is none."""
    parser = read_config(path)
    if parser is None or not parser.has_section(name):
        return None
    section = parser[name]
    secret = section.get("client_secret") or None
    if secret is not None:
        SECRETS.add(secret)
    host, client_id = section.get("host") or None, section.get("client_id") or None
    return FactoryProfile(name, path, host, client_id, secret)


def write_profile(path: Path, name: str, values: Mapping[str, str]) -> None:
    """Write one profile, keeping the file's others, and its place among them."""
    parser = read_config(path) or new_config()
    parser[name] = dict(values)
    _write(path, parser)


def write_setting(path: Path, key: str, value: str) -> None:
    """Set one of the CLI's own settings, keeping the file's profiles."""
    parser = read_config(path) or new_config()
    if not parser.has_section(SETTINGS):
        parser.add_section(SETTINGS)
    parser[SETTINGS][key] = value
    _write(path, parser)


def remove_profile(path: Path, name: str) -> bool:
    """Remove one profile, and the file once it has none. The CLI's settings,
    and the empty `[DEFAULT]` its logins add, are no profiles. Returns
    whether there was one."""
    parser = read_config(path)
    if parser is None or not parser.remove_section(name):
        return False
    if any(parser.options(section) for section in parser.sections() if section != SETTINGS):
        _write(path, parser)
    else:
        path.unlink()
    return True


def _write(path: Path, parser: ConfigParser) -> None:
    text = io.StringIO()
    parser.write(text)
    write_private(path, text.getvalue(), secret=True)


# what the workspace holds


def entitlements(principal: Json) -> list[str]:
    found = principal.get("entitlements")
    if not isinstance(found, list):
        return []
    return [str(e.get("value")) for e in found if isinstance(e, dict)]


def is_admin(me: Json) -> bool:
    """Whether SCIM `Me` is a workspace admin."""
    groups = me.get("groups")
    return isinstance(groups, list) and any(
        isinstance(group, dict) and group.get("display") == ADMINS for group in groups
    )


def is_principal(me: Json, client_id: str, name: str) -> bool:
    """Whether SCIM `Me` is the principal: its client id, which `Me` gives as
    its `userName`, and its name."""
    return me.get("userName") == client_id and me.get("displayName") == name


def expiry(secret: Mapping[str, Any]) -> datetime | None:
    """A secret's `expire_time`, as Databricks lists it or the state records it."""
    raw = secret.get("expire_time")
    if not isinstance(raw, str):
        return None
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def find_principal(
    client: Databricks, name: str, record: Mapping[str, Any] | None, workspace: str
) -> Json | None:
    """The principal by its name. Of several, the one the state records; with
    none listed, the recorded one, since a new principal may not be listed yet."""
    found = client.service_principals(display_name=name)
    recorded = str((record or {}).get("id") or "")
    if len(found) > 1:
        mine = next((p for p in found if str(p.get("id")) == recorded), None)
        if mine is None:
            raise AifError(
                f"{len(found)} service principals in {workspace} are named {name}",
                "ask a workspace admin to remove all but one, or name another in "
                "identity.databricks.service_principal",
            )
        return mine
    if found:
        return found[0]
    if recorded.isdigit():
        by_id = client.service_principal(recorded)
        if by_id is not None and by_id.get("displayName") == name:
            return by_id
    return None


def create_ask(name: str) -> str:
    return (
        f"ask a workspace admin to create the service principal {name}, with the {CONSUME} "
        "entitlement, and to make you its manager"
    )


def entitle_ask(name: str) -> str:
    return f"ask a workspace admin to give the service principal {name} the {CONSUME} entitlement"


def manager_ask(name: str) -> str:
    return (
        f"ask a workspace admin, or a manager of the service principal {name}, to make you "
        "its manager"
    )


def remove_ask(name: str) -> str:
    return f"ask a workspace admin to remove the service principal {name} from the workspace"


class PrincipalLive:
    """What the workspace and this machine hold for the principal, each read
    once, with your login."""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        identity = ctx.spec.identity.databricks
        self.name = identity.service_principal
        self.profile_name = identity.profile
        self.workspace = workspace_host(identity.workspace)
        self.link = self.workspace + PAGE

    @property
    def client(self) -> Databricks:
        return self.ctx.clients.databricks

    @cached_property
    def admin(self) -> bool:
        return is_admin(self.client.me())

    @cached_property
    def principal(self) -> Json | None:
        return find_principal(self.client, self.name, self.record(PRINCIPAL), self.workspace)

    @cached_property
    def profile(self) -> FactoryProfile | None:
        return read_profile(self.ctx.paths.databricks_file, self.profile_name)

    def record(self, kind: str) -> dict[str, Any] | None:
        return self.ctx.state.get(NAME, kind, self.name)


# the provider


class DatabricksProvider:
    """Plans the principal, then its secret, then what M4 brings."""

    name = NAME
    needs: tuple[str, ...] = ()

    def plan(self, ctx: Context) -> list[Change]:
        live = PrincipalLive(ctx)
        return [_plan_principal(ctx, live), _plan_secret(ctx, live), *_later(ctx.spec)]

    def apply(self, ctx: Context, change: Change) -> None:
        live = PrincipalLive(ctx)
        kind, action = change.resource.kind, change.action
        if kind == PRINCIPAL and action in ("create", "update"):
            _apply_principal(ctx, live)
        elif kind == SECRET and action in ("create", "update"):
            _apply_secret(ctx, live)
        else:
            raise ValueError(f"databricks can't {action} {change.resource}")


# plan


def _plan_principal(ctx: Context, live: PrincipalLive) -> Change:
    resource = Resource(NAME, PRINCIPAL, live.name)
    found = live.principal
    if found is None:
        if live.admin:
            return Change(resource, "create", f"with {CONSUME}")
        return Change(
            resource,
            "waiting",
            "needs a workspace admin (below)",
            request=create_ask(live.name),
            link=live.link,
        )
    _record_principal(ctx, live.name, found)
    if CONSUME not in entitlements(found):
        if live.admin:
            return Change(resource, "update", f"add {CONSUME}")
        return Change(
            resource,
            "waiting",
            f"lacks {CONSUME} (below)",
            request=entitle_ask(live.name),
            link=live.link,
        )
    return Change(resource, "no-op")


def _plan_secret(ctx: Context, live: PrincipalLive) -> Change:
    resource = Resource(NAME, SECRET, live.name)
    new = Change(resource, "create", f"for {DAYS} days, in the profile {live.profile_name}")
    found = live.principal
    if found is None:
        return new
    scim_id = str(found["id"])
    why = _why_new(ctx, live, found)
    if why is None:
        _record_listed(ctx, live, scim_id)
        return Change(resource, "no-op")
    try:
        live.client.secrets(scim_id)
    except HttpError as error:
        if error.status != 403:
            raise
        return Change(
            resource,
            "waiting",
            "needs you to be its manager (below)",
            request=manager_ask(live.name),
            link=live.link,
        )
    if live.profile is None:
        return new
    return Change(resource, "update", f"a new one: {why}")


def _why_new(ctx: Context, live: PrincipalLive, found: Json) -> str | None:
    """Why the profile needs a new secret; None when it signs in as the principal."""
    profile = live.profile
    if profile is None:
        return "there is no profile"
    problem = profile.problem(live.workspace)
    if problem is not None:
        return f"the profile {problem}"
    client_id = profile.client_id or ""
    if client_id != str(found.get("applicationId")):
        return "the profile is another principal's"
    try:
        ctx.clients.m2m(client_id, profile.client_secret or "", retry_on=FLAKY)
    except HttpError as error:
        if error.status not in REFUSED:
            raise
        return "the workspace refuses the profile's secret"
    return None


def _record_listed(ctx: Context, live: PrincipalLive, scim_id: str) -> None:
    """Record the profile's secret, when the state has none for this
    principal and the principal has only the one."""
    record = live.record(SECRET)
    if record is not None and record.get("principal") == scim_id:
        return
    try:
        listed = live.client.secrets(scim_id)
    except HttpError as error:
        if error.status == 403:
            return
        raise
    active = [s for s in listed if s.get("status") == "ACTIVE"]
    if len(active) == 1:
        _record_secret(ctx, live.name, scim_id, active[0])


def _later(spec: FactorySpec) -> list[Change]:
    """What M4 brings: the environments' own principals, the grants, the
    rate limits and the connections."""
    factory = spec.identity.databricks.service_principal
    environments = spec.release.environments
    principals = [e.service_principal for e in environments if e.service_principal != factory]
    grants = [f"{e.name} catalog" for e in environments if e.stage == "test"]
    principal_mode = spec.inference.identity == "principal"
    if principal_mode:
        grants.append("usage view")
    rows = [
        ("principals", list(dict.fromkeys(p for p in principals if p))),
        ("grants", grants),
        ("rate limits", list(spec.inference.models) if principal_mode else []),
        ("connections", list(spec.connections)),
    ]
    return [
        Change(Resource(NAME, kind, ", ".join(names)), "later", later="M4")
        for kind, names in rows
        if names
    ]


# apply


def _apply_principal(ctx: Context, live: PrincipalLive) -> None:
    """Create the principal, with `workspace-consume`, or give the one there
    is the entitlement."""
    found = live.principal
    if found is None:
        try:
            found = live.client.create_service_principal(live.name)
        except HttpError as error:
            if error.status == 403:
                raise Waiting(create_ask(live.name), live.link) from None
            if error.status == 409:
                raise AifError(
                    f"a service principal named {live.name} was made in {live.workspace} "
                    "while aif apply ran",
                    "run aif apply again",
                ) from None
            raise
    _record_principal(ctx, live.name, found)
    if CONSUME in entitlements(found):
        return
    try:
        live.client.patch_service_principal(str(found["id"]), [ADD_CONSUME])
    except HttpError as error:
        if error.status == 403:
            raise Waiting(entitle_ask(live.name), live.link) from None
        raise


def _apply_secret(ctx: Context, live: PrincipalLive) -> None:
    """A new secret, written to the profile. The one the state recorded
    before is deleted, and the new one must mint a token."""
    found = live.principal
    if found is None:
        raise AifError(
            f"there is no service principal {live.name} in {live.workspace}", "run aif apply again"
        )
    scim_id, client_id = str(found["id"]), str(found["applicationId"])
    previous = live.record(SECRET) or {}
    try:
        created = live.client.create_secret(scim_id)
    except HttpError as error:
        if error.status == 403:
            raise Waiting(manager_ask(live.name), live.link) from None
        raise
    value = created.get("secret")
    if not isinstance(value, str) or not value:
        raise AifError(
            f"Databricks made a secret for the service principal {live.name}, but didn't "
            "return its value",
            "run aif apply again",
        )
    _record_secret(ctx, live.name, scim_id, created)
    values = {
        "host": live.workspace,
        "client_id": client_id,
        "client_secret": value,
        "auth_type": AUTH_TYPE,
    }
    write_profile(ctx.paths.databricks_file, live.profile_name, values)
    old = str(previous.get("id") or "")
    replaced = previous.get("principal") == scim_id and old and old != str(created.get("id"))
    if replaced and any(str(s.get("id")) == old for s in live.client.secrets(scim_id)):
        live.client.delete_secret(scim_id, old)
    try:
        ctx.clients.m2m(client_id, value)
    except HttpError as error:
        raise AifError(
            f"the new secret of the service principal {live.name} mints no token: {_said(error)}",
            "run aif apply again",
        ) from None


def _record_principal(ctx: Context, name: str, found: Json) -> None:
    record = {"id": str(found["id"]), "application_id": str(found.get("applicationId", ""))}
    ctx.state.put(NAME, PRINCIPAL, name, record)


def _record_secret(ctx: Context, name: str, scim_id: str, secret: Json) -> None:
    """A secret's id and expiry, never its value."""
    expires = secret.get("expire_time")
    record = {"id": str(secret["id"]), "principal": scim_id, "expire_time": expires}
    ctx.state.put(NAME, SECRET, name, record)


# retire


def retire(ctx: Context) -> list[str]:
    """Deletes the principal's secrets, as its manager, and its profile on
    this machine; then removes it from the workspace, as an admin (retiring,
    step 3). Where the workspace shares its identities with the account, it
    stays there, for an account admin to delete. Returns what it removed.
    Raises Waiting when that needs a manager or an admin."""
    live = PrincipalLive(ctx)
    client = live.client
    done = []
    found = live.principal
    if found is not None:
        scim_id = str(found["id"])
        try:
            listed = client.secrets(scim_id)
        except HttpError as error:
            if error.status == 403:
                raise Waiting(manager_ask(live.name), live.link) from None
            raise
        for secret in listed:
            client.delete_secret(scim_id, str(secret["id"]))
        if listed:
            secrets = "OAuth secret" if len(listed) == 1 else "OAuth secrets"
            done.append(f"{len(listed)} {secrets} of the service principal {live.name}")
    ctx.state.remove(NAME, SECRET, live.name)
    path = ctx.paths.databricks_file
    if remove_profile(path, live.profile_name):
        done.append(f"the profile {live.profile_name} in {path}")
    if found is not None:
        if not live.admin:
            raise Waiting(remove_ask(live.name), live.link)
        try:
            client.delete_service_principal(scim_id)
        except HttpError as error:
            if error.status == 403:
                raise Waiting(remove_ask(live.name), live.link) from None
            raise
        done.append(
            f"the service principal {live.name} from {live.workspace}. Where the workspace "
            "shares its identities with the account, an account admin deletes it there: "
            f"databricks account service-principals delete {scim_id}"
        )
    ctx.state.remove(NAME, PRINCIPAL, live.name)
    return done


# helpers


def _said(error: HttpError) -> str:
    if error.status is None:
        return error.detail
    return f"it returned {error.status}" + (f": {error.detail}" if error.detail else "")


def _and(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]
