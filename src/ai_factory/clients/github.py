"""The GitHub calls aif makes, over REST (and GraphQL for pins).

Your own token comes from `gh auth token`. The factory's own are made in
tokens.py: the App's JWT for the `/app` calls, and installation tokens for
`installation_repos`. A `GitHub` acts as whichever token it is given.
"""

import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any
from urllib.parse import quote

import httpx

from ai_factory.clients import command
from ai_factory.clients.command import MISSING, Runner
from ai_factory.clients.http import (
    SECRETS,
    Client,
    HttpError,
    TokenSource,
    json_object,
    json_objects,
)
from ai_factory.errors import AifError

API = "https://api.github.com"
API_VERSION = "2022-11-28"
PER_PAGE = 100

Json = dict[str, Any]


def gh_token(run: Runner | None = None) -> str:
    """Your token, from the GitHub CLI's login."""
    result = (run or command.run)(["gh", "auth", "token"])
    if result.returncode == MISSING:
        raise AifError("the GitHub CLI (gh) isn't installed", "install gh, then run gh auth login")
    token = result.stdout.strip()
    if not result.ok or not token:
        raise AifError("gh has no login", "run gh auth login")
    return SECRETS.add(token)


def secondary_rate_limit(response: httpx.Response) -> bool:
    """GitHub's secondary rate limit: a 403 or 429 that asks to wait."""
    if response.status_code not in (403, 429):
        return False
    return "retry-after" in response.headers or "secondary rate limit" in response.text.lower()


