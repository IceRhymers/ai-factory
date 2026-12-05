"""An in-memory GitHub: accounts, repos, labels, rulesets, issues and pins, pull
requests, Apps, their installations and tokens, and the manifest flow's
conversion.

With a `git_root`, each repo is also a bare git repo, at
`<git_root>/<owner>/<name>.git`, that git can push to and clone from; its
branches and files are what the REST API shows. Without one, repos have no
branches."""

import base64
import os
import secrets
import subprocess
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from ai_factory.provision.app import PERMISSIONS

from fakes.server import FakeServer, body_of, link_pages, reply

API = "https://api.github.com"
Json = dict[str, Any]
UPGRADE = "Upgrade to GitHub Pro or make this repository public to enable this feature."
RIGHTS = ("pull", "triage", "push", "maintain", "admin")
"""A repo's roles, weakest first: each has the rights of those before it."""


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
    invited: set[str] = field(default_factory=set)
    """Who is invited to the organisation, and hasn't accepted yet."""
    plan: str = "free"

    def brief(self) -> Json:
        return {"login": self.login, "id": self.id, "type": self.type}


@dataclass
class Repo:
    data: Json
    creator: str = ""
    """Who created it: an admin of it, as on GitHub."""
    collaborators: dict[str, str] = field(default_factory=dict)
    """Login to role, one of `RIGHTS`."""
    labels: dict[str, Json] = field(default_factory=dict)
    rulesets: dict[int, Json] = field(default_factory=dict)
    issues: list[Json] = field(default_factory=list)
    """Issues and pull requests, which share their numbers."""
    pulls: dict[int, Json] = field(default_factory=dict)
    pinned: list[int] = field(default_factory=list)


@dataclass
class App:
    id: int
    slug: str
    owner: str
    key: str
    public_key: str
    client_id: str
    permissions: dict[str, str] = field(default_factory=lambda: dict(PERMISSIONS))
    public: bool = False
    setup_url: str | None = None
    """The manifest's, where the install page sends the browser next."""

    def brief(self) -> Json:
        return {
            "id": self.id,
            "slug": self.slug,
            "name": self.slug,
            "client_id": self.client_id,
            "permissions": dict(self.permissions),
            "html_url": f"https://github.com/apps/{self.slug}",
        }


@dataclass
class Installation:
    id: int
    app_id: int
    account: str
    repos: list[str]
    """Full names, lowercase; for the selection `selected`."""
    selection: str = "selected"
    """`selected`, or `all` of the account's repos."""
    suspended: bool = False
    permissions: dict[str, str] = field(default_factory=dict)
    """What the installation accepted: the App's, when it was installed."""


@dataclass(frozen=True)
class Caller:
    kind: str
    """`user`, `app` or `installation`."""
    login: str = ""
    app_id: int = 0
    installation_id: int = 0


