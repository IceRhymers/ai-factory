"""The Databricks provider, on the command line, against the fake workspace:
the principal and its entitlement, its secret in the factory's profile, what
they wait on, what stops it, retiring, and doctor's check of the principal."""

import configparser
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from ai_factory.cli import app as cli
from ai_factory.clients.databricks import Databricks
from ai_factory.doctor import checks
from ai_factory.doctor.checks import Doctor
from ai_factory.doctor.system import System
from ai_factory.errors import AifError
from ai_factory.provision import databricks as dbx
from ai_factory.provision.context import Clients, Context, Waiting
from ai_factory.provision.databricks import DatabricksProvider
from ai_factory.provision.paths import Paths
from ai_factory.provision.run import Machine
from ai_factory.provision.state import State
from ai_factory.render.files import Tree, check
from ai_factory.spec.load import load
from ai_factory.spec.model import FactorySpec

from fakes.databricks import SCIM, FakeDatabricks, Principal

runner = CliRunner()

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme"
VALID = ROOT / "tests" / "fixtures" / "specs" / "valid"
WORKSPACE = "https://acme.cloud.databricks.com"
OTHER = "https://other.cloud.databricks.com"
NAME = "acme-factory"
LINK = f"{WORKSPACE}/settings/workspace/identity-and-access/service-principals"
NEW = "for 730 days, in the profile acme-factory"
LATER = [
    "  · principals   acme-staging, acme-prod  later (M4)",
    "  · grants       dev catalog, usage view  later (M4)",
    "  · rate limits  strong, fast             later (M4)",
    "  · connections  slack, jira, glean       later (M4)",
]
CREATE_ASK = (
    f"ask a workspace admin to create the service principal {NAME}, with the "
    "workspace-consume entitlement, and to make you its manager"
)
ENTITLE_ASK = (
    f"ask a workspace admin to give the service principal {NAME} the workspace-consume entitlement"
)
MANAGER_ASK = (
    f"ask a workspace admin, or a manager of the service principal {NAME}, to make you its manager"
)
REMOVE_ASK = f"ask a workspace admin to remove the service principal {NAME} from the workspace"
RENEW = "run aif apply, which makes a new secret"


@dataclass
class World:
    """acme's factory repo, a home, the fake workspace with you in it, and the
    machine plan and apply run on."""

    root: Path
    home: Path
    fake: FakeDatabricks
    token: str
    admin_token: str

    @property
    def spec(self) -> Path:
        return self.root / "factory.yaml"

    @property
    def paths(self) -> Paths:
        return Paths("acme", self.home, "linux")

    @property
    def file(self) -> Path:
        return self.paths.databricks_file

    def edit(self, old: str, new: str) -> None:
        text = self.spec.read_text()
        assert old in text, old
        self.spec.write_text(text.replace(old, new, 1))

    def login(self, user_name: str, *, admin: bool = False) -> None:
        """Act as another workspace user."""
        self.token = self.fake.add_user(user_name, admin=admin)

    def clients(self, spec: FactorySpec, profile: str | None = None) -> Clients:
        return Clients(
            spec.identity.databricks.workspace,
            spec.omnigent.server,
            databricks_profile=profile,
            transports={"databricks": self.fake.transport},
            databricks_token=lambda: self.token,
            sleep=lambda _: None,
        )

    def machine(self) -> Machine:
        return Machine(self.home, "linux", [DatabricksProvider()], self.clients, dot=lambda: None)

    def aif(self, *args: str) -> Result:
        return runner.invoke(cli, [*args, "--spec", str(self.spec)], obj=self.machine())

    def plan(self) -> Result:
        return self.aif("plan")

    def apply(self) -> Result:
        return self.aif("apply", "--yes", "--only", "databricks")

    def applied(self) -> Result:
        """`apply`, which must succeed."""
        result = self.apply()
        assert result.exit_code == 0, result.output
        return result

    def rows(self) -> list[str]:
        """The plan's principal and secret rows, and what they wait on. The
        plan must succeed, and have acme's later rows."""
        result = self.plan()
        assert result.exit_code == 0, result.output
        lines = result.stdout.splitlines()
        rows = lines[lines.index("databricks") + 1 :]
        later = rows.index(LATER[0])
        assert rows[later : later + len(LATER)] == LATER
        return rows[:later] + rows[later + len(LATER) :]

    def loaded(self) -> tuple[FactorySpec, Tree]:
        loaded = load(self.spec)
        tree = check(loaded, self.root).tree
        assert loaded.spec is not None and tree is not None
        return loaded.spec, tree

    def context(self) -> Context:
        spec, tree = self.loaded()
        state = State.load(self.root, spec.factory.name)
        return Context(spec, self.root, tree, state, self.paths, self.clients(spec), echo=_ignore)

    def doctor(self, *, login: bool = True) -> list[tuple[str, str, str | None]]:
        """doctor's principal check: each finding's result, message and fix."""
        spec, tree = self.loaded()
        state = State.load(self.root, spec.factory.name)
        system = System(self.root, "alice")
        clients = self.clients(spec)
        d = Doctor(spec, self.root, tree, state, self.paths, clients, system, databricks_read=login)
        try:
            return [(f.status, f.message, f.fix) for f in checks.principal(d)]
        except AifError as error:
            return [("fail", error.message, error.fix)]

    def principal(self) -> Principal:
        (found,) = [p for p in self.fake.principals.values() if p.display_name == NAME]
        return found

    def profile(self) -> dict[str, str]:
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(self.file.read_text())
        return dict(parser[NAME])

    def write_profile(self, **values: str | None) -> None:
        """Change the profile's keys; None removes one."""
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(self.file.read_text())
        for key, value in values.items():
            if value is None:
                parser.remove_option(NAME, key)
            else:
                parser[NAME][key] = value
        with self.file.open("w") as out:
            parser.write(out)

    def recorded(self, kind: str) -> dict[str, str] | None:
        return State.load(self.root, "acme").get("databricks", kind, NAME)

    def as_admin(self) -> Databricks:
        return Databricks(WORKSPACE, lambda: self.admin_token, transport=self.fake.transport)


