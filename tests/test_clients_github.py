"""The GitHub client against the fake: your login, repos with their branches,
files and pull requests, labels, rulesets, issues and pins, the App with its
JWT and installation tokens, and the manifest flow."""

import base64
import time
from dataclasses import dataclass, field
from pathlib import Path

import jwt
import pytest

from ai_factory.clients.command import MISSING, Result
from ai_factory.clients.github import GitHub, gh_token
from ai_factory.clients.http import REDACTED, HttpError, redact
from ai_factory.clients.tokens import app_jwt, installation_token
from ai_factory.errors import AifError

from fakes.github import FakeGitHub

ME = "octo"
ORG = "example-org"


@dataclass
class World:
    fake: FakeGitHub
    token: str
    sleeps: list[float] = field(default_factory=list)

    def client(self, token: str | None = None) -> GitHub:
        value = token or self.token
        return GitHub(lambda: value, transport=self.fake.transport, sleep=self.sleeps.append)


@pytest.fixture
def world() -> World:
    fake = FakeGitHub()
    token = fake.add_user(ME)
    fake.add_org(ORG, owners=(ME,))
    return World(fake, token)


# your token, from gh


def test_gh_token_reads_gh_auth_token() -> None:
    def gh(args: object, **_: object) -> Result:
        assert args == ["gh", "auth", "token"]
        return Result(0, "gho_" + "t" * 36 + "\n", "")

    token = gh_token(gh)
    assert token == "gho_" + "t" * 36
    assert redact(f"x {token}") == f"x {REDACTED}"


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (Result(MISSING, "", "no gh"), "the GitHub CLI (gh) isn't installed"),
        (Result(1, "", "not logged in"), "gh has no login"),
        (Result(0, "\n", ""), "gh has no login"),
    ],
)
def test_gh_token_says_how_to_log_in(result: Result, message: str) -> None:
    with pytest.raises(AifError) as raised:
        gh_token(lambda args, **_: result)
    assert raised.value.message == message
    assert "gh auth login" in (raised.value.fix or "")


def test_tests_never_borrow_your_login() -> None:
    with pytest.raises(AssertionError, match="a test tried to run gh"):
        gh_token()


# you


def test_who_you_are(world: World) -> None:
    gh = world.client()
    assert gh.user()["login"] == ME
    assert gh.scopes() == ["gist", "read:org", "repo"]
    assert gh.account(ORG) is not None
    assert gh.account(ORG)["type"] == "Organization"  # type: ignore[index]
    assert gh.account("nobody") is None
    membership = gh.membership(ORG)
    assert membership is not None
    assert membership["role"] == "admin"
    world.fake.add_org("other-org")
    assert gh.membership("other-org") is None


def test_a_bad_token_is_an_error_without_the_token(world: World) -> None:
    bad = "gho_" + "b" * 36
    with pytest.raises(HttpError) as raised:
        world.client(bad).user()
    assert raised.value.status == 401
    assert bad not in str(raised.value)


# repos


def test_repos(world: World) -> None:
    gh = world.client()
    created = gh.create_repo(f"{ORG}/factory", in_org=True, description="the factory")
    assert created["full_name"] == f"{ORG}/factory"
    assert created["visibility"] == "private"
    assert world.fake.calls("POST") == [f"POST /orgs/{ORG}/repos"]
    mine = gh.create_repo(f"{ME}/mono", in_org=False, visibility="public")
    assert mine["private"] is False
    assert world.fake.calls("POST")[-1] == "POST /user/repos"
    assert gh.repo(f"{ORG}/factory") is not None
    assert gh.repo(f"{ORG}/nothing") is None
    with pytest.raises(HttpError) as raised:
        gh.create_repo(f"{ORG}/factory", in_org=True)
    assert raised.value.status == 422
    assert "name already exists on this account" in raised.value.detail
    assert gh.update_repo(f"{ORG}/factory", {"delete_branch_on_merge": True})[
        "delete_branch_on_merge"
    ]


def test_deleting_a_repo_needs_the_delete_repo_scope(world: World) -> None:
    world.fake.add_repo(f"{ORG}/old")
    with pytest.raises(HttpError) as raised:
        world.client().delete_repo(f"{ORG}/old")
    assert raised.value.status == 403
    world.client(world.fake.add_user(ME, scopes=("repo", "delete_repo"))).delete_repo(f"{ORG}/old")
    assert world.fake.repo_data(f"{ORG}/old") is None


