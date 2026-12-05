"""The Databricks client against the fake: your profile and token, SCIM, rule
sets, OAuth secrets, M2M tokens and the AI Gateway's models."""

import json
from pathlib import Path

import pytest

from ai_factory.clients.command import MISSING, Result
from ai_factory.clients.databricks import (
    CONSUME,
    MANAGER_ROLE,
    Databricks,
    Profile,
    config_file,
    find_profile,
    profile_token,
    workspace_host,
)
from ai_factory.clients.http import REDACTED, HttpError, redact
from ai_factory.clients.tokens import FLAKY, m2m_token
from ai_factory.errors import AifError

from fakes.databricks import WORKSPACE, FakeDatabricks, rule_set_name

OTHER = "https://other.cloud.databricks.com"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.cloud.databricks.com",
        "https://Example.Cloud.Databricks.com/",
        "https://example.cloud.databricks.com:443/?o=1",
        " https://example.cloud.databricks.com/login ",
    ],
)
def test_workspace_host(url: str) -> None:
    assert workspace_host(url) == WORKSPACE


def test_config_file(tmp_path: Path) -> None:
    assert config_file({}, tmp_path) == tmp_path / ".databrickscfg"
    assert (
        config_file({"DATABRICKS_CONFIG_FILE": str(tmp_path / "cfg")}, tmp_path) == tmp_path / "cfg"
    )


# your profile


def _config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".databrickscfg"
    path.write_text(text)
    return path


def test_the_one_profile_for_the_workspace(tmp_path: Path) -> None:
    path = _config(
        tmp_path,
        f"[DEFAULT]\nhost = {OTHER}\n\n"
        f"[mine]\nhost = {WORKSPACE}/\nauth_type = databricks-cli\n\n"
        f"[robot]\nhost = {WORKSPACE}\nclient_id = x\nclient_secret = y\n",
    )
    assert find_profile(WORKSPACE, path=path) == Profile("mine", WORKSPACE, None)
    assert find_profile(OTHER, path=path).name == "DEFAULT"


def test_several_profiles_need_a_name(tmp_path: Path) -> None:
    path = _config(
        tmp_path,
        f"[a]\nhost = {WORKSPACE}\n\n[b]\nhost = {WORKSPACE}\ntoken = dapi{'1' * 32}\n",
    )
    with pytest.raises(AifError) as raised:
        find_profile(WORKSPACE, path=path)
    assert raised.value.message == f"2 Databricks profiles point at {WORKSPACE}: a, b"
    assert raised.value.fix == "pass --databricks-profile <name>"
    assert find_profile(WORKSPACE, name="b", path=path).token == "dapi" + "1" * 32


def test_a_named_profile_must_point_at_the_workspace(tmp_path: Path) -> None:
    path = _config(tmp_path, f"[other]\nhost = {OTHER}\n")
    with pytest.raises(AifError, match=f"points at {OTHER}, not {WORKSPACE}"):
        find_profile(WORKSPACE, name="other", path=path)
    with pytest.raises(AifError, match="has no profile missing"):
        find_profile(WORKSPACE, name="missing", path=path)


def test_no_profile_says_how_to_log_in(tmp_path: Path) -> None:
    path = _config(tmp_path, f"[other]\nhost = {OTHER}\n")
    with pytest.raises(AifError) as raised:
        find_profile(WORKSPACE, path=path)
    assert raised.value.fix == f"run databricks auth login --host {WORKSPACE}"
    with pytest.raises(AifError, match="there is no Databricks config file"):
        find_profile(WORKSPACE, path=tmp_path / "missing")
    with pytest.raises(AifError, match="can't read"):
        find_profile(WORKSPACE, path=_config(tmp_path, "host = x\n"))


def test_a_profile_token_is_its_personal_access_token() -> None:
    token = "dapi" + "2" * 32
    assert profile_token(Profile("p", WORKSPACE, token)) == token
    assert redact(token) == REDACTED


def test_an_oauth_profile_asks_the_cli() -> None:
    access = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJtZSJ9.c2lnbmF0dXJlLXZhbHVl"
    seen: list[object] = []

    def cli(args: object, **_: object) -> Result:
        seen.append(args)
        return Result(0, json.dumps({"access_token": access, "token_type": "Bearer"}), "")

    assert profile_token(Profile("p", WORKSPACE, None), cli) == access
    assert seen == [["databricks", "auth", "token", "--profile", "p"]]


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (Result(MISSING, "", ""), "the Databricks CLI isn't installed"),
        (
            Result(1, "", "Error: refresh token expired: Bearer abcdefghijklmnop\n"),
            f"the Databricks CLI gave no token for the profile p: "
            f"Error: refresh token expired: Bearer {REDACTED}",
        ),
        (Result(0, "not json", ""), "databricks auth token printed no access_token"),
    ],
)
def test_the_cli_failing_says_what_to_do(result: Result, message: str) -> None:
    with pytest.raises(AifError) as raised:
        profile_token(Profile("p", WORKSPACE, None), lambda args, **_: result)
    assert raised.value.message == message


# the workspace


@pytest.fixture
def fake() -> FakeDatabricks:
    return FakeDatabricks()


def _client(fake: FakeDatabricks, token: str) -> Databricks:
    return Databricks(WORKSPACE, lambda: token, transport=fake.transport, sleep=lambda _: None)


