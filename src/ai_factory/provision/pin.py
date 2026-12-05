"""The factory repo's pin on ai-factory (D7).

`ai-factory` isn't on PyPI, so the factory repo's `pyproject.toml` names it
with a `[tool.uv.sources]` git entry: the commit this aif was installed from.
`detect_source` finds that commit, `pyproject` writes the file, and `uv_lock`
locks it, so `check.yml` and the factory host sync the same versions with
`--locked`. `uv lock` resolves from your own default index; `for_pypi`
rewrites a lock from a mirror of PyPI to name PyPI, which Actions can reach.
"""

import json
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from ai_factory.clients import command
from ai_factory.clients.command import MISSING, Runner
from ai_factory.clients.http import redact
from ai_factory.errors import AifError

DISTRIBUTION = "ai-factory"
PYPI = "https://pypi.org/simple"
PYPI_FILES = "https://files.pythonhosted.org/packages/"
SOURCE_FIX = "pass --ai-factory-source <git url>@<commit>"
INDEX_FIX = "set uv's default index to PyPI, or to a mirror of it, with UV_DEFAULT_INDEX"

_PYPI_PATH = re.compile(r"/packages/([0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60}/[^/?#]+)$")
"""A file's path on PyPI, which its mirrors keep: the tail of its URL."""

_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_SCP = re.compile(r"^(?:[^@/]+@)?(?P<host>[^:/]+):(?P<path>[^/].*)$")
"""git's scp-like syntax, `git@github.com:owner/repo.git`."""
_USERINFO = re.compile(r"//[^/@]*@")


@dataclass(frozen=True)
class Source:
    """A commit of ai-factory, and the https URL to fetch it from."""

    git: str
    rev: str

    def __str__(self) -> str:
        return f"{self.git}@{self.rev}"


def ssh_to_https(url: str) -> str:
    """A git remote as an https URL, with no credentials and no `.git`: what a
    uv git source names, and what Actions can fetch."""
    url = url.strip()
    scp = _SCP.match(url)
    if scp and "://" not in url:
        host, path = scp["host"], scp["path"]
    else:
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http", "ssh", "git", "git+https", "git+ssh"):
            raise AifError(f"{shown_url(url)} isn't a git URL that Actions can fetch", SOURCE_FIX)
        host = parts.hostname or ""
        if parts.scheme in ("https", "http", "git+https") and parts.port:
            host = f"{host}:{parts.port}"
        path = parts.path
    path = path.strip("/").removesuffix(".git")
    if not host or not path:
        raise AifError(f"{shown_url(url)} isn't a git URL that Actions can fetch", SOURCE_FIX)
    return f"https://{host.lower()}/{path}"


def parse_source(value: str) -> Source:
    """`--ai-factory-source`: `<git url>@<commit>`, the commit in full."""
    url, at, rev = value.strip().rpartition("@")
    if not at or not url or not _COMMIT.match(rev):
        raise AifError(
            f"--ai-factory-source {shown_url(value)} isn't <git url>@<commit>",
            "give the commit's full 40-character id, as git rev-parse HEAD prints it",
        )
    return Source(ssh_to_https(url), rev)


def installed_direct_url() -> str | None:
    """This aif's `direct_url.json`: how it was installed, if not from an index."""
    try:
        return metadata.distribution(DISTRIBUTION).read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return None


def detect_source(
    override: str | None = None,
    *,
    run: Runner | None = None,
    direct_url: Callable[[], str | None] = installed_direct_url,
) -> Source:
    """Where this aif came from:

    1. `override`, from `--ai-factory-source`;
    2. a git install's commit, from its install metadata;
    3. an install from a checkout (editable or not): its `origin` and `HEAD`,
       once `HEAD` is pushed;
    4. otherwise an AifError that asks for `--ai-factory-source`.
    """
    if override is not None:
        return parse_source(override)
    try:
        installed = json.loads(direct_url() or "null")
    except ValueError:
        installed = None
    if not isinstance(installed, dict):
        raise AifError("this aif wasn't installed from git, so it can't pin itself", SOURCE_FIX)
    url = str(installed.get("url", ""))
    vcs = installed.get("vcs_info")
    if isinstance(vcs, dict) and vcs.get("vcs") == "git" and vcs.get("commit_id"):
        return Source(ssh_to_https(url.removeprefix("git+")), str(vcs["commit_id"]))
    if url.startswith("file://"):
        return _checkout_source(Path(unquote(urlsplit(url).path)), run or command.run)
    raise AifError("this aif wasn't installed from git, so it can't pin itself", SOURCE_FIX)


