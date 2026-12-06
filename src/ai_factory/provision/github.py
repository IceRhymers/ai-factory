"""The GitHub provider: the factory repo and the monorepo with their first
commits, the tracker repo's labels, both repos' rulesets, the monorepo's
settings and the control issue (docs/design/m1-plan.md, Resources).

It acts as you, through your `gh` login. A change that needs a right you lack
on a repo waits for one of its admins. Resources are found by name, and
`.aif/state.json` records their ids, so that a repo by the factory's name that
the state doesn't know is a clash, not the factory's own.
"""

import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, Literal

from ai_factory import __version__
from ai_factory.clients.github import GitHub, Json
from ai_factory.clients.http import HttpError
from ai_factory.errors import AifError
from ai_factory.provision import pin
from ai_factory.provision.context import Context, Waiting
from ai_factory.provision.git import Git, remote_url
from ai_factory.provision.model import Action, Change, Resource
from ai_factory.provision.registration import SPEC
from ai_factory.provision.state import Record, State
from ai_factory.render.context import agent_name, roles
from ai_factory.render.files import PIPELINE_SVG
from ai_factory.render.monorepo import issue_forms, monorepo_files
from ai_factory.render.tree import write as write_tree
from ai_factory.runtime.lifecycle import MODIFIERS, STATE_NAMES
from ai_factory.spec.model import FactorySpec
from ai_factory.spec.resolve import automations

NAME = "github"
FACTORY_BRANCH = "main"
FILES_BRANCH = "ai-factory/files"
"""An adopted monorepo's branch for the PR with the factory's files."""
RULESET = "ai-factory"
TAG_RULESET = "ai-factory-tags"
TAG_PATTERN = "v*"
FACTORY_CHECK = "check"
"""check.yml's job: the factory repo's required check."""
GITIGNORE = (".aif/", ".venv/")
UPGRADE = "Upgrade to GitHub Pro"
"""What GitHub says when a private repo's plan has no rulesets."""
MAX_PINNED = 3
"""The most pinned issues GitHub allows a repo."""

FACTORY_COMMIT = "Start the factory repo (aif apply)"
MONOREPO_COMMIT = "Start the monorepo (aif apply)"
FILES_COMMIT = "Add the factory's files (aif apply)"

Role = Literal["factory", "monorepo"]
ROLES: tuple[Role, ...] = ("factory", "monorepo")
Right = Literal["admin", "push"]


# labels


@dataclass(frozen=True)
class Label:
    name: str
    color: str
    description: str


STATE_LABELS: dict[str, tuple[str, str]] = {
    "proposed": ("d4c5f9", "Awaiting triage (agent-sourced, or from an untrusted author)"),
    "clarifying": ("c5def5", "The clarifier and the owner refine the PRD"),
    "ready": ("0e8a16", "PRD complete; waiting for a builder and its dependencies"),
    "building": ("fbca04", "A builder is working in the item's worktree"),
    "in-review": ("1d76db", "Review checks run on the PR head"),
    "changes-requested": ("d93f0b", "A check asked for changes"),
    "ready-for-test": ("0052cc", "All review checks passed on the head"),
    "testing": ("5319e7", "Test checks run on the head"),
    "ready-to-merge": ("2ea44f", "Every check passed on the head, CI green"),
    "integrated": ("6f42c1", "Merged to {base_branch}"),
    "staged": ("006b75", "In a release candidate deployed to staging"),
    "released": ("c2e0c6", "In prod, tagged"),
    "blocked": ("b60205", "Escalated; the previous state is recorded"),
    "priority": ("e99695", "Worked first in every lane, ignoring concurrency caps and cooldowns"),
    "paused": (
        "cfd3d7",
        "No lane picks the item. A session already working on it finishes its step",
    ),
    "halt": ("000000", "Only on the control issue: a remote soft kill"),
}
"""Each state's and modifier's colour and description, from protocol.md."""

SOURCE_LABELS: dict[str, str] = {
    "human": "Opened by a person, from an issue form",
    "conversation": "From a conversation with the intake agent",
    "scout": "Proposed by the scout",
    "roadmap": "From the roadmap, by the product agent",
    "goal": "Proposed by the product agent, for a goal",
    "factory": "Found by the factory itself: a regression, broken CI or a daily role's finding",
}
SOURCE_COLOR = "f9d0c4"
ROLE_COLOR = "bfd4f2"
EPIC = Label(
    "epic", "3e4b9e", "An item with children: a roadmap item, a goal's workstream or a split PRD"
)


def labels(spec: FactorySpec) -> list[Label]:
    """The tracker repo's labels, in order: a state label per state and
    modifier, with `tracker.label_prefix`, then `source:*`, `role:*` for each
    enabled role, and `epic`."""
    prefix = spec.tracker.label_prefix
    out = []
    for name in (*STATE_NAMES, *MODIFIERS):
        color, about = STATE_LABELS[name]
        out.append(Label(prefix + name, color, about.format(base_branch=spec.pipeline.base_branch)))
    out += [Label(f"source:{name}", SOURCE_COLOR, about) for name, about in SOURCE_LABELS.items()]
    enabled = spec.roles.enabled()
    out += [
        Label(f"role:{name}", ROLE_COLOR, f"Claimed by {agent_name(spec, name)}")
        for name in roles(spec)
        if name in enabled
    ]
    out.append(EPIC)
    return out


# rulesets and settings


def rulesets(spec: FactorySpec, role: Role) -> list[Json]:
    """A repo's rulesets, as GitHub takes them. On its base branch: changes
    by PR, with the required checks, and no force-push or deletion. On the
    monorepo's release tags too: no change or deletion. With no bypass list,
    they bind admins too."""
    if role == "factory":
        return [_branch_ruleset(FACTORY_BRANCH, [FACTORY_CHECK])]
    pr = spec.pipeline.pr
    return [_branch_ruleset(spec.pipeline.base_branch, pr.required_ci), _tag_ruleset()]


def _branch_ruleset(branch: str, checks: Iterable[str]) -> Json:
    review = {
        "required_approving_review_count": 0,
        "dismiss_stale_reviews_on_push": False,
        "require_code_owner_review": False,
        "require_last_push_approval": False,
        "required_review_thread_resolution": False,
    }
    rules: list[Json] = [
        {"type": "deletion"},
        {"type": "non_fast_forward"},
        {"type": "pull_request", "parameters": review},
    ]
    contexts = [{"context": check} for check in checks]
    if contexts:
        status = {"strict_required_status_checks_policy": False, "required_status_checks": contexts}
        rules.append({"type": "required_status_checks", "parameters": status})
    return _ruleset(RULESET, "branch", f"refs/heads/{branch}", rules)