class GitHub:
    def __init__(
        self,
        token: TokenSource | None,
        *,
        base_url: str = API,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.http = Client(
            "github",
            base_url,
            token=token,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "ai-factory",
            },
            transport=transport,
            retry_if=secondary_rate_limit,
            sleep=sleep,
        )

    # you

    def user(self) -> Json:
        """The login the token is for."""
        return self._send("GET", "/user")

    def scopes(self) -> list[str] | None:
        """A classic token's OAuth scopes; None for a token that has none (an App's,
        or a fine-grained one)."""
        response = self.http.request("GET", "/user")
        header = response.headers.get("x-oauth-scopes")
        if header is None:
            return None
        return [scope.strip() for scope in header.split(",") if scope.strip()]

    def account(self, login: str) -> Json | None:
        """A user or an organisation (`type` says which)."""
        return self._get(f"/users/{login}")

    def bot(self, slug: str) -> Json | None:
        """An App's bot account, `<slug>[bot]`, whose id its commits' email has."""
        return self._get(f"/users/{_segment(slug + '[bot]')}")

    def membership(self, org: str) -> Json | None:
        """Your membership of an organisation: `role` is `admin` for an owner."""
        return self._get(f"/user/memberships/orgs/{org}")

    def org(self, login: str) -> Json | None:
        """An organisation. Its `plan` is shown only to its owners."""
        return self._get(f"/orgs/{login}")

    # repos

    def repo(self, full_name: str) -> Json | None:
        return self._get(f"/repos/{full_name}")

    def create_repo(
        self,
        full_name: str,
        *,
        in_org: bool,
        visibility: str = "private",
        description: str = "",
    ) -> Json:
        """An empty repo, owned by an organisation or by you."""
        owner, name = full_name.split("/", 1)
        body: Json = {"name": name, "description": description, "private": visibility != "public"}
        if in_org:
            body["visibility"] = visibility
        return self._send("POST", f"/orgs/{owner}/repos" if in_org else "/user/repos", body)

    def update_repo(self, full_name: str, fields: Mapping[str, Any]) -> Json:
        return self._send("PATCH", f"/repos/{full_name}", fields)

    def delete_repo(self, full_name: str) -> None:
        self.http.request("DELETE", f"/repos/{full_name}")

    def branch(self, repo: str, name: str) -> Json | None:
        """A branch, with its head `commit`; None if there is none, as in an empty repo."""
        return self._get(f"/repos/{repo}/branches/{quote(name, safe='/')}")

    def contents(self, repo: str, path: str, ref: str) -> Json | None:
        """A file at `ref`: its `sha`, `size` and base64 `content`. None if
        there is none, or `path` is a directory."""
        response = self.http.request(
            "GET", f"/repos/{repo}/contents/{quote(path)}", params={"ref": ref}, allow={404}
        )
        if response.status_code == 404:
            return None
        data = response.json()
        return data if isinstance(data, dict) else None

    # pull requests

    def pulls(self, repo: str, *, head: str | None = None, state: str = "open") -> list[Json]:
        """Pull requests; `head` is `owner:branch`."""
        return list(self._pages(f"/repos/{repo}/pulls", {"head": head, "state": state}))

    def create_pull(self, repo: str, *, title: str, head: str, base: str, body: str) -> Json:
        fields = {"title": title, "head": head, "base": base, "body": body}
        return self._send("POST", f"/repos/{repo}/pulls", fields)

    # labels

    def labels(self, repo: str) -> list[Json]:
        return list(self._pages(f"/repos/{repo}/labels"))

    def create_label(self, repo: str, name: str, *, color: str, description: str = "") -> Json:
        body = {"name": name, "color": color, "description": description}
        return self._send("POST", f"/repos/{repo}/labels", body)

    def update_label(
        self,
        repo: str,
        name: str,
        *,
        new_name: str | None = None,
        color: str | None = None,
        description: str | None = None,
    ) -> Json:
        fields = {"new_name": new_name, "color": color, "description": description}
        body = {key: value for key, value in fields.items() if value is not None}
        return self._send("PATCH", f"/repos/{repo}/labels/{_segment(name)}", body)

    def delete_label(self, repo: str, name: str) -> None:
        self.http.request("DELETE", f"/repos/{repo}/labels/{_segment(name)}")

    # rulesets

    def rulesets(self, repo: str) -> list[Json]:
        """The repo's own rulesets, in brief: id, name, target, enforcement."""
        return list(self._pages(f"/repos/{repo}/rulesets", {"includes_parents": "false"}))

    def ruleset(self, repo: str, ruleset_id: int) -> Json | None:
        return self._get(f"/repos/{repo}/rulesets/{ruleset_id}")

    def create_ruleset(self, repo: str, ruleset: Mapping[str, Any]) -> Json:
        return self._send("POST", f"/repos/{repo}/rulesets", ruleset)

    def update_ruleset(self, repo: str, ruleset_id: int, ruleset: Mapping[str, Any]) -> Json:
        return self._send("PUT", f"/repos/{repo}/rulesets/{ruleset_id}", ruleset)

    def delete_ruleset(self, repo: str, ruleset_id: int) -> None:
        self.http.request("DELETE", f"/repos/{repo}/rulesets/{ruleset_id}")

    # issues

    def issues(
        self,
        repo: str,
        *,
        state: str = "open",
        labels: Sequence[str] = (),
        creator: str | None = None,
    ) -> list[Json]:
        """Issues, without the pull requests GitHub lists with them."""
        params = {"state": state, "labels": ",".join(labels) or None, "creator": creator}
        items = self._pages(f"/repos/{repo}/issues", params)
        return [item for item in items if "pull_request" not in item]

    def issue(self, repo: str, number: int) -> Json | None:
        return self._get(f"/repos/{repo}/issues/{number}")

    def create_issue(self, repo: str, *, title: str, body: str, labels: Sequence[str] = ()) -> Json:
        fields = {"title": title, "body": body, "labels": list(labels)}
        return self._send("POST", f"/repos/{repo}/issues", fields)

    def update_issue(self, repo: str, number: int, fields: Mapping[str, Any]) -> Json:
        return self._send("PATCH", f"/repos/{repo}/issues/{number}", fields)

    def pinned_issues(self, repo: str) -> list[Json]:
        """The repo's pinned issues: each one's `number` and node `id`."""
        owner, name = repo.split("/", 1)
        query = (
            "query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) "
            "{ pinnedIssues(first: 10) { nodes { issue { number id } } } } }"
        )
        data = self.graphql(query, {"owner": owner, "name": name})
        nodes = data["repository"]["pinnedIssues"]["nodes"]
        return [node["issue"] for node in json_objects(nodes)]

    def pin_issue(self, node_id: str) -> None:
        mutation = "mutation($id: ID!) { pinIssue(input: {issueId: $id}) { issue { number } } }"
        self.graphql(mutation, {"id": node_id})

    def unpin_issue(self, node_id: str) -> None:
        mutation = "mutation($id: ID!) { unpinIssue(input: {issueId: $id}) { issue { number } } }"
        self.graphql(mutation, {"id": node_id})

    def graphql(self, query: str, variables: Mapping[str, Any]) -> Json:
        response = self.http.request(
            "POST", "/graphql", json={"query": query, "variables": variables}
        )
        body = json_object(response)
        errors = body.get("errors")
        if errors:
            messages = "; ".join(str(e.get("message", e)) for e in json_objects(errors))
            raise HttpError("github", "POST", "/graphql", response.status_code, messages)
        data = body.get("data")
        if not isinstance(data, dict):
            raise HttpError("github", "POST", "/graphql", response.status_code, "no data")
        return data

    # the App, with its JWT

    def app(self) -> Json:
        return self._send("GET", "/app")

    def installations(self) -> list[Json]:
        return list(self._pages("/app/installations"))

    def installation(self, installation_id: int) -> Json | None:
        return self._get(f"/app/installations/{installation_id}")

    def repo_installation(self, repo: str) -> Json | None:
        """The App's installation on a repo, if the repo is in it."""
        return self._get(f"/repos/{repo}/installation")

    def create_installation_token(
        self,
        installation_id: int,
        repositories: Sequence[str] | None,
        permissions: Mapping[str, str] | None = None,
    ) -> Json:
        """A token for the named repos (names without their owner): `token`,
        `expires_at`. A repo outside the installation gives 422. With
        `repositories` None, the token reaches every repo the installation has."""
        body: Json = {}
        if repositories is not None:
            body["repositories"] = list(repositories)
        if permissions is not None:
            body["permissions"] = dict(permissions)
        created = self._send("POST", f"/app/installations/{installation_id}/access_tokens", body)
        SECRETS.add(str(created.get("token", "")))
        return created

    def delete_installation(self, installation_id: int) -> None:
        """Uninstall the App, with its own JWT."""
        self.http.request("DELETE", f"/app/installations/{installation_id}")

    # with an installation token

    def installation_repos(self) -> list[Json]:
        """The repos the token's installation can reach."""
        return list(self._pages("/installation/repositories", key="repositories"))

    # the manifest flow

    def app_by_slug(self, slug: str) -> Json | None:
        """An App by its slug. GitHub shows a private App to its own account,
        an owner of its organisation, and the App itself, and gives 404
        without a token (T4); a member may get 404 too."""
        return self._get(f"/apps/{_segment(slug)}")

    def convert_manifest(self, code: str) -> Json:
        """The App the manifest flow just created: its id, slug, client id and
        secret, webhook secret and private key (`pem`). Takes no token."""
        response = self.http.request("POST", f"/app-manifests/{code}/conversions", auth=False)
        created = json_object(response)
        for key in ("pem", "client_secret", "webhook_secret"):
            if isinstance(created.get(key), str):
                SECRETS.add(created[key])
        return created

    # helpers

    def _get(self, path: str, params: Mapping[str, Any] | None = None) -> Json | None:
        response = self.http.request("GET", path, params=params, allow={404})
        return None if response.status_code == 404 else json_object(response)

    def _send(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Json:
        return json_object(self.http.request(method, path, json=body))

    def _pages(
        self, path: str, params: Mapping[str, Any] | None = None, *, key: str | None = None
    ) -> Iterator[Json]:
        """Every item of a list, following the Link header's next page. `key` names
        the list in a response that wraps it in an object."""
        url: str | None = path
        query: Mapping[str, Any] | None = {**(params or {}), "per_page": PER_PAGE}
        while url is not None:
            response = self.http.request("GET", url, params=query)
            data = response.json()
            if key is None and isinstance(data, dict):
                key = next((k for k, v in data.items() if isinstance(v, list)), None)
            items = data[key] if key is not None and isinstance(data, dict) else data
            yield from json_objects(items)
            url = response.links.get("next", {}).get("url")
            query = None


def _segment(value: str) -> str:
    """A label name, or a bot's login, as one URL path segment."""
    return quote(value, safe="")
