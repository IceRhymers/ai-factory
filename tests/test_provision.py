"""The provider model, the state, the machine paths, the registration, and
plan and apply's order, waits and re-plans, with providers of the tests' own."""

import json
import os
import shutil
import stat
from pathlib import Path

import pytest

from ai_factory.errors import AifError
from ai_factory.provision import run
from ai_factory.provision.context import Clients, Context, Provider
from ai_factory.provision.model import PROVIDERS, Change, Plan, Resource
from ai_factory.provision.paths import Paths, private_dir, write_private
from ai_factory.provision.registration import Registration, register, spec_path
from ai_factory.provision.registration import read as read_registration
from ai_factory.provision.state import FILE, State, atomic_write
from ai_factory.render.files import check
from ai_factory.spec.load import load

from providers import Listed

VALID = Path(__file__).parent / "fixtures" / "specs" / "valid"


def _r(provider: str, kind: str, name: str) -> Resource:
    return Resource(provider, kind, name)


# changes and the plan


def test_a_change_says_why_it_waits() -> None:
    principal = _r("databricks", "principal", "mini-factory")
    with pytest.raises(ValueError, match="needs a request or a provider"):
        Change(principal, "waiting")
    with pytest.raises(ValueError, match="needs a request or a provider"):
        Change(principal, "waiting", request="ask", after="app")
    with pytest.raises(ValueError, match="only a wait"):
        Change(principal, "create", request="ask")
    with pytest.raises(ValueError, match="names its milestone"):
        Change(principal, "later")
    with pytest.raises(ValueError, match="names its milestone"):
        Change(principal, "create", later="M4")


ACME = [
    Change(_r("github", "repo", "acme/acme-factory"), "create", "private; the rendered tree"),
    Change(_r("github", "repo", "acme/acme-monorepo"), "create", "from dab-python"),
    Change(_r("github", "labels", "acme/acme-monorepo"), "update", "36 labels"),
    Change(_r("github", "label", "acme/acme-monorepo old"), "delete"),
    Change(_r("github", "environments", "staging, prod"), "later", later="M4"),
    Change(
        _r("databricks", "principal", "acme-factory"),
        "waiting",
        "needs a workspace admin (below)",
        request="ask a workspace admin to create it, and make you its manager",
        link="https://example.cloud.databricks.com/settings/workspace/identity-and-access",
    ),
    Change(_r("databricks", "principals", "acme-staging, acme-prod"), "later", later="M4"),
    Change(_r("omnigent", "agent", "acme-builder"), "create"),
    Change(_r("omnigent", "agent", "acme-reviewer"), "no-op"),
    Change(_r("omnigent", "agent", "acme-tester"), "create"),
    Change(_r("omnigent", "agent", "acme-docs"), "create"),
    Change(_r("omnigent", "project", "Acme · Plan"), "create", '"+" starts acme-intake'),
    Change(_r("omnigent", "project", "Acme · Build"), "create"),
    Change(_r("omnigent", "automation", "acme:tick"), "create", "paused"),
    Change(_r("omnigent", "automation", "acme:sweep"), "create", "paused"),
]


def test_the_plan_shows_its_changes_grouped() -> None:
    assert Plan("acme", ACME).lines() == [
        "acme: 9 to create, 1 to update, 1 to delete with --prune, 1 waiting on someone else,"
        " 2 later (M4)",
        "",
        "github",
        "  + repo          acme/acme-factory        private; the rendered tree",
        "  + repo          acme/acme-monorepo       from dab-python",
        "  ~ labels        acme/acme-monorepo       36 labels",
        "  - label         acme/acme-monorepo old",
        "  · environments  staging, prod            later (M4)",
        "databricks",
        "  ! principal     acme-factory             needs a workspace admin (below)",
        "  · principals    acme-staging, acme-prod  later (M4)",
        "omnigent",
        "  + agents        acme-builder             and 2 more",
        '  + projects      Acme · Plan              and 1 more; "+" starts acme-intake',
        "  + automations   acme:tick                and 1 more; paused",
    ]