def _tag_ruleset() -> Json:
    rules: list[Json] = [{"type": "update"}, {"type": "deletion"}, {"type": "non_fast_forward"}]
    return _ruleset(TAG_RULESET, "tag", f"refs/tags/{TAG_PATTERN}", rules)


def _ruleset(name: str, target: str, ref: str, rules: list[Json]) -> Json:
    return {
        "name": name,
        "target": target,
        "enforcement": "active",
        "bypass_actors": [],
        "conditions": {"ref_name": {"include": [ref], "exclude": []}},
        "rules": rules,
    }


def same_ruleset(want: Json, have: Json) -> bool:
    """Whether a live ruleset is the one wanted. What the wanted one doesn't
    set, GitHub's own additions included, is ignored."""
    if any(have.get(key) != want[key] for key in ("target", "enforcement")):
        return False
    if (have.get("bypass_actors") or []) != want["bypass_actors"]:
        return False
    ref = (have.get("conditions") or {}).get("ref_name") or {}
    wanted = want["conditions"]["ref_name"]
    if any(set(ref.get(key) or []) != set(wanted[key]) for key in ("include", "exclude")):
        return False
    have_rules = {r.get("type"): r.get("parameters") or {} for r in have.get("rules") or []}
    want_rules = {r["type"]: r.get("parameters") or {} for r in want["rules"]}
    if set(have_rules) != set(want_rules):
        return False
    for kind, parameters in want_rules.items():
        got = have_rules[kind]
        for key, value in parameters.items():
            if key == "required_status_checks":
                if _contexts(got.get(key)) != _contexts(value):
                    return False
            elif got.get(key) != value:
                return False
    return True


def _contexts(checks: Any) -> set[str]:
    return {str(c.get("context")) for c in checks or [] if isinstance(c, dict)}


def _pattern(ruleset: Json) -> str:
    ref = str(ruleset["conditions"]["ref_name"]["include"][0])
    return ref.removeprefix("refs/heads/").removeprefix("refs/tags/")


def _ruleset_detail(sets: Iterable[Json]) -> str:
    return ", ".join(f"{r['name']} ({_pattern(r)})" for r in sets)


def settings(spec: FactorySpec) -> dict[str, bool]:
    """The monorepo's settings: `pipeline.pr.merge_method` only, and delete
    branches on merge."""
    method = spec.pipeline.pr.merge_method
    return {
        "allow_squash_merge": method == "squash",
        "allow_merge_commit": method == "merge",
        "allow_rebase_merge": method == "rebase",
        "delete_branch_on_merge": True,
    }


# the control issue


def control_title(spec: FactorySpec) -> str:
    return f"{spec.factory.display_name}: control"


def control_marker(spec: FactorySpec) -> str:
    return f"<!-- ai-factory: control issue for {spec.factory.name} -->"


def called(spec: FactorySpec) -> str:
    """The factory by its display name: `the mini factory`, or `Acme AI Factory`."""
    name = spec.factory.display_name
    return name if name.casefold().endswith("factory") else f"the {name} factory"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def control_body(spec: FactorySpec) -> str:
    stop = spec.tracker.label_prefix + "halt"
    return (
        f"{control_marker(spec)}\n"
        f"This issue is {called(spec)}'s remote switch. "
        "Keep it open and pinned.\n"
        "\n"
        f"**Stop:** label this issue `{stop}`. The Brain's next survey then performs a soft "
        "kill: it pauses the factory's automations and dispatches nothing new, and running "
        "sessions finish their current step.\n"
        "\n"
        "**Resume:** remove the label. That resumes only a kill the label started.\n"
        "\n"
        "`aif apply` keeps this text as it is.\n"
    )


def _normal(text: Any) -> str:
    return str(text or "").replace("\r\n", "\n").strip()


# what GitHub holds


class Live:
    """What GitHub holds for the factory, each read once: you, the repos'
    owner and the two repos."""

    def __init__(self, spec: FactorySpec, github: GitHub) -> None:
        self.spec = spec
        self.github = github
        self._branches: dict[tuple[Role, str], Json | None] = {}

    @classmethod
    def of(cls, ctx: Context) -> "Live":
        return cls(ctx.spec, ctx.clients.github)

    @cached_property
    def user(self) -> Json:
        return self.github.user()

    @property
    def me(self) -> str:
        return str(self.user.get("login", ""))

    @property
    def owner(self) -> str:
        """The repos' owner: both have the same (rule 19)."""
        return self.spec.repos.factory.name.split("/", 1)[0]

    @property
    def mine(self) -> bool:
        """Whether the repos are your own account's."""
        return self.owner.casefold() == self.me.casefold()

    @cached_property
    def account(self) -> Json | None:
        return self.user if self.mine else self.github.account(self.owner)

    @property
    def in_org(self) -> bool:
        return not self.mine and (self.account or {}).get("type") == "Organization"

    @cached_property
    def membership(self) -> Json | None:
        """Your membership of the owner, an organisation."""
        return self.github.membership(self.owner) if self.in_org else None

    @cached_property
    def plan_name(self) -> str | None:
        """The owner's GitHub plan (`free` for GitHub Free), if GitHub shows it to you."""
        plan: Any = None
        if self.mine:
            plan = self.user.get("plan")
        elif self.in_org:
            org = self.github.org(self.owner)
            plan = org.get("plan") if org else None
        name = plan.get("name") if isinstance(plan, dict) else None
        return str(name).lower() if name else None

    @cached_property
    def factory(self) -> Json | None:
        return self.github.repo(self.name("factory"))

    @cached_property
    def monorepo(self) -> Json | None:
        return self.github.repo(self.name("monorepo"))

    def name(self, role: Role) -> str:
        repos = self.spec.repos
        return repos.factory.name if role == "factory" else repos.monorepo.name

    def repo(self, role: Role) -> Json | None:
        return self.factory if role == "factory" else self.monorepo

    def branch(self, role: Role, branch: str) -> Json | None:
        """A branch of one of the repos, with its head `commit`."""
        key = (role, branch)
        if key not in self._branches:
            found = self.repo(role)
            self._branches[key] = (
                None if found is None else self.github.branch(self.name(role), branch)
            )
        return self._branches[key]

    @property
    def tracker_role(self) -> Role:
        """Which repo is the tracker's (rule 12: one of the two)."""
        return "factory" if _same(self.spec.tracker.repo, self.name("factory")) else "monorepo"

    @property
    def needs_creating(self) -> bool:
        """Whether apply creates a repo: the factory repo, or a monorepo to create."""
        created = self.spec.repos.monorepo.mode == "create"
        return self.factory is None or (created and self.monorepo is None)