def test_an_orgs_plan_is_shown_to_its_owners(world: World) -> None:
    gh = world.client()
    assert (gh.org(ORG) or {}).get("plan") == {"name": "team"}
    world.fake.add_org("other-org", members=(ME,))
    other = gh.org("other-org")
    assert other is not None and "plan" not in other
    assert gh.org(ME) is None
    assert gh.org("nobody") is None


@pytest.fixture
def git_world(tmp_path: Path) -> World:
    """A fake whose repos have git behind them."""
    fake = FakeGitHub(git_root=tmp_path / "git")
    token = fake.add_user(ME)
    fake.add_org(ORG, owners=(ME,))
    return World(fake, token)


def test_branches_and_contents(git_world: World) -> None:
    repo = f"{ORG}/mono"
    fake = git_world.fake
    fake.add_repo(repo, files={"README.md": "# mono\n", "docs/a b.md": "spaced\n"})
    fake.add_repo(f"{ORG}/empty")
    gh = git_world.client()
    branch = gh.branch(repo, "main")
    assert branch is not None
    assert branch["commit"]["sha"] == fake.git(repo, "rev-parse", "main").strip()
    assert gh.branch(repo, "ai-factory/files") is None
    assert gh.branch(f"{ORG}/empty", "main") is None
    readme = gh.contents(repo, "README.md", "main")
    assert readme is not None and base64.b64decode(readme["content"]) == b"# mono\n"
    assert gh.contents(repo, "docs/a b.md", "main") is not None
    assert gh.contents(repo, "docs", "main") is None
    assert gh.contents(repo, "missing.md", "main") is None
    assert gh.contents(repo, "README.md", "nothing") is None


def test_pull_requests(git_world: World) -> None:
    repo = f"{ORG}/mono"
    fake = git_world.fake
    fake.add_repo(repo, files={"README.md": "# mono\n"})
    fake.seed(repo, {"more.md": "more\n"}, branch="topic")
    gh = git_world.client()
    assert gh.pulls(repo) == []
    pull = gh.create_pull(repo, title="More", head="topic", base="main", body="Adds more.")
    assert (pull["number"], pull["title"], pull["state"]) == (1, "More", "open")
    head = f"{ORG}:topic"
    assert [p["number"] for p in gh.pulls(repo, head=head)] == [1]
    assert gh.pulls(repo, head=f"{ORG}:other") == []
    with pytest.raises(HttpError) as raised:
        gh.create_pull(repo, title="Again", head="topic", base="main", body="")
    assert raised.value.status == 422
    fake.repos[repo].pulls[1]["state"] = "closed"
    assert gh.pulls(repo, head=head) == []
    assert [p["number"] for p in gh.pulls(repo, head=head, state="all")] == [1]


# labels


def test_labels_are_listed_page_by_page(world: World) -> None:
    repo = f"{ORG}/factory"
    world.fake.add_repo(repo)
    gh = world.client()
    for n in range(130):
        gh.create_label(repo, f"label-{n}", color="ededed")
    world.fake.requests.clear()
    labels = gh.labels(repo)
    assert len(labels) == 130
    assert world.fake.calls() == [f"GET /repos/{repo}/labels"] * 2
    assert world.fake.requests[0].url.params["per_page"] == "100"


def test_label_names_are_quoted(world: World) -> None:
    repo = f"{ORG}/factory"
    world.fake.add_repo(repo)
    gh = world.client()
    gh.create_label(repo, "needs: human/review", color="d93f0b", description="a person")
    updated = gh.update_label(repo, "needs: human/review", new_name="needs: you", color="0e8a16")
    assert (updated["name"], updated["color"]) == ("needs: you", "0e8a16")
    assert "/labels/needs%3A%20human%2Freview" in str(world.fake.requests[-1].url)
    gh.delete_label(repo, "needs: you")
    assert gh.labels(repo) == []
    gh.create_label(repo, "x", color="ededed")
    with pytest.raises(HttpError) as raised:
        gh.create_label(repo, "x", color="ededed")
    assert raised.value.status == 422


# rulesets


