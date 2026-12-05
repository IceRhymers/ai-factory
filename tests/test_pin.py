"""The factory repo's pin on ai-factory (D7): where this aif came from, its
`pyproject.toml`, and `uv lock`."""

import json
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from ai_factory.clients.command import MISSING, Result
from ai_factory.errors import AifError
from ai_factory.provision.pin import (
    INDEX_FIX,
    PYPI,
    SOURCE_FIX,
    Source,
    detect_source,
    for_pypi,
    lock_indexes,
    parse_source,
    pyproject,
    ssh_to_https,
    uv_lock,
)

SHA = "0123456789abcdef0123456789abcdef01234567"
REPO = "https://github.com/example-org/ai-factory"


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:example-org/ai-factory.git",
        "git@github.com:example-org/ai-factory",
        "ssh://git@github.com/example-org/ai-factory.git",
        "ssh://git@github.com:22/example-org/ai-factory.git",
        "https://github.com/example-org/ai-factory.git",
        "https://github.com/example-org/ai-factory/",
        "https://x-access-token:secret-value@github.com/example-org/ai-factory.git",
        "git+https://GitHub.com/example-org/ai-factory",
    ],
)
def test_ssh_to_https(url: str) -> None:
    assert ssh_to_https(url) == REPO


def test_ssh_to_https_keeps_an_https_port() -> None:
    assert (
        ssh_to_https("https://git.example.com:8443/a/b.git") == "https://git.example.com:8443/a/b"
    )


@pytest.mark.parametrize("url", ["/home/me/ai-factory", "file:///home/me/ai-factory", "github.com"])
def test_ssh_to_https_refuses_what_actions_cant_fetch(url: str) -> None:
    with pytest.raises(AifError) as caught:
        ssh_to_https(url)
    assert caught.value.fix == SOURCE_FIX


def test_ssh_to_https_shows_no_credentials() -> None:
    with pytest.raises(AifError) as caught:
        ssh_to_https("ftp://someone:hunter22@example.com/")
    assert "hunter22" not in caught.value.message


def test_parse_source() -> None:
    assert parse_source(f"git@github.com:example-org/ai-factory.git@{SHA}") == Source(REPO, SHA)
    assert str(Source(REPO, SHA)) == f"{REPO}@{SHA}"


@pytest.mark.parametrize("value", [REPO, f"{REPO}@main", f"{REPO}@{SHA[:12]}", f"@{SHA}"])
def test_parse_source_needs_a_full_commit(value: str) -> None:
    with pytest.raises(AifError, match="isn't <git url>@<commit>"):
        parse_source(value)


# detecting it


def _never(args: Sequence[str], **_: object) -> Result:
    raise AssertionError(f"ran {args}")


def test_the_override_wins() -> None:
    source = detect_source(f"{REPO}@{SHA}", run=_never, direct_url=lambda: None)
    assert source == Source(REPO, SHA)


def test_a_git_install_names_its_commit() -> None:
    installed = {"url": f"{REPO}.git", "vcs_info": {"vcs": "git", "commit_id": SHA}}
    source = detect_source(run=_never, direct_url=lambda: json.dumps(installed))
    assert source == Source(REPO, SHA)


class Git:
    """git in a checkout: its origin, HEAD, and the remote branches with HEAD."""

    def __init__(self, contains: str = "  origin/main\n", fails: str | None = None) -> None:
        self.contains = contains
        self.fails = fails
        self.calls: list[tuple[list[str], Path | None]] = []

    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> Result:
        self.calls.append((list(args), cwd))
        if args[1] == self.fails:
            return Result(128, "", "fatal: no")
        answers = {
            "remote": "git@github.com:example-org/ai-factory.git\n",
            "rev-parse": SHA + "\n",
            "branch": self.contains,
        }
        return Result(0, answers[args[1]], "")


def _editable(path: Path) -> str:
    return json.dumps({"url": path.as_uri(), "dir_info": {"editable": True}})


def test_a_checkout_names_its_origin_and_head(tmp_path: Path) -> None:
    git = Git()
    source = detect_source(run=git, direct_url=lambda: _editable(tmp_path))
    assert source == Source(REPO, SHA)
    assert git.calls == [
        (["git", "remote", "get-url", "origin"], tmp_path),
        (["git", "rev-parse", "HEAD"], tmp_path),
        (["git", "branch", "-r", "--contains", "HEAD"], tmp_path),
    ]


def test_a_checkout_needs_head_pushed(tmp_path: Path) -> None:
    with pytest.raises(AifError, match="isn't pushed") as caught:
        detect_source(run=Git(contains=""), direct_url=lambda: _editable(tmp_path))
    assert caught.value.fix is not None and SOURCE_FIX in caught.value.fix


def test_a_checkout_with_no_origin(tmp_path: Path) -> None:
    with pytest.raises(AifError, match="git remote failed") as caught:
        detect_source(run=Git(fails="remote"), direct_url=lambda: _editable(tmp_path))
    assert caught.value.fix == SOURCE_FIX


def test_no_git(tmp_path: Path) -> None:
    def missing(args: Sequence[str], **_: object) -> Result:
        return Result(MISSING, "", "")

    with pytest.raises(AifError, match="git isn't installed"):
        detect_source(run=missing, direct_url=lambda: _editable(tmp_path))