def _ignore(line: str) -> None:
    pass


@pytest.fixture
def acme(tmp_path: Path) -> World:
    """acme's factory repo; alice is a workspace admin."""
    root = tmp_path / "factory"
    root.mkdir()
    shutil.copy(ACME / "factory.yaml", root / "factory.yaml")
    shutil.copytree(ACME / "roles", root / "roles")
    fake = FakeDatabricks(WORKSPACE)
    token = fake.add_user("alice", admin=True)
    return World(root, tmp_path / "home", fake, token, token)


@pytest.fixture
def applied(acme: World) -> World:
    """acme's principal and its profile, as alice applied them."""
    acme.applied()
    return acme


# the plan, and the first apply


def test_acmes_plan_as_an_admin(acme: World) -> None:
    result = acme.plan()
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "acme: 2 to create, 4 later (M4)",
        "",
        "databricks",
        "  + principal    acme-factory             with workspace-consume",
        f"  + secret       acme-factory             {NEW}",
        *LATER,
    ]
    assert acme.fake.principals == {}
    assert not acme.file.exists()


def test_an_admin_applies_it_all(acme: World) -> None:
    result = acme.applied()
    assert result.stdout.splitlines()[-3:] == [
        f"databricks: + principal {NAME}",
        f"databricks: + secret {NAME}",
        "Applied 2 changes to acme.",
    ]
    principal = acme.principal()
    assert principal.entitlements == ["workspace-consume"]
    (secret_id,) = principal.secrets

    # the profile, private, with the secret's value, which is printed nowhere
    profile = acme.profile()
    value = principal.values[secret_id]
    assert profile == {
        "host": WORKSPACE,
        "client_id": principal.application_id,
        "client_secret": value,
        "auth_type": "oauth-m2m",
    }
    assert stat.S_IMODE(acme.file.stat().st_mode) == 0o600
    assert stat.S_IMODE(acme.file.parent.stat().st_mode) == 0o700
    assert value not in result.output

    # the state has the ids and the expiry, never the value
    assert acme.recorded("principal") == {
        "id": principal.id,
        "application_id": principal.application_id,
    }
    assert acme.recorded("secret") == {
        "id": secret_id,
        "principal": principal.id,
        "expire_time": principal.secrets[secret_id]["expire_time"],
    }
    state = (acme.root / ".aif" / "state.json").read_text()
    assert value not in state

    # the profile's token is the principal's
    clients = acme.clients(acme.loaded()[0])
    token = clients.m2m(profile["client_id"], profile["client_secret"])
    me = clients.as_principal(token.value).me()
    assert me["userName"] == principal.application_id
    assert me["displayName"] == NAME

    # and the next apply has nothing to do
    assert acme.rows() == []
    assert acme.applied().stdout.splitlines()[-1] == "Nothing to do."
    assert list(acme.principal().secrets) == [secret_id]


