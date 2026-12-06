"""The httpx setup every client shares: tokens kept out of errors and logs,
retries, and tokens asked for only when a request needs one."""

import logging

import httpx
import pytest

from ai_factory.clients.http import (
    MAX_WAIT,
    REDACTED,
    SECRETS,
    Client,
    HttpError,
    RetryIf,
    json_object,
    json_objects,
    once,
    redact,
)

from fakes.server import FakeServer, reply

BASE = "https://service.example.com"


def _server() -> FakeServer:
    server = FakeServer(BASE)
    server.route("GET", "/thing", lambda request, _: reply(200, {"ok": True}))
    server.route("POST", "/thing", lambda request, _: reply(201, {"made": True}))
    return server


def _sleeps() -> list[float]:
    return []


def _client(
    server: FakeServer, sleeps: list[float], *, retries: int = 4, retry_if: RetryIf | None = None
) -> Client:
    return Client(
        "svc",
        BASE,
        transport=server.transport,
        sleep=sleeps.append,
        retries=retries,
        retry_if=retry_if,
    )


# redaction


@pytest.mark.parametrize(
    "secret",
    [
        "gho_" + "a1B2" * 9,
        "ghs_" + "Zz09" * 9,
        "github_pat_" + "x" * 30,
        "dapi" + "0123456789abcdef" * 2,
        "dose" + "fedcba9876543210" * 2,
        "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4eXoifQ.c2lnbmF0dXJl",
    ],
)
def test_token_shapes_are_redacted(secret: str) -> None:
    text = redact(f"got {secret} back")
    assert secret not in text
    assert text == f"got {REDACTED} back"


def test_authorization_values_and_keys_are_redacted() -> None:
    assert redact("Authorization: Bearer abc.def.ghi-jkl") == f"Authorization: Bearer {REDACTED}"
    assert redact("basic dXNlcjpwYXNzd29yZA==") == f"basic {REDACTED}"
    key = "-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----"
    assert redact(f"key: {key}") == f"key: {REDACTED}"


def test_registered_secrets_are_redacted_whatever_their_shape() -> None:
    value = SECRETS.add("plain-looking-secret-42")
    assert redact(f"x{value}y") == f"x{REDACTED}y"
    assert SECRETS.add("short") == "short"
    assert redact("short") == "short"


def test_errors_carry_no_token() -> None:
    token = "gho_" + "Q" * 36
    server = FakeServer(BASE)
    server.route("GET", "/echo", lambda request, _: reply(401, {"message": f"bad token {token}"}))
    client = Client("svc", BASE, token=lambda: token, transport=server.transport)
    with pytest.raises(HttpError) as raised:
        client.request("GET", "/echo")
    assert token not in str(raised.value)
    assert raised.value.status == 401
    assert str(raised.value) == f"svc: GET /echo returned 401: bad token {REDACTED}"


def test_logs_carry_no_token(caplog: pytest.LogCaptureFixture) -> None:
    token = SECRETS.add("dapi" + "9" * 32)
    with caplog.at_level(logging.DEBUG):
        logging.getLogger("ai_factory.test").warning("sent %s", token)
        logging.getLogger("httpx").warning("header Bearer %s", "abcdefghijklmnop")
    assert token not in caplog.text
    assert "abcdefghijklmnop" not in caplog.text
    assert caplog.text.count(REDACTED) == 2


def test_the_shown_path_has_no_query() -> None:
    server = FakeServer(BASE)
    server.route("POST", "/code", lambda request, _: reply(400, {"message": "no"}))
    client = Client("svc", BASE, transport=server.transport)
    with pytest.raises(HttpError) as raised:
        client.request("POST", "/code?code=s3cret-code")
    assert "s3cret-code" not in str(raised.value)
    assert raised.value.path == "/code"


@pytest.mark.parametrize(
    ("body", "detail", "code"),
    [
        (
            {"error": {"code": "not_found", "message": "Agent x not found"}},
            "Agent x not found",
            "not_found",
        ),
        ({"error_code": "PERMISSION_DENIED", "message": "nope"}, "nope", "PERMISSION_DENIED"),
        (
            {"detail": "This API is only accessible by admins"},
            "This API is only accessible by admins",
            None,
        ),
        (
            {
                "message": "Validation Failed",
                "errors": [{"code": "already_exists", "field": "name"}],
            },
            "Validation Failed; already_exists",
            None,
        ),
        ({"error": "invalid_client", "error_description": "failed"}, "failed", None),
    ],
)
def test_errors_say_what_the_service_said(body: object, detail: str, code: str | None) -> None:
    server = FakeServer(BASE)
    server.route("GET", "/x", lambda request, _: reply(403, body))
    with pytest.raises(HttpError) as raised:
        Client("svc", BASE, transport=server.transport).request("GET", "/x")
    assert (raised.value.detail, raised.value.code) == (detail, code)


# tokens


