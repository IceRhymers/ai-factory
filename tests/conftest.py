import webbrowser
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

import httpx
import pytest

from ai_factory.clients import command
from ai_factory.clients.command import Result

from omnigent_server import free_port, running

REACHABLE: set[str] = set()
"""The only hosts a test may reach over the network: the servers the tests start."""

collect_ignore = ["golden"]
"""The golden trees hold rendered tests of their own, which aren't aif's."""


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--update-golden",
        action="store_true",
        help="rewrite the golden files from a fresh render, instead of comparing them",
    )
    parser.addoption(
        "--omnigent",
        action="store_true",
        help="also run the tests that start a real Omnigent server (CI does)",
    )


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "omnigent_server: starts a real Omnigent server; runs with --omnigent"
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--omnigent"):
        return
    skip = pytest.mark.skip(reason="starts a real Omnigent server: run pytest --omnigent")
    for item in items:
        if "omnigent_server" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def update_golden(request: pytest.FixtureRequest) -> bool:
    return bool(request.config.getoption("--update-golden"))


@pytest.fixture(scope="session")
def omnigent_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """The URL of a throwaway Omnigent server, shared by the session's tests."""
    port = free_port()
    REACHABLE.add(f"127.0.0.1:{port}")
    with running(tmp_path_factory.mktemp("omnigent"), port) as url:
        yield url


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test reaches a real service, or your own Omnigent server: only the
    fakes' transports and the servers the tests start."""
    real = httpx.HTTPTransport.handle_request

    def guarded(self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        netloc = request.url.netloc.decode()
        if netloc not in REACHABLE:
            raise AssertionError(f"a test tried to reach {request.url.scheme}://{netloc}")
        return real(self, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", guarded)


@pytest.fixture(autouse=True)
def no_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test borrows your logins: `gh`, `databricks`, `git` and `uv` run only
    where a test passes a runner of its own."""

    def refuse(
        args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> Result:
        raise AssertionError(f"a test tried to run {args[0]}")

    def refuse_interactive(args: Sequence[str], env: Mapping[str, str] | None = None) -> int:
        raise AssertionError(f"a test tried to run {args[0]} on your terminal")

    monkeypatch.setattr(command, "run", refuse)
    monkeypatch.setattr(command, "interactive", refuse_interactive)


@pytest.fixture(autouse=True)
def no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test opens your browser: the App's flow runs where a test passes a
    browser of its own."""

    def refuse(url: str, new: int = 0, autoraise: bool = True) -> bool:
        raise AssertionError(f"a test tried to open {url} in a browser")

    monkeypatch.setattr(webbrowser, "open", refuse)