def names_repo(url: str, repo: str) -> bool:
    """Whether a git remote URL is the GitHub repo `owner/name`."""
    try:
        https = pin.ssh_to_https(url)
    except AifError:
        return False
    return https.casefold() == f"https://github.com/{repo}".casefold()


def cannot_create(live: Live) -> AifError | None:
    """Why you can't create the factory's repos, if you can't."""
    if live.mine:
        return None
    owner, account = live.owner, live.account
    fix = (
        "name repos that you, or an organisation you belong to, will own, in "
        "repos.factory.name and repos.monorepo.name"
    )
    if account is None:
        return AifError(f"there is no GitHub account {owner} to own the factory's repos", fix)
    if account.get("type") != "Organization":
        return AifError(f"{owner} is another user's account, where you can't create repos", fix)
    membership = live.membership
    if membership is not None and membership.get("state") == "pending":
        return AifError(
            f"you ({live.me}) are invited to {owner}, but aren't a member yet",
            f"accept the invitation at https://github.com/orgs/{owner}/invitation",
        )
    if membership is None or membership.get("state") != "active":
        return AifError(
            f"you ({live.me}) aren't a member of {owner}, so you can't create its repos",
            f"ask an owner of {owner} to add you",
        )
    return None


def origin_problem(live: Live, origin: str | None) -> AifError | None:
    """An origin that isn't the factory repo, which the first commit would be pushed to."""
    name = live.name("factory")
    if origin is None or names_repo(origin, name):
        return None
    if live.factory is not None and live.branch("factory", FACTORY_BRANCH) is not None:
        return None
    return AifError(
        f"this factory repo's origin is {pin.shown_url(origin)}, not {name}",
        f"run git remote set-url origin https://github.com/{name}.git, or name that repo "
        "in repos.factory.name",
    )


def factory_clash(live: Live, state: State, origin: str | None) -> AifError | None:
    """A repo by the factory repo's name that isn't the factory's: the state
    doesn't know it, and the checkout's origin isn't it."""
    name = live.name("factory")
    found = live.factory
    if found is None or _recorded(state, "repo", name, found):
        return None
    if origin is not None and names_repo(origin, name):
        return None
    how = "set-url" if origin is not None else "add"
    return AifError(
        f"{name} already exists, and isn't this factory's repo",
        f"name a new repo in repos.factory.name; or, if this checkout is that repo's, run "
        f"git remote {how} origin https://github.com/{name}.git",
    )


def monorepo_problem(live: Live, state: State) -> AifError | None:
    """A monorepo to create that exists, but isn't the factory's; or one to
    adopt that doesn't exist, or has no base branch."""
    spec = live.spec
    name = live.name("monorepo")
    base = spec.pipeline.base_branch
    found = live.monorepo
    if spec.repos.monorepo.mode == "create":
        if found is None or _recorded(state, "repo", name, found):
            return None
        return AifError(
            f"{name} already exists, and isn't this factory's repo",
            "set repos.monorepo.mode: adopt to work in it (as when .aif/state.json was lost), "
            "or name a new repo in repos.monorepo.name",
        )
    if found is None:
        return AifError(
            f"{name} doesn't exist, so the factory can't adopt it",
            f"create it with a {base} branch, or set repos.monorepo.mode: create",
        )
    if live.branch("monorepo", base) is None:
        default = found.get("default_branch")
        instead = f", {default}" if default and default != base else ""
        return AifError(
            f"{name} has no {base} branch, so the factory can't adopt it",
            f"push a {base} branch, or set pipeline.base_branch to its default branch{instead}",
        )
    return None


def problems(live: Live, state: State, origin: str | None) -> list[AifError]:
    """What stops `apply`: a repo you can't create, a clash, or a monorepo
    that can't be adopted."""
    found = [
        cannot_create(live) if live.needs_creating else None,
        origin_problem(live, origin),
        factory_clash(live, state, origin),
        monorepo_problem(live, state),
    ]
    return [problem for problem in found if problem is not None]


def status(live: Live, state: State, role: Role) -> str:
    """What `apply` makes of a repo, once `problems` finds none."""
    found = live.repo(role)
    if found is None:
        return "to create"
    if role == "monorepo" and not _recorded(state, "repo", live.name(role), found):
        return "to adopt"
    return "the factory's own"


def free_plan(live: Live, role: Role) -> AifError | None:
    """Why a repo gets no rulesets, if GitHub says its owner is on GitHub Free
    and the repo is, or will be, private."""
    if live.plan_name != "free":
        return None
    found = live.repo(role)
    if found is not None:
        private = found.get("private") is not False
    else:
        private = role == "monorepo" or live.spec.repos.factory.visibility != "public"
    return without_rulesets(live, role) if private else None


def without_rulesets(live: Live, role: Role) -> AifError:
    name = live.name(role)
    branch = FACTORY_BRANCH if role == "factory" else live.spec.pipeline.base_branch
    plan = "Pro" if live.mine else "Team"
    return AifError(
        f"{name} is private, and GitHub Free has no rulesets for private repos, so nothing "
        f"protects its {branch} branch",
        f"upgrade {live.owner} to GitHub {plan}, or make {name} public; then run aif apply again",
    )


def warnings(live: Live) -> list[AifError]:
    """What `apply` can't do for you, and goes on without: rulesets on GitHub
    Free, and what needs an admin of a repo."""
    found = [problem for role in ROLES if (problem := free_plan(live, role)) is not None]
    for role in ROLES:
        repo = live.repo(role)
        if repo is None or _can(repo, "admin"):
            continue
        name = live.name(role)
        what = "rulesets or settings" if role == "monorepo" else "rulesets"
        request, link = _ask("admin", name)
        found.append(
            AifError(
                f"you aren't an admin of {name}, so aif apply waits for one to set its {what}",
                f"{request}: {link}",
            )
        )
    return found


def find_control(live: Live, state: State) -> Json | None:
    """The control issue: the one the state records, or else an open issue
    with its title or marker."""
    spec = live.spec
    record = state.get(NAME, "issue", spec.tracker.repo)
    if record is not None:
        issue = _recorded_issue(live, record)
        if issue is not None:
            return issue
    title, marker = control_title(spec), control_marker(spec)
    for issue in live.github.issues(spec.tracker.repo):
        if issue.get("title") == title or marker in str(issue.get("body") or ""):
            return issue
    return None