@pytest.mark.parametrize(
    "installed",
    [
        None,
        "not json",
        json.dumps({"url": "https://example.com/ai_factory.whl", "archive_info": {}}),
    ],
)
def test_otherwise_it_asks_for_the_source(installed: str | None) -> None:
    with pytest.raises(AifError, match="wasn't installed from git") as caught:
        detect_source(run=_never, direct_url=lambda: installed)
    assert caught.value.fix == SOURCE_FIX


# pyproject.toml and uv.lock


def test_pyproject() -> None:
    text = pyproject("example-org/mini-factory", "0.1.0", Source(REPO, SHA))
    assert text.startswith("# Written by aif")
    assert tomllib.loads(text) == {
        "project": {
            "name": "mini-factory",
            "version": "0",
            "requires-python": ">=3.12",
            "dependencies": ["ai-factory==0.1.0"],
        },
        "tool": {
            "uv": {
                "package": False,
                "sources": {"ai-factory": {"git": REPO, "rev": SHA}},
            }
        },
    }


LOCK = f"""\
version = 1
requires-python = ">=3.12"

[[package]]
name = "ai-factory"
version = "0.1.0"
source = {{ git = "{REPO}?rev={SHA}#{SHA}" }}

[[package]]
name = "httpx"
version = "0.29.0"
source = {{ registry = "{PYPI}" }}

[[package]]
name = "mini-factory"
version = "0"
source = {{ virtual = "." }}

[[package]]
name = "typer"
version = "0.29.3"
source = {{ registry = "{PYPI}" }}

[[package]]
name = "omnigent"
version = "0.23.0"
source = {{ registry = "https://packages.example.com/simple" }}
"""


def test_uv_lock(tmp_path: Path) -> None:
    calls: list[tuple[list[str], Path | None]] = []

    def uv(
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> Result:
        calls.append((list(args), cwd))
        assert cwd is not None
        (cwd / "uv.lock").write_text(LOCK)
        return Result(0, "", "Resolved 5 packages\n")

    assert uv_lock(tmp_path, run=uv) == LOCK
    assert uv_lock(tmp_path, run=uv, default_index=PYPI) == LOCK
    assert calls == [
        (["uv", "lock"], tmp_path),
        (["uv", "lock", "--default-index", PYPI], tmp_path),
    ]


def test_uv_lock_fails() -> None:
    def failing(args: Sequence[str], **_: object) -> Result:
        return Result(1, "", "Resolving\nerror: no version of omnigent matches\n")

    def missing(args: Sequence[str], **_: object) -> Result:
        return Result(MISSING, "", "")

    with pytest.raises(AifError, match=r"uv lock failed in .*: error: no version of omnigent"):
        uv_lock(Path("."), run=failing)
    with pytest.raises(AifError, match="uv isn't installed"):
        uv_lock(Path("."), run=missing)


def test_lock_indexes() -> None:
    assert lock_indexes(LOCK) == [PYPI, "https://packages.example.com/simple"]
    with pytest.raises(AifError, match="isn't valid TOML"):
        lock_indexes("[[package]\n")


FILE = "ab/cd/" + "0123456789abcdef" * 3 + "0123456789ab"
AT = f"https://mirror.example.com/packages/{FILE}"
MIRRORED = f"""\
version = 1
requires-python = ">=3.12"

[[package]]
name = "ai-factory"
version = "0.1.0"
source = {{ git = "{REPO}?rev={SHA}#{SHA}" }}

[[package]]
name = "httpx"
version = "0.29.0"
source = {{ registry = "https://mirror.example.com/simple/" }}
sdist = {{ url = "{AT}/httpx-0.29.0.tar.gz", hash = "sha256:00" }}
wheels = [
    {{ url = "{AT}/httpx-0.29.0-py3-none-any.whl", hash = "sha256:11" }},
]

[[package]]
name = "typer"
version = "0.29.3"
source = {{ registry = "{PYPI}/" }}
"""


def test_for_pypi_names_pypi_for_a_mirror_of_it() -> None:
    lock = for_pypi(MIRRORED)
    assert lock_indexes(lock) == [PYPI, f"{PYPI}/"]
    assert "mirror.example.com" not in lock
    httpx = tomllib.loads(lock)["package"][1]
    files = "https://files.pythonhosted.org/packages"
    assert httpx["sdist"] == {"url": f"{files}/{FILE}/httpx-0.29.0.tar.gz", "hash": "sha256:00"}
    assert httpx["wheels"][0]["url"] == f"{files}/{FILE}/httpx-0.29.0-py3-none-any.whl"
    assert for_pypi(lock) == lock


def test_for_pypi_leaves_a_pypi_lock_alone() -> None:
    pypi = LOCK.replace("https://packages.example.com/simple", PYPI)
    assert for_pypi(pypi) == pypi


def test_for_pypi_refuses_another_index() -> None:
    other = MIRRORED.replace(f"packages/{FILE}/httpx-0.29.0.tar.gz", "files/httpx-0.29.0.tar.gz")
    with pytest.raises(AifError) as caught:
        for_pypi(other)
    assert "httpx from https://mirror.example.com/simple/" in caught.value.message
    assert caught.value.fix == INDEX_FIX