def test_the_plan_counts() -> None:
    plan = Plan("acme", ACME)
    assert len(plan.actionable()) == 10
    assert plan.requests() == [ACME[5]]
    assert plan.has_changes
    pruned = Plan("acme", ACME, prune=True)
    assert len(pruned.actionable()) == 11
    assert pruned.summary().startswith("acme: 9 to create, 1 to update, 1 to delete, 1 waiting")


def test_deletes_without_prune_and_later_changes_are_no_changes() -> None:
    quiet = [ACME[3], ACME[4], ACME[8]]
    plan = Plan("acme", quiet)
    assert not plan.has_changes
    assert plan.summary() == "acme: 1 to delete with --prune, 1 later (M4)"
    assert Plan("acme", quiet, prune=True).has_changes
    assert Plan("acme", [ACME[8]]).lines() == ["acme: no changes"]
    assert not Plan("acme", [ACME[8]]).has_changes


def test_waits_on_providers_are_counted_in_order() -> None:
    changes = [
        Change(_r("host", "host", "mini"), "waiting", after="databricks"),
        Change(_r("omnigent", "agent", "a"), "waiting", after="host"),
        Change(_r("omnigent", "agent", "b"), "waiting", after="host"),
    ]
    plan = Plan("mini", changes)
    assert plan.summary() == "mini: 1 waiting on databricks, 2 waiting on host"
    assert plan.has_changes
    assert plan.lines()[-2:] == [
        "omnigent",
        "  ! agents  a     and 1 more; waiting on host",
    ]


def test_the_plan_as_json() -> None:
    data = Plan("acme", ACME[4:6]).as_dict()
    assert data == {
        "factory": "acme",
        "summary": "acme: 1 waiting on someone else, 1 later (M4)",
        "has_changes": True,
        "changes": [
            {
                "provider": "github",
                "kind": "environments",
                "name": "staging, prod",
                "action": "later",
                "detail": "",
                "request": None,
                "link": None,
                "after": None,
                "later": "M4",
            },
            {
                "provider": "databricks",
                "kind": "principal",
                "name": "acme-factory",
                "action": "waiting",
                "detail": "needs a workspace admin (below)",
                "request": "ask a workspace admin to create it, and make you its manager",
                "link": "https://example.cloud.databricks.com/settings/workspace/identity-and-access",
                "after": None,
                "later": None,
            },
        ],
    }


def test_a_change_never_shows_its_data() -> None:
    change = Change(_r("app", "github app", "mini-factory"), "create", data={"key": "secret"})
    assert "secret" not in repr(change)
    assert "secret" not in json.dumps(Plan("mini", [change]).as_dict())


# the state


def test_state_round_trip(tmp_path: Path) -> None:
    state = State.load(tmp_path, "mini")
    assert state.get("github", "repo", "example-org/mini-factory") is None
    assert not state.save(), "an empty state isn't written"
    assert not (tmp_path / FILE).exists()

    state.put("github", "repo", "example-org/mini-factory", {"id": 7})
    state.put("omnigent", "agent", "mini-builder", {"id": "ag_1", "hash": "abc"})
    assert state.save()
    assert not state.save(), "nothing changed"
    data = json.loads((tmp_path / FILE).read_text())
    assert data == {
        "state_version": 1,
        "factory": "mini",
        "resources": {
            "github": {"repo": {"example-org/mini-factory": {"id": 7}}},
            "omnigent": {"agent": {"mini-builder": {"hash": "abc", "id": "ag_1"}}},
        },
    }

    again = State.load(tmp_path, "mini")
    assert again.get("omnigent", "agent", "mini-builder") == {"id": "ag_1", "hash": "abc"}
    assert not again.save()
    again.remove("omnigent", "agent", "mini-builder")
    again.remove("omnigent", "agent", "never-there")
    assert again.save()
    assert State.load(tmp_path, "mini").resources == {
        "github": {"repo": {"example-org/mini-factory": {"id": 7}}}
    }
    assert [p.name for p in (tmp_path / ".aif").iterdir()] == ["state.json"]