def test_rulesets(world: World) -> None:
    repo = f"{ORG}/factory"
    world.fake.add_repo(repo)
    gh = world.client()
    created = gh.create_ruleset(repo, {"name": "main", "rules": [{"type": "deletion"}]})
    assert [r["name"] for r in gh.rulesets(repo)] == ["main"]
    assert "rules" not in gh.rulesets(repo)[0]
    assert world.fake.requests[-1].url.params["includes_parents"] == "false"
    full = gh.ruleset(repo, created["id"])
    assert full is not None
    assert full["rules"] == [{"type": "deletion"}]
    gh.update_ruleset(repo, created["id"], {"name": "main", "enforcement": "evaluate"})
    assert gh.ruleset(repo, created["id"])["enforcement"] == "evaluate"  # type: ignore[index]
    gh.delete_ruleset(repo, created["id"])
    assert gh.ruleset(repo, created["id"]) is None


# issues and pins


def test_issues_without_pull_requests(world: World) -> None:
    repo = f"{ORG}/factory"
    world.fake.add_repo(repo)
    gh = world.client()
    first = gh.create_issue(repo, title="Factory", body="status", labels=["factory"])
    gh.create_issue(repo, title="Other", body="")
    world.fake.repos[repo.lower()].issues.append(
        {
            "number": 3,
            "title": "a PR",
            "state": "open",
            "labels": [],
            "user": {"login": ME},
            "pull_request": {},
        }
    )
    assert [i["title"] for i in gh.issues(repo)] == ["Other", "Factory"]
    assert [i["number"] for i in gh.issues(repo, labels=["factory"])] == [first["number"]]
    assert gh.issues(repo, creator="someone-else") == []
    gh.update_issue(repo, first["number"], {"state": "closed"})
    assert [i["title"] for i in gh.issues(repo)] == ["Other"]
    assert len(gh.issues(repo, state="all")) == 2
    assert gh.issue(repo, 99) is None


def test_pins(world: World) -> None:
    repo = f"{ORG}/factory"
    world.fake.add_repo(repo)
    gh = world.client()
    issue = gh.create_issue(repo, title="Factory", body="")
    assert gh.pinned_issues(repo) == []
    gh.pin_issue(issue["node_id"])
    assert gh.pinned_issues(repo) == [{"number": issue["number"], "id": issue["node_id"]}]
    gh.unpin_issue(issue["node_id"])
    assert gh.pinned_issues(repo) == []
    with pytest.raises(HttpError, match="Could not resolve to a node"):
        gh.pin_issue("I_missing")


# the App


@pytest.fixture
def app(world: World) -> tuple[int, str]:
    for name in ("factory", "mono", "elsewhere"):
        world.fake.add_repo(f"{ORG}/{name}")
    return world.fake.add_app("acme-factory", ORG)


def test_the_app_with_its_jwt(world: World, app: tuple[int, str]) -> None:
    app_id, key = app
    gh = GitHub(lambda: app_jwt(app_id, key), transport=world.fake.transport)
    assert gh.app()["slug"] == "acme-factory"
    installation_id = world.fake.install(app_id, ORG, [f"{ORG}/factory", f"{ORG}/mono"])
    assert [i["id"] for i in gh.installations()] == [installation_id]
    assert gh.installation(installation_id) is not None
    found = gh.repo_installation(f"{ORG}/mono")
    assert found is not None
    assert found["id"] == installation_id
    assert gh.repo_installation(f"{ORG}/elsewhere") is None
    gh.delete_installation(installation_id)
    assert gh.installations() == []
    assert key not in redact(key)
    with pytest.raises(HttpError) as raised:
        world.client().app()
    assert raised.value.status == 401


def test_the_jwt(app: tuple[int, str]) -> None:
    app_id, key = app
    claims = jwt.decode(
        app_jwt(app_id, key, now=lambda: 1_000_000), options={"verify_signature": False}
    )
    assert claims == {"iat": 999_940, "exp": 1_000_540, "iss": str(app_id)}


def test_a_jwt_from_a_clock_far_ahead_is_refused(world: World, app: tuple[int, str]) -> None:
    app_id, key = app
    ahead = GitHub(
        lambda: app_jwt(app_id, key, now=lambda: time.time() + 3600),
        transport=world.fake.transport,
    )
    with pytest.raises(HttpError) as raised:
        ahead.app()
    assert raised.value.status == 401


