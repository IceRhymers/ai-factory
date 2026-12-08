"""`.aif/state.json`: what the providers found, cached.

Resources are found by their deterministic names. The state records their ids,
and the hash of each uploaded bundle, so that a name it doesn't know is a
clash, not the factory's own. Without it the next plan finds the factory repo
again through the checkout's origin, an adopted monorepo, the factory host,
and the principal and its secret. But it stops on the agents, automations and projects on the
Omnigent server, and on a monorepo the factory created, as it can't tell them
from someone else's. It is git-ignored, and written only when it changes.
"""

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ai_factory.errors import AifError

STATE_VERSION = 1
FILE = Path(".aif") / "state.json"
FIX = "delete it: the next plan finds what it can again, and stops on what it can't"

Record = dict[str, Any]


@dataclass
class State:
    """Each resource's record, by provider, kind and name."""

    path: Path
    factory: str
    resources: dict[str, dict[str, dict[str, Record]]] = field(default_factory=dict)
    _saved: str | None = field(default=None, repr=False)

    @classmethod
    def load(cls, root: Path, factory: str) -> "State":
        """The factory repo's state, or an empty one. A file that can't be read,
        or is another factory's, is an AifError."""
        path = root / FILE
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return cls(path, factory)
        except (OSError, UnicodeDecodeError) as error:
            raise AifError(f"can't read {path}: {error}", FIX) from None
        try:
            data = json.loads(text)
        except ValueError as error:
            raise AifError(f"{path} isn't valid JSON: {error}", FIX) from None
        if not isinstance(data, dict):
            raise AifError(f"{path} isn't aif's state", FIX)
        version = data.get("state_version")
        if version != STATE_VERSION:
            if isinstance(version, int) and version > STATE_VERSION:
                raise AifError(f"{path} was written by a newer aif", "upgrade aif, or " + FIX)
            raise AifError(f"{path} isn't aif's state: state_version is {version!r}", FIX)
        if data.get("factory") != factory:
            raise AifError(f"{path} is the state of {data.get('factory')!r}, not {factory}", FIX)
        resources = data.get("resources", {})
        if not _well_formed(resources):
            raise AifError(f"{path} isn't aif's state: resources is malformed", FIX)
        state = cls(path, factory, resources)
        state._saved = state.text()
        return state

    def get(self, provider: str, kind: str, name: str) -> Record | None:
        return self.resources.get(provider, {}).get(kind, {}).get(name)

    def put(self, provider: str, kind: str, name: str, record: Mapping[str, Any]) -> None:
        self.resources.setdefault(provider, {}).setdefault(kind, {})[name] = dict(record)

    def remove(self, provider: str, kind: str, name: str) -> None:
        kinds = self.resources.get(provider, {})
        kinds.get(kind, {}).pop(name, None)
        if kind in kinds and not kinds[kind]:
            del kinds[kind]
        if provider in self.resources and not kinds:
            del self.resources[provider]

    def text(self) -> str:
        data = {
            "state_version": STATE_VERSION,
            "factory": self.factory,
            "resources": self.resources,
        }
        return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    def save(self) -> bool:
        """Write the state if it changed, atomically. An empty state with no
        file is left unwritten. Returns whether it wrote."""
        text = self.text()
        if text == self._saved or (self._saved is None and not self.resources):
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(self.path, text)
        self._saved = text
        return True


def atomic_write(path: Path, text: str, *, mode: int = 0o644) -> None:
    """Write `path` whole or not at all: a temporary file beside it, synced,
    then a rename, then the directory synced. Without the syncs, a crash just
    after the rename can leave `path` empty."""
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    _sync_directory(path.parent)


def _sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _well_formed(resources: Any) -> bool:
    return isinstance(resources, dict) and all(
        isinstance(kinds, dict)
        and all(
            isinstance(names, dict) and all(isinstance(r, dict) for r in names.values())
            for names in kinds.values()
        )
        for kinds in resources.values()
    )
