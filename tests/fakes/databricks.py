"""An in-memory Databricks workspace: users, service principals with their
entitlements, rule sets, OAuth secrets and M2M tokens, and the AI Gateway's
model list."""

import base64
import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from fakes.server import FakeServer, body_of, reply

WORKSPACE = "https://example.cloud.databricks.com"
ACCOUNT = "00000000-0000-4000-8000-000000000000"
SCIM = "/api/2.0/preview/scim/v2"
RULE_SETS = "/api/2.0/preview/accounts/access-control/rule-sets"
SECRETS = "/api/2.0/accounts/servicePrincipals/(?P<id>[0-9]+)/credentials/secrets"
MANAGER = "roles/servicePrincipal.manager"
MAX_LIFETIME = 63072000
ENTITLED = {"workspace-consume", "workspace-access"}
"""Either lets a principal use the workspace's APIs."""
MODELS = [
    {"query_name": "system.ai.claude-opus-5-5", "api_types": ["anthropic/v1/messages"]},
    {"query_name": "system.ai.claude-sonnet-4-6", "api_types": ["anthropic/v1/messages"]},
    {"query_name": "system.ai.gpt-6-1", "api_types": ["codex/v1/responses"]},
]

Json = dict[str, Any]


@dataclass
class User:
    id: str
    user_name: str
    admin: bool

    def json(self) -> Json:
        groups = [{"display": "admins"}] if self.admin else []
        return {
            "id": self.id,
            "userName": self.user_name,
            "groups": [*groups, {"display": "users"}],
        }


@dataclass
class Principal:
    id: str
    application_id: str
    display_name: str
    entitlements: list[str]
    secrets: dict[str, Json] = field(default_factory=dict)
    values: dict[str, str] = field(default_factory=dict)
    """Each secret's value, by its id."""

    def json(self) -> Json:
        return {
            "id": self.id,
            "applicationId": self.application_id,
            "displayName": self.display_name,
            "active": True,
            "entitlements": [{"value": value} for value in self.entitlements],
        }

    def me(self) -> Json:
        """SCIM `Me` for the principal: its application id is its `userName`,
        and there is no `applicationId` (T5)."""
        return {
            "id": self.id,
            "userName": self.application_id,
            "displayName": self.display_name,
            "active": True,
            "entitlements": [{"value": value} for value in self.entitlements],
            "groups": [{"display": "users"}],
        }


def rule_set_name(application_id: str) -> str:
    return f"accounts/{ACCOUNT}/servicePrincipals/{application_id}/ruleSets/default"