def test_atomic_write_syncs_the_file_then_its_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "spec.yaml"
    synced: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        synced.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        real_fsync(fd)

    def replace(src: str, dst: Path) -> None:
        synced.append("rename")
        real_replace(src, dst)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    atomic_write(target, "factory: {}\n")
    assert synced == ["file", "rename", "dir"]
    assert target.read_text() == "factory: {}\n"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{", "isn't valid JSON"),
        ("[]", "isn't aif's state"),
        ('{"state_version": "1", "factory": "mini"}', "state_version is '1'"),
        ('{"state_version": 2, "factory": "mini"}', "was written by a newer aif"),
        ('{"state_version": 1, "factory": "acme"}', "is the state of 'acme', not mini"),
        ('{"state_version": 1, "factory": "mini", "resources": {"github": []}}', "malformed"),
    ],
)
def test_state_that_cant_be_used(tmp_path: Path, text: str, message: str) -> None:
    (tmp_path / ".aif").mkdir()
    (tmp_path / FILE).write_text(text)
    with pytest.raises(AifError, match=message) as caught:
        State.load(tmp_path, "mini")
    assert caught.value.fix is not None
    assert "delete it: the next plan finds what it can again" in caught.value.fix


# the machine paths


def test_paths_on_macos(tmp_path: Path) -> None:
    paths = Paths("acme", tmp_path, "darwin")
    config = tmp_path / ".config" / "ai-factory" / "acme"
    share = tmp_path / ".local" / "share" / "ai-factory" / "acme"
    assert paths.env == config / "env"
    assert paths.app_key == config / "github-app.pem"
    assert paths.databricks_file == config / "databrickscfg"
    assert paths.databricks_backup == config / "databrickscfg.bak"
    assert paths.host_env == config / "host.env"
    assert paths.omnigent_config == config / "omnigent"
    assert paths.registration == config / "factory.json"
    assert paths.factory_home == share / "home"
    assert paths.shim == share / "bin" / "gh"
    assert paths.venv == share / "venv"
    assert paths.omnigent_data == share / "omnigent-data"
    assert paths.state == tmp_path / ".local" / "state" / "ai-factory" / "acme"
    assert paths.cache == tmp_path / ".cache" / "ai-factory" / "acme"
    assert paths.unit == tmp_path / "Library" / "LaunchAgents" / "ai-factory-acme-host.plist"
    assert paths.private_dirs() == [config, share, paths.state, paths.cache]


def test_paths_on_linux(tmp_path: Path) -> None:
    paths = Paths("acme", tmp_path, "linux")
    assert paths.unit == tmp_path / ".config/systemd/user/ai-factory-acme-host.service"


def test_the_clone(tmp_path: Path) -> None:
    paths = Paths("acme", tmp_path, "linux")
    clone = "~/.local/share/ai-factory/acme/monorepo"
    assert paths.clone(clone) == paths.share / "monorepo"
    assert paths.worktrees(clone) == paths.share / "monorepo-worktrees"
    assert paths.clone("/srv/acme/monorepo") == Path("/srv/acme/monorepo")


def test_no_windows(tmp_path: Path) -> None:
    with pytest.raises(AifError, match="macOS or Linux, not win32"):
        Paths("acme", tmp_path, "win32")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_private_files(tmp_path: Path) -> None:
    paths = Paths("acme", tmp_path, "linux")
    write_private(paths.app_key, "key\n", secret=True)
    write_private(paths.registration, "{}\n")
    assert _mode(paths.config) == 0o700
    assert _mode(paths.app_key) == 0o600
    assert _mode(paths.registration) == 0o644
    paths.cache.mkdir(parents=True, mode=0o755)
    paths.cache.chmod(0o755)
    private_dir(paths.cache)
    assert _mode(paths.cache) == 0o700


# the registration


def test_registration(tmp_path: Path) -> None:
    root = _repo(tmp_path / "repo")
    spec = load(root / "factory.yaml").spec
    assert spec is not None
    paths = Paths("mini", tmp_path / "home", "linux")
    mine = Registration.of(spec, root)
    assert mine == Registration("mini", root.resolve(), "http://127.0.0.1:6790")
    assert read_registration(paths) is None

    assert register(paths, mine)
    assert not register(paths, mine), "unchanged"
    assert json.loads(paths.registration.read_text()) == {
        "registration_version": 1,
        "factory": "mini",
        "repo": str(root.resolve()),
        "brain": "http://127.0.0.1:6790",
    }
    assert _mode(paths.config) == 0o700
    assert read_registration(paths) == mine
    assert spec_path("mini", tmp_path / "home", "linux") == root.resolve() / "factory.yaml"