def _checkout_source(directory: Path, run: Runner) -> Source:
    def git(*args: str) -> str:
        result = run(["git", *args], cwd=directory)
        if result.returncode == MISSING:
            raise AifError("git isn't installed", "install git")
        if not result.ok:
            raise AifError(
                f"aif is installed from {directory}, but git {args[0]} failed there", SOURCE_FIX
            )
        return result.stdout.strip()

    origin = git("remote", "get-url", "origin")
    head = git("rev-parse", "HEAD")
    if not git("branch", "-r", "--contains", "HEAD"):
        raise AifError(
            f"aif is installed from {directory}, whose HEAD {head[:12]} isn't pushed",
            "push it, then run this again; or " + SOURCE_FIX,
        )
    return Source(ssh_to_https(origin), head)


def pyproject(repo: str, version: str, source: Source) -> str:
    """The factory repo's `pyproject.toml`: no package of its own, just the
    pinned `ai-factory`. `repo` is the factory repo, `owner/name`."""
    name = repo.rpartition("/")[2]
    return (
        "# Written by aif when it created this repo. It pins the ai-factory that\n"
        "# check.yml and the factory host run; uv.lock pins the rest.\n"
        "[project]\n"
        f"name = {_toml(name)}\n"
        'version = "0"\n'
        'requires-python = ">=3.12"\n'
        f"dependencies = [{_toml(f'{DISTRIBUTION}=={version}')}]\n"
        "\n"
        "[tool.uv]\n"
        "package = false\n"
        "\n"
        "[tool.uv.sources]\n"
        f"{DISTRIBUTION} = {{ git = {_toml(source.git)}, rev = {_toml(source.rev)} }}\n"
    )


def uv_lock(directory: Path, *, run: Runner | None = None, default_index: str | None = None) -> str:
    """Run `uv lock` in `directory`, and return the `uv.lock` it wrote. A lock
    records the index it resolved from: `default_index` picks it."""
    args = ["uv", "lock"]
    if default_index is not None:
        args += ["--default-index", default_index]
    result = (run or command.run)(args, cwd=directory)
    if result.returncode == MISSING:
        raise AifError("uv isn't installed", "install uv: https://docs.astral.sh/uv/")
    if not result.ok:
        lines = result.stderr.strip().splitlines()
        said = f": {redact(lines[-1])}" if lines else ""
        raise AifError(f"uv lock failed in {directory}{said}")
    try:
        return (directory / "uv.lock").read_text(encoding="utf-8")
    except FileNotFoundError:
        raise AifError(f"uv lock wrote no uv.lock in {directory}") from None


def lock_indexes(lock: str) -> list[str]:
    """The package indexes a `uv.lock` resolved from, in order. Actions can
    reach only public ones."""
    found: list[str] = []
    for package in _packages(lock):
        registry = _registry(package)
        if registry is not None and registry not in found:
            found.append(registry)
    return found


def for_pypi(lock: str) -> str:
    """The lock as Actions can sync it: from PyPI. A lock resolved from a
    mirror of PyPI, one that keeps PyPI's file paths, is rewritten to name PyPI
    and its files; the hashes stay the same. A lock from any other index is an
    AifError."""
    replace: dict[str, str] = {}
    for package in _packages(lock):
        registry = _registry(package)
        if registry is None or _is_pypi(registry):
            continue
        replace[registry] = PYPI
        wheels = package.get("wheels", [])
        for file in [package.get("sdist"), *(wheels if isinstance(wheels, list) else [])]:
            url = file.get("url") if isinstance(file, dict) else None
            if url is None:
                continue
            tail = _PYPI_PATH.search(url) if isinstance(url, str) else None
            if tail is None:
                raise AifError(
                    f"uv.lock has {package.get('name')} from {shown_url(registry)}, which isn't "
                    "PyPI or a mirror of it, and Actions can't reach it",
                    INDEX_FIX,
                )
            replace[url] = PYPI_FILES + tail[1]
    for old, new in replace.items():
        lock = lock.replace(_toml(old), _toml(new))
    left = [index for index in lock_indexes(lock) if not _is_pypi(index)]
    if left:
        raise AifError(f"uv.lock still names {shown_url(left[0])} after naming PyPI", INDEX_FIX)
    return lock


def _packages(lock: str) -> list[dict[str, Any]]:
    try:
        data = tomllib.loads(lock)
    except tomllib.TOMLDecodeError as error:
        raise AifError(f"uv.lock isn't valid TOML: {error}") from None
    packages = data.get("package", [])
    return [p for p in packages if isinstance(p, dict)] if isinstance(packages, list) else []


def _registry(package: dict[str, Any]) -> str | None:
    source = package.get("source")
    registry = source.get("registry") if isinstance(source, dict) else None
    return registry if isinstance(registry, str) else None


def _is_pypi(index: str) -> bool:
    return index.rstrip("/") == PYPI


def shown_url(url: str) -> str:
    """A URL fit for a message: no credentials in it."""
    return redact(_USERINFO.sub("//", url))


def _toml(value: str) -> str:
    """A TOML basic string: JSON's escapes are TOML's."""
    return json.dumps(value)