def test_the_profile_keeps_the_files_other_profiles(acme: World) -> None:
    acme.file.parent.mkdir(parents=True)
    acme.file.write_text(
        f"[DEFAULT]\nhost = {OTHER}\ntoken = dapi0\n\n"
        f"[{NAME}]\nhost = {WORKSPACE}\n\n"
        f"[later]\nhost = {OTHER}\n"
    )
    acme.applied()
    parser = configparser.ConfigParser(default_section="\x00", interpolation=None)
    parser.read_string(acme.file.read_text())
    assert parser.sections() == ["DEFAULT", NAME, "later"]
    assert dict(parser["DEFAULT"]) == {"host": OTHER, "token": "dapi0"}
    assert dict(parser["later"]) == {"host": OTHER}
    assert parser[NAME]["client_id"] == acme.principal().application_id
    assert stat.S_IMODE(acme.file.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("name", "later"),
    [
        (
            "minimal",
            [
                "  · grants       usage view    later (M4)",
                "  · rate limits  strong, fast  later (M4)",
            ],
        ),
        ("owner", []),
    ],
)
def test_the_later_rows_follow_the_spec(tmp_path: Path, name: str, later: list[str]) -> None:
    root = tmp_path / "factory"
    root.mkdir()
    shutil.copy(VALID / f"{name}.yaml", root / "factory.yaml")
    fake = FakeDatabricks()
    token = fake.add_user("alice", admin=True)
    result = World(root, tmp_path / "home", fake, token, token).plan()
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[lines.index("databricks") + 3 :] == later


# what it waits on


def test_someone_who_isnt_an_admin_waits_for_one(acme: World) -> None:
    acme.login("bob")
    result = acme.plan()
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[0] == (
        "acme: 1 to create, 1 waiting on someone else, 4 later (M4)"
    )
    assert acme.rows() == [
        "  ! principal    acme-factory             needs a workspace admin (below)",
        f"  + secret       acme-factory             {NEW}",
        "",
        "Waiting on someone else:",
        f"  principal acme-factory: {CREATE_ASK}",
        f"    {LINK}",
    ]
    result = acme.apply()
    assert result.exit_code == 3, result.output
    assert result.stdout.splitlines()[-4:] == [
        "",
        f"Waiting on someone else for principal acme-factory: {CREATE_ASK}",
        f"  {LINK}",
        "Run aif apply again once they are done.",
    ]
    assert acme.fake.principals == {}

    # an admin makes it, but doesn't make bob its manager
    principal = acme.fake.add_principal(NAME)
    assert acme.rows() == [
        "  ! secret       acme-factory             needs you to be its manager (below)",
        "",
        "Waiting on someone else:",
        f"  secret acme-factory: {MANAGER_ASK}",
        f"    {LINK}",
    ]
    result = acme.apply()
    assert result.exit_code == 3, result.output
    assert f"Waiting on someone else for secret acme-factory: {MANAGER_ASK}" in result.stdout
    assert not acme.file.exists()

    # then does
    acme.fake.manage(principal, "bob")
    assert acme.applied().stdout.splitlines()[-2:] == [
        f"databricks: + secret {NAME}",
        "Applied 1 change to acme.",
    ]
    assert acme.profile()["client_id"] == principal.application_id
    assert acme.rows() == []


