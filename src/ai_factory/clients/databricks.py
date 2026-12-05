"""The Databricks calls aif makes: SCIM, rule sets, OAuth secrets and the AI
Gateway's model list.

Your own token comes from your Databricks CLI profile for the factory's
workspace: `find_profile` picks the profile by its host, and `profile_token`
reads a personal access token from it, or asks the CLI for a fresh OAuth token.
"""

import configparser
import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from ai_factory.clients import command
from ai_factory.clients.command import MISSING, Runner
from ai_factory.clients.http import (
    SECRETS,
    Client,
    TokenSource,
    json_object,
    json_objects,
    redact,
)
from ai_factory.errors import AifError

SCIM = "/api/2.0/preview/scim/v2"
RULE_SETS = "/api/2.0/preview/accounts/access-control/rule-sets"
SECRET_LIFETIME = "63072000s"
"""730 days, the most Databricks allows for an OAuth secret."""
CONSUME = "workspace-consume"
MANAGER_ROLE = "roles/servicePrincipal.manager"

Json = dict[str, Any]


def workspace_host(url: str) -> str:
    """A workspace URL as `https://host`, lowercase, with no path, trailing slash
    or default port."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    port = f":{parts.port}" if parts.port and parts.port != 443 else ""
    return f"{parts.scheme.lower()}://{host}{port}"


@dataclass(frozen=True)
class Profile:
    name: str
    host: str
    token: str | None
    """A personal access token, when the profile holds one."""


def config_file(env: Mapping[str, str] | None = None, home: Path | None = None) -> Path:
    """The Databricks CLI's config file: `DATABRICKS_CONFIG_FILE`, else `~/.databrickscfg`."""
    env = os.environ if env is None else env
    if env.get("DATABRICKS_CONFIG_FILE"):
        return Path(env["DATABRICKS_CONFIG_FILE"]).expanduser()
    return (home or Path.home()) / ".databrickscfg"


def new_config() -> configparser.ConfigParser:
    """An empty Databricks config file. It has no section of defaults, so a
    `[DEFAULT]` profile is a profile like any other."""
    return configparser.ConfigParser(default_section="\x00", interpolation=None)


def read_config(path: Path) -> configparser.ConfigParser | None:
    """A Databricks config file's profiles; None when there is no file. One
    that can't be read is an AifError that shows none of its lines, since
    they may hold secrets."""
    parser = new_config()
    try:
        parser.read_string(path.read_text(encoding="utf-8"), source=str(path))
    except FileNotFoundError:
        return None
    except configparser.Error as error:
        first = str(error).splitlines()[0] if str(error) else type(error).__name__
        raise AifError(f"can't read {path}: {redact(first)}", f"fix or remove {path}") from None
    except UnicodeDecodeError:
        raise AifError(f"can't read {path}: it isn't UTF-8", f"fix or remove {path}") from None
    return parser


def find_profile(workspace: str, *, name: str | None = None, path: Path) -> Profile:
    """Your profile for the workspace. With `name`, that profile, which must point
    at the workspace. Without it, the one profile that does; profiles with a
    `client_secret` are a principal's, not yours, and are skipped."""
    want = workspace_host(workspace)
    parser = read_config(path)
    if parser is None:
        raise AifError(
            f"there is no Databricks config file at {path}",
            f"run databricks auth login --host {want}",
        )
    profiles = [
        Profile(section, workspace_host(parser[section]["host"]), parser[section].get("token"))
        for section in parser.sections()
        if parser[section].get("host")
    ]
    if name is not None:
        named = next((p for p in profiles if p.name == name), None)
        if named is None:
            raise AifError(
                f"{path} has no profile {name}", f"run databricks auth login --host {want}"
            )
        if named.host != want:
            raise AifError(
                f"the Databricks profile {name} points at {named.host}, not {want}",
                "pass --databricks-profile with a profile for the factory's workspace",
            )
        return named
    mine = [p for p in profiles if p.host == want and not parser[p.name].get("client_secret")]
    if not mine:
        raise AifError(
            f"no Databricks profile in {path} points at {want}",
            f"run databricks auth login --host {want}",
        )
    if len(mine) > 1:
        names = ", ".join(p.name for p in mine)
        raise AifError(
            f"{len(mine)} Databricks profiles point at {want}: {names}",
            "pass --databricks-profile <name>",
        )
    return mine[0]


