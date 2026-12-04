"""An in-memory GitHub: accounts, repos, labels, rulesets, issues and pins, Apps,
their installations and tokens, and the manifest flow's conversion."""

import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from fakes.server import FakeServer, body_of, link_pages, reply

API = "https://api.github.com"
Json = dict[str, Any]


def private_key() -> str:
    """A fresh RSA private key, as PEM."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _public_key(pem: str) -> str:
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    return (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )


@dataclass
class Account:
    login: str
    id: int
    type: str
    members: dict[str, str] = field(default_factory=dict)
    """An organisation's members, login to role: `admin` (an owner) or `member`."""

    def brief(self) -> Json:
        return {"login": self.login, "id": self.id, "type": self.type}


@dataclass
class Repo:
    data: Json
    labels: dict[str, Json] = field(default_factory=dict)
    rulesets: dict[int, Json] = field(default_factory=dict)
    issues: list[Json] = field(default_factory=list)
    pinned: list[int] = field(default_factory=list)


@dataclass
class App:
    id: int
    slug: str
    owner: str
    key: str
    public_key: str
    client_id: str

    def brief(self) -> Json:
        return {"id": self.id, "slug": self.slug, "name": self.slug, "client_id": self.client_id}


@dataclass
class Installation:
    id: int
    app_id: int
    account: str
    repos: list[str]
    """Full names, lowercase."""


@dataclass(frozen=True)
class Caller:
    kind: str
    """`user`, `app` or `installation`."""
    login: str = ""
    app_id: int = 0
    installation_id: int = 0