def test_installation_tokens_reach_only_their_repos(world: World, app: tuple[int, str]) -> None:
    app_id, key = app
    installation_id = world.fake.install(app_id, ORG, [f"{ORG}/factory", f"{ORG}/mono"])
    token = installation_token(
        app_id, key, installation_id, [f"{ORG}/factory"], transport=world.fake.transport
    )
    assert token.value.startswith("ghs_")
    assert token.fresh()
    assert redact(token.value) == REDACTED
    repos = world.client(token.value).installation_repos()
    assert [r["full_name"] for r in repos] == [f"{ORG}/factory"]
    with pytest.raises(HttpError) as raised:
        installation_token(
            app_id, key, installation_id, ["elsewhere"], transport=world.fake.transport
        )
    assert raised.value.status == 422


def test_the_manifest_conversion_takes_no_token(world: World) -> None:
    world.fake.manifests["code-1"] = (ORG, "acme-factory")
    created = world.client().convert_manifest("code-1")
    assert created["slug"] == "acme-factory"
    assert "authorization" not in world.fake.requests[-1].headers
    for key in ("pem", "client_secret", "webhook_secret"):
        assert redact(created[key]) == REDACTED
    with pytest.raises(HttpError) as raised:
        world.client().convert_manifest("code-1")
    assert raised.value.status == 404


# GitHub's secondary rate limit


def test_the_secondary_rate_limit_is_waited_out(world: World) -> None:
    world.fake.fail("GET", "/user", status=403, headers={"Retry-After": "5"}, body={"message": "x"})
    world.fake.fail(
        "GET", "/user", status=403, body={"message": "You have exceeded a secondary rate limit"}
    )
    assert world.client().user()["login"] == ME
    assert world.sleeps == [5.0, 2.0]


def test_other_403s_are_not_tried_again(world: World) -> None:
    world.fake.fail("GET", "/user", status=403, body={"message": "Forbidden"})
    with pytest.raises(HttpError):
        world.client().user()
    assert world.sleeps == []


# the App on its repos: the Brain's calls


@pytest.fixture
def as_app(world: World, app: tuple[int, str]) -> GitHub:
    app_id, key = app
    installation_id = world.fake.install(app_id, ORG, [f"{ORG}/factory", f"{ORG}/mono"])
    repos = [f"{ORG}/factory", f"{ORG}/mono"]
    token = installation_token(app_id, key, installation_id, repos, transport=world.fake.transport)
    return world.client(token.value)


def test_open_issues_are_read_oldest_first_and_conditionally(world: World, as_app: GitHub) -> None:
    repo = f"{ORG}/factory"
    for n in range(150):
        world.fake.add_issue(repo, f"item {n}")
    world.fake.add_pull(repo, "aif/item-1", sha="a" * 40)
    first = as_app.open_issues(repo)
    assert [i["number"] for i in first] == list(range(1, 152))
    assert (as_app.cache.fresh, as_app.cache.unchanged) == (2, 0)

    assert as_app.open_issues(repo) == first
    assert (as_app.cache.fresh, as_app.cache.unchanged) == (2, 2)
    assert world.fake.unchanged == 2

    world.fake.add_issue(repo, "a new one")
    assert len(as_app.open_issues(repo)) == 152
    assert (as_app.cache.fresh, as_app.cache.unchanged) == (3, 3)


def test_labels_on_an_issue_and_their_events(world: World, as_app: GitHub) -> None:
    repo = f"{ORG}/factory"
    number = world.fake.add_issue(repo, "item", labels=["bug"], by=ME)
    labels = as_app.add_labels(repo, number, ["factory:ready", "factory:priority"])
    assert [label["name"] for label in labels] == ["bug", "factory:ready", "factory:priority"]
    as_app.remove_label(repo, number, "factory:ready")
    as_app.remove_label(repo, number, "factory:ready")
    world.fake.label(repo, number, "factory:paused", by=ME)
    issue = as_app.issue(repo, number)
    assert issue is not None
    assert [label["name"] for label in issue["labels"]] == [
        "bug",
        "factory:priority",
        "factory:paused",
    ]
    events = as_app.issue_events(repo, number)
    assert [(e["event"], e["label"]["name"], e["actor"]["login"]) for e in events] == [
        ("labeled", "bug", ME),
        ("labeled", "factory:ready", "acme-factory[bot]"),
        ("labeled", "factory:priority", "acme-factory[bot]"),
        ("unlabeled", "factory:ready", "acme-factory[bot]"),
        ("labeled", "factory:paused", ME),
    ]
    assert events[1]["actor"]["type"] == "Bot"
    assert as_app.issue_events(repo, number) == events
    assert as_app.cache.unchanged == 1