def _recorded_issue(live: Live, record: Record) -> Json | None:
    number = record.get("number")
    if not isinstance(number, int):
        return None
    issue = live.github.issue(live.spec.tracker.repo, number)
    return issue if issue is not None and "pull_request" not in issue else None


def _recorded(state: State, kind: str, name: str, found: Json) -> bool:
    record = state.get(NAME, kind, name)
    return record is not None and record.get("id") == found.get("id")


def _can(found: Json | None, right: Right) -> bool:
    """Whether you have a right on a repo; True for one that doesn't exist
    yet, which you would create, or whose rights GitHub doesn't show."""
    if found is None or not isinstance(found.get("permissions"), dict):
        return True
    return found["permissions"].get(right) is True


def _ask(right: Right, repo: str) -> tuple[str, str]:
    what = "make you an admin of it" if right == "admin" else "give you write access to it"
    return f"ask an admin of {repo} to {what}", f"https://github.com/{repo}/settings/access"


def _require(found: Json | None, right: Right, repo: str) -> None:
    if not _can(found, right):
        raise Waiting(*_ask(right, repo))


def _wait(resource: Resource, right: Right, repo: str, data: dict[str, Any]) -> Change:
    needs = f"an admin of {repo}" if right == "admin" else f"write access to {repo}"
    request, link = _ask(right, repo)
    return Change(
        resource, "waiting", f"needs {needs} (below)", request=request, link=link, data=data
    )


def _warning(error: AifError) -> str:
    return f"{error.message}; {error.fix}" if error.fix else error.message