class FakeGitHub(FakeServer):
    def __init__(self) -> None:
        super().__init__(API)
        self.accounts: dict[str, Account] = {}
        self.tokens: dict[str, tuple[str, list[str]]] = {}
        """User tokens: the login and the token's scopes."""
        self.fine_grained: set[str] = set()
        """User tokens with no scopes GitHub lists."""
        self.repos: dict[str, Repo] = {}
        self.apps: dict[int, App] = {}
        self.installations: dict[int, Installation] = {}
        self.installation_tokens: dict[str, tuple[int, list[str], datetime]] = {}
        self.manifests: dict[str, tuple[str, str]] = {}
        """Codes the manifest flow would return: the owner and the App's name."""
        self._nodes: dict[str, tuple[str, int]] = {}
        r = self.route
        r("GET", "/user", self._user)
        r("GET", "/users/(?P<login>[^/]+)", self._account)
        r("GET", "/user/memberships/orgs/(?P<org>[^/]+)", self._membership)
        r("POST", "/orgs/(?P<org>[^/]+)/repos", self._create_repo)
        r("POST", "/user/repos", self._create_repo)
        repo = "/repos/(?P<owner>[^/]+)/(?P<name>[^/]+)"
        r("GET", repo, self._repo)
        r("PATCH", repo, self._update_repo)
        r("DELETE", repo, self._delete_repo)
        r("GET", f"{repo}/labels", self._labels)
        r("POST", f"{repo}/labels", self._create_label)
        r("PATCH", f"{repo}/labels/(?P<label>[^/]+)", self._update_label)
        r("DELETE", f"{repo}/labels/(?P<label>[^/]+)", self._delete_label)
        r("GET", f"{repo}/rulesets", self._rulesets)
        r("POST", f"{repo}/rulesets", self._create_ruleset)
        r("GET", f"{repo}/rulesets/(?P<id>[0-9]+)", self._ruleset)
        r("PUT", f"{repo}/rulesets/(?P<id>[0-9]+)", self._update_ruleset)
        r("DELETE", f"{repo}/rulesets/(?P<id>[0-9]+)", self._delete_ruleset)
        r("GET", f"{repo}/issues", self._issues)
        r("POST", f"{repo}/issues", self._create_issue)
        r("GET", f"{repo}/issues/(?P<number>[0-9]+)", self._issue)
        r("PATCH", f"{repo}/issues/(?P<number>[0-9]+)", self._update_issue)
        r("GET", f"{repo}/installation", self._repo_installation)
        r("POST", "/graphql", self._graphql)
        r("GET", "/app", self._app)
        r("GET", "/app/installations", self._installations)
        r("GET", "/app/installations/(?P<id>[0-9]+)", self._installation)
        r("DELETE", "/app/installations/(?P<id>[0-9]+)", self._delete_installation)
        r("POST", "/app/installations/(?P<id>[0-9]+)/access_tokens", self._create_token)
        r("GET", "/installation/repositories", self._installation_repos)
        r("POST", "/app-manifests/(?P<code>[^/]+)/conversions", self._convert)

    # seeding

    def add_user(
        self,
        login: str,
        *,
        scopes: tuple[str, ...] = ("gist", "read:org", "repo"),
        fine_grained: bool = False,
    ) -> str:
        """A user, and a token for them: a classic one with `scopes`, or a
        fine-grained one, whose replies list no scopes."""
        if login.lower() not in self.accounts:
            self.accounts[login.lower()] = Account(login, self.next_id(), "User")
        token = "gho_" + secrets.token_hex(18)
        self.tokens[token] = (login, [] if fine_grained else list(scopes))
        if fine_grained:
            self.fine_grained.add(token)
        return token

    def add_org(
        self, login: str, *, owners: tuple[str, ...] = (), members: tuple[str, ...] = ()
    ) -> None:
        roles = {**{m.lower(): "member" for m in members}, **{o.lower(): "admin" for o in owners}}
        self.accounts[login.lower()] = Account(login, self.next_id(), "Organization", roles)

    def add_repo(self, full_name: str, *, private: bool = True) -> Json:
        owner, name = full_name.split("/")
        return self._new_repo(self.accounts[owner.lower()], name, private, "")

    def add_app(self, slug: str, owner: str) -> tuple[int, str]:
        """An App, with its id and private key."""
        key = private_key()
        app = App(self.next_id(), slug, owner, key, _public_key(key), f"Iv1.{secrets.token_hex(8)}")
        self.apps[app.id] = app
        return app.id, key

    def install(self, app_id: int, account: str, repos: list[str]) -> int:
        installation = Installation(self.next_id(), app_id, account, [r.lower() for r in repos])
        self.installations[installation.id] = installation
        return installation.id

    def repo_data(self, full_name: str) -> Json | None:
        repo = self.repos.get(full_name.lower())
        return None if repo is None else repo.data

    # auth

    def _caller(self, request: httpx.Request) -> Caller | None:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() not in ("bearer", "token") or not token:
            return None
        if token in self.tokens:
            return Caller("user", login=self.tokens[token][0])
        if token in self.installation_tokens:
            installation_id, _, expires = self.installation_tokens[token]
            if expires > datetime.now(UTC) and installation_id in self.installations:
                return Caller("installation", installation_id=installation_id)
            return None
        return self._app_caller(token)

    def _app_caller(self, token: str) -> Caller | None:
        try:
            claims = jwt.decode(token, options={"verify_signature": False})
            app = self.apps.get(int(claims["iss"]))
            if app is None:
                return None
            claims = jwt.decode(
                token,
                app.public_key,
                algorithms=["RS256"],
                options={"require": ["iat", "exp", "iss"]},
            )
        except (jwt.PyJWTError, KeyError, ValueError):
            return None
        if claims["exp"] - claims["iat"] > 660 or claims["exp"] > time.time() + 600:
            return None
        return Caller("app", app_id=app.id)

    def _need(self, request: httpx.Request, kind: str) -> Caller | httpx.Response:
        caller = self._caller(request)
        if caller is None:
            return reply(401, {"message": "Bad credentials"})
        if caller.kind != kind:
            message = {
                "app": "A JSON web token could not be decoded",
                "user": "Resource not accessible by integration",
                "installation": "Resource not accessible by integration",
            }[kind]
            return reply(401 if kind == "app" else 403, {"message": message})
        return caller

    # you

    def _user(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        caller = self._caller(request)
        if caller is None or caller.kind != "user":
            return reply(401, {"message": "Bad credentials"})
        account = self.accounts[caller.login.lower()]
        token = _token(request)
        if token in self.fine_grained:
            return reply(200, account.brief())
        return reply(200, account.brief(), {"X-OAuth-Scopes": ", ".join(self.tokens[token][1])})

    def _account(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        account = self.accounts.get(m["login"].lower())
        return reply(200, account.brief()) if account else reply(404, {"message": "Not Found"})

    def _membership(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        caller = self._need(request, "user")
        if isinstance(caller, httpx.Response):
            return caller
        org = self.accounts.get(m["org"].lower())
        if org is None or caller.login.lower() not in org.members:
            return reply(404, {"message": "Not Found"})
        role = org.members[caller.login.lower()]
        return reply(200, {"state": "active", "role": role, "organization": org.brief()})

    # repos

    def _new_repo(self, owner: Account, name: str, private: bool, description: str) -> Json:
        full = f"{owner.login}/{name}"
        repo_id = self.next_id()
        data: Json = {
            "id": repo_id,
            "node_id": f"R_{repo_id}",
            "name": name,
            "full_name": full,
            "owner": owner.brief(),
            "private": private,
            "visibility": "private" if private else "public",
            "description": description,
            "default_branch": "main",
            "archived": False,
            "allow_squash_merge": True,
            "allow_merge_commit": True,
            "allow_rebase_merge": True,
            "delete_branch_on_merge": False,
            "html_url": f"https://github.com/{full}",
        }
        self.repos[full.lower()] = Repo(data)
        return data

    def _found(self, m: dict[str, str]) -> Repo | None:
        return self.repos.get(f"{m['owner']}/{m['name']}".lower())

    def _writable(self, request: httpx.Request, m: dict[str, str]) -> Repo | httpx.Response:
        """The repo, if the caller may change it."""
        caller = self._caller(request)
        if caller is None:
            return reply(401, {"message": "Bad credentials"})
        repo = self._found(m)
        if repo is None:
            return reply(404, {"message": "Not Found"})
        owner = self.accounts[repo.data["owner"]["login"].lower()]
        if caller.kind == "user" and caller.login.lower() not in (
            owner.login.lower(),
            *owner.members,
        ):
            return reply(404, {"message": "Not Found"})
        return repo

    def _create_repo(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        caller = self._need(request, "user")
        if isinstance(caller, httpx.Response):
            return caller
        owner = self.accounts[(m.get("org") or caller.login).lower()]
        if owner.type == "Organization" and caller.login.lower() not in owner.members:
            return reply(403, {"message": "You need admin access to the organization"})
        body = body_of(request)
        if f"{owner.login}/{body['name']}".lower() in self.repos:
            return _invalid("Repository", "custom", "name already exists on this account")
        private = body.get("visibility", "private" if body.get("private") else "public") != "public"
        return reply(201, self._new_repo(owner, body["name"], private, body.get("description", "")))

    def _repo(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        if self._caller(request) is None:
            return reply(401, {"message": "Bad credentials"})
        repo = self._found(m)
        return reply(200, repo.data) if repo else reply(404, {"message": "Not Found"})

    def _update_repo(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        repo.data.update(body_of(request))
        return reply(200, repo.data)

    def _delete_repo(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        if "delete_repo" not in self.tokens.get(_token(request), ("", []))[1]:
            return reply(403, {"message": "Must have admin rights to Repository."})
        del self.repos[repo.data["full_name"].lower()]
        return reply(204)

    # labels

    def _labels(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._found(m)
        if repo is None:
            return reply(404, {"message": "Not Found"})
        items, headers = link_pages(request, list(repo.labels.values()))
        return reply(200, items, headers)

    def _create_label(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        body = body_of(request)
        if body["name"].lower() in repo.labels:
            return _invalid("Label", "already_exists", "")
        label_id = self.next_id()
        label = {
            "id": label_id,
            "node_id": f"LA_{label_id}",
            "name": body["name"],
            "color": body.get("color", "ededed"),
            "description": body.get("description") or None,
            "default": False,
        }
        repo.labels[body["name"].lower()] = label
        return reply(201, label)

    def _update_label(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        label = repo.labels.pop(unquote(m["label"]).lower(), None)
        if label is None:
            return reply(404, {"message": "Not Found"})
        body = body_of(request)
        label["name"] = body.get("new_name", label["name"])
        label.update({k: body[k] for k in ("color", "description") if k in body})
        repo.labels[label["name"].lower()] = label
        return reply(200, label)

    def _delete_label(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        if repo.labels.pop(unquote(m["label"]).lower(), None) is None:
            return reply(404, {"message": "Not Found"})
        return reply(204)

    # rulesets

    def _rulesets(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._found(m)
        if repo is None:
            return reply(404, {"message": "Not Found"})
        brief = [
            {k: r[k] for k in ("id", "name", "target", "enforcement", "source_type", "source")}
            for r in repo.rulesets.values()
        ]
        items, headers = link_pages(request, brief)
        return reply(200, items, headers)

    def _create_ruleset(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        body = body_of(request)
        if any(r["name"] == body["name"] for r in repo.rulesets.values()):
            return _invalid("Ruleset", "already_exists", "Name must be unique")
        ruleset = {
            "target": "branch",
            "enforcement": "active",
            "bypass_actors": [],
            "conditions": {},
            "rules": [],
            **body,
            "id": self.next_id(),
            "source_type": "Repository",
            "source": repo.data["full_name"],
        }
        repo.rulesets[ruleset["id"]] = ruleset
        return reply(201, ruleset)

    def _ruleset(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._found(m)
        ruleset = repo.rulesets.get(int(m["id"])) if repo else None
        return reply(200, ruleset) if ruleset else reply(404, {"message": "Not Found"})

    def _update_ruleset(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        ruleset = repo.rulesets.get(int(m["id"]))
        if ruleset is None:
            return reply(404, {"message": "Not Found"})
        ruleset.update(body_of(request))
        return reply(200, ruleset)

    def _delete_ruleset(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        if repo.rulesets.pop(int(m["id"]), None) is None:
            return reply(404, {"message": "Not Found"})
        return reply(204)

    # issues

    def _issues(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._found(m)
        if repo is None:
            return reply(404, {"message": "Not Found"})
        params = request.url.params
        state = params.get("state", "open")
        wanted = {name for name in params.get("labels", "").split(",") if name}
        creator = params.get("creator")
        found = [
            issue
            for issue in reversed(repo.issues)
            if (state == "all" or issue["state"] == state)
            and wanted <= {label["name"] for label in issue["labels"]}
            and (creator is None or issue["user"]["login"].lower() == creator.lower())
        ]
        items, headers = link_pages(request, found)
        return reply(200, items, headers)

    def _create_issue(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        caller = self._caller(request)
        login = caller.login if caller and caller.kind == "user" else "app[bot]"
        body = body_of(request)
        number = len(repo.issues) + 1
        node_id = f"I_{repo.data['id']}_{number}"
        issue = {
            "id": self.next_id(),
            "node_id": node_id,
            "number": number,
            "title": body["title"],
            "body": body.get("body", ""),
            "state": "open",
            "labels": [{"name": name} for name in body.get("labels", [])],
            "user": {"login": login},
        }
        repo.issues.append(issue)
        self._nodes[node_id] = (repo.data["full_name"].lower(), number)
        return reply(201, issue)

    def _issue(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._found(m)
        number = int(m["number"])
        if repo is None or not 0 < number <= len(repo.issues):
            return reply(404, {"message": "Not Found"})
        return reply(200, repo.issues[number - 1])

    def _update_issue(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        number = int(m["number"])
        if not 0 < number <= len(repo.issues):
            return reply(404, {"message": "Not Found"})
        issue = repo.issues[number - 1]
        body = body_of(request)
        if "labels" in body:
            body["labels"] = [{"name": name} for name in body["labels"]]
        issue.update(body)
        return reply(200, issue)

    def _graphql(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        if self._caller(request) is None:
            return reply(401, {"message": "Bad credentials"})
        body = body_of(request)
        query, variables = body["query"], body.get("variables", {})
        if "pinnedIssues" in query:
            repo = self.repos.get(f"{variables['owner']}/{variables['name']}".lower())
            if repo is None:
                return reply(
                    200, {"data": {"repository": None}, "errors": [{"message": "no repo"}]}
                )
            nodes = [
                {"issue": {"number": n, "id": repo.issues[n - 1]["node_id"]}} for n in repo.pinned
            ]
            return reply(200, {"data": {"repository": {"pinnedIssues": {"nodes": nodes}}}})
        target = self._nodes.get(variables.get("id", ""))
        if target is None:
            return reply(
                200, {"data": None, "errors": [{"message": "Could not resolve to a node"}]}
            )
        repo, number = self.repos[target[0]], target[1]
        if "unpinIssue" in query:
            if number in repo.pinned:
                repo.pinned.remove(number)
            name = "unpinIssue"
        elif "pinIssue" in query:
            if number not in repo.pinned:
                repo.pinned.append(number)
            name = "pinIssue"
        else:
            return reply(200, {"errors": [{"message": "unknown query"}]})
        return reply(200, {"data": {name: {"issue": {"number": number}}}})

    # the App

    def _installation_json(self, installation: Installation) -> Json:
        account = self.accounts[installation.account.lower()]
        return {
            "id": installation.id,
            "app_id": installation.app_id,
            "app_slug": self.apps[installation.app_id].slug,
            "account": account.brief(),
            "target_type": account.type,
            "repository_selection": "selected",
        }

    def _own_installation(
        self, request: httpx.Request, m: dict[str, str]
    ) -> Installation | httpx.Response:
        caller = self._need(request, "app")
        if isinstance(caller, httpx.Response):
            return caller
        installation = self.installations.get(int(m["id"]))
        if installation is None or installation.app_id != caller.app_id:
            return reply(404, {"message": "Not Found"})
        return installation

    def _app(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        caller = self._need(request, "app")
        if isinstance(caller, httpx.Response):
            return caller
        app = self.apps[caller.app_id]
        owner = self.accounts[app.owner.lower()]
        return reply(200, {**app.brief(), "owner": owner.brief()})

    def _installations(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        caller = self._need(request, "app")
        if isinstance(caller, httpx.Response):
            return caller
        mine = [
            self._installation_json(i)
            for i in self.installations.values()
            if i.app_id == caller.app_id
        ]
        items, headers = link_pages(request, mine)
        return reply(200, items, headers)

    def _installation(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        installation = self._own_installation(request, m)
        if isinstance(installation, httpx.Response):
            return installation
        return reply(200, self._installation_json(installation))

    def _delete_installation(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        installation = self._own_installation(request, m)
        if isinstance(installation, httpx.Response):
            return installation
        del self.installations[installation.id]
        return reply(204)

    def _repo_installation(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        caller = self._need(request, "app")
        if isinstance(caller, httpx.Response):
            return caller
        full = f"{m['owner']}/{m['name']}".lower()
        for installation in self.installations.values():
            if installation.app_id == caller.app_id and full in installation.repos:
                return reply(200, self._installation_json(installation))
        return reply(404, {"message": "Not Found"})

    def _create_token(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        installation = self._own_installation(request, m)
        if isinstance(installation, httpx.Response):
            return installation
        names = body_of(request).get("repositories") or [
            r.split("/")[1] for r in installation.repos
        ]
        repos = [f"{installation.account}/{name}".lower() for name in names]
        if any(repo not in installation.repos for repo in repos):
            return reply(
                422,
                {
                    "message": "There is at least one repository that does not exist "
                    "or is not accessible to the parent installation."
                },
            )
        token = "ghs_" + secrets.token_hex(18)
        expires = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=1)
        self.installation_tokens[token] = (installation.id, repos, expires)
        return reply(
            201,
            {
                "token": token,
                "expires_at": expires.isoformat().replace("+00:00", "Z"),
                "repository_selection": "selected",
                "repositories": [self.repos[r].data for r in repos if r in self.repos],
            },
        )

    def _installation_repos(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        caller = self._need(request, "installation")
        if isinstance(caller, httpx.Response):
            return caller
        repos = self.installation_tokens[_token(request)][1]
        found = [self.repos[r].data for r in repos if r in self.repos]
        items, headers = link_pages(request, found)
        return reply(200, {"total_count": len(found), "repositories": items}, headers)

    def _convert(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        if m["code"] not in self.manifests:
            return reply(404, {"message": "Not Found"})
        owner, name = self.manifests.pop(m["code"])
        app_id, key = self.add_app(name, owner)
        app = self.apps[app_id]
        return reply(
            201,
            {
                **app.brief(),
                "owner": self.accounts[owner.lower()].brief(),
                "client_secret": secrets.token_hex(20),
                "webhook_secret": secrets.token_hex(20),
                "pem": key,
            },
        )


def _token(request: httpx.Request) -> str:
    return str(request.headers.get("authorization", "")).partition(" ")[2]


def _invalid(resource: str, code: str, message: str) -> httpx.Response:
    error = {"resource": resource, "code": code, "field": "name"}
    if message:
        error["message"] = message
    return reply(422, {"message": "Validation Failed", "errors": [error]})
