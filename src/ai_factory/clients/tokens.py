"""The factory's own tokens, which aif mints itself: the App's JWT and its
installation tokens, and the principal's M2M tokens."""

import base64
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
import jwt

from ai_factory.clients.databricks import workspace_host
from ai_factory.clients.github import API, GitHub
from ai_factory.clients.http import SECRETS, Client, json_object

JWT_LIFETIME = 540
"""Seconds; GitHub takes an App JWT that expires at most 10 minutes ahead."""
JWT_BACKDATE = 60
"""Seconds; covers a clock a little ahead of GitHub's."""
FRESH_FOR = timedelta(minutes=5)
"""A token this close to its expiry is not used again."""
REFUSED = frozenset({400, 401})
"""How the token endpoint refuses a principal's secret: `401` when it is
wrong, and `400` at first for a new principal (S10). A secret just made may
be refused either way for a moment."""
FLAKY = frozenset({400})
"""What S10's new principal got at first, and then never again."""


@dataclass(frozen=True)
class Token:
    value: str
    expires_at: datetime

    def fresh(self, now: datetime | None = None) -> bool:
        """Whether it has more than `FRESH_FOR` left."""
        return self.expires_at - (now or datetime.now(UTC)) > FRESH_FOR


def app_jwt(app_id: int | str, private_key: str, *, now: Callable[[], float] = time.time) -> str:
    """The App's JWT, signed with its private key (RS256)."""
    SECRETS.add(private_key)
    issued = int(now())
    payload = {"iat": issued - JWT_BACKDATE, "exp": issued + JWT_LIFETIME, "iss": str(app_id)}
    return SECRETS.add(jwt.encode(payload, private_key, algorithm="RS256"))


def installation_token(
    app_id: int | str,
    private_key: str,
    installation_id: int,
    repos: Sequence[str],
    *,
    base_url: str = API,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
) -> Token:
    """A token for exactly these repos, named `owner/name` or `name`."""
    app = GitHub(
        lambda: app_jwt(app_id, private_key, now=now),
        base_url=base_url,
        transport=transport,
        sleep=sleep,
    )
    names = [repo.rsplit("/", 1)[-1] for repo in repos]
    created = app.create_installation_token(installation_id, names)
    expires = datetime.fromisoformat(str(created["expires_at"]).replace("Z", "+00:00"))
    return Token(SECRETS.add(str(created["token"])), expires)


def m2m_token(
    workspace: str,
    client_id: str,
    client_secret: str,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
    retry_on: Collection[int] = REFUSED,
) -> Token:
    """A token for the principal, by the client-credentials grant. A refusal
    with a status in `retry_on` is tried again. A check of a secret made
    earlier passes `FLAKY`, so that a wrong one fails at once."""
    SECRETS.add(client_secret)
    basic = SECRETS.add(base64.b64encode(f"{client_id}:{client_secret}".encode()).decode())
    client = Client(
        "databricks",
        workspace_host(workspace),
        transport=transport,
        sleep=sleep,
        retry_if=lambda response: response.status_code in retry_on,
    )
    try:
        response = client.request(
            "POST",
            "/oidc/v1/token",
            data={"grant_type": "client_credentials", "scope": "all-apis"},
            headers={"Authorization": f"Basic {basic}"},
        )
    finally:
        client.close()
    body = json_object(response)
    token = SECRETS.add(str(body["access_token"]))
    expires = datetime.fromtimestamp(now() + int(body.get("expires_in", 3600)), UTC)
    return Token(token, expires)