def test_a_name_registered_from_another_repo_clashes(tmp_path: Path) -> None:
    paths = Paths("mini", tmp_path / "home", "linux")
    register(paths, Registration("mini", tmp_path / "one", "http://127.0.0.1:6790"))
    with pytest.raises(AifError, match=f"registered to {tmp_path / 'one'}") as caught:
        register(paths, Registration("mini", tmp_path / "two", "http://127.0.0.1:6790"))
    assert caught.value.fix is not None and str(paths.registration) in caught.value.fix


def test_finding_a_factory_by_name(tmp_path: Path) -> None:
    with pytest.raises(AifError, match="no factory mini is registered"):
        spec_path("mini", tmp_path, "linux")
    with pytest.raises(AifError, match="isn't a factory name"):
        spec_path("../mini", tmp_path, "linux")
    paths = Paths("mini", tmp_path, "linux")
    write_private(paths.registration, '{"registration_version": 1, "factory": "acme"}')
    with pytest.raises(AifError, match="isn't a registration of mini"):
        spec_path("mini", tmp_path, "linux")
    write_private(paths.registration, "{")
    with pytest.raises(AifError, match="can't read"):
        spec_path("mini", tmp_path, "linux")


# plan and apply


def _repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    shutil.copy(VALID / "minimal.yaml", root / "factory.yaml")
    return root


def _context(tmp_path: Path, *, prune: bool = False) -> tuple[Context, list[str]]:
    root = _repo(tmp_path / "repo")
    loaded = load(root / "factory.yaml")
    checked = check(loaded, root)
    assert loaded.spec is not None and checked.tree is not None
    spec = loaded.spec
    out: list[str] = []
    ctx = Context(
        spec,
        root,
        checked.tree,
        State.load(root, spec.factory.name),
        Paths(spec.factory.name, tmp_path / "home", "linux"),
        Clients.of(spec),
        prune=prune,
        echo=out.append,
    )
    return ctx, out


def _yes(question: str) -> bool:
    return True


def _no(question: str) -> bool:
    return False


def test_providers_run_in_order() -> None:
    omnigent = Listed("omnigent", "agent", needs=("host",))
    host = Listed("host", "host", needs=("databricks",))
    databricks = Listed("databricks", "principal")
    github = Listed("github", "repo")
    providers: list[Provider] = [omnigent, host, github, databricks]
    assert run.ordered(providers) == [github, databricks, host, omnigent]
    assert run.ordered(providers, "host") == [databricks, host]
    assert run.ordered(providers, "app") == []
    with pytest.raises(ValueError, match="distinct"):
        run.ordered([github, Listed("github", "repo")])
    with pytest.raises(ValueError, match="distinct"):
        run.ordered([Listed("pond", "pond")])
    with pytest.raises(ValueError, match="only the providers before it"):
        run.ordered([Listed("github", "repo", needs=("omnigent",))])
    assert tuple(p.name for p in run.providers()) == PROVIDERS
    assert PROVIDERS == ("github", "app", "databricks", "host", "omnigent", "brain")


def test_plan_writes_only_the_state(tmp_path: Path) -> None:
    ctx, _ = _context(tmp_path)

    class Finds:
        name, needs = "github", ()

        def plan(self, ctx: Context) -> list[Change]:
            ctx.state.put("github", "repo", "example-org/mini-factory", {"id": 3})
            return [Change(_r("github", "repo", "example-org/mini-factory"), "no-op")]

        def apply(self, ctx: Context, change: Change) -> None:
            raise AssertionError("plan applies nothing")

    planned = run.plan(ctx, [Finds()])
    assert planned.summary() == "mini: no changes"
    assert State.load(ctx.root, "mini").get("github", "repo", "example-org/mini-factory") == {
        "id": 3
    }
    assert sorted(p.name for p in ctx.root.iterdir()) == [".aif", "factory.yaml"]
    assert not ctx.paths.config.exists()