class FakeDatabricks(FakeServer):
    def __init__(self, workspace: str = WORKSPACE) -> None:
        super().__init__(workspace)
        self.users: dict[str, User] = {}
        self.tokens: dict[str, str] = {}
        """Tokens to a user's userName or a principal's application id."""
        self.principals: dict[str, Principal] = {}
        self.rule_sets: dict[str, Json] = {}
        self.models: list[Json] = [dict(m) for m in MODELS]
        self.refuse_tokens = 0
        """Refuse this many M2M token requests with 400, as for a new principal (S10)."""
        r = self.route
        r("GET", f"{SCIM}/Me", self._me)
        r("GET", f"{SCIM}/ServicePrincipals", self._principals)
        r("POST", f"{SCIM}/ServicePrincipals", self._create)
        r("GET", f"{SCIM}/ServicePrincipals/(?P<id>[0-9]+)", self._principal)
        r("PATCH", f"{SCIM}/ServicePrincipals/(?P<id>[0-9]+)", self._patch)
        r("DELETE", f"{SCIM}/ServicePrincipals/(?P<id>[0-9]+)", self._delete)
        r("GET", RULE_SETS, self._rule_set)
        r("PUT", RULE_SETS, self._put_rule_set)
        r("GET", SECRETS, self._secrets)
        r("POST", SECRETS, self._create_secret)
        r("DELETE", f"{SECRETS}/(?P<secret>[A-Za-z0-9]+)", self._delete_secret)
        r("GET", "/ai-gateway/v1/models", self._models)
        r("POST", "/oidc/v1/token", self._token)

    def not_found(self, request: httpx.Request) -> httpx.Response:
        return reply(404, {"error_code": "ENDPOINT_NOT_FOUND", "message": "No API found"})

    # seeding

    def add_user(self, user_name: str, *, admin: bool = False) -> str:
        """A workspace user, and a token for them."""
        user = User(str(self.next_id()), user_name, admin)
        self.users[user_name] = user
        token = "dapi" + secrets.token_hex(16)
        self.tokens[token] = user_name
        return token

    def add_principal(
        self, display_name: str, *, entitlements: tuple[str, ...] = ("workspace-consume",)
    ) -> Principal:
        principal = Principal(
            str(self.next_id()),
            f"{secrets.token_hex(4)}-0000-4000-8000-{secrets.token_hex(6)}",
            display_name,
            list(entitlements),
        )
        self.principals[principal.id] = principal
        self.rule_sets[rule_set_name(principal.application_id)] = {
            "name": rule_set_name(principal.application_id),
            "etag": secrets.token_hex(6),
            "grant_rules": [],
        }
        return principal

    def manage(self, principal: Principal, user_name: str) -> None:
        rules = self.rule_sets[rule_set_name(principal.application_id)]
        rules["grant_rules"] = [{"role": MANAGER, "principals": [f"users/{user_name}"]}]
        rules["etag"] = secrets.token_hex(6)

    # who

    def _who(self, request: httpx.Request) -> User | Principal | None:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        name = self.tokens.get(token) if scheme == "Bearer" else None
        if name is None:
            return None
        if name in self.users:
            return self.users[name]
        return next((p for p in self.principals.values() if p.application_id == name), None)

    def _user(self, request: httpx.Request) -> User | Principal | httpx.Response:
        """Who calls, or the refusal: a principal with no entitlement to the
        workspace gets a token, but every API refuses it (T0)."""
        who = self._who(request)
        if who is None:
            return reply(
                401,
                {
                    "error_code": "401",
                    "message": "Credential was not sent or was of an unsupported type",
                },
            )
        if isinstance(who, Principal) and not set(who.entitlements) & ENTITLED:
            return reply(
                403,
                {
                    "error_code": "PERMISSION_DENIED",
                    "message": f"{who.application_id} is not entitled to use this workspace",
                },
            )
        return who

    def _admin(self, request: httpx.Request) -> User | httpx.Response:
        who = self._user(request)
        if isinstance(who, httpx.Response):
            return who
        if not isinstance(who, User) or not who.admin:
            return _scim(403, "This API is only accessible by admins")
        return who

    def _manager(self, request: httpx.Request, principal: Principal) -> httpx.Response | None:
        who = self._user(request)
        if isinstance(who, httpx.Response):
            return who
        if isinstance(who, User) and who.admin:
            return None
        rules = self.rule_sets[rule_set_name(principal.application_id)]["grant_rules"]
        name = f"users/{who.user_name}" if isinstance(who, User) else ""
        if any(rule["role"] == MANAGER and name in rule["principals"] for rule in rules):
            return None
        return reply(403, {"error_code": "PERMISSION_DENIED", "message": "not authorized"})

    # SCIM

    def _me(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        who = self._user(request)
        if isinstance(who, httpx.Response):
            return who
        return reply(200, who.me() if isinstance(who, Principal) else who.json())

    def _principals(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        who = self._user(request)
        if isinstance(who, httpx.Response):
            return who
        found = list(self.principals.values())
        where = request.url.params.get("filter")
        if where:
            attribute, _, value = where.partition(" eq ")
            key = {"displayName": "display_name", "applicationId": "application_id"}[attribute]
            found = [p for p in found if getattr(p, key) == value.strip('"')]
        resources = [p.json() for p in found]
        return reply(
            200,
            {"totalResults": len(resources), "Resources": resources}
            if resources
            else {"totalResults": 0},
        )

    def _create(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        admin = self._admin(request)
        if isinstance(admin, httpx.Response):
            return admin
        body = body_of(request)
        if any(p.display_name == body["displayName"] for p in self.principals.values()):
            return _scim(409, "Service principal with the same name already exists")
        principal = self.add_principal(
            body["displayName"],
            entitlements=tuple(e["value"] for e in body.get("entitlements", [])),
        )
        self.manage(principal, admin.user_name)
        return reply(201, principal.json())

    def _principal(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        who = self._user(request)
        if isinstance(who, httpx.Response):
            return who
        principal = self.principals.get(m["id"])
        return reply(200, principal.json()) if principal else _scim(404, "Resource not found")

    def _patch(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        admin = self._admin(request)
        if isinstance(admin, httpx.Response):
            return admin
        principal = self.principals.get(m["id"])
        if principal is None:
            return _scim(404, "Resource not found")
        for op in body_of(request)["Operations"]:
            values = [v["value"] for v in op.get("value", [])]
            if op["op"] == "add" and op["path"] == "entitlements":
                principal.entitlements += [v for v in values if v not in principal.entitlements]
            elif op["op"] == "remove" and op["path"].startswith("entitlements"):
                principal.entitlements = [v for v in principal.entitlements if v not in values]
        return reply(204)

    def _delete(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        admin = self._admin(request)
        if isinstance(admin, httpx.Response):
            return admin
        if self.principals.pop(m["id"], None) is None:
            return _scim(404, "Resource not found")
        return reply(204)

    # rule sets

    def _rule_set(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        who = self._user(request)
        if isinstance(who, httpx.Response):
            return who
        rules = self.rule_sets.get(request.url.params.get("name", ""))
        if rules is None:
            return reply(404, {"error_code": "RESOURCE_DOES_NOT_EXIST", "message": "no rule set"})
        return reply(200, rules)

    def _put_rule_set(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        who = self._user(request)
        if isinstance(who, httpx.Response):
            return who
        body = body_of(request)
        rules = self.rule_sets.get(body["name"])
        if rules is None:
            return reply(404, {"error_code": "RESOURCE_DOES_NOT_EXIST", "message": "no rule set"})
        principal = next(
            p for p in self.principals.values() if rule_set_name(p.application_id) == body["name"]
        )
        refused = self._manager(request, principal)
        if refused is not None:
            return refused
        if body["rule_set"]["etag"] != rules["etag"]:
            return reply(409, {"error_code": "RESOURCE_CONFLICT", "message": "etag mismatch"})
        rules["grant_rules"] = body["rule_set"]["grant_rules"]
        rules["etag"] = secrets.token_hex(6)
        return reply(200, rules)

    # secrets and tokens

    def _secret_target(
        self, request: httpx.Request, m: dict[str, str]
    ) -> Principal | httpx.Response:
        principal = self.principals.get(m["id"])
        if principal is None:
            return reply(404, {"error_code": "RESOURCE_DOES_NOT_EXIST", "message": "no principal"})
        refused = self._manager(request, principal)
        return refused if refused is not None else principal

    def _secrets(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        principal = self._secret_target(request, m)
        if isinstance(principal, httpx.Response):
            return principal
        return reply(200, {"secrets": list(principal.secrets.values())})

    def _create_secret(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        principal = self._secret_target(request, m)
        if isinstance(principal, httpx.Response):
            return principal
        lifetime = int(
            str((body_of(request) or {}).get("lifetime", f"{MAX_LIFETIME}s")).rstrip("s")
        )
        if lifetime > MAX_LIFETIME:
            return reply(
                400, {"error_code": "INVALID_PARAMETER_VALUE", "message": "lifetime too long"}
            )
        now = datetime.now(UTC).replace(microsecond=0)
        secret_id = secrets.token_hex(8)
        value = "dose" + secrets.token_hex(16)
        info = {
            "id": secret_id,
            "status": "ACTIVE",
            "create_time": now.isoformat().replace("+00:00", "Z"),
            "expire_time": (now + timedelta(seconds=lifetime)).isoformat().replace("+00:00", "Z"),
            "secret_hash": secrets.token_hex(4),
        }
        principal.secrets[secret_id] = info
        principal.values[secret_id] = value
        return reply(200, {**info, "secret": value})

    def _delete_secret(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        principal = self._secret_target(request, m)
        if isinstance(principal, httpx.Response):
            return principal
        principal.secrets.pop(m["secret"], None)
        principal.values.pop(m["secret"], None)
        return reply(200, {})

    def _models(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        who = self._user(request)
        if isinstance(who, httpx.Response):
            return who
        return reply(200, {"data": self.models})

    def _token(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        scheme, _space, encoded = request.headers.get("authorization", "").partition(" ")
        client_id, _colon, secret = (
            base64.b64decode(encoded).decode().partition(":") if scheme == "Basic" else ("", "", "")
        )
        principal = next(
            (p for p in self.principals.values() if p.application_id == client_id), None
        )
        if principal is None or secret not in principal.values.values():
            return reply(
                401,
                {"error": "invalid_client", "error_description": "Client authentication failed"},
            )
        if self.refuse_tokens:
            self.refuse_tokens -= 1
            return reply(
                400, {"error": "invalid_request", "error_description": "temporarily unavailable"}
            )
        token = (
            "eyJhbGciOiJSUzI1NiJ9." + secrets.token_urlsafe(24) + "." + secrets.token_urlsafe(16)
        )
        self.tokens[token] = principal.application_id
        return reply(
            200,
            {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": "all-apis",
            },
        )


def _scim(status: int, detail: str) -> httpx.Response:
    return reply(
        status,
        {
            "schemas": ["urn:ietf:params:scim:api:messages:2.0:Error"],
            "detail": detail,
            "status": str(status),
        },
    )