def test_a_principal_without_workspace_consume(acme: World) -> None:
    principal = acme.fake.add_principal(NAME, entitlements=())
    acme.login("bob")
    acme.fake.manage(principal, "bob")
    assert acme.rows() == [
        "  ! principal    acme-factory             lacks workspace-consume (below)",
        f"  + secret       acme-factory             {NEW}",
        "",
        "Waiting on someone else:",
        f"  principal acme-factory: {ENTITLE_ASK}",
        f"    {LINK}",
    ]
    result = acme.apply()
    assert result.exit_code == 3, result.output
    assert f"Waiting on someone else for principal acme-factory: {ENTITLE_ASK}" in result.stdout
    assert principal.entitlements == []

    # an admin's apply adds it
    acme.token = acme.admin_token
    assert acme.rows() == [
        "  ~ principal    acme-factory             add workspace-consume",
        f"  + secret       acme-factory             {NEW}",
    ]
    acme.applied()
    assert principal.entitlements == ["workspace-consume"]
    assert acme.rows() == []


def test_what_the_workspace_refuses_an_admin(acme: World) -> None:
    principals = f"{SCIM}/ServicePrincipals"
    acme.fake.fail("POST", principals, status=403, body={"detail": "only accessible by admins"})
    result = acme.apply()
    assert result.exit_code == 3, result.output
    assert f"Waiting on someone else for principal acme-factory: {CREATE_ASK}" in result.stdout

    acme.fake.fail("POST", principals, status=409, body={"detail": "already exists"})
    result = acme.apply()
    assert result.exit_code == 1
    assert f"a service principal named {NAME} was made in {WORKSPACE} while aif apply ran" in (
        result.output
    )

    acme.fake.add_principal(NAME, entitlements=())
    acme.fake.fail("PATCH", f"{principals}/[0-9]+", status=403, body={"detail": "no"})
    result = acme.apply()
    assert result.exit_code == 3, result.output
    assert f"Waiting on someone else for principal acme-factory: {ENTITLE_ASK}" in result.stdout


# the secret


def test_a_new_secret_may_be_refused_at_first(acme: World) -> None:
    acme.fake.refuse_tokens = 3
    acme.applied()
    assert acme.fake.refuse_tokens == 0
    assert acme.rows() == []


def test_plan_and_doctor_try_a_new_principals_refusals_again(applied: World) -> None:
    applied.fake.refuse_tokens = 2
    assert applied.rows() == []
    applied.fake.refuse_tokens = 2
    assert [status for status, _, _ in applied.doctor()] == ["pass"]
    assert applied.fake.refuse_tokens == 0


def test_a_new_secret_that_mints_no_token(acme: World) -> None:
    acme.fake.refuse_tokens = 99
    result = acme.apply()
    assert result.exit_code == 1
    assert f"the new secret of the service principal {NAME} mints no token: it returned 400" in (
        result.output
    )
    acme.fake.refuse_tokens = 0
    assert acme.rows() == []


@pytest.mark.parametrize(
    ("values", "why"),
    [
        ({"client_secret": None}, "the profile has no client_secret"),
        ({"host": None, "client_id": None}, "the profile has no host and client_id"),
        ({"host": OTHER}, f"the profile points at {OTHER}"),
        ({"client_secret": "dose" + "0" * 32}, "the workspace refuses the profile's secret"),
    ],
)
def test_a_broken_profile_gets_a_new_secret(
    applied: World, values: dict[str, str | None], why: str
) -> None:
    (old,) = applied.principal().secrets
    applied.write_profile(**values)
    assert applied.rows() == [f"  ~ secret       acme-factory             a new one: {why}"]
    applied.applied()
    principal = applied.principal()
    (new,) = principal.secrets
    assert new != old
    assert applied.profile()["client_secret"] == principal.values[new]
    assert (applied.recorded("secret") or {})["id"] == new
    assert applied.rows() == []


def test_another_principals_profile_gets_a_new_secret(applied: World) -> None:
    other = applied.fake.add_principal("acme-other")
    secret = applied.as_admin().create_secret(other.id)["secret"]
    applied.write_profile(client_id=other.application_id, client_secret=secret)
    assert applied.rows() == [
        "  ~ secret       acme-factory             a new one: the profile is another principal's"
    ]
    applied.applied()
    assert applied.profile()["client_id"] == applied.principal().application_id
    assert len(applied.principal().secrets) == 1
    assert len(other.secrets) == 1


def test_a_lost_profile_gets_a_new_secret(applied: World) -> None:
    (old,) = applied.principal().secrets
    applied.file.unlink()
    assert applied.rows() == [f"  + secret       acme-factory             {NEW}"]
    applied.applied()
    (new,) = applied.principal().secrets
    assert new != old