def test_comments(world: World, as_app: GitHub) -> None:
    repo = f"{ORG}/factory"
    number = world.fake.add_issue(repo, "item")
    world.fake.comment(repo, number, "/answer a", by=ME)
    posted = as_app.create_comment(repo, number, "Claimed.")
    assert posted["user"]["login"] == "acme-factory[bot]"
    edited = as_app.update_comment(repo, posted["id"], "Claimed, by #2.")
    assert edited["body"] == "Claimed, by #2."
    comments = as_app.comments(repo, number)
    assert [(c["user"]["login"], c["body"]) for c in comments] == [
        (ME, "/answer a"),
        ("acme-factory[bot]", "Claimed, by #2."),
    ]


def test_pulls_checks_and_merges(world: World, as_app: GitHub) -> None:
    factory, mono = f"{ORG}/factory", f"{ORG}/mono"
    item = world.fake.add_issue(mono, "item")
    head = "b" * 40
    number = world.fake.add_pull(mono, "aif/item-1", sha=head, body=f"Closes #{item}")
    world.fake.add_pull(mono, "aif/item-9", sha="c" * 40)
    assert [p["number"] for p in as_app.open_pulls(mono)] == [number, number + 1]
    world.fake.add_check_run(mono, head, "test")
    world.fake.add_check_run(mono, head, "lint", status="in_progress")
    world.fake.add_status(mono, head, "deploy", "pending")
    world.fake.add_status(mono, head, "deploy", "success")
    runs = as_app.check_runs(mono, head)
    assert [(r["name"], r["status"], r["conclusion"]) for r in runs] == [
        ("test", "completed", "success"),
        ("lint", "in_progress", None),
    ]
    assert [(s["context"], s["state"]) for s in as_app.statuses(mono, head)] == [
        ("deploy", "success")
    ]
    assert as_app.check_runs(mono, "d" * 40) == []

    with pytest.raises(HttpError) as raised:
        as_app.merge_pull(mono, number, sha="e" * 40)
    assert raised.value.status == 409
    merged = as_app.merge_pull(mono, number, sha=head)
    assert merged["merged"] is True
    pull = as_app.pull(mono, number)
    assert pull is not None
    assert (pull["state"], pull["merged"], pull["merge_commit_sha"]) == (
        "closed",
        True,
        merged["sha"],
    )
    closed = as_app.issue(mono, item)
    assert closed is not None
    assert closed["state"] == "closed"
    with pytest.raises(HttpError) as raised:
        as_app.merge_pull(mono, number, sha=head)
    assert raised.value.status == 405
    assert as_app.pull(factory, 99) is None


def test_tags_and_releases(world: World, as_app: GitHub) -> None:
    mono = f"{ORG}/mono"
    assert as_app.tag(mono, "v0.1.0") is None
    assert as_app.tags(mono) == []
    as_app.create_tag(mono, "v0.1.0", "f" * 40)
    as_app.create_tag(mono, "v0.2.0", "e" * 40)
    assert as_app.tags(mono) == ["v0.2.0", "v0.1.0"]
    tag = as_app.tag(mono, "v0.1.0")
    assert tag is not None
    assert tag["object"]["sha"] == "f" * 40
    with pytest.raises(HttpError) as raised:
        as_app.create_tag(mono, "v0.1.0", "f" * 40)
    assert raised.value.status == 422
    assert as_app.release(mono, "v0.1.0") is None
    as_app.create_release(mono, "v0.1.0", name="v0.1.0", body="- #1")
    release = as_app.release(mono, "v0.1.0")
    assert release is not None
    assert (release["name"], release["body"]) == ("v0.1.0", "- #1")


def test_the_cache_keeps_the_pages_used_last(world: World, as_app: GitHub) -> None:
    mono = f"{ORG}/mono"
    as_app.cache.limit = 2
    for sha in ("1" * 40, "2" * 40, "3" * 40):
        as_app.check_runs(mono, sha)
    assert len(as_app.cache.pages) == 2
    as_app.check_runs(mono, "1" * 40)
    assert as_app.cache.unchanged == 0