def test_the_token_is_asked_for_only_when_a_request_needs_it() -> None:
    asked: list[int] = []

    def token() -> str:
        asked.append(1)
        return "tok-" + "1" * 20

    server = _server()
    client = Client("svc", BASE, token=once(token), transport=server.transport)
    assert asked == []
    client.request("GET", "/thing", auth=False)
    assert asked == []
    assert "authorization" not in server.requests[-1].headers
    client.request("GET", "/thing")
    client.request("GET", "/thing")
    assert asked == [1]
    assert server.requests[-1].headers["authorization"] == "Bearer tok-" + "1" * 20


def test_cookies_are_never_sent_back() -> None:
    server = FakeServer(BASE)
    server.route(
        "GET", "/login", lambda request, _: reply(200, {}, {"Set-Cookie": "session=abc; Path=/"})
    )
    server.route("GET", "/thing", lambda request, _: reply(200, {}))
    client = Client("svc", BASE, transport=server.transport)
    client.request("GET", "/login")
    client.request("GET", "/thing")
    assert "cookie" not in server.requests[-1].headers


# retries


@pytest.mark.parametrize("status", [429, 502, 503, 504])
def test_busy_statuses_are_tried_again(status: int) -> None:
    server, sleeps = _server(), _sleeps()
    server.fail("POST", "/thing", status=status, times=2)
    response = _client(server, sleeps).request("POST", "/thing")
    assert response.status_code == 201
    assert sleeps == [1.0, 2.0]
    assert server.calls() == ["POST /thing"] * 3


def test_500_is_tried_again_for_get_only() -> None:
    server, sleeps = _server(), _sleeps()
    server.fail("GET", "/thing", status=500)
    assert _client(server, sleeps).request("GET", "/thing").status_code == 200
    server.fail("POST", "/thing", status=500)
    with pytest.raises(HttpError) as raised:
        _client(server, sleeps).request("POST", "/thing")
    assert raised.value.status == 500
    assert sleeps == [1.0]


def test_a_connection_that_fails_is_tried_again_for_any_method() -> None:
    server, sleeps = _server(), _sleeps()
    server.fail("POST", "/thing", status=None, times=1)
    assert _client(server, sleeps).request("POST", "/thing").status_code == 201
    assert sleeps == [1.0]


def test_a_read_timeout_is_tried_again_for_get_only() -> None:
    sleeps: list[float] = []

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client = Client("svc", BASE, transport=httpx.MockTransport(timeout), sleep=sleeps.append)
    with pytest.raises(HttpError) as raised:
        client.request("POST", "/thing")
    assert sleeps == []
    assert (raised.value.status, raised.value.detail) == (None, "timed out")
    with pytest.raises(HttpError):
        client.request("GET", "/thing")
    assert sleeps == [1.0, 2.0, 4.0, 8.0]


@pytest.mark.parametrize("status", [502, 504])
def test_a_delete_tried_again_that_finds_nothing_is_done(status: int) -> None:
    server, sleeps = _server(), _sleeps()
    server.fail("DELETE", "/gone", status=status, times=1)
    assert _client(server, sleeps).request("DELETE", "/gone").status_code == 404
    assert server.calls() == ["DELETE /gone"] * 2
    with pytest.raises(HttpError) as raised:
        _client(server, sleeps).request("DELETE", "/gone")
    assert raised.value.status == 404


def test_retries_end() -> None:
    server, sleeps = _server(), _sleeps()
    server.fail("GET", "/thing", status=None, times=10)
    with pytest.raises(HttpError) as raised:
        _client(server, sleeps, retries=2).request("GET", "/thing")
    assert str(raised.value) == f"svc: GET /thing failed: can't connect to {BASE}"
    assert len(server.requests) == 3


def test_retry_after_is_honoured_up_to_a_limit() -> None:
    server, sleeps = _server(), _sleeps()
    server.fail("GET", "/thing", status=429, headers={"Retry-After": "7"})
    server.fail("GET", "/thing", status=503, headers={"Retry-After": "3600"})
    _client(server, sleeps).request("GET", "/thing")
    assert sleeps == [7.0, MAX_WAIT]


def test_retry_if_adds_statuses() -> None:
    server, sleeps = _server(), _sleeps()
    server.fail("POST", "/thing", status=400, times=1)
    client = _client(server, sleeps, retry_if=lambda r: r.status_code == 400)
    assert client.request("POST", "/thing").status_code == 201
    server.fail("POST", "/thing", status=401, times=1)
    assert client.request("POST", "/thing", retry_if=lambda r: r.status_code == 401).status_code
    assert sleeps == [1.0, 1.0]


def test_allowed_statuses_are_returned() -> None:
    server = FakeServer(BASE)
    response = Client("svc", BASE, transport=server.transport).request("GET", "/gone", allow={404})
    assert response.status_code == 404


# JSON


def test_json_helpers_check_the_shape() -> None:
    request = httpx.Request("GET", f"{BASE}/x")
    assert json_object(httpx.Response(204, request=request)) == {}
    assert json_object(httpx.Response(200, json={"a": 1}, request=request)) == {"a": 1}
    with pytest.raises(ValueError, match="expected a JSON object"):
        json_object(httpx.Response(200, json=[1], request=request))
    assert json_objects([{"a": 1}]) == [{"a": 1}]
    with pytest.raises(ValueError):
        json_objects([1])
