"""What a provider is given, and what it implements.

A provider plans with what the `Context` holds: the spec, its fresh render,
the state, the machine paths and the clients. The clients are made when a
provider first uses one, so a plan that makes no calls needs no login.
"""

import sys
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Protocol

import httpx

from ai_factory.clients.brain import Brain
from ai_factory.clients.command import Runner
from ai_factory.clients.databricks import (
    Databricks,
    Profile,
    config_file,
    find_profile,
    profile_token,
)
from ai_factory.clients.github import GitHub, gh_token
from ai_factory.clients.http import TokenSource, once
from ai_factory.clients.omnigent import Omnigent
from ai_factory.clients.tokens import REFUSED, Token, app_jwt, m2m_token
from ai_factory.provision.model import Change
from ai_factory.provision.paths import Paths
from ai_factory.provision.state import State
from ai_factory.render.files import Tree
from ai_factory.spec.model import FactorySpec


@dataclass
class Clients:
    """Your clients for the factory's services, and the App's and the
    principal's own. `transports` replaces a service's (`github`,
    `databricks`, `omnigent`, `brain`), as the tests' fakes do; the tokens replace
    yours, and `run` the commands that give them."""

    workspace: str
    server: str
    databricks_profile: str | None = None
    transports: Mapping[str, httpx.BaseTransport] = field(default_factory=dict)
    github_token: TokenSource | None = None
    databricks_token: TokenSource | None = None
    run: Runner | None = None
    databricks_config: Path | None = None
    sleep: Callable[[float], None] = time.sleep
    _factory: list[GitHub | Databricks] = field(default_factory=list, repr=False)
    """The clients made with the factory's own tokens, to close."""

    @classmethod
    def of(cls, spec: FactorySpec, databricks_profile: str | None = None) -> "Clients":
        return cls(
            spec.identity.databricks.workspace,
            spec.omnigent.server,
            databricks_profile=databricks_profile,
        )

    @cached_property
    def github(self) -> GitHub:
        token = self.github_token or once(lambda: gh_token(self.run))
        return GitHub(token, transport=self.transports.get("github"), sleep=self.sleep)

    def app(self, app_id: int, key: str) -> GitHub:
        """The App's own client, with a JWT signed with its private key."""
        return self._made(lambda: app_jwt(app_id, key))

    def installation(self, token: str) -> GitHub:
        """A client with one of the App's installation tokens."""
        return self._made(lambda: token)

    def _made(self, token: TokenSource) -> GitHub:
        client = GitHub(token, transport=self.transports.get("github"), sleep=self.sleep)
        self._factory.append(client)
        return client

    @cached_property
    def databricks(self) -> Databricks:
        token = self.databricks_token or once(self._databricks_token)
        return Databricks(
            self.workspace, token, transport=self.transports.get("databricks"), sleep=self.sleep
        )

    def m2m(self, client_id: str, secret: str, *, retry_on: Collection[int] = REFUSED) -> Token:
        """A token for the factory's principal, from its OAuth secret."""
        return m2m_token(
            self.workspace,
            client_id,
            secret,
            transport=self.transports.get("databricks"),
            sleep=self.sleep,
            retry_on=retry_on,
        )

    def as_principal(self, token: str) -> Databricks:
        """A client with one of the principal's tokens."""
        client = Databricks(
            self.workspace,
            lambda: token,
            transport=self.transports.get("databricks"),
            sleep=self.sleep,
        )
        self._factory.append(client)
        return client

    @cached_property
    def omnigent(self) -> Omnigent:
        return Omnigent(self.server, transport=self.transports.get("omnigent"), sleep=self.sleep)

    def brain(self, url: str) -> Brain:
        """A factory's Brain, at its registration's URL."""
        return Brain(url, transport=self.transports.get("brain"))

    @cached_property
    def profile(self) -> Profile:
        """Your Databricks CLI profile for the workspace."""
        path = self.databricks_config or config_file()
        return find_profile(self.workspace, name=self.databricks_profile, path=path)

    def close(self) -> None:
        for made in ("github", "databricks", "omnigent"):
            client = self.__dict__.get(made)
            if client is not None:
                client.http.close()
        for ours in self._factory:
            ours.http.close()
        self._factory.clear()

    def _databricks_token(self) -> str:
        return profile_token(self.profile, self.run)


@dataclass
class Context:
    spec: FactorySpec
    root: Path
    """The factory repo."""
    tree: Tree
    """The spec's fresh render."""
    state: State
    paths: Paths
    clients: Clients
    prune: bool = False
    echo: Callable[[str], None] = print
    warn: Callable[[str], None] = field(default=lambda message: _warn(message))
    """What `apply` goes on without, on stderr."""
    ai_factory_source: str | None = None
    """`--ai-factory-source`: the ai-factory the factory repo pins, `<git url>@<commit>`."""


def _warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


class Waiting(Exception):
    """Raised by `apply` when a change turns out to need someone else: what to
    ask them for, and the link they need. `apply` stops with exit 3."""

    def __init__(self, request: str, link: str | None = None) -> None:
        super().__init__(request)
        self.request = request
        self.link = link


class Provider(Protocol):
    """One of `PROVIDERS`: it plans its resources' changes, in the order it
    applies them, and applies one at a time."""

    @property
    def name(self) -> str: ...

    @property
    def needs(self) -> tuple[str, ...]:
        """The providers that must be applied first."""
        ...

    def plan(self, ctx: Context) -> list[Change]: ...

    def apply(self, ctx: Context, change: Change) -> None:
        """Make one change, and record it in `ctx.state`. Raises Waiting when
        it needs someone else."""
        ...