def profile_token(profile: Profile, run: Runner | None = None) -> str:
    """A token for your profile: its personal access token, or a fresh one from
    `databricks auth token`."""
    if profile.token:
        return SECRETS.add(profile.token)
    result = (run or command.run)(["databricks", "auth", "token", "--profile", profile.name])
    if result.returncode == MISSING:
        raise AifError(
            "the Databricks CLI isn't installed",
            f"install it, then run databricks auth login --profile {profile.name}",
        )
    if not result.ok:
        said = redact(result.stderr.strip().splitlines()[-1]) if result.stderr.strip() else ""
        raise AifError(
            f"the Databricks CLI gave no token for the profile {profile.name}"
            + (f": {said}" if said else ""),
            f"run databricks auth login --profile {profile.name}",
        )
    try:
        token = json.loads(result.stdout)["access_token"]
    except (ValueError, KeyError, TypeError):
        raise AifError(
            "databricks auth token printed no access_token", "update the Databricks CLI"
        ) from None
    return SECRETS.add(str(token))


class Databricks:
    def __init__(
        self,
        workspace: str,
        token: TokenSource | None,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.workspace = workspace_host(workspace)
        self.http = Client(
            "databricks",
            self.workspace,
            token=token,
            headers={"User-Agent": "ai-factory"},
            transport=transport,
            sleep=sleep,
        )

    # identities

    def me(self) -> Json:
        """Who the token is: a user, or a principal, whose `userName` is its
        application id."""
        return self._send("GET", f"{SCIM}/Me")

    def service_principals(
        self, *, display_name: str | None = None, application_id: str | None = None
    ) -> list[Json]:
        """The workspace's principals with that name or application id."""
        if display_name is not None:
            where = f'displayName eq "{display_name}"'
        elif application_id is not None:
            where = f'applicationId eq "{application_id}"'
        else:
            where = None
        response = self.http.request("GET", f"{SCIM}/ServicePrincipals", params={"filter": where})
        return json_objects(json_object(response).get("Resources", []))

    def service_principal(self, scim_id: str) -> Json | None:
        response = self.http.request("GET", f"{SCIM}/ServicePrincipals/{scim_id}", allow={404})
        return None if response.status_code == 404 else json_object(response)

    def create_service_principal(
        self, display_name: str, *, entitlements: Sequence[str] = (CONSUME,)
    ) -> Json:
        """Needs a workspace admin; the creator becomes its manager."""
        body = {
            "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServicePrincipal"],
            "displayName": display_name,
            "active": True,
            "entitlements": [{"value": value} for value in entitlements],
        }
        return self._send("POST", f"{SCIM}/ServicePrincipals", body)

    def patch_service_principal(
        self, scim_id: str, operations: Sequence[Mapping[str, Any]]
    ) -> None:
        """SCIM PatchOp `Operations`, such as adding an entitlement. Needs an admin."""
        body = {
            "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
            "Operations": list(operations),
        }
        self.http.request("PATCH", f"{SCIM}/ServicePrincipals/{scim_id}", json=body)

    def delete_service_principal(self, scim_id: str) -> None:
        """Removes it from the workspace. Needs an admin."""
        self.http.request("DELETE", f"{SCIM}/ServicePrincipals/{scim_id}")

    # rule sets, by their full name:
    # accounts/<id>/servicePrincipals/<application id>/ruleSets/default

    def rule_set(self, name: str, etag: str = "") -> Json:
        return self._send("GET", RULE_SETS, params={"name": name, "etag": etag})

    def update_rule_set(
        self, name: str, etag: str, grant_rules: Sequence[Mapping[str, Any]]
    ) -> Json:
        """Replace the whole rule set. A stale etag gives 409."""
        body = {
            "name": name,
            "rule_set": {"name": name, "etag": etag, "grant_rules": list(grant_rules)},
        }
        return self._send("PUT", RULE_SETS, body)

    # OAuth secrets, by the principal's numeric SCIM id

    def secrets(self, scim_id: str) -> list[Json]:
        """Its secrets, each with `id`, `status`, `create_time` and `expire_time`."""
        data = self._send("GET", _secrets_path(scim_id))
        return json_objects(data.get("secrets", []))

    def create_secret(self, scim_id: str, lifetime: str = SECRET_LIFETIME) -> Json:
        """A new secret: its value is in this response only, as `secret`."""
        created = self._send("POST", _secrets_path(scim_id), {"lifetime": lifetime})
        if isinstance(created.get("secret"), str):
            SECRETS.add(created["secret"])
        return created

    def delete_secret(self, scim_id: str, secret_id: str) -> None:
        self.http.request("DELETE", f"{_secrets_path(scim_id)}/{secret_id}")

    # the AI Gateway

    def models(self) -> list[Json]:
        """The models the gateway serves, each with `query_name` and `api_types`."""
        return json_objects(self._send("GET", "/ai-gateway/v1/models").get("data", []))

    def _send(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        *,
        params: Mapping[str, Any] | None = None,
    ) -> Json:
        return json_object(self.http.request(method, path, json=body, params=params))


def _secrets_path(scim_id: str) -> str:
    return f"/api/2.0/accounts/servicePrincipals/{scim_id}/credentials/secrets"
