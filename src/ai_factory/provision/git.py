"""The git aif runs: the factory repo's first commit, in your checkout, and the
monorepo's, or its PR, in a temporary one.

Pushes and clones sign in to GitHub with your `gh` login, through `gh auth
git-credential`, and never prompt. A read git can't make, as when git isn't
installed, gives None or False; a write that fails is an AifError.
"""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ai_factory.clients import command
from ai_factory.clients.command import MISSING, Result, Runner
from ai_factory.clients.http import redact
from ai_factory.errors import AifError

CREDENTIALS = ("-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential")
"""Your `gh` login, and no other credential helper."""

IDENTITY_FIX = 'run git config --global user.name "Your Name", and the same for user.email'
_NO_IDENTITY = ("Please tell me who you are", "Author identity unknown", "empty ident")


@dataclass
class Git:
    """git in one directory."""

    directory: Path
    run: Runner | None = None

    # reads

    def is_repo(self) -> bool:
        """Whether the directory is a checkout's top, not just inside one."""
        top = self._read("rev-parse", "--show-toplevel")
        return top is not None and Path(top).resolve() == self.directory.resolve()

    def origin(self) -> str | None:
        if not self.is_repo():
            return None
        return self._read("config", "--get", "remote.origin.url") or None

    def head(self) -> str | None:
        """The commit checked out; None before the first."""
        if not self.is_repo():
            return None
        return self._read("rev-parse", "--verify", "--quiet", "HEAD^{commit}") or None

    def dirty(self) -> bool:
        """Whether anything is changed, staged or untracked."""
        return bool(self._read("status", "--porcelain"))

    def staged(self) -> bool:
        """Whether anything is staged to commit."""
        result = self._run("diff", "--cached", "--quiet")
        if result.returncode == 1:
            return True
        self._check(("diff",), result)
        return False

    # writes

    def init(self, branch: str) -> None:
        self._write("init", "--quiet", "--initial-branch", branch)

    def add(self, paths: Sequence[str]) -> None:
        if paths:
            self._write("add", "--", *paths)

    def add_all(self) -> None:
        self._write("add", "--all")

    def commit(self, message: str) -> None:
        result = self._run("commit", "--quiet", "--message", message)
        if any(text in result.stderr for text in _NO_IDENTITY):
            raise AifError("git doesn't know who you are, so it can't commit", IDENTITY_FIX)
        self._check(("commit",), result)

    def add_remote(self, name: str, url: str) -> None:
        self._write("remote", "add", name, url)

    def new_branch(self, name: str) -> None:
        self._write("checkout", "--quiet", "-b", name)

    def push(
        self, remote: str, refspec: str, *, force: bool = False, upstream: bool = False
    ) -> None:
        """Push to a remote, by name or URL."""
        flags = [*(["--force"] if force else []), *(["--set-upstream"] if upstream else [])]
        self._write(*CREDENTIALS, "push", "--quiet", *flags, remote, refspec, remote_call=True)

    def clone(self, url: str, branch: str) -> None:
        """A shallow clone of `branch` into the directory, which mustn't exist yet."""
        args = ("clone", "--quiet", "--depth", "1", "--branch", branch, url, str(self.directory))
        self._write(*CREDENTIALS, *args, remote_call=True, cwd=self.directory.parent)

    # helpers

    def _run(
        self, *args: str, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> Result:
        return (self.run or command.run)(["git", *args], cwd=cwd or self.directory, env=env)

    def _read(self, *args: str) -> str | None:
        result = self._run(*args)
        return result.stdout.strip() if result.ok else None

    def _write(self, *args: str, remote_call: bool = False, cwd: Path | None = None) -> None:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"} if remote_call else None
        self._check(args, self._run(*args, cwd=cwd, env=env))

    def _check(self, args: Sequence[str], result: Result) -> None:
        if result.returncode == MISSING:
            raise AifError("git isn't installed", "install git")
        if not result.ok:
            name = next(arg for arg in args if not arg.startswith("-") and "=" not in arg)
            lines = result.stderr.strip().splitlines()
            said = f": {redact(lines[-1])}" if lines else ""
            raise AifError(f"git {name} failed in {self.directory}{said}")


def protocol(run: Runner | None = None) -> str:
    """The protocol your `gh` login uses for git: `ssh` or `https`."""
    result = (run or command.run)(["gh", "config", "get", "git_protocol", "-h", "github.com"])
    return "ssh" if result.ok and result.stdout.strip() == "ssh" else "https"


def remote_url(repo: Mapping[str, object], run: Runner | None = None) -> str:
    """The URL to push a repo to, by its REST data, in your `gh` login's protocol."""
    key = "ssh_url" if protocol(run) == "ssh" else "clone_url"
    return str(repo[key])
