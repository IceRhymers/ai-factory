"""Running the CLIs aif borrows your logins from (`gh`, `databricks`) and `git`
and `uv`, behind one signature that tests replace; and, on your terminal, the
one that signs you in."""

import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

MISSING = 127
"""The exit code for a command that isn't installed, as a shell gives."""
TIMED_OUT = 124
"""The exit code for a command that ran past its timeout, as `timeout(1)` gives."""


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


class Runner(Protocol):
    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> Result: ...


def run(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
) -> Result:
    """Run a command and capture its output. A command that isn't installed
    gives `MISSING`, and one still running after `timeout` seconds is killed
    and gives `TIMED_OUT`, not an exception."""
    try:
        done = subprocess.run(
            list(args),
            cwd=cwd,
            env=dict(env) if env is not None else None,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except FileNotFoundError:
        return Result(MISSING, "", f"{args[0]} isn't installed, or isn't on PATH")
    except subprocess.TimeoutExpired:
        return Result(TIMED_OUT, "", f"{args[0]} didn't finish within {timeout:g} seconds")
    return Result(done.returncode, done.stdout, done.stderr)


def interactive(args: Sequence[str], env: Mapping[str, str] | None = None) -> int:
    """Run a command on your terminal, its output uncaptured, and give its exit
    code: `MISSING` for one that isn't installed."""
    try:
        return subprocess.run(
            list(args), env=dict(env) if env is not None else None, check=False
        ).returncode
    except FileNotFoundError:
        return MISSING