class FakeGitHub(FakeServer):
    def __init__(self, git_root: Path | None = None) -> None:
        super().__init__(API)
        self.git_root = git_root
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
        self.posted: dict[str, Json] = {}
        """The manifest each code's flow posted, if a test's browser posted one."""
        self._nodes: dict[str, tuple[str, int]] = {}
        r = self.route
        r("GET", "/user", self._user)
        r("GET", "/users/(?P<login>[^/]+)", self._account)
        r("GET", "/user/memberships/orgs/(?P<org>[^/]+)", self._membership)
        r("GET", "/orgs/(?P<org>[^/]+)", self._org)
        r("POST", "/orgs/(?P<org>[^/]+)/repos", self._create_repo)
        r("POST", "/user/repos", self._create_repo)
        repo = "/repos/(?P<owner>[^/]+)/(?P<name>[^/]+)"
        r("GET", repo, self._repo)
        r("PATCH", repo, self._update_repo)
        r("DELETE", repo, self._delete_repo)
        r("GET", f"{repo}/branches/(?P<branch>.+)", self._branch)
        r("GET", f"{repo}/contents/(?P<path>.+)", self._contents)
        r("GET", f"{repo}/pulls", self._pulls)
        r("POST", f"{repo}/pulls", self._create_pull)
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
        r("GET", "/apps/(?P<slug>[^/]+)", self._app_by_slug)
        r("POST", "/app-manifests/(?P<code>[^/]+)/conversions", self._convert)

    # seeding

    def add_user(
        self,
        login: str,
        *,
        scopes: tuple[str, ...] = ("gist", "read:org", "repo"),
        fine_grained: bool = False,
        plan: str = "free",
    ) -> str:
        """A user, and a token for them: a classic one with `scopes`, or a
        fine-grained one, whose replies list no scopes."""
        if login.lower() not in self.accounts:
            self.accounts[login.lower()] = Account(login, self.next_id(), "User", plan=plan)
        token = "gho_" + secrets.token_hex(18)
        self.tokens[token] = (login, [] if fine_grained else list(scopes))
        if fine_grained:
            self.fine_grained.add(token)
        return token

    def add_org(
        self,
        login: str,
        *,
        owners: tuple[str, ...] = (),
        members: tuple[str, ...] = (),
        invited: tuple[str, ...] = (),
        plan: str = "team",
    ) -> None:
        roles = {**{m.lower(): "member" for m in members}, **{o.lower(): "admin" for o in owners}}
        self.accounts[login.lower()] = Account(
            login, self.next_id(), "Organization", roles, {i.lower() for i in invited}, plan
        )

    def add_repo(
        self,
        full_name: str,
        *,
        private: bool = True,
        files: Mapping[str, str] | None = None,
        branch: str = "main",
        collaborators: Mapping[str, str] | None = None,
    ) -> Json:
        """A repo; with `files`, and a `git_root`, a first commit of them on `branch`."""
        owner, name = full_name.split("/")
        data = self._new_repo(self.accounts[owner.lower()], name, private, "", "")
        repo = self.repos[full_name.lower()]
        repo.collaborators = {k.lower(): v for k, v in (collaborators or {}).items()}
        if files is not None:
            self.seed(full_name, files, branch)
        return data

    def seed(self, full_name: str, files: Mapping[str, str], branch: str = "main") -> str:
        """Push a commit of `files`, on top of `branch` if it exists, and
        return its sha."""
        bare = self._bare(full_name)
        assert bare is not None, "seeding a repo's files needs a git_root"
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            if self.git(full_name, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"):
                _git(work.parent, "clone", "--quiet", "--branch", branch, str(bare), str(work))
            else:
                _git(work, "init", "--quiet", "--initial-branch", branch)
            for path, text in files.items():
                (work / path).parent.mkdir(parents=True, exist_ok=True)
                (work / path).write_text(text)
            _git(work, "add", "--all")
            _git(work, "commit", "--quiet", "--message", "Seed")
            _git(work, "push", "--quiet", str(bare), f"HEAD:refs/heads/{branch}")
            return _git(work, "rev-parse", "HEAD")

    def add_issue(self, full_name: str, title: str, body: str = "", *, pinned: bool = False) -> int:
        """An open issue, by someone else; returns its number."""
        repo = self.repos[full_name.lower()]
        number = len(repo.issues) + 1
        node_id = f"I_{repo.data['id']}_{number}"
        repo.issues.append(
            {
                "id": self.next_id(),
                "node_id": node_id,
                "number": number,
                "title": title,
                "body": body,
                "state": "open",
                "labels": [],
                "user": {"login": "someone"},
            }
        )
        self._nodes[node_id] = (repo.data["full_name"].lower(), number)
        if pinned:
            repo.pinned.append(number)
        return number

    def git(self, full_name: str, *args: str) -> str:
        """git's output in a repo's bare repo; empty when it fails."""
        bare = self._bare(full_name)
        assert bare is not None, "a repo's git needs a git_root"
        done = subprocess.run(
            ["git", "--git-dir", str(bare), *args],
            capture_output=True,
            text=True,
            env=git_env(),
            check=False,
        )
        return done.stdout if done.returncode == 0 else ""

    def files(self, full_name: str, ref: str = "main") -> list[str]:
        """The paths of the files at `ref`."""
        return self.git(full_name, "ls-tree", "-r", "--name-only", ref).splitlines()

    def read(self, full_name: str, path: str, ref: str = "main") -> str:
        return self.git(full_name, "show", f"{ref}:{path}")

    def _bare(self, full_name: str) -> Path | None:
        repo = self.repos.get(full_name.lower())
        if self.git_root is None or repo is None:
            return None
        return self.git_root / f"{repo.data['full_name']}.git"

    def add_app(self, slug: str, owner: str) -> tuple[int, str]:
        """An App, with its id and private key, and its bot account."""
        key = private_key()
        app = App(self.next_id(), slug, owner, key, _public_key(key), f"Iv1.{secrets.token_hex(8)}")
        self.apps[app.id] = app
        bot = f"{slug}[bot]"
        self.accounts[bot.lower()] = Account(bot, self.next_id(), "Bot")
        return app.id, key

    def install(
        self, app_id: int, account: str, repos: list[str], *, selection: str = "selected"
    ) -> int:
        """Install an App, accepting its permissions."""
        installation = Installation(
            self.next_id(),
            app_id,
            account,
            [r.lower() for r in repos] if selection == "selected" else [],
            selection,
            permissions=dict(self.apps[app_id].permissions),
        )
        self.installations[installation.id] = installation
        return installation.id

    def app_named(self, slug: str) -> App | None:
        return next((a for a in self.apps.values() if a.slug == slug.lower()), None)

    def reach(self, installation: Installation) -> list[str]:
        """The repos an installation reaches, full names lowercase."""
        if installation.selection == "selected":
            return list(installation.repos)
        owner = installation.account.lower()
        return [name for name, repo in self.repos.items() if name.split("/")[0] == owner]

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
        scopes = self.tokens[token][1]
        # GitHub shows your plan only to a token with the user scope.
        data = {**account.brief(), **({"plan": {"name": account.plan}} if "user" in scopes else {})}
        return reply(200, data, {"X-OAuth-Scopes": ", ".join(scopes)})

    def _account(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        account = self.accounts.get(unquote(m["login"]).lower())
        return reply(200, account.brief()) if account else reply(404, {"message": "Not Found"})

    def _org(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        caller = self._caller(request)
        org = self.accounts.get(m["org"].lower())
        if org is None or org.type != "Organization":
            return reply(404, {"message": "Not Found"})
        data = org.brief()
        if caller is not None and org.members.get(caller.login.lower()) == "admin":
            data["plan"] = {"name": org.plan}
        return reply(200, data)

    def _membership(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        caller = self._need(request, "user")
        if isinstance(caller, httpx.Response):
            return caller
        org = self.accounts.get(m["org"].lower())
        login = caller.login.lower()
        if org is not None and login in org.invited:
            return reply(200, {"state": "pending", "role": "member", "organization": org.brief()})
        if org is None or login not in org.members:
            return reply(404, {"message": "Not Found"})
        role = org.members[login]
        return reply(200, {"state": "active", "role": role, "organization": org.brief()})

    # repos

    def _new_repo(
        self, owner: Account, name: str, private: bool, description: str, creator: str
    ) -> Json:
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
            "clone_url": f"https://github.com/{full}.git",
            "ssh_url": f"git@github.com:{full}.git",
        }
        self.repos[full.lower()] = Repo(data, creator.lower())
        bare = self._bare(full)
        if bare is not None:
            bare.parent.mkdir(parents=True, exist_ok=True)
            _git(bare.parent, "init", "--quiet", "--bare", "--initial-branch", "main", bare.name)
        return data

    def _found(self, m: dict[str, str]) -> Repo | None:
        return self.repos.get(f"{m['owner']}/{m['name']}".lower())

    def role(self, repo: Repo, login: str) -> str | None:
        """A user's role on a repo, one of `RIGHTS`; None if they can't see it."""
        login = login.lower()
        owner = self.accounts[repo.data["owner"]["login"].lower()]
        roles = [repo.collaborators.get(login)]
        if login == owner.login.lower() or login == repo.creator:
            roles.append("admin")
        if owner.type == "Organization" and login in owner.members:
            roles.append("admin" if owner.members[login] == "admin" else "pull")
        if not repo.data["private"]:
            roles.append("pull")
        found = [RIGHTS.index(r) for r in roles if r is not None]
        return RIGHTS[max(found)] if found else None

    def _repo_json(self, repo: Repo, caller: Caller | None) -> Json:
        """The repo as the caller sees it: with their `permissions`, and the
        merge settings only to its admins."""
        data = dict(repo.data)
        if caller is None or caller.kind != "user":
            return data
        role = self.role(repo, caller.login)
        rank = RIGHTS.index(role) if role else -1
        data["permissions"] = {right: rank >= i for i, right in enumerate(RIGHTS)}
        if role != "admin":
            for key in [k for k in data if k.startswith("allow_") or k.startswith("delete_")]:
                del data[key]
        return data

    def _writable(
        self, request: httpx.Request, m: dict[str, str], right: str = "push"
    ) -> Repo | httpx.Response:
        """The repo, if the caller has `right` on it."""
        caller = self._caller(request)
        if caller is None:
            return reply(401, {"message": "Bad credentials"})
        repo = self._found(m)
        if repo is None:
            return reply(404, {"message": "Not Found"})
        if caller.kind != "user":
            return repo
        role = self.role(repo, caller.login)
        if role is None:
            return reply(404, {"message": "Not Found"})
        if RIGHTS.index(role) < RIGHTS.index(right):
            return reply(403, {"message": f"Must have {right} rights to Repository."})
        return repo

    def _free_private(self, repo: Repo) -> bool:
        owner = self.accounts[repo.data["owner"]["login"].lower()]
        return bool(repo.data["private"]) and owner.plan == "free"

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
        description = body.get("description", "")
        data = self._new_repo(owner, body["name"], private, description, caller.login)
        return reply(201, self._repo_json(self.repos[data["full_name"].lower()], caller))

    def _repo(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        caller = self._caller(request)
        if caller is None:
            return reply(401, {"message": "Bad credentials"})
        repo = self._found(m)
        if repo is None or (caller.kind == "user" and self.role(repo, caller.login) is None):
            return reply(404, {"message": "Not Found"})
        return reply(200, self._repo_json(repo, caller))

    def _update_repo(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m, "admin")
        if isinstance(repo, httpx.Response):
            return repo
        body = body_of(request)
        branch = body.get("default_branch")
        if branch is not None and self._bare(repo.data["full_name"]) is not None:
            if self._sha(repo, f"refs/heads/{branch}") is None:
                return _invalid("Repository", "invalid", "default_branch doesn't exist")
            self.git(repo.data["full_name"], "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        repo.data.update(body)
        return reply(200, self._repo_json(repo, self._caller(request)))

    def _delete_repo(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m, "admin")
        if isinstance(repo, httpx.Response):
            return repo
        if "delete_repo" not in self.tokens.get(_token(request), ("", []))[1]:
            return reply(403, {"message": "Must have admin rights to Repository."})
        del self.repos[repo.data["full_name"].lower()]
        return reply(204)

    def _visible(self, request: httpx.Request, m: dict[str, str]) -> Repo | httpx.Response:
        """The repo, if the caller can see it."""
        return self._writable(request, m, "pull")

    def _branch(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._visible(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        branch = unquote(m["branch"])
        sha = self._sha(repo, f"refs/heads/{branch}")
        if sha is None:
            return reply(404, {"message": "Branch not found"})
        return reply(200, {"name": branch, "commit": {"sha": sha}, "protected": False})

    def _sha(self, repo: Repo, ref: str) -> str | None:
        if self._bare(repo.data["full_name"]) is None:
            return None
        found = self.git(repo.data["full_name"], "rev-parse", "--verify", "--quiet", ref)
        return found.strip() or None

    def _contents(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._visible(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        path = unquote(m["path"]).strip("/")
        ref = request.url.params.get("ref") or repo.data["default_branch"]
        full = repo.data["full_name"]
        if self._bare(full) is None or self._sha(repo, f"{ref}^{{commit}}") is None:
            return reply(404, {"message": "No commit found for the ref"})
        kind = self.git(full, "cat-file", "-t", f"{ref}:{path}").strip()
        if kind == "tree":
            names = self.git(full, "ls-tree", "--name-only", f"{ref}:{path}").splitlines()
            return reply(200, [{"type": "file", "name": n, "path": f"{path}/{n}"} for n in names])
        if kind != "blob":
            return reply(404, {"message": "Not Found"})
        text = self.git(full, "show", f"{ref}:{path}")
        sha = self.git(full, "rev-parse", f"{ref}:{path}").strip()
        content = base64.b64encode(text.encode()).decode()
        return reply(
            200,
            {
                "type": "file",
                "name": path.rpartition("/")[2],
                "path": path,
                "sha": sha,
                "size": len(text.encode()),
                "encoding": "base64",
                "content": content,
            },
        )

    # pull requests

    def _pulls(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._visible(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        params = request.url.params
        state = params.get("state", "open")
        head = params.get("head")
        found = [
            pull
            for pull in reversed(repo.pulls.values())
            if (state == "all" or pull["state"] == state)
            and (head is None or pull["head"]["label"].lower() == head.lower())
        ]
        items, headers = link_pages(request, found)
        return reply(200, items, headers)

    def _create_pull(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m)
        if isinstance(repo, httpx.Response):
            return repo
        caller = self._caller(request)
        body = body_of(request)
        owner = repo.data["owner"]["login"]
        branch = str(body["head"]).rpartition(":")[2]
        for key, ref in (("head", branch), ("base", body["base"])):
            if self._sha(repo, f"refs/heads/{ref}") is None:
                return _invalid("PullRequest", "invalid", "", field=key)
        label = f"{owner}:{branch}"
        if any(p["state"] == "open" and p["head"]["label"] == label for p in repo.pulls.values()):
            return reply(
                422,
                {
                    "message": "Validation Failed",
                    "errors": [
                        {
                            "resource": "PullRequest",
                            "code": "custom",
                            "message": f"A pull request already exists for {label}.",
                        }
                    ],
                },
            )
        number = len(repo.issues) + 1
        full = repo.data["full_name"]
        login = caller.login if caller and caller.kind == "user" else "app[bot]"
        pull = {
            "id": self.next_id(),
            "number": number,
            "state": "open",
            "title": body["title"],
            "body": body.get("body", ""),
            "head": {"ref": branch, "label": label},
            "base": {"ref": body["base"]},
            "user": {"login": login},
            "merged_at": None,
            "html_url": f"https://github.com/{full}/pull/{number}",
        }
        repo.pulls[number] = pull
        repo.issues.append(
            {
                "id": self.next_id(),
                "node_id": f"PR_{repo.data['id']}_{number}",
                "number": number,
                "title": pull["title"],
                "body": pull["body"],
                "state": "open",
                "labels": [],
                "user": {"login": login},
                "pull_request": {"url": f"{API}/repos/{full}/pulls/{number}"},
            }
        )
        return reply(201, pull)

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

    def _ruleset_repo(
        self, request: httpx.Request, m: dict[str, str], right: str
    ) -> Repo | httpx.Response:
        """The repo, if the caller has `right` on it, and its plan has rulesets."""
        repo = self._writable(request, m, right)
        if isinstance(repo, Repo) and self._free_private(repo):
            return reply(403, {"message": UPGRADE})
        return repo

    def _rulesets(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._ruleset_repo(request, m, "pull")
        if isinstance(repo, httpx.Response):
            return repo
        brief = [
            {k: r[k] for k in ("id", "name", "target", "enforcement", "source_type", "source")}
            for r in repo.rulesets.values()
        ]
        items, headers = link_pages(request, brief)
        return reply(200, items, headers)

    def _create_ruleset(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._ruleset_repo(request, m, "admin")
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
        repo = self._ruleset_repo(request, m, "pull")
        if isinstance(repo, httpx.Response):
            return repo
        ruleset = repo.rulesets.get(int(m["id"]))
        return reply(200, ruleset) if ruleset else reply(404, {"message": "Not Found"})

    def _update_ruleset(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._ruleset_repo(request, m, "admin")
        if isinstance(repo, httpx.Response):
            return repo
        ruleset = repo.rulesets.get(int(m["id"]))
        if ruleset is None:
            return reply(404, {"message": "Not Found"})
        ruleset.update(body_of(request))
        return reply(200, ruleset)

    def _delete_ruleset(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        repo = self._writable(request, m, "admin")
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
            "repository_selection": installation.selection,
            "suspended_at": "2026-01-01T00:00:00Z" if installation.suspended else None,
            "permissions": dict(installation.permissions),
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
        return reply(200, self._app_json(self.apps[caller.app_id]))

    def _app_json(self, app: App) -> Json:
        return {**app.brief(), "owner": self.accounts[app.owner.lower()].brief()}

    def _app_by_slug(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        """A public App to anyone; a private one to its own account, the
        owners of its organisation, and itself. GitHub showed a private App to
        an owner, and gave 404 without a token; what a member sees is unknown,
        so here a member gets 404 too."""
        app = self.app_named(m["slug"])
        caller = self._caller(request)
        if app is None or caller is None:
            return reply(404, {"message": "Not Found"})
        owner = self.accounts[app.owner.lower()]
        login = caller.login.lower()
        visible = (
            app.public
            or (caller.kind == "app" and caller.app_id == app.id)
            or (
                caller.kind == "user"
                and (login == owner.login.lower() or owner.members.get(login) == "admin")
            )
        )
        return reply(200, self._app_json(app)) if visible else reply(404, {"message": "Not Found"})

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
            if installation.app_id == caller.app_id and full in self.reach(installation):
                return reply(200, self._installation_json(installation))
        return reply(404, {"message": "Not Found"})

    def _create_token(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        installation = self._own_installation(request, m)
        if isinstance(installation, httpx.Response):
            return installation
        if installation.suspended:
            return reply(403, {"message": "This installation has been suspended"})
        reach = self.reach(installation)
        names = (body_of(request) or {}).get("repositories") or [r.split("/")[1] for r in reach]
        repos = [f"{installation.account}/{name}".lower() for name in names]
        if any(repo not in reach for repo in repos):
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
                "repository_selection": installation.selection,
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
        posted = self.posted.pop(m["code"], {})
        app_id, key = self.add_app(name.lower(), owner)
        app = self.apps[app_id]
        app.permissions = dict(posted.get("default_permissions", app.permissions))
        app.public = bool(posted.get("public", False))
        app.setup_url = posted.get("setup_url")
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


def git_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """An environment for git with none of your config, and a test identity."""
    return {
        "PATH": os.environ.get("PATH", ""),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "aif test",
        "GIT_AUTHOR_EMAIL": "aif-test@example.com",
        "GIT_COMMITTER_NAME": "aif test",
        "GIT_COMMITTER_EMAIL": "aif-test@example.com",
        "GIT_TERMINAL_PROMPT": "0",
        **(extra or {}),
    }


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, env=git_env(), check=False
    )
    assert done.returncode == 0, f"git {args[0]} failed: {done.stderr}"
    return done.stdout.strip()


def _invalid(resource: str, code: str, message: str, *, field: str = "name") -> httpx.Response:
    error = {"resource": resource, "code": code, "field": field}
    if message:
        error["message"] = message
    return reply(422, {"message": "Validation Failed", "errors": [error]})