def _same(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _and(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


# the provider


class GitHubProvider:
    """Plans the repos, then what is on them, in the order it applies them."""

    name = NAME
    needs: tuple[str, ...] = ()

    def plan(self, ctx: Context) -> list[Change]:
        live = Live.of(ctx)
        git = Git(ctx.root, ctx.clients.run)
        origin = git.origin()
        found = problems(live, ctx.state, origin)
        if found:
            raise found[0]
        changes = [_plan_factory(ctx, live, git, origin), *_plan_monorepo(ctx, live)]
        # What needs write access comes before what needs an admin, since
        # apply stops at the first change that waits on someone else.
        changes += _plan_labels(ctx, live)
        changes += _plan_control(ctx, live)
        for role in ROLES:
            changes += _plan_rulesets(ctx, live, role)
        changes.append(_plan_settings(ctx, live))
        changes += _later(ctx.spec)
        return changes

    def apply(self, ctx: Context, change: Change) -> None:
        live = Live.of(ctx)
        kind, action, role = change.resource.kind, change.action, change.data.get("role")
        if kind == "repo" and role == "factory":
            _apply_factory(ctx, live)
        elif kind == "repo" and role == "monorepo":
            _apply_monorepo(ctx, live)
        elif kind == "pull request" and action == "create":
            _apply_files(ctx, live)
        elif kind == "labels" and action == "delete":
            _delete_labels(ctx, live)
        elif kind == "labels":
            _apply_labels(ctx, live)
        elif kind == "rulesets" and role in ROLES:
            _apply_rulesets(ctx, live, "factory" if role == "factory" else "monorepo")
        elif kind == "settings":
            _apply_settings(ctx, live)
        elif kind == "issue" and action == "delete":
            _close_control(ctx, live)
        elif kind == "issue":
            _apply_control(ctx, live)
        else:
            raise ValueError(f"github can't {action} {change.resource}")


# plan


def _plan_factory(ctx: Context, live: Live, git: Git, origin: str | None) -> Change:
    name = live.name("factory")
    resource = Resource(NAME, "repo", name)
    data = {"role": "factory"}
    found = live.factory
    if found is None:
        visibility = ctx.spec.repos.factory.visibility
        return Change(resource, "create", f"{visibility}; {SPEC} and the rendered tree", data=data)
    ctx.state.put(NAME, "repo", name, {"id": found.get("id")})
    main = live.branch("factory", FACTORY_BRANCH)
    if main is None:
        if not _can(found, "push"):
            return _wait(resource, "push", name, data)
        return Change(resource, "update", "push the first commit", data=data)
    for warning in _drift(git, origin, name, main):
        ctx.warn(warning)
    return Change(resource, "no-op", data=data)


def _drift(git: Git, origin: str | None, name: str, main: Json) -> list[str]:
    """How the checkout differs from the factory repo's main (D6): after its
    first commit, the factory repo changes by PR."""
    if not git.is_repo():
        return [f"this factory repo isn't a git checkout of {name}: clone it, and run aif there"]
    out = []
    if origin is None:
        out.append(
            f"this checkout has no origin: run git remote add origin https://github.com/{name}.git"
        )
    elif not names_repo(origin, name):
        out.append(f"this checkout's origin is {pin.shown_url(origin)}, not {name}")
    if git.dirty():
        out.append("this checkout has changes not committed: commit them, and merge them by PR")
    if git.head() != (main.get("commit") or {}).get("sha"):
        out.append(f"this checkout isn't at {name}'s main: pull it, or merge your branch by PR")
    return out


def _plan_monorepo(ctx: Context, live: Live) -> list[Change]:
    spec = ctx.spec
    name = live.name("monorepo")
    resource = Resource(NAME, "repo", name)
    data = {"role": "monorepo"}
    found = live.monorepo
    if found is None:
        stacks = spec.repos.monorepo.stacks
        detail = f"from {', '.join(stacks)}" if stacks else "with the factory's files"
        return [Change(resource, "create", detail, data=data)]
    ctx.state.put(NAME, "repo", name, {"id": found.get("id")})
    if spec.repos.monorepo.mode == "adopt":
        return [Change(resource, "no-op", data=data), _plan_files(ctx, live, found)]
    if live.branch("monorepo", spec.pipeline.base_branch) is None:
        if not _can(found, "push"):
            return [_wait(resource, "push", name, data)]
        return [Change(resource, "update", "push the first commit", data=data)]
    return [Change(resource, "no-op", data=data)]


def _plan_files(ctx: Context, live: Live, found: Json) -> Change:
    """An adopted monorepo's PR with the factory's files it lacks: opened
    once. Merged or not, the files are the monorepo's after that (D6)."""
    name = live.name("monorepo")
    resource = Resource(NAME, "pull request", name)
    data = {"role": "monorepo"}
    pull = _files_pull(live)
    if pull is not None:
        ctx.state.put(NAME, "pull request", name, {"number": pull.get("number")})
        return Change(resource, "no-op", data=data)
    base = ctx.spec.pipeline.base_branch
    files = monorepo_files(ctx.spec)
    missing = [path for path in files if live.github.contents(name, path, base) is None]
    if not missing:
        return Change(resource, "no-op", data=data)
    if not _can(found, "push"):
        return _wait(resource, "push", name, data)
    return Change(
        resource, "create", f"{_count(len(missing), 'file')} on {FILES_BRANCH}", data=data
    )


def _files_pull(live: Live) -> Json | None:
    head = f"{live.owner}:{FILES_BRANCH}"
    pulls = live.github.pulls(live.name("monorepo"), head=head, state="all")
    return pulls[0] if pulls else None


def _plan_labels(ctx: Context, live: Live) -> list[Change]:
    tracker = ctx.spec.tracker.repo
    resource = Resource(NAME, "labels", tracker)
    data = {"role": "tracker"}
    wanted = labels(ctx.spec)
    found = live.repo(live.tracker_role)
    if found is None:
        return [Change(resource, "create", _count(len(wanted), "label"), data=data)]
    have = live.github.labels(tracker)
    create, update = _label_changes(wanted, have)
    stale = _stale_labels(ctx, have)
    ctx.state.put(NAME, "labels", tracker, {"names": [label.name for label in wanted] + stale})
    out = []
    if not create and not update:
        out.append(Change(resource, "no-op", data=data))
    elif not _can(found, "push"):
        out.append(_wait(resource, "push", tracker, data))
    elif len(create) == len(wanted):
        out.append(Change(resource, "create", _count(len(wanted), "label"), data=data))
    else:
        parts = [f"{len(create)} to create"] if create else []
        parts += [f"{len(update)} to update"] if update else []
        out.append(Change(resource, "update", ", ".join(parts), data=data))
    if stale:
        detail = ", ".join(stale) if len(stale) <= 3 else _count(len(stale), "label")
        out.append(Change(resource, "delete", detail, data=data))
    return out


def _label_changes(
    wanted: list[Label], have: list[Json]
) -> tuple[list[Label], list[tuple[Label, Json]]]:
    """The labels to create, and those to update with the live label each
    replaces. Names match whatever their case, as on GitHub."""
    by_name = {str(label.get("name", "")).casefold(): label for label in have}
    create: list[Label] = []
    update: list[tuple[Label, Json]] = []
    for label in wanted:
        current = by_name.get(label.name.casefold())
        if current is None:
            create.append(label)
        elif not _same_label(label, current):
            update.append((label, current))
    return create, update


def _same_label(label: Label, current: Json) -> bool:
    return (
        current.get("name") == label.name
        and str(current.get("color", "")).lower() == label.color
        and (current.get("description") or "") == label.description
    )


def _stale_labels(ctx: Context, have: list[Json]) -> list[str]:
    """Live labels the factory no longer wants: ones the state records, or
    with the label prefix."""
    spec = ctx.spec
    wanted = {label.name.casefold() for label in labels(spec)}
    record = ctx.state.get(NAME, "labels", spec.tracker.repo) or {}
    recorded = {str(name).casefold() for name in record.get("names") or []}
    prefix = spec.tracker.label_prefix.casefold()
    stale = []
    for label in have:
        name = str(label.get("name", ""))
        key = name.casefold()
        if key not in wanted and (key in recorded or (prefix and key.startswith(prefix))):
            stale.append(name)
    return stale


def _plan_rulesets(ctx: Context, live: Live, role: Role) -> list[Change]:
    name = live.name(role)
    resource = Resource(NAME, "rulesets", name)
    data = {"role": role}
    wanted = rulesets(ctx.spec, role)
    problem = free_plan(live, role)
    if problem is not None:
        ctx.warn(_warning(problem))
        return []
    found = live.repo(role)
    if found is None:
        return [Change(resource, "create", _ruleset_detail(wanted), data=data)]
    brief = _repo_rulesets(live.github, name)
    if brief is None:
        ctx.warn(_warning(without_rulesets(live, role)))
        return []
    ids: dict[str, Any] = {}
    todo = []
    for want in wanted:
        match = brief.get(want["name"])
        if match is None:
            todo.append(want)
            continue
        ids[want["name"]] = match.get("id")
        full = live.github.ruleset(name, int(match["id"]))
        if full is None or not same_ruleset(want, full):
            todo.append(want)
    if ids:
        ctx.state.put(NAME, "rulesets", name, {"ids": ids})
    else:
        ctx.state.remove(NAME, "rulesets", name)
    if not todo:
        return [Change(resource, "no-op", data=data)]
    if not _can(found, "admin"):
        return [_wait(resource, "admin", name, data)]
    action: Action = "update" if any(want["name"] in ids for want in todo) else "create"
    return [Change(resource, action, _ruleset_detail(todo), data=data)]


def _repo_rulesets(github: GitHub, repo: str) -> dict[str, Json] | None:
    """The repo's own rulesets, in brief, by name; None when its plan has none."""
    try:
        found = github.rulesets(repo)
    except HttpError as error:
        if _upgrade(error):
            return None
        raise
    return {
        str(r.get("name")): r for r in found if r.get("source_type", "Repository") == "Repository"
    }


def _upgrade(error: HttpError) -> bool:
    return error.status == 403 and UPGRADE in error.detail


def _plan_settings(ctx: Context, live: Live) -> Change:
    name = live.name("monorepo")
    resource = Resource(NAME, "settings", name)
    data = {"role": "monorepo"}
    detail = f"{ctx.spec.pipeline.pr.merge_method} only; delete branches on merge"
    found = live.monorepo
    if found is None:
        return Change(resource, "create", detail, data=data)
    if not _settings_differ(ctx.spec, found):
        return Change(resource, "no-op", data=data)
    if not _can(found, "admin"):
        return _wait(resource, "admin", name, data)
    return Change(resource, "update", detail, data=data)


def _settings_differ(spec: FactorySpec, found: Json) -> bool:
    """Whether a setting GitHub shows differs: it shows them only to those
    who can change them."""
    return any(key in found and found[key] != value for key, value in settings(spec).items())


def _plan_control(ctx: Context, live: Live) -> list[Change]:
    spec = ctx.spec
    tracker = spec.tracker.repo
    resource = Resource(NAME, "issue", tracker)
    data = {"role": "tracker"}
    found = live.repo(live.tracker_role)
    if not spec.brain.control_issue:
        record = ctx.state.get(NAME, "issue", tracker)
        issue = _recorded_issue(live, record) if record and found else None
        if issue is None or issue.get("state") != "open":
            ctx.state.remove(NAME, "issue", tracker)
            return []
        return [Change(resource, "delete", "the control issue: unpin and close it", data=data)]
    create = Change(resource, "create", "the control issue, pinned", data=data)
    if found is None:
        return [create]
    issue = find_control(live, ctx.state)
    change = create
    if issue is not None:
        ctx.state.put(NAME, "issue", tracker, {"number": issue.get("number")})
        fixes = _control_fixes(live, issue)
        if not fixes:
            return [Change(resource, "no-op", data=data)]
        change = Change(resource, "update", f"the control issue: {_and(fixes)}", data=data)
    if not _can(found, "push"):
        return [_wait(resource, "push", tracker, data)]
    return [change]


def _control_fixes(live: Live, issue: Json) -> list[str]:
    spec = live.spec
    fixes = []
    if issue.get("state") != "open":
        fixes.append("reopen it")
    if issue.get("title") != control_title(spec):
        fixes.append("set its title")
    if _normal(issue.get("body")) != _normal(control_body(spec)):
        fixes.append("set its text")
    if not _pinned(live, issue):
        fixes.append("pin it")
    return fixes


def _pinned(live: Live, issue: Json) -> bool:
    pinned = live.github.pinned_issues(live.spec.tracker.repo)
    return issue.get("number") in {p.get("number") for p in pinned}


def _later(spec: FactorySpec) -> list[Change]:
    """The deploy environments and their workflow, for environments that
    deploy from Actions: M4."""
    names = [env.name for env in spec.release.environments if env.deploy_from == "actions"]
    if not names:
        return []
    return [
        Change(Resource(NAME, "environments", ", ".join(names)), "later", later="M4"),
        Change(Resource(NAME, "workflow", "deploy.yml"), "later", later="M4"),
    ]


# apply


def _apply_factory(ctx: Context, live: Live) -> None:
    """The factory repo's first commit, in your checkout, and the repo to push
    it to: `factory.yaml`, the rendered tree, `pyproject.toml` with its
    `uv.lock` (D7) and a `.gitignore`. What you have already is kept."""
    root, run = ctx.root, ctx.clients.run
    name = live.name("factory")
    git = Git(root, run)
    origin = git.origin()
    problem = origin_problem(live, origin)
    if problem is not None:
        raise problem
    found = live.factory
    _require(found, "push", name)
    paths = _write_factory(ctx, live)
    if not git.is_repo():
        git.init(FACTORY_BRANCH)
    git.add(paths)
    if git.staged():
        git.commit(FACTORY_COMMIT)
    if git.head() is None:
        raise AifError(
            f"{root} has no commit to push", f"commit {SPEC} there, then run aif apply again"
        )
    if not (root / PIPELINE_SVG).exists():
        ctx.warn(
            f"the factory repo has no {PIPELINE_SVG}, since Graphviz isn't installed; "
            "install it, run aif render, and merge the result by PR"
        )
    if found is None:
        description = f"{_capital(called(ctx.spec))}: its spec and generated files"
        found = _create_repo(live, "factory", ctx.spec.repos.factory.visibility, description)
        ctx.state.put(NAME, "repo", name, {"id": found.get("id")})
    if origin is None:
        git.add_remote("origin", remote_url(found, run))
    git.push("origin", f"HEAD:refs/heads/{FACTORY_BRANCH}", upstream=True)


def _write_factory(ctx: Context, live: Live) -> list[str]:
    """Writes the factory repo's files, and returns those to commit."""
    spec, root, run = ctx.spec, ctx.root, ctx.clients.run
    pyproject, lock = root / "pyproject.toml", root / "uv.lock"
    written = False
    if not pyproject.exists():
        source = pin.detect_source(ctx.ai_factory_source, run=run)
        pyproject.write_text(
            pin.pyproject(live.name("factory"), __version__, source), encoding="utf-8"
        )
        written = True
    if written or not lock.exists():
        try:
            text = pin.for_pypi(pin.uv_lock(root, run=run))
        except AifError:
            lock.unlink(missing_ok=True)
            raise
        lock.write_text(text, encoding="utf-8")
    write_tree(root, ctx.tree.files)
    _ignore(root / ".gitignore")
    forms = issue_forms(spec) if live.tracker_role == "factory" else {}
    _write_files(root, {path: text for path, text in forms.items() if not (root / path).exists()})
    prompts = [role.prompt for role in roles(spec).values() if role.prompt]
    prompts += [a.settings.prompt for a in automations(spec) if a.settings.prompt]
    docs = [
        d.removeprefix("factory:") for d in spec.intake.roadmap.docs if d.startswith("factory:")
    ]
    paths = [SPEC, *ctx.tree.files, PIPELINE_SVG, "pyproject.toml", "uv.lock", ".gitignore"]
    paths += [*prompts, *docs, *forms]
    return [path for path in dict.fromkeys(paths) if (root / path).is_file()]


def _ignore(path: Path) -> None:
    """Adds what aif keeps out of git to a `.gitignore`."""
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = {line.strip() for line in text.splitlines()}
    missing = [
        entry
        for entry in GITIGNORE
        if not lines & {entry, entry.rstrip("/"), f"/{entry}", f"/{entry.rstrip('/')}"}
    ]
    if not missing:
        return
    if text and not text.endswith("\n"):
        text += "\n"
    path.write_text(text + "".join(f"{entry}\n" for entry in missing), encoding="utf-8")


def _write_files(root: Path, files: Mapping[str, str]) -> None:
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")


def _create_repo(live: Live, role: Role, visibility: str, description: str) -> Json:
    name = live.name(role)
    try:
        return live.github.create_repo(
            name, in_org=live.in_org, visibility=visibility, description=description
        )
    except HttpError as error:
        if error.status != 403:
            raise
        raise AifError(
            f"GitHub refused to create {name}: {error.detail}",
            f"ask an owner of {live.owner} to let you create its repos",
        ) from None


def _apply_monorepo(ctx: Context, live: Live) -> None:
    """A created monorepo's first commit, from the stacks, made in a temporary
    checkout, and the private repo to push it to."""
    spec, run = ctx.spec, ctx.clients.run
    if spec.repos.monorepo.mode != "create":
        raise ValueError("an adopted monorepo is never created")
    name = live.name("monorepo")
    base = spec.pipeline.base_branch
    found = live.monorepo
    _require(found, "push", name)
    with tempfile.TemporaryDirectory(prefix="aif-") as temporary:
        directory = Path(temporary) / "monorepo"
        _write_files(directory, monorepo_files(spec))
        git = Git(directory, run)
        git.init(base)
        git.add_all()
        git.commit(MONOREPO_COMMIT)
        if found is None:
            description = f"{_capital(called(spec))}'s monorepo"
            found = _create_repo(live, "monorepo", "private", description)
            ctx.state.put(NAME, "repo", name, {"id": found.get("id")})
        git.push(remote_url(found, run), f"HEAD:refs/heads/{base}")
    fresh = live.github.repo(name)
    if fresh is not None and fresh.get("default_branch") != base and _can(fresh, "admin"):
        live.github.update_repo(name, {"default_branch": base})


def _apply_files(ctx: Context, live: Live) -> None:
    """An adopted monorepo's PR, with the factory's files it lacks on its base
    branch, from a temporary clone."""
    problem = monorepo_problem(live, ctx.state)
    if problem is not None:
        raise problem
    name = live.name("monorepo")
    found = live.monorepo
    if found is None or ctx.spec.repos.monorepo.mode != "adopt":
        raise ValueError("only an adopted monorepo, which exists, has the files PR")
    _require(found, "push", name)
    pull = _files_pull(live) or _open_files_pull(ctx, live, found)
    if pull is not None:
        ctx.state.put(NAME, "pull request", name, {"number": pull.get("number")})


def _open_files_pull(ctx: Context, live: Live, found: Json) -> Json | None:
    spec, run = ctx.spec, ctx.clients.run
    base = spec.pipeline.base_branch
    with tempfile.TemporaryDirectory(prefix="aif-") as temporary:
        git = Git(Path(temporary) / "monorepo", run)
        git.clone(remote_url(found, run), base)
        files = monorepo_files(spec)
        missing = {p: text for p, text in files.items() if not (git.directory / p).exists()}
        if not missing:
            return None
        git.new_branch(FILES_BRANCH)
        _write_files(git.directory, missing)
        git.add(list(missing))
        git.commit(FILES_COMMIT)
        git.push("origin", f"HEAD:refs/heads/{FILES_BRANCH}", force=True)
    title = f"Add {called(spec)}'s files"
    body = _files_body(spec, list(missing))
    return live.github.create_pull(
        live.name("monorepo"), title=title, head=FILES_BRANCH, base=base, body=body
    )


def _files_body(spec: FactorySpec, paths: list[str]) -> str:
    lines = [
        f"aif apply adds the files {called(spec)} needs here, which this repo doesn't have yet:",
        "",
        *(f"- `{path}`" for path in paths),
        "",
    ]
    if "AGENTS.md" in paths:
        lines += [
            "`AGENTS.md` tells the factory's agents how to work in this repo. Add what they "
            "should know: how to build, test and run the code, and what to leave alone.",
            "",
        ]
    lines.append(
        "Once this is merged, the files are this repo's own: change them by PR, as any other. "
        "aif doesn't open this PR again."
    )
    return "\n".join(lines) + "\n"


def _apply_labels(ctx: Context, live: Live) -> None:
    tracker = ctx.spec.tracker.repo
    found = _tracker(live)
    _require(found, "push", tracker)
    github = live.github
    have = github.labels(tracker)
    wanted = labels(ctx.spec)
    create, update = _label_changes(wanted, have)
    for label in create:
        github.create_label(tracker, label.name, color=label.color, description=label.description)
    for label, current in update:
        old = str(current.get("name"))
        github.update_label(
            tracker,
            old,
            new_name=label.name if old != label.name else None,
            color=label.color,
            description=label.description,
        )
    stale = _stale_labels(ctx, have)
    ctx.state.put(NAME, "labels", tracker, {"names": [label.name for label in wanted] + stale})


def _delete_labels(ctx: Context, live: Live) -> None:
    tracker = ctx.spec.tracker.repo
    _require(_tracker(live), "push", tracker)
    for name in _stale_labels(ctx, live.github.labels(tracker)):
        live.github.delete_label(tracker, name)
    ctx.state.put(NAME, "labels", tracker, {"names": [label.name for label in labels(ctx.spec)]})


def _tracker(live: Live) -> Json:
    found = live.repo(live.tracker_role)
    if found is None:
        raise AifError(f"{live.spec.tracker.repo} doesn't exist", "run aif apply again")
    return found


def _apply_rulesets(ctx: Context, live: Live, role: Role) -> None:
    name = live.name(role)
    found = live.repo(role)
    if found is None:
        raise AifError(f"{name} doesn't exist", "run aif apply again")
    _require(found, "admin", name)
    github = live.github
    brief = _repo_rulesets(github, name)
    if brief is None:
        ctx.warn(_warning(without_rulesets(live, role)))
        return
    ids: dict[str, Any] = {}
    try:
        for want in rulesets(ctx.spec, role):
            match = brief.get(want["name"])
            if match is None:
                ids[want["name"]] = github.create_ruleset(name, want).get("id")
                continue
            ids[want["name"]] = match.get("id")
            full = github.ruleset(name, int(match["id"]))
            if full is None or not same_ruleset(want, full):
                github.update_ruleset(name, int(match["id"]), want)
    except HttpError as error:
        if not _upgrade(error):
            raise
        ctx.warn(_warning(without_rulesets(live, role)))
    finally:
        if ids:
            ctx.state.put(NAME, "rulesets", name, {"ids": ids})


def _apply_settings(ctx: Context, live: Live) -> None:
    name = live.name("monorepo")
    found = live.monorepo
    if found is None:
        raise AifError(f"{name} doesn't exist", "run aif apply again")
    _require(found, "admin", name)
    live.github.update_repo(name, settings(ctx.spec))


def _apply_control(ctx: Context, live: Live) -> None:
    spec = ctx.spec
    tracker = spec.tracker.repo
    github = live.github
    _require(_tracker(live), "push", tracker)
    title, body = control_title(spec), control_body(spec)
    issue = find_control(live, ctx.state)
    if issue is None:
        issue = github.create_issue(tracker, title=title, body=body)
    else:
        fields = {
            "state": "open" if issue.get("state") != "open" else None,
            "title": title if issue.get("title") != title else None,
            "body": body if _normal(issue.get("body")) != _normal(body) else None,
        }
        changed = {key: value for key, value in fields.items() if value is not None}
        if changed:
            issue = github.update_issue(tracker, int(issue["number"]), changed)
    ctx.state.put(NAME, "issue", tracker, {"number": issue.get("number")})
    pinned = github.pinned_issues(tracker)
    if issue.get("number") in {p.get("number") for p in pinned}:
        return
    if len(pinned) >= MAX_PINNED:
        raise AifError(
            f"{tracker} has {MAX_PINNED} pinned issues, the most GitHub allows, so aif can't "
            "pin the control issue",
            f"unpin one at https://github.com/{tracker}/issues, then run aif apply again",
        )
    github.pin_issue(str(issue["node_id"]))


def _close_control(ctx: Context, live: Live) -> None:
    tracker = ctx.spec.tracker.repo
    _require(_tracker(live), "push", tracker)
    record = ctx.state.get(NAME, "issue", tracker)
    issue = _recorded_issue(live, record) if record else None
    if issue is not None:
        _close(live, issue)
    ctx.state.remove(NAME, "issue", tracker)


def _close(live: Live, issue: Json, pinned: bool | None = None) -> bool:
    """Unpins and closes the control issue. Returns whether it changed it."""
    tracker = live.spec.tracker.repo
    changed = False
    if _pinned(live, issue) if pinned is None else pinned:
        live.github.unpin_issue(str(issue["node_id"]))
        changed = True
    if issue.get("state") == "open":
        fields = {"state": "closed", "state_reason": "completed"}
        live.github.update_issue(tracker, int(issue["number"]), fields)
        changed = True
    return changed


# retire


@dataclass(frozen=True)
class Added:
    """What the factory added to its repos that is still there: the control
    issue, if it is open or pinned; the factory's labels on the tracker; and
    the `ai-factory` rulesets, by repo."""

    issue: Json | None
    pinned: bool
    labels: list[str]
    rulesets: dict[Role, list[Json]]


def added(ctx: Context, live: Live) -> Added:
    """What the factory added to its repos, as GitHub shows it to you."""
    spec = ctx.spec
    issue, pinned, names = None, False, []
    if live.repo(live.tracker_role) is not None:
        found = find_control(live, ctx.state)
        if found is not None:
            pinned = _pinned(live, found)
            issue = found if pinned or found.get("state") == "open" else None
        have = live.github.labels(spec.tracker.repo)
        wanted = {label.name.casefold() for label in labels(spec)}
        stale = set(_stale_labels(ctx, have))
        names = [
            str(label["name"])
            for label in have
            if str(label.get("name", "")).casefold() in wanted or label.get("name") in stale
        ]
    ours: dict[Role, list[Json]] = {}
    for role in ROLES:
        brief = _repo_rulesets(live.github, live.name(role)) if live.repo(role) else None
        found_rulesets = [r for key, r in (brief or {}).items() if key in (RULESET, TAG_RULESET)]
        if found_rulesets:
            ours[role] = found_rulesets
    return Added(issue, pinned, names, ours)


def retire(ctx: Context) -> list[str]:
    """Removes what the factory added to its repos (retiring, step 8): the
    control issue, unpinned and closed; the factory's labels; and the
    `ai-factory` rulesets. The repos stay. Returns what it removed. Raises
    Waiting when that needs an admin."""
    live = Live.of(ctx)
    github = live.github
    tracker = ctx.spec.tracker.repo
    found = added(ctx, live)
    done = []
    if found.issue is not None or found.labels:
        _require(live.repo(live.tracker_role), "push", tracker)
    if found.issue is not None and _close(live, found.issue, found.pinned):
        done.append(f"the control issue on {tracker}")
    for label in found.labels:
        github.delete_label(tracker, label)
    if found.labels:
        done.append(f"{_count(len(found.labels), 'label')} on {tracker}")
    ctx.state.remove(NAME, "issue", tracker)
    ctx.state.remove(NAME, "labels", tracker)
    for role in ROLES:
        name = live.name(role)
        ours = found.rulesets.get(role, [])
        if ours:
            _require(live.repo(role), "admin", name)
        for ruleset in ours:
            github.delete_ruleset(name, int(ruleset["id"]))
            done.append(f"the {ruleset['name']} ruleset on {name}")
        ctx.state.remove(NAME, "rulesets", name)
    return done


RepoChoice = Literal["keep", "archive", "delete"]
REPO_CHOICES: tuple[RepoChoice, ...] = ("keep", "archive", "delete")
DELETE_SCOPE = "delete_repo"


DELETE_ASK = f"run gh auth refresh -s {DELETE_SCOPE}, so your gh login can delete repos"


def unrecorded(ctx: Context, live: Live, choices: Mapping[Role, RepoChoice]) -> list[str]:
    """The repos to archive or delete that the state doesn't record: aif
    only removes what it knows to be the factory's."""
    return [
        live.name(role)
        for role in ROLES
        if choices.get(role, "keep") != "keep"
        and (found := live.repo(role)) is not None
        and not _recorded(ctx.state, "repo", live.name(role), found)
    ]


def check_recorded(ctx: Context, live: Live, choices: Mapping[Role, RepoChoice]) -> None:
    """Refuse to archive or delete a repo the state doesn't record."""
    missing = unrecorded(ctx, live, choices)
    if missing:
        one = len(missing) == 1
        raise AifError(
            f"the state doesn't record {_and(missing)}, so aif can't tell "
            f"{'it is' if one else 'they are'} the factory's",
            f"run aif plan, which records {'it' if one else 'them'}, then aif retire --apply again",
        )


def retire_repos(ctx: Context, choices: Mapping[Role, RepoChoice]) -> list[str]:
    """Archives or deletes the repos, as `choices` say (retiring, step 9).
    Returns what it did. Raises Waiting when that needs an admin, or the
    `delete_repo` scope on your `gh` login."""
    live = Live.of(ctx)
    github = live.github
    check_recorded(ctx, live, choices)
    deleting = any(choices.get(r) == "delete" and live.repo(r) is not None for r in ROLES)
    scopes = github.scopes() if deleting else None
    done = []
    for role in ROLES:
        choice = choices.get(role, "keep")
        name = live.name(role)
        found = live.repo(role)
        if choice == "keep" or found is None:
            if choice == "delete":
                ctx.state.remove(NAME, "repo", name)
            continue
        _require(found, "admin", name)
        if choice == "archive":
            if not found.get("archived"):
                github.update_repo(name, {"archived": True})
                done.append(f"{name}, archived")
            continue
        if scopes is not None and DELETE_SCOPE not in scopes:
            raise Waiting(DELETE_ASK)
        try:
            github.delete_repo(name)
        except HttpError as error:
            if error.status == 403:
                raise Waiting(DELETE_ASK) from None
            raise
        ctx.state.remove(NAME, "repo", name)
        done.append(f"{name}, deleted")
    return done