def test_a_lost_state_is_found_again(applied: World) -> None:
    recorded = applied.recorded("principal"), applied.recorded("secret")
    (applied.root / ".aif" / "state.json").unlink()
    assert applied.rows() == []
    assert (applied.recorded("principal"), applied.recorded("secret")) == recorded


def test_a_deleted_principal_is_made_again(applied: World) -> None:
    old = applied.principal()
    del applied.fake.principals[old.id]
    assert applied.rows() == [
        "  + principal    acme-factory             with workspace-consume",
        f"  + secret       acme-factory             {NEW}",
    ]
    applied.applied()
    new = applied.principal()
    assert new.id != old.id
    assert applied.profile()["client_id"] == new.application_id
    assert (applied.recorded("principal") or {})["id"] == new.id


# finding the principal


def test_two_principals_by_the_name(acme: World) -> None:
    first = acme.fake.add_principal(NAME)
    second = acme.fake.add_principal(NAME)
    result = acme.plan()
    assert result.exit_code == 1
    assert f"2 service principals in {WORKSPACE} are named {NAME}" in result.output
    assert "ask a workspace admin to remove all but one" in result.output

    # the one the state records is the factory's
    state = State.load(acme.root, "acme")
    record = {"id": second.id, "application_id": second.application_id}
    state.put("databricks", "principal", NAME, record)
    state.save()
    acme.applied()
    assert (len(first.secrets), len(second.secrets)) == (0, 1)
    assert acme.profile()["client_id"] == second.application_id


def test_a_principal_not_listed_yet(applied: World) -> None:
    principal = applied.principal()
    applied.fake.fail("GET", f"{SCIM}/ServicePrincipals", status=200, body={"totalResults": 0})
    assert applied.rows() == []
    assert f"GET {SCIM}/ServicePrincipals/{principal.id}" in applied.fake.calls("GET")


# retiring


def test_retiring_as_an_admin(applied: World) -> None:
    principal = applied.principal()
    ctx = applied.context()
    assert dbx.retire(ctx) == [
        f"1 OAuth secret of the service principal {NAME}",
        f"the profile {NAME} in {applied.file}",
        f"the service principal {NAME} from {WORKSPACE}. Where the workspace shares its "
        "identities with the account, an account admin deletes it there: "
        f"databricks account service-principals delete {principal.id}",
    ]
    assert applied.fake.principals == {}
    assert not applied.file.exists()
    assert ctx.state.get("databricks", "principal", NAME) is None
    assert ctx.state.get("databricks", "secret", NAME) is None
    assert dbx.retire(applied.context()) == []


def test_retiring_keeps_the_files_other_profiles(applied: World) -> None:
    text = applied.file.read_text()
    applied.file.write_text(f"[other]\nhost = {OTHER}\n\n{text}")
    dbx.retire(applied.context())
    assert applied.file.read_text() == f"[other]\nhost = {OTHER}\n\n"


def test_retiring_removes_a_file_of_no_other_profiles(applied: World) -> None:
    """The CLI's settings, and the empty `[DEFAULT]` its logins add, are no profiles."""
    text = applied.file.read_text()
    applied.file.write_text(f"[DEFAULT]\n\n[__settings__]\nauth_storage = plaintext\n\n{text}")
    dbx.retire(applied.context())
    assert not applied.file.exists()


def test_a_setting_keeps_the_files_profiles(tmp_path: Path) -> None:
    path = tmp_path / "databrickscfg"
    path.write_text(f"[other]\nhost = {OTHER}\n")
    dbx.write_setting(path, "auth_storage", "plaintext")
    want = f"[other]\nhost = {OTHER}\n\n[__settings__]\nauth_storage = plaintext\n\n"
    assert path.read_text() == want
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    dbx.write_setting(path, "auth_storage", "plaintext")
    assert path.read_text() == want
    assert dbx.remove_profile(path, "other")
    assert not path.exists()


