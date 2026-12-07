"""The machine paths, per factory, under the factory host's Unix user.

The table is in docs/design/m1-plan.md (Machine paths). Directories are
`0700`, and files that hold a secret `0600`. The home is the Unix user's, from
the password database, not `$HOME`: the factory host runs `aif credential`
with a `HOME` of its own.
"""

import os
import pwd
import sys
from dataclasses import dataclass
from pathlib import Path

from ai_factory.errors import AifError
from ai_factory.provision.state import atomic_write

PLATFORMS = ("darwin", "linux")
PRIVATE_DIR = 0o700
SECRET_FILE = 0o600
SOCKET_PATH = {"darwin": 104, "linux": 108}
"""A Unix socket's path limit, in bytes, with its NUL."""
TMUX_SOCKET = len("/omnigent-terminal-XXXXXXXX/tmux.sock")
"""What Omnigent adds to `TMPDIR` for a terminal's tmux socket."""


def user_home() -> Path:
    """This Unix user's home, from the password database."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


@dataclass(frozen=True)
class Paths:
    """Where one factory's files live on this machine. `home` is the Unix
    user's home; `platform` is `sys.platform`'s `darwin` or `linux`."""

    factory: str
    home: Path
    platform: str = sys.platform

    def __post_init__(self) -> None:
        if self.platform not in PLATFORMS:
            raise AifError(
                f"aif runs a factory host on macOS or Linux, not {self.platform}",
                "run aif on a Mac, or on Linux with systemd --user",
            )

    # ~/.config/ai-factory/<factory>/

    @property
    def config(self) -> Path:
        return self.home / ".config" / "ai-factory" / self.factory

    @property
    def env(self) -> Path:
        """The factory's tokens, and the App's ids and key path."""
        return self.config / "env"

    @property
    def app_key(self) -> Path:
        return self.config / "github-app.pem"

    @property
    def databricks_file(self) -> Path:
        """The principal's M2M profile; in `owner` mode, your login's too."""
        return self.config / "databrickscfg"

    @property
    def databricks_backup(self) -> Path:
        """The Databricks CLI's copy of `databricks_file` from before it last
        wrote it: in `owner` mode, its login leaves one."""
        return self.config / "databrickscfg.bak"

    @property
    def host_env(self) -> Path:
        return self.config / "host.env"

    @property
    def omnigent_config(self) -> Path:
        """The factory host's `OMNIGENT_CONFIG_HOME`."""
        return self.config / "omnigent"

    @property
    def registration(self) -> Path:
        """`factory.json`: the factory repo's path and the Brain's URL."""
        return self.config / "factory.json"

    @property
    def brain_spec(self) -> Path:
        """The spec as `apply` last applied it, which the Brain runs on (M2, D6)."""
        return self.config / "brain" / "spec.yaml"

    # ~/.local/share/ai-factory/<factory>/

    @property
    def share(self) -> Path:
        return self.home / ".local" / "share" / "ai-factory" / self.factory

    @property
    def factory_home(self) -> Path:
        """The factory host's `HOME`."""
        return self.share / "home"

    @property
    def shim(self) -> Path:
        """The `gh` shim, first on the host's `PATH`."""
        return self.share / "bin" / "gh"

    @property
    def venv(self) -> Path:
        return self.share / "venv"

    @property
    def omnigent_data(self) -> Path:
        """The factory host's `OMNIGENT_DATA_DIR`."""
        return self.share / "omnigent-data"

    def clone(self, clone: str) -> Path:
        """`workspace.clone`, with `~` as this user's home."""
        if clone == "~" or clone.startswith("~/"):
            return self.home / clone[2:]
        return Path(clone)

    def worktrees(self, clone: str) -> Path:
        """Where Omnigent puts the workers' worktrees: `<clone>-worktrees/`."""
        path = self.clone(clone)
        return path.with_name(f"{path.name}-worktrees")

    # state, cache and the unit

    @property
    def state(self) -> Path:
        """The host's log, and the Brain's store (M2)."""
        return self.home / ".local" / "state" / "ai-factory" / self.factory

    @property
    def host_log(self) -> Path:
        return self.state / "host.log"

    @property
    def brain_store(self) -> Path:
        """The Brain's SQLite store, by `brain.store`'s default."""
        return self.state / "brain.db"

    @property
    def brain_log(self) -> Path:
        return self.state / "brain.log"

    @property
    def tmp(self) -> Path:
        """The factory host's `TMPDIR`: its own, or `/tmp` when that is too long
        for a tmux socket in it. Omnigent makes each terminal's directory there
        private."""
        own = self.state / "tmp"
        if len(os.fsencode(own)) + TMUX_SOCKET < SOCKET_PATH[self.platform]:
            return own
        return Path("/tmp")

    @property
    def cache(self) -> Path:
        """Installation tokens, until five minutes before they expire."""
        return self.home / ".cache" / "ai-factory" / self.factory

    @property
    def unit_name(self) -> str:
        return f"ai-factory-{self.factory}-host"

    @property
    def unit(self) -> Path:
        """The factory host's launchd plist, or its systemd user service."""
        return self.unit_file(self.unit_name)

    @property
    def brain_unit_name(self) -> str:
        return f"ai-factory-{self.factory}"

    @property
    def brain_unit(self) -> Path:
        """The Brain's launchd plist, or its systemd user service."""
        return self.unit_file(self.brain_unit_name)

    def unit_file(self, label: str) -> Path:
        if self.platform == "darwin":
            return self.home / "Library" / "LaunchAgents" / f"{label}.plist"
        return self.home / ".config" / "systemd" / "user" / f"{label}.service"

    def private_dirs(self) -> list[Path]:
        """The factory's own directories, each `0700`."""
        return [self.config, self.share, self.state, self.cache]


def private_dir(path: Path) -> Path:
    """Make `path` and its parents, and make `path` itself `0700`."""
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(PRIVATE_DIR)
    return path


def write_private(path: Path, text: str, *, secret: bool = False) -> None:
    """Write a file in a `0700` directory, atomically; `0600` if it holds a secret."""
    private_dir(path.parent)
    atomic_write(path, text, mode=SECRET_FILE if secret else 0o644)