def test_me(fake: FakeDatabricks) -> None:
    me = _client(fake, fake.add_user("you@example.com", admin=True)).me()
    assert me["userName"] == "you@example.com"
    assert {"display": "admins"} in me["groups"]


def test_service_principals(fake: FakeDatabricks) -> None:
    admin = _client(fake, fake.add_user("admin", admin=True))
    created = admin.create_service_principal("acme-factory")
    assert created["entitlements"] == [{"value": CONSUME}]
    found = admin.service_principals(display_name="acme-factory")
    assert [p["id"] for p in found] == [created["id"]]
    assert admin.service_principals(application_id=created["applicationId"]) == found
    assert admin.service_principals(display_name="nothing") == []
    assert admin.service_principal(created["id"]) is not None
    admin.patch_service_principal(
        created["id"],
        [{"op": "add", "path": "entitlements", "value": [{"value": "allow-cluster-create"}]}],
    )
    entitlements = admin.service_principal(created["id"])["entitlements"]  # type: ignore[index]
    assert entitlements == [{"value": CONSUME}, {"value": "allow-cluster-create"}]
    admin.delete_service_principal(created["id"])
    assert admin.service_principal(created["id"]) is None


def test_principals_need_an_admin(fake: FakeDatabricks) -> None:
    user = _client(fake, fake.add_user("someone"))
    principal = fake.add_principal("acme-factory")
    with pytest.raises(HttpError) as raised:
        user.create_service_principal("acme-other")
    assert (raised.value.status, raised.value.detail) == (
        403,
        "This API is only accessible by admins",
    )
    fake.manage(principal, "someone")
    with pytest.raises(HttpError):
        user.delete_service_principal(principal.id)


def test_rule_sets_need_the_current_etag(fake: FakeDatabricks) -> None:
    admin = _client(fake, fake.add_user("admin", admin=True))
    principal = fake.add_principal("acme-factory")
    name = rule_set_name(principal.application_id)
    current = admin.rule_set(name)
    rules = [{"role": MANAGER_ROLE, "principals": ["users/admin", "users/you"]}]
    updated = admin.update_rule_set(name, current["etag"], rules)
    assert updated["grant_rules"] == rules
    with pytest.raises(HttpError) as raised:
        admin.update_rule_set(name, current["etag"], [])
    assert raised.value.status == 409


def test_secrets(fake: FakeDatabricks) -> None:
    admin = _client(fake, fake.add_user("admin", admin=True))
    principal = fake.add_principal("acme-factory")
    created = admin.create_secret(principal.id)
    assert redact(created["secret"]) == REDACTED
    assert fake.requests[-1].content == b'{"lifetime":"63072000s"}'
    assert [s["id"] for s in admin.secrets(principal.id)] == [created["id"]]
    assert "secret" not in admin.secrets(principal.id)[0]
    admin.delete_secret(principal.id, created["id"])
    assert admin.secrets(principal.id) == []


def test_a_manager_may_make_secrets(fake: FakeDatabricks) -> None:
    principal = fake.add_principal("acme-factory")
    user = _client(fake, fake.add_user("someone"))
    with pytest.raises(HttpError) as raised:
        user.create_secret(principal.id)
    assert raised.value.status == 403
    fake.manage(principal, "someone")
    assert user.create_secret(principal.id)["status"] == "ACTIVE"


def test_m2m_tokens_wait_for_a_new_principal(fake: FakeDatabricks) -> None:
    admin = _client(fake, fake.add_user("admin", admin=True))
    principal = fake.add_principal("acme-factory")
    secret = admin.create_secret(principal.id)["secret"]
    fake.refuse_tokens = 2
    sleeps: list[float] = []
    token = m2m_token(
        WORKSPACE, principal.application_id, secret, transport=fake.transport, sleep=sleeps.append
    )
    assert sleeps == [1.0, 2.0]
    assert token.fresh()
    assert redact(token.value) == REDACTED
    assert _client(fake, token.value).me()["userName"] == principal.application_id
    with pytest.raises(HttpError) as raised:
        m2m_token(
            WORKSPACE,
            principal.application_id,
            "wrong",
            transport=fake.transport,
            sleep=sleeps.append,
        )
    assert raised.value.status == 401
    assert "wrong" not in str(raised.value)


def test_a_check_of_a_secret_retries_only_what_a_new_principal_gets(
    fake: FakeDatabricks,
) -> None:
    admin = _client(fake, fake.add_user("admin", admin=True))
    principal = fake.add_principal("acme-factory")
    secret = admin.create_secret(principal.id)["secret"]
    fake.refuse_tokens = 1
    sleeps: list[float] = []
    token = m2m_token(
        WORKSPACE,
        principal.application_id,
        secret,
        transport=fake.transport,
        sleep=sleeps.append,
        retry_on=FLAKY,
    )
    assert token.fresh()
    assert sleeps == [1.0]
    with pytest.raises(HttpError) as raised:
        m2m_token(
            WORKSPACE,
            principal.application_id,
            "wrong",
            transport=fake.transport,
            sleep=sleeps.append,
            retry_on=FLAKY,
        )
    assert raised.value.status == 401
    assert sleeps == [1.0]


def test_models(fake: FakeDatabricks) -> None:
    models = _client(fake, fake.add_user("someone")).models()
    assert "system.ai.claude-opus-4-8" in [m["query_name"] for m in models]