def test_a_provider_plans_only_its_own(tmp_path: Path) -> None:
    ctx, _ = _context(tmp_path)

    class Strays:
        name, needs = "github", ()

        def plan(self, ctx: Context) -> list[Change]:
            return [Change(_r("omnigent", "agent", "mini-builder"), "create")]

        def apply(self, ctx: Context, change: Change) -> None: ...

    with pytest.raises(ValueError, match="github planned omnigent's agent mini-builder"):
        run.plan(ctx, [Strays()])


def test_only_waits_on_an_unapplied_dependency(tmp_path: Path) -> None:
    ctx, _ = _context(tmp_path)
    github = Listed("github", "repo", ["mini-factory"])
    app = Listed("app", "installation", ["mini-factory"], needs=("github",))
    databricks = Listed("databricks", "principal", ["mini-factory"], {"mini-factory"})
    host = Listed("host", "host", ["mini"], later=["usage view"], needs=("app", "databricks"))
    providers: list[Provider] = [github, app, databricks, host]

    planned = run.plan(ctx, providers, "host")
    assert [(c.resource.name, c.action, c.after) for c in planned.changes] == [
        ("mini", "waiting", "github"),
        ("usage view", "later", None),
    ]
    assert planned.summary() == "mini: 1 waiting on github, 1 later (M4)"

    github.have.add("mini-factory")
    planned = run.plan(ctx, providers, "host")
    assert planned.changes[0].after == "app", "transitively"

    app.have.add("mini-factory")
    planned = run.plan(ctx, providers, "host")
    assert planned.summary() == "mini: 1 to create, 1 later (M4)"


def test_apply_refuses_what_waits_on_a_provider(tmp_path: Path) -> None:
    ctx, out = _context(tmp_path)
    github = Listed("github", "repo", ["mini-factory"])
    app = Listed("app", "installation", ["mini-factory"], needs=("github",))
    with pytest.raises(AifError, match="app needs github, which has changes") as caught:
        run.apply(ctx, [github, app], "app", confirm=_yes)
    assert caught.value.fix == "run aif apply --only github, or aif apply"
    assert out[0] == "mini: 1 waiting on github"
    assert github.log == app.log == []
    assert not ctx.paths.registration.exists()


def test_apply_in_order_then_nothing_to_do(tmp_path: Path) -> None:
    ctx, out = _context(tmp_path)
    github = Listed("github", "repo", ["mini-factory", "mini-monorepo"])
    app = Listed("app", "installation", ["mini-factory"], needs=("github",))
    questions: list[str] = []

    def ask(question: str) -> bool:
        questions.append(question)
        return True

    assert run.apply(ctx, [app, github], confirm=ask) == run.DONE
    assert questions == ["Apply these changes to mini?"]
    assert github.log + app.log == [
        "create github mini-factory",
        "create github mini-monorepo",
        "create app mini-factory",
    ]
    assert out[0] == "mini: 3 to create"
    assert out[-4:] == [
        "github: + repo mini-factory",
        "github: + repo mini-monorepo",
        "app: + installation mini-factory",
        "Applied 3 changes to mini.",
    ]
    assert (github.plans, app.plans) == (1, 2), "app planned again after github's changes"
    assert State.load(ctx.root, "mini").get("app", "installation", "mini-factory") == {"id": 1}
    assert read_registration(ctx.paths) == Registration.of(ctx.spec, ctx.root)

    out.clear()
    assert run.apply(ctx, [app, github], confirm=ask) == run.DONE
    assert out == ["mini: no changes", "Nothing to do."]
    assert len(questions) == 1, "nothing to ask"


def test_declining_changes_nothing(tmp_path: Path) -> None:
    ctx, out = _context(tmp_path)
    github = Listed("github", "repo", ["mini-factory"])
    assert run.apply(ctx, [github], confirm=_no) == run.FAILED
    assert out[-1] == "Cancelled: nothing changed."
    assert github.log == []
    assert not ctx.paths.registration.exists()