def test_retiring_as_its_manager_waits_for_an_admin(applied: World) -> None:
    principal = applied.principal()
    applied.login("bob")
    applied.fake.manage(principal, "bob")
    ctx = applied.context()
    with pytest.raises(Waiting) as raised:
        dbx.retire(ctx)
    assert raised.value.request == REMOVE_ASK
    assert raised.value.link == LINK
    assert principal.secrets == {}
    assert not applied.file.exists()
    assert ctx.state.get("databricks", "secret", NAME) is None
    assert ctx.state.get("databricks", "principal", NAME) is not None

    # an admin's re-run removes only the principal
    applied.token = applied.admin_token
    (done,) = dbx.retire(applied.context())
    assert done.startswith(f"the service principal {NAME} from {WORKSPACE}. ")
    assert applied.fake.principals == {}


def test_retiring_waits_for_a_manager(applied: World) -> None:
    applied.login("carol")
    with pytest.raises(Waiting) as raised:
        dbx.retire(applied.context())
    assert raised.value.request == MANAGER_ASK
    assert len(applied.principal().secrets) == 1
    assert applied.file.exists()


# doctor


def test_doctor_checks_nothing_before_the_profile(acme: World) -> None:
    assert acme.doctor() == []


def test_doctor_passes_the_principal(applied: World) -> None:
    date = str((applied.recorded("secret") or {})["expire_time"])[:10]
    signs = f"{NAME} signs in through the profile {NAME}"
    passed = ("pass", f"{signs}, with workspace-consume; its secret expires on {date}", None)
    assert applied.doctor() == [passed]

    # without the state, the principal's one secret is listed
    (applied.root / ".aif" / "state.json").unlink()
    assert applied.doctor() == [passed]

    # and without your login, its entitlement isn't checked
    skipped = f"{NAME}'s workspace-consume: not checked, since your Databricks login failed"
    assert applied.doctor(login=False) == [("skip", skipped, None), ("pass", signs, None)]


def test_doctor_without_your_login_reads_the_state(applied: World) -> None:
    date = str((applied.recorded("secret") or {})["expire_time"])[:10]
    assert applied.doctor(login=False)[1] == (
        "pass",
        f"{NAME} signs in through the profile {NAME}; its secret expires on {date}",
        None,
    )


def test_doctor_warns_of_the_secrets_expiry(applied: World) -> None:
    applied.edit("warn_before: 14d", "warn_before: 800d")
    date = str((applied.recorded("secret") or {})["expire_time"])[:10]
    assert applied.doctor() == [
        (
            "warn",
            f"{NAME}'s secret, in the profile {NAME} in {applied.file}, expires on {date}",
            f"remove the profile {NAME} from {applied.file}, then run aif apply for a new secret",
        )
    ]


@pytest.mark.parametrize(
    ("values", "problem"),
    [
        ({"client_secret": None}, "has no client_secret"),
        ({"host": OTHER}, f"points at {OTHER}"),
    ],
)
def test_doctor_fails_a_broken_profile(
    applied: World, values: dict[str, str | None], problem: str
) -> None:
    applied.write_profile(**values)
    assert applied.doctor() == [("fail", f"the profile {NAME} in {applied.file} {problem}", RENEW)]


def test_doctor_fails_a_refused_secret(applied: World) -> None:
    applied.write_profile(client_secret="dose" + "0" * 32)
    assert applied.doctor() == [
        ("fail", f"{WORKSPACE} refuses the secret in the profile {NAME} in {applied.file}", RENEW)
    ]


def test_doctor_fails_another_principals_profile(applied: World) -> None:
    other = applied.fake.add_principal("acme-other")
    secret = applied.as_admin().create_secret(other.id)["secret"]
    applied.write_profile(client_id=other.application_id, client_secret=secret)
    assert applied.doctor() == [
        (
            "fail",
            f"the profile {NAME} in {applied.file} is another principal's, not {NAME}'s",
            RENEW,
        )
    ]


def test_doctor_fails_a_principal_without_workspace_consume(applied: World) -> None:
    principal = applied.principal()
    principal.entitlements = ["workspace-access"]
    fix = "run aif apply, which adds it or says whom to ask"
    assert applied.doctor() == [
        ("fail", f"the service principal {NAME} lacks workspace-consume", fix)
    ]

    # with no entitlement at all, the workspace refuses its tokens
    principal.entitlements = []
    ((status, message, refused),) = applied.doctor()
    assert status == "fail"
    assert message.startswith(
        f"{WORKSPACE} refuses the tokens of the profile {NAME} in {applied.file}: it returned 403"
    )
    assert refused == "run aif apply, which adds workspace-consume or says whom to ask"
