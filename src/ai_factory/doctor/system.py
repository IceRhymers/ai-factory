"""What `aif doctor` reads of this machine beyond your home: its system files,
the commands it runs, its memory and its ports. Tests give a System of their
own."""

import getpass
import os
import socket
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ai_factory.clients import command
from ai_factory.clients.command import Result, Runner

CGROUP_MEMORY = Path("sys/fs/cgroup/memory.max")
"""A container's memory limit (cgroup v2), under the system's root."""


def physical_memory() -> int | None:
    """The machine's memory in bytes, or None where it can't be read."""
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (ValueError, OSError):
        return None


def listening(host: str, port: int) -> bool:
    """Whether something accepts connections on the port."""
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


@dataclass(frozen=True)
class System:
    root: Path = Path("/")
    """Where the system's files are: `/`, or a test's directory."""
    user: str = field(default_factory=getpass.getuser)
    """The Unix user aif runs as."""
    run: Runner | None = None
    """Runs a command; by default `command.run`."""
    physical_memory: Callable[[], int | None] = physical_memory
    listening: Callable[[str, int], bool] = listening

    def command(
        self,
        args: Sequence[str],
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> Result:
        return (self.run or command.run)(args, env=env, timeout=timeout)

    def memory(self) -> int | None:
        """The memory sessions can use, in bytes: the machine's, or a
        container's limit when that is lower."""
        total = self.physical_memory()
        try:
            text = (self.root / CGROUP_MEMORY).read_text().strip()
        except OSError:
            return total
        if not text.isdigit():
            return total
        return int(text) if total is None else min(total, int(text))