def test_apply_writes_the_registration_with_nothing_to_do(tmp_path: Path) -> None:
    ctx, out = _context(tmp_path)
    assert run.apply(ctx, [], confirm=_no) == run.DONE
    assert out == ["mini: no changes", "Nothing to do."]
    assert read_registration(ctx.paths) == Registration.of(ctx.spec, ctx.root)


def test_plan_and_apply_refuse_a_clash(tmp_path: Path) -> None:
    ctx, _ = _context(tmp_path)
    register(ctx.paths, Registration("mini", tmp_path / "elsewhere", "http://127.0.0.1:6790"))
    with pytest.raises(AifError, match="is registered to"):
        run.plan(ctx, [])
    with pytest.raises(AifError, match="is registered to"):
        run.apply(ctx, [], confirm=_yes)


def test_prune(tmp_path: Path) -> None:
    ctx, out = _context(tmp_path)
    github = Listed("github", "repo", ["mini-factory"], {"mini-factory", "old"})
    assert run.apply(ctx, [github], confirm=_yes) == run.DONE
    assert out == [
        "mini: 1 to delete with --prune",
        "",
        "github",
        "  - repo  old",
        "Nothing to do.",
    ]
    assert github.log == []

    ctx, out = _context(tmp_path, prune=True)
    assert run.apply(ctx, [github], confirm=_yes) == run.DONE
    assert github.log == ["delete github old"]
    assert github.have == {"mini-factory"}


def _stop(tmp_path: Path) -> tuple[Context, list[str], list[Listed]]:
    ctx, out = _context(tmp_path)
    github = Listed("github", "repo", ["mini-factory"])
    databricks = Listed(
        "databricks",
        "principal",
        ["mini-factory"],
        asks={"mini-factory": "ask a workspace admin to create it"},
    )
    host = Listed("host", "host", ["mini"], needs=("databricks",))
    return ctx, out, [github, databricks, host]


def test_apply_stops_at_a_wait_and_the_rerun_carries_on(tmp_path: Path) -> None:
    ctx, out, (github, databricks, host) = _stop(tmp_path)
    assert run.apply(ctx, [github, databricks, host], confirm=_yes) == run.WAITING
    assert github.log == ["create github mini-factory"]
    assert host.log == []
    assert "Waiting on someone else:" in out
    assert out[-4:] == [
        "",
        "Waiting on someone else for principal mini-factory: ask a workspace admin to create it",
        "  https://example.com/mini-factory",
        "Run aif apply again once they are done.",
    ]

    out.clear()
    assert run.apply(ctx, [github, databricks, host], confirm=_no) == run.WAITING, (
        "nothing to apply before the wait, so no question"
    )
    assert out[0] == "mini: 1 to create, 1 waiting on someone else"
    assert out[-3].startswith("Waiting on someone else for principal mini-factory: ")
    assert host.log == []

    databricks.asks.clear()
    databricks.have.add("mini-factory")
    out.clear()
    assert run.apply(ctx, [github, databricks, host], confirm=_yes) == run.DONE
    assert host.log == ["create host mini"]
    assert out[-1] == "Applied 1 change to mini."


def test_a_wait_found_while_applying(tmp_path: Path) -> None:
    ctx, out = _context(tmp_path)
    app = Listed("app", "github app", ["mini-factory"], refused={"mini-factory"})
    assert run.apply(ctx, [app], confirm=_yes) == run.WAITING
    assert out[-3:] == [
        "Waiting on someone else for github app mini-factory: ask an owner to make mini-factory",
        "  https://example.com/mini-factory",
        "Run aif apply again once they are done.",
    ]


def test_a_failure_keeps_what_was_done(tmp_path: Path) -> None:
    ctx, _ = _context(tmp_path)
    github = Listed("github", "repo", ["mini-factory", "mini-monorepo"], broken={"mini-monorepo"})
    with pytest.raises(AifError, match="can't make mini-monorepo"):
        run.apply(ctx, [github], confirm=_yes)
    assert State.load(ctx.root, "mini").get("github", "repo", "mini-factory") == {"id": 1}
    assert github.have == {"mini-factory"}
